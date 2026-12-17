from __future__ import annotations

import dataclasses
import logging
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass

import click

from ..llm import ModelCapabilityError, fit_prompt_sections
from ..manifest import file_hash
from ..parser.base import ParseStatus
from ..parser.python_facts import PythonFacts
from ..python_fact_cache import PythonFactReader
from ..language_support import language_name_for_extension
from ..source_metadata import KNOWN_UNSUPPORTED_LANGUAGE_EXTENSIONS
from ..telemetry import RunTelemetry
from ..docs_system import classify_doc_role, DocRole
from .common import (
    APIEndpoint,
    ASSIGN_PROMPT,
    ASSIGN_SYSTEM,
    Any,
    BarColumn,
    CLASSIFY_PROMPT,
    CLASSIFY_SYSTEM,
    CONFIG_FILE_PATTERNS,
    DocBucket,
    DocPlan,
    ENTRY_POINT_NAMES,
    FRAMEWORK_INDICATORS,
    LLMClient,
    PROPOSE_PROMPT,
    PROPOSE_SYSTEM,
    Panel,
    ParsedFile,
    Path,
    Progress,
    RepoScan,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    build_call_graph,
    classify_source_kind,
    defaultdict,
    detect_endpoints,
    discover_debug_signals,
    endpoint_publication_decision,
    fnmatch,
    json,
    os,
    parse_file,
    resolve_repo_endpoints,
    supported_extensions,
    time,
)
from .common import console

logger = logging.getLogger(__name__)


def _record_scan_timing(
    timings: dict[str, float],
    telemetry: RunTelemetry | None,
    name: str,
    started_at: float,
) -> float:
    elapsed = time.perf_counter() - started_at
    timings[name] = timings.get(name, 0.0) + elapsed
    if telemetry is not None:
        telemetry.record_duration(f"scan.{name}", elapsed)
    return elapsed


def _build_repo_model_if_wanted(
    scan: RepoScan, repo_root: str, cfg: dict[str, Any]
) -> None:
    """Construct a RepositoryModel from the completed scan and attach it to the scan.

    Controlled by ``scan.build_repo_model`` config key (default: True).
    The model is additive — never alters the scan itself.
    """
    if not cfg.get("scan", {}).get("build_repo_model", True):
        return
    try:
        from ..repo_model import build_repo_model_from_scan

        model = build_repo_model_from_scan(scan, repo_root)
        scan._repo_model = model  # type: ignore[attr-defined]
    except Exception:
        pass


def _persist_scan_index(
    repo_root: Path,
    scan: RepoScan,
    cfg: dict[str, Any],
    *,
    fact_misses: set[str],
) -> None:
    """Write scan results to the persistent index and content store.

    Controlled by ``scan.persistent_index`` config key (default: True).
    RepoScan dicts remain fully populated — this is an additive write,
    not a replacement.
    """
    if not (cfg.get("scan", {}) or {}).get("persistent_index", True):
        return
    try:
        from ..content_store import ContentStore
        from ..persistent_index import PersistentIndex

        content_store = ContentStore(repo_root)
        with PersistentIndex(repo_root) as index:
            fact_rows: list[tuple[str, str, PythonFacts]] = []
            invalidate_facts = set(scan.skipped_source_reasons)
            for rel_path, content in getattr(scan, "file_contents", {}).items():
                content_hash = content_store.put(content)

                rel_path_str = str(rel_path)
                source_kind = getattr(scan, "source_kind_by_file", {}).get(
                    rel_path_str, "product"
                )
                parsed = getattr(scan, "parsed_files", {}).get(rel_path_str)
                line_count = getattr(scan, "file_line_counts", {}).get(rel_path_str, 0)
                if rel_path_str in fact_misses:
                    if parsed is not None and parsed.python_facts is not None:
                        fact_rows.append(
                            (rel_path_str, content_hash, parsed.python_facts)
                        )
                    else:
                        invalidate_facts.add(rel_path_str)

                status = (
                    parsed.parse_status
                    if parsed is not None
                    else ParseStatus.INVENTORY_ONLY
                )
                file_id = index.upsert_file(
                    rel_path=rel_path_str,
                    language=parsed.language if parsed is not None else "",
                    source_kind=source_kind,
                    parse_status=status.value,
                    line_count=line_count,
                    byte_count=len(content.encode("utf-8")),
                    content_hash=content_hash,
                )
                index.upsert_symbols(file_id, parsed.symbols if parsed else [])
                index.upsert_imports(file_id, parsed.imports if parsed else [])

            for rel_path in scan.skipped_source_reasons:
                file_id = index.upsert_file(
                    rel_path=rel_path,
                    language=language_name_for_extension(Path(rel_path).suffix.lower()),
                    source_kind=scan.source_kind_by_file.get(rel_path, "product"),
                    parse_status=ParseStatus.SKIPPED.value,
                )
                index.upsert_symbols(file_id, [])
                index.upsert_imports(file_id, [])

            # Targeted and interrupted scans cannot establish repository-wide absence.
            retained = None
            if not scan.partial and not scan.scan_scope:
                retained = {
                    path
                    for path, parsed in scan.parsed_files.items()
                    if parsed.python_facts is not None
                }
            index.sync_python_facts(
                fact_rows, invalidate=invalidate_facts, retained=retained
            )
    except Exception:
        # The index is a cache; a failed write must not fail the scan.
        logger.debug("Failed to persist scan index for %s", repo_root, exc_info=True)


def plan_docs(
    scan: RepoScan, cfg: dict[str, Any], llm: LLMClient, repo_root: Path = Path(".")
) -> DocPlan:
    """Run the multi-step planner.

    Phase 2 scans (giant-file clustering, endpoint bundles, integration discovery)
    run once on the full repo scan. `build_planning_units()` then groups files by
    `scan.file_services`. `unit_likely_fits_budget`/`bound_planning_unit` are a
    cheap preflight optimization only — the ASSIGN bucket JSON is
    proposal-dependent and genuinely cannot be known before PROPOSE runs, so a
    unit that looks fine can still overflow for real. The actual guarantee comes
    from `_plan_unit_with_retry`: it calls `_plan_local`, and if that raises
    `UnitNeedsSplit` (a real `ModelCapabilityError` from an actual
    `fit_prompt_sections` call, not the preflight guess), it splits *only* that
    unit and retries — sibling units already planned are untouched, and an
    indivisible unit that still overflows becomes explicit coarse coverage
    (`_coarse_unit_plan`) instead of ever reaching the LLM over budget.

    A repo with zero/one meaningful *and* budget-fitting unit plans exactly as
    before — no partitioning, no slug prefixing. Otherwise every final unit is
    planned against a filtered sub-scan (`make_sub_scan`) without the
    global-only bucket injectors (Start Here, glossary, database/runtime/
    interface — see `_apply_global_plan_stage`), the unit plans are merged
    (`merge_unit_plans`), and the global injectors plus final nav/orphan/
    coverage shaping run exactly once on the merged result.
    """
    phase_start = time.perf_counter()

    # ── Phase 2 Scans (enrich before planning; runs once, globally) ──────
    console.print(
        Panel("[bold]Running Phase 2 scan upgrades[/bold]", border_style="green")
    )
    step_start = time.perf_counter()
    scan = run_phase2_scans(scan, cfg, llm, repo_root=repo_root)
    scan.planner_timings["phase2_scans"] = time.perf_counter() - step_start

    raw_units = build_planning_units(scan)
    unit_call_edges: list[tuple[str, str]] | None = None
    if len(raw_units) > 1:
        # Flow candidates are deterministic, LLM-free computation over the raw
        # scan, but their only other builder runs in `_apply_global_plan_stage`
        # — after every unit is planned. Build them here so refinement and
        # boundary stubs actually see them; the lazy guard in
        # `_attach_flow_hints_to_cluster_buckets` then finds the field
        # populated and becomes a no-op, so there is no double build.
        if scan.call_graph and not scan.flow_candidates:
            step_start = time.perf_counter()
            scan.flow_candidates = build_flow_candidates(scan)
            scan.planner_timings["flow_candidates"] = time.perf_counter() - step_start
        # Serializing the call graph is O(edges) plus every graph relation, so
        # derive the local pair list once and hand it to every consumer rather
        # than rebuilding it per unit and per retry-split.
        unit_call_edges = local_call_edges(scan)
        # Semantic refinement (Slice B): conservatively attach unclaimed
        # `core` files to a single named unit when deterministic call-graph/
        # topology/flow evidence has one unambiguous dominant affinity.
        # No-op for the single-unit parity path (never reached here).
        raw_units = refine_unit_ownership(scan, raw_units, call_edges=unit_call_edges)
    baseline_unit_files = {u.slug: frozenset(u.files) for u in raw_units}
    max_files_seed_cap = int(cfg.get("planning_unit_max_files_seed", 0) or 0)

    if len(raw_units) == 1 and unit_likely_fits_budget(scan, llm):
        try:
            return _plan_local(scan, cfg, llm, repo_root, unit=raw_units[0])
        except UnitNeedsSplit as exc:
            console.print(
                f"[yellow]Preflight expected this repo to fit as one unit, but the "
                f"real required prompt overflowed at step '{exc.step}' — falling "
                "back to bounded multi-unit planning.[/yellow]"
            )
            # fall through to the general multi-unit path below

    # ── Bounded multi-unit planning ───────────────────────────────────────
    seeded_units: list[PlanningUnit] = []
    for unit in raw_units:
        seeded_units.extend(
            bound_planning_unit(unit, scan, llm, max_files_seed_cap=max_files_seed_cap)
        )

    console.print(
        Panel(
            f"[bold]Partitioned repo into {len(seeded_units)} planning unit(s)[/bold]: "
            + ", ".join(
                f"{u.slug} ({len(u.files)} files{', coarse' if u.coarse else ''})"
                for u in seeded_units
            ),
            border_style="green",
        )
    )

    unit_plans: list[tuple[str, DocPlan]] = []
    unit_metadata: list[dict[str, Any]] = []
    unit_files_by_slug: dict[str, set[str]] = {}
    repository_max_pages = int(cfg.get("max_pages", 0) or 0)
    unit_page_budgets = _allocate_page_budgets(seeded_units, repository_max_pages)
    for unit, page_budget in zip(seeded_units, unit_page_budgets):
        unit_cfg = dict(cfg)
        unit_cfg["max_pages"] = page_budget
        for final_unit, plan_for_unit in _plan_unit_with_retry(
            unit,
            scan,
            unit_cfg,
            llm,
            repo_root,
            max_files_seed_cap=max_files_seed_cap,
            page_budget=page_budget,
            baseline_unit_files=baseline_unit_files,
            call_edges=unit_call_edges,
        ):
            unit_plans.append((final_unit.slug, plan_for_unit))
            unit_metadata.append(
                {
                    "slug": final_unit.slug,
                    "file_count": len(final_unit.files),
                    "coarse": final_unit.coarse,
                    "boundary_stub_count": len(final_unit.boundary_stubs),
                }
            )
            unit_files_by_slug[final_unit.slug] = set(final_unit.files)

    plan = merge_unit_plans(unit_plans)
    plan = _apply_global_plan_stage(plan, scan, cfg, plan.classification, llm)
    plan = normalize_plan_disposition(plan, unit_files_by_slug)

    leftover = missing_files(scan, plan)
    if leftover:
        plan.orphaned_files = sorted(set(plan.orphaned_files) | set(leftover))

    plan.classification = dict(plan.classification)
    plan.classification["planning_units"] = unit_metadata

    validate_plan_contract(plan)

    scan.planner_timings["total"] = time.perf_counter() - phase_start
    _print_plan_summary(plan)
    return plan


# Circuit breaker matching partitioning._MAX_SPLIT_DEPTH: bounds how many
# times a single unit can be re-split after a genuine UnitNeedsSplit before
# it's forced into coarse coverage, rather than retried indefinitely.
_MAX_RETRY_SPLITS = 16


def _allocate_page_budgets(units: list[PlanningUnit], total_pages: int) -> list[int]:
    """Allocate a finite repository page budget across units deterministically.

    Every independently planned unit needs at least one page. Unlimited
    repositories return ``0`` for each unit. Extra pages are distributed
    by file count with stable unit-order tie breaking.
    """
    if total_pages <= 0:
        return [0] * len(units)
    if total_pages < len(units):
        raise click.ClickException(
            f"max_pages={total_pages} cannot cover {len(units)} planning units; "
            "increase max_pages or use 0 for unlimited"
        )

    budgets: list[int] = [1] * len(units)
    remaining = total_pages - len(units)
    total_files = sum(max(1, len(unit.files)) for unit in units)
    shares = [remaining * max(1, len(unit.files)) / total_files for unit in units]
    for index, share in enumerate(shares):
        budgets[index] += int(share)
    leftover = total_pages - sum(budgets)
    order = sorted(
        range(len(units)),
        key=lambda index: (-(shares[index] - int(shares[index])), units[index].slug),
    )
    for index in order[:leftover]:
        budgets[index] += 1
    return budgets


def _plan_unit_with_retry(
    unit: PlanningUnit,
    scan: RepoScan,
    cfg: dict[str, Any],
    llm: LLMClient,
    repo_root: Path,
    *,
    max_files_seed_cap: int,
    page_budget: int | None = None,
    baseline_unit_files: dict[str, frozenset[str]] | None = None,
    call_edges: list[tuple[str, str]] | None = None,
    _depth: int = 0,
) -> list[tuple[PlanningUnit, DocPlan]]:
    """Plan one unit; on a genuine `UnitNeedsSplit` — a real over-budget
    prompt caught at the actual `fit_prompt_sections` call site inside
    `_plan_local`, never the preflight guess — split only this unit and
    retry. Sibling units the caller already planned are untouched, and no
    LLM request is ever sent for a required section already proven to
    overflow.

    Boundary stubs (Slice B) are recomputed here, fresh, against `unit`'s
    exact current file membership every time this is called — including
    every retry-split recursive call — so a split child never carries a
    stale copy of its parent's cross-unit aggregate.
    """
    baseline_unit_files = baseline_unit_files or {}
    unit = dataclasses.replace(
        unit,
        boundary_stubs=compute_boundary_stubs(
            scan,
            frozenset(unit.files),
            unit.slug.split("/part-")[0],
            baseline_unit_files,
            call_edges=call_edges,
        ),
    )
    if unit.coarse:
        return [(unit, _coarse_unit_plan(unit, make_sub_scan(scan, unit)))]

    sub_scan = make_sub_scan(scan, unit)
    local_cfg = dict(cfg)
    local_cfg["max_pages"] = page_budget or 0
    try:
        plan_for_unit = _plan_local(
            sub_scan,
            local_cfg,
            llm,
            repo_root,
            apply_global_stage=False,
            unit=unit,
        )
        return [(unit, plan_for_unit)]
    except UnitNeedsSplit as exc:
        if len(unit.files) <= 1 or _depth >= _MAX_RETRY_SPLITS:
            console.print(
                f"[yellow]Unit '{unit.slug}' still overflows the model budget at "
                f"step '{exc.step}' and cannot be split further — marking coarse.[/yellow]"
            )
            coarse_unit = dataclasses.replace(unit, coarse=True)
            return [
                (
                    coarse_unit,
                    _coarse_unit_plan(coarse_unit, make_sub_scan(scan, coarse_unit)),
                )
            ]

        console.print(
            f"[yellow]Unit '{unit.slug}' overflowed at step '{exc.step}' — splitting and retrying.[/yellow]"
        )
        parts = next_split(unit, max_files_seed_cap)
        if page_budget and page_budget < len(parts):
            coarse_unit = dataclasses.replace(unit, coarse=True)
            return [
                (
                    coarse_unit,
                    _coarse_unit_plan(coarse_unit, make_sub_scan(scan, coarse_unit)),
                )
            ]
        child_budgets = _allocate_page_budgets(parts, page_budget or 0)
        results: list[tuple[PlanningUnit, DocPlan]] = []
        for part, child_budget in zip(parts, child_budgets):
            results.extend(
                _plan_unit_with_retry(
                    part,
                    scan,
                    cfg,
                    llm,
                    repo_root,
                    max_files_seed_cap=max_files_seed_cap,
                    page_budget=child_budget,
                    baseline_unit_files=baseline_unit_files,
                    call_edges=call_edges,
                    _depth=_depth + 1,
                )
            )
        return results


def _coarse_unit_plan(unit: PlanningUnit, sub_scan: RepoScan) -> DocPlan:
    """Deterministic placeholder plan for a unit too large to ever fit the
    model budget, even after maximal splitting (a single indivisible file or
    an unsplittable flat group).

    Never runs classify/propose/assign for this unit — that would mean
    handing the LLM a required prompt already known to exceed the budget.
    The files are still fully accounted for (owned by this bucket), just
    without per-file LLM planning.
    """
    bucket = DocBucket(
        bucket_type="coarse_oversized",
        title=f"{unit.label} (oversized)",
        # Unique within this unit's own single-bucket plan; merge_unit_plans
        # namespaces it under `{unit.slug}/` for global uniqueness.
        slug="oversized",
        section="Supporting Material",
        description=(
            f"{len(unit.files)} file(s) exceed the configured model token budget "
            "even after maximal splitting, so they are listed here without "
            "per-file LLM planning."
        ),
        owned_files=list(unit.files),
        generation_hints={"coarse_unit": True},
        publication_tier="supporting",
    )
    return DocPlan(
        buckets=[bucket],
        nav_structure={"Supporting Material": [bucket.slug]},
        skipped_files=[],
    )


def _plan_local(
    scan: RepoScan,
    cfg: dict[str, Any],
    llm: LLMClient,
    repo_root: Path,
    *,
    apply_global_stage: bool = True,
    unit: PlanningUnit | None = None,
) -> DocPlan:
    """Run classify → propose → assign → refine for one phase-2-enriched scan.

    Shared by the single-unit path and by each partitioned planning unit.
    Does not run Phase 2 scans — the caller owns that, exactly once, on the
    global scan before any unit is planned.

    `apply_global_stage` controls whether the global-only bucket injectors
    (Start Here/setup/glossary/debug, database/runtime/interface) and the
    final nav/publication/orphan/coverage shaping run here. The single-unit
    path leaves this True (unchanged, original behavior). Each unit in a
    multi-unit run passes False so those steps run exactly once, on the
    merged plan, instead of once per unit — see `_apply_global_plan_stage`
    and `plan_docs`.

    `unit` identifies which `PlanningUnit` this scan came from, purely so a
    real `ModelCapabilityError` at any of the three `fit_prompt_sections`
    calls below can be re-raised as `UnitNeedsSplit(unit, step, ...)` for
    the orchestration layer to split and retry. If omitted, a unit is
    synthesized from `scan.file_summaries` so the exception always carries
    a valid, splittable unit.

    Step 1: CLASSIFY — categorize every file/artifact
    Step 2: PROPOSE — create bucket candidates (no cap, LLM decides freely)
    Step 3: ASSIGN — map files to buckets, produce final plan
    Step 4: attach scanned endpoints to grouped API-reference buckets
    """
    current_unit = unit or PlanningUnit(
        slug="__scan__", label="scan", files=tuple(sorted(scan.file_summaries))
    )

    phase_start = time.perf_counter()

    max_pages = cfg.get("max_pages", 0)
    giant_file_threshold = cfg.get("giant_file_lines", 2000)

    # Build shared context strings
    file_summaries_str = _format_summaries_compressed(scan.file_summaries)
    published_endpoints = scan.published_api_endpoints
    endpoints_str = _format_endpoints(published_endpoints)
    lang_str = ", ".join(
        f"{lang} ({count})"
        for lang, count in sorted(scan.languages.items(), key=lambda x: -x[1])
    )
    fw_str = ", ".join(scan.frameworks_detected) or "none detected"

    # ── Step 1: Classify — name topology clusters ────────────────────────
    console.print(
        Panel(
            "[bold]Planner Step 1/3: Naming topology clusters[/bold]",
            border_style="cyan",
        )
    )

    topology_clusters_str = _format_topology_clusters(scan)
    has_topology = bool(
        getattr(scan, "topology_map", None) and scan.topology_map.clusters
    )

    # Slice B: compact, bounded cross-unit relationship context — remote
    # unit slugs/direction/aggregate counts only, never remote file paths.
    # Optional: a tight prompt budget may omit it (recorded via
    # `omitted_records` below), it never becomes a required section.
    cross_unit_context_str = format_boundary_stubs(current_unit.boundary_stubs)

    def _render_classify(sections: dict[str, str]) -> str:
        return CLASSIFY_PROMPT.format(
            languages=lang_str,
            frameworks=fw_str,
            total_files=scan.total_files,
            endpoint_count=len(published_endpoints),
            entry_points=sections.get("entry_points") or "none",
            config_files=sections.get("config_files") or "none",
            topology_clusters=sections["topology_clusters"],
            file_summaries=sections.get("file_summaries") or "(none)",
            endpoints=sections.get("endpoints") or "(none)",
            cross_unit_context=sections.get("cross_unit_context") or "(none)",
            giant_file_threshold=giant_file_threshold,
        )

    try:
        classify_fit = fit_prompt_sections(
            llm.capabilities,
            system=CLASSIFY_SYSTEM,
            render_prompt=_render_classify,
            required_sections={"topology_clusters": topology_clusters_str},
            optional_sections=[
                # First on purpose: `fit_prompt_sections` fills optional
                # sections greedily in list order and each one consumes the
                # remaining budget, so a trailing section is the first thing
                # an unbounded inventory starves. This one is capped at
                # `_MAX_STUBS_PER_UNIT` lines, so giving it absolute priority
                # can displace at most ~5 records of whatever follows —
                # every other section here is unbounded in principle.
                ("cross_unit_context", cross_unit_context_str.splitlines()),
                ("entry_points", [f"- {path}" for path in scan.entry_points]),
                ("config_files", [f"- {path}" for path in scan.config_files]),
                ("file_summaries", file_summaries_str.splitlines()),
                ("endpoints", endpoints_str.splitlines()),
            ],
            output_reserve_tokens=llm.output_reserve_tokens,
            step_name="planner classify",
        )
    except ModelCapabilityError as exc:
        raise UnitNeedsSplit(current_unit, "classify", str(exc)) from exc
    classify_prompt = classify_fit.prompt
    if getattr(llm, "telemetry", None) is not None:
        for name, count in classify_fit.omitted_records.items():
            llm.telemetry.counter(f"planner.classify.omitted_{name}", count)

    step_start = time.perf_counter()
    classification = _llm_step(llm, CLASSIFY_SYSTEM, classify_prompt, "classify")
    scan.planner_timings["classify"] = time.perf_counter() - step_start
    if not classification:
        console.print(
            "[yellow]⚠ Classification failed — falling back to auto-plan[/yellow]"
        )
        return _fallback_plan(scan, cfg)

    classification = _normalize_repo_profile(classification, scan)
    classification = _fix_slug_cluster_sections(classification)
    _print_classification_summary(classification)

    # ── Step 2: Propose Buckets ──────────────────────────────────────────
    console.print(
        Panel(
            "[bold]Planner Step 2/3: Proposing documentation buckets[/bold]",
            border_style="cyan",
        )
    )

    repo_profile = classification.get("repo_profile", {})
    repo_profile_str = json.dumps(repo_profile, indent=2) if repo_profile else "unknown"
    research_context_str = _format_research_context(scan)

    # Build named clusters string for the propose prompt
    # cluster_names comes from classify step; merge with topology cluster file lists
    named_clusters_str = _build_named_clusters_str(classification, scan)

    # Integration signals from classification or Phase 2 identities
    if scan.integration_identities:
        integration_signals = "## Discovered Integration Identities (Phase 2)\n"
        for ident in scan.integration_identities:
            substantial_tag = (
                "[SUBSTANTIAL — create standalone page]"
                if ident.is_substantial
                else "[EMBEDDED — keep in feature pages]"
            )
            party_tag = (
                "[FIRST-PARTY — treat as subsystem]"
                if getattr(ident, "party", "third_party") == "first_party"
                else "[THIRD-PARTY]"
            )
            integration_signals += f"- **{ident.display_name}** ({ident.name}) {substantial_tag} {party_tag}\n"
            integration_signals += f"  Files: {', '.join(ident.files[:5])}\n"
            integration_signals += f"  Evidence: {', '.join(ident.evidence[:3])}\n"
    else:
        integration_signals = json.dumps(
            classification.get("integration_signals", []), indent=2
        )

    cross_cutting = json.dumps(classification.get("cross_cutting", []), indent=2)

    # Giant files with decomposition cluster info
    giant_files_list = classification.get("giant_files", [])
    giant_parts = []
    for f in giant_files_list:
        lc = scan.file_line_counts.get(f, "?")
        cluster_info = ""
        if f in scan.giant_file_clusters:
            analysis = scan.giant_file_clusters[f]
            cluster_names_list = [c.cluster_name for c in analysis.clusters]
            cluster_info = f" → clusters: {', '.join(cluster_names_list)}"
        giant_parts.append(f"- {f} ({lc} lines){cluster_info}")
    giant_files_str = "\n".join(giant_parts) or "(none)"

    # Database info from artifact_scan
    database_info = "(none detected)"
    if (
        scan.artifact_scan
        and hasattr(scan.artifact_scan, "database_scan")
        and scan.artifact_scan.database_scan
    ):
        db_scan = scan.artifact_scan.database_scan
        db_parts = [
            f"ORM: {db_scan.orm_framework or 'unknown'}",
            f"Total models: {db_scan.total_models}",
        ]
        for mf in db_scan.model_files[:20]:
            if not mf.is_migration:
                models_str = ", ".join(mf.model_names[:10]) if mf.model_names else "?"
                db_parts.append(f"  - {mf.file_path}: [{models_str}]")
        if db_scan.migration_files:
            db_parts.append(f"  Migrations: {len(db_scan.migration_files)} files")
        if db_scan.schema_files:
            db_parts.append(f"  Schema files: {', '.join(db_scan.schema_files)}")
        database_info = "\n".join(db_parts)

    # Debug signals summary for PROPOSE context
    debug_signals_str = "(none)"
    if scan.debug_signals:
        counts: dict[str, int] = {}
        for sig in scan.debug_signals:
            counts[sig.signal_type] = counts.get(sig.signal_type, 0) + 1
        debug_signals_str = "\n".join(
            f"- {kind}: {n} signal(s)" for kind, n in counts.items()
        )

    # Artifact summary for PROPOSE context
    artifacts_str = "(none)"
    if scan.artifact_scan:
        a = scan.artifact_scan
        parts = []
        if getattr(a, "setup_artifacts", []):
            sample = ", ".join(a.setup_artifacts[:3])
            parts.append(f"- {len(a.setup_artifacts)} setup files ({sample})")
        if getattr(a, "deploy_artifacts", []):
            parts.append(f"- {len(a.deploy_artifacts)} deploy files")
        if getattr(a, "ci_artifacts", []):
            parts.append(f"- {len(a.ci_artifacts)} CI files")
        if getattr(a, "test_artifacts", []):
            parts.append(f"- {len(a.test_artifacts)} test files")
        if parts:
            artifacts_str = "\n".join(parts)

    # max_pages instruction
    if max_pages and max_pages > 0:
        max_pages_instruction = f"- Maximum total buckets: {max_pages}"
    else:
        max_pages_instruction = (
            "- No hard limit. Generate a dedicated page for each meaningfully distinct "
            "subsystem, feature domain, or integration. If a subsystem has a complex "
            "internal architecture (e.g., multiple layers, a unique algorithm, or its own "
            "config surface), give it its own page rather than merging it. "
            "Typical range: 25-45 pages for a medium-large repo. "
            "Never merge unrelated topics just to reduce page count."
        )

    integration_records = (
        [
            f"- {identity.display_name} ({identity.name}) | files: "
            f"{', '.join(identity.files)} | evidence: {', '.join(identity.evidence)}"
            for identity in scan.integration_identities
        ]
        if scan.integration_identities
        else [integration_signals]
    )

    def _render_propose(sections: dict[str, str]) -> str:
        return PROPOSE_PROMPT.format(
            named_clusters=sections["named_clusters"],
            endpoint_count=len(published_endpoints),
            endpoints=sections.get("endpoints") or "(none)",
            integration_signals=sections.get("integration_signals") or "(none)",
            cross_cutting=cross_cutting,
            giant_files=giant_files_str,
            database_info=database_info,
            debug_signals=debug_signals_str,
            artifacts=artifacts_str,
            research_context=sections.get("research_context") or "(none)",
            repo_profile=repo_profile_str,
            max_pages_instruction=max_pages_instruction,
            global_bucket_instructions=(
                "- Must include: 1 introduction/overview bucket "
                "(is_introduction_page: true)\n"
                "- If setup/deploy/CI artifacts listed above: include a setup/getting-started bucket\n"
                "- If debug signals listed above (≥2 types): include a Debugging & Observability bucket\n"
                "- Include a Domain Glossary bucket (omit only for trivial domains with <5 terms)\n"
                "- If database models detected: include a database bucket with "
                "include_database_context: true, prompt_style: 'database', "
                "required_sections: ['er_diagram', 'table_definitions', "
                "'relationships', 'migrations']"
                if apply_global_stage
                else "- Do NOT create repository-wide introduction, Start Here, "
                "global glossary, setup, debug, database, runtime, or interface "
                "buckets; the global stage creates those once from the full repository scan."
            ),
        )

    try:
        propose_fit = fit_prompt_sections(
            llm.capabilities,
            system=PROPOSE_SYSTEM,
            render_prompt=_render_propose,
            required_sections={"named_clusters": named_clusters_str},
            optional_sections=[
                ("endpoints", endpoints_str.splitlines()),
                ("integration_signals", integration_records),
                ("research_context", research_context_str.splitlines()),
            ],
            output_reserve_tokens=llm.output_reserve_tokens,
            step_name="planner propose",
        )
    except ModelCapabilityError as exc:
        raise UnitNeedsSplit(current_unit, "propose", str(exc)) from exc
    propose_prompt = propose_fit.prompt
    if getattr(llm, "telemetry", None) is not None:
        for name, count in propose_fit.omitted_records.items():
            llm.telemetry.counter(f"planner.propose.omitted_{name}", count)

    step_start = time.perf_counter()
    proposal = _llm_step(llm, PROPOSE_SYSTEM, propose_prompt, "propose")
    scan.planner_timings["propose"] = time.perf_counter() - step_start
    if not proposal:
        console.print(
            "[yellow]⚠ Bucket proposal failed — falling back to auto-plan[/yellow]"
        )
        return _fallback_plan(scan, cfg)

    proposal = _refine_proposal(proposal, scan, classification)
    _print_proposal_summary(proposal)

    # ── Step 3: Assign Files ─────────────────────────────────────────────
    console.print(
        Panel(
            "[bold]Planner Step 3/3: Assigning files to buckets[/bold]",
            border_style="cyan",
        )
    )

    deterministic_assignment, unresolved_files = _partition_topology_assignment(
        proposal, scan
    )
    assignment_buckets = [
        {
            "slug": bucket.get("slug", ""),
            "title": bucket.get("title", ""),
            "bucket_type": bucket.get("bucket_type", ""),
            "section": bucket.get("section", ""),
            "cluster_id": bucket.get("cluster_id", ""),
            "candidate_files": bucket.get("candidate_files", []),
            "generation_hints": bucket.get("generation_hints", {}),
        }
        for bucket in proposal.get("buckets", [])
    ]
    proposed_buckets_str = json.dumps(assignment_buckets, separators=(",", ":"))
    all_files_str = "\n".join(f"- {f}" for f in unresolved_files)
    setup_artifacts_str = "\n".join(f"- {f}" for f in scan.config_files) or "(none)"

    telemetry = getattr(llm, "telemetry", None)
    deterministic_count = sum(
        len(bucket.get("owned_files", []))
        for bucket in deterministic_assignment.get("buckets", [])
    )
    if telemetry is not None:
        telemetry.counter("planner.assign.files_total", len(scan.file_summaries))
        telemetry.counter("planner.assign.files_deterministic", deterministic_count)
        telemetry.counter("planner.assign.files_ambiguous", len(unresolved_files))

    step_start = time.perf_counter()
    if unresolved_files:

        def _render_assign(sections: dict[str, str]) -> str:
            return ASSIGN_PROMPT.format(
                proposed_buckets=sections["proposed_buckets"],
                all_files=sections["all_files"],
                endpoints=sections.get("endpoints") or "(none)",
                giant_files=giant_files_str,
                setup_artifacts=setup_artifacts_str,
            )

        try:
            assign_fit = fit_prompt_sections(
                llm.capabilities,
                system=ASSIGN_SYSTEM,
                render_prompt=_render_assign,
                required_sections={
                    "proposed_buckets": proposed_buckets_str,
                    "all_files": all_files_str,
                },
                optional_sections=[("endpoints", endpoints_str.splitlines())],
                output_reserve_tokens=llm.output_reserve_tokens,
                step_name="planner assign",
            )
        except ModelCapabilityError as exc:
            raise UnitNeedsSplit(current_unit, "assign", str(exc)) from exc
        assign_prompt = assign_fit.prompt
        if getattr(llm, "telemetry", None) is not None:
            for name, count in assign_fit.omitted_records.items():
                llm.telemetry.counter(f"planner.assign.omitted_{name}", count)
        llm_assignment = _llm_step(llm, ASSIGN_SYSTEM, assign_prompt, "assign")
        assignment = (
            _merge_partial_assignment(
                proposal,
                deterministic_assignment,
                llm_assignment,
                unresolved_files,
            )
            if llm_assignment
            else None
        )
    else:
        assignment = _merge_partial_assignment(
            proposal,
            deterministic_assignment,
            None,
            [],
        )
        if telemetry is not None:
            telemetry.counter("planner.assign.llm_skipped")
    scan.planner_timings["assign"] = time.perf_counter() - step_start
    if not assignment:
        console.print(
            "[yellow]⚠ Assignment failed — using deterministic file assignment fallback[/yellow]"
        )
        assignment = _build_heuristic_assignment(proposal, scan)
        if not assignment.get("buckets"):
            console.print(
                "[yellow]⚠ Deterministic assignment had no buckets — falling back to auto-plan[/yellow]"
            )
            return _fallback_plan(scan, cfg)

    # ── Merge proposal + assignment into final plan ──────────────────────
    plan = _merge_plan(proposal, assignment, classification, scan)
    plan = _deduplicate_bucket_slugs(plan)
    plan = _refine_bucket_ownership(plan, scan, classification)

    # ── Step 3.5: Decompose broad buckets into focused sub-topics ────────
    repo_profile = classification.get("repo_profile", {})
    console.print("[dim]Decomposing broad buckets...[/dim]")
    step_start = time.perf_counter()
    plan = _decompose_buckets(plan, scan, cfg, llm, repo_profile)
    scan.planner_timings["decompose"] = time.perf_counter() - step_start

    # ── Step 3.6: Consolidate near-duplicate buckets ────────────────────
    console.print("[dim]Consolidating similar buckets...[/dim]")
    step_start = time.perf_counter()
    plan = _consolidate_similar_buckets(plan, cfg)
    scan.planner_timings["consolidate"] = time.perf_counter() - step_start

    plan = _inject_research_context_buckets(plan, scan, classification)

    # ── Step 4: Attach endpoint reference details without one-page-per-route spam ─
    plan = _auto_generate_endpoint_refs(
        plan,
        scan,
        include_endpoint_pages=cfg.get("include_endpoint_pages", True),
        cfg=cfg,
    )

    if apply_global_stage:
        plan = _apply_global_plan_stage(plan, scan, cfg, classification, llm)

    scan.planner_timings["total"] = time.perf_counter() - phase_start
    summary = ", ".join(
        f"{name}={duration:.2f}s"
        for name, duration in scan.planner_timings.items()
        if duration >= 0.01
    )
    if summary:
        console.print(f"[dim]Planner timings: {summary}[/dim]")

    _print_plan_summary(plan)
    return plan


def _apply_global_plan_stage(
    plan: DocPlan,
    scan: RepoScan,
    cfg: dict[str, Any],
    classification: dict[str, Any],
    llm: LLMClient,
) -> DocPlan:
    """Global-only bucket injection and final shaping — runs exactly once.

    For a single-unit repo this is called from inside `_plan_local` on that
    one scan, identical to the pre-partitioning behavior. For a multi-unit
    repo, `plan_docs` calls this once on the merged plan and the full global
    scan instead of once per unit — otherwise every unit would get its own
    Start Here/setup/glossary/debug/database/runtime/interface buckets,
    which namespacing keeps contract-valid but duplicates content that
    should be one consolidated global set.
    """
    plan = _ensure_database_runtime_and_interface_buckets(plan, scan, cfg)
    step_start = time.perf_counter()
    plan = _attach_flow_hints_to_cluster_buckets(plan, scan, cfg)
    _record_scan_timing(
        scan.scan_timings,
        getattr(llm, "telemetry", None),
        "flow_candidates",
        step_start,
    )

    # ── Inject Start Here and Debug Runbook buckets ──────────────────────
    plan = _inject_start_here_and_debug_buckets(plan, scan, cfg)

    plan = _assign_publication_tiers(plan, scan, classification)
    plan = _shape_plan_nav(plan, classification, scan)
    plan = _apply_page_contracts(plan, scan, classification)

    step_start = time.perf_counter()
    plan = _attach_orphans_semantically(plan, scan, classification)
    scan.planner_timings["attach_orphans"] = time.perf_counter() - step_start

    # Validate coverage
    console.print("[dim]Validating file coverage...[/dim]")
    step_start = time.perf_counter()
    plan = _validate_coverage(plan, scan)
    scan.planner_timings["validate_coverage"] = time.perf_counter() - step_start
    if plan.orphaned_files:
        console.print(
            f"[yellow]⚠ {len(plan.orphaned_files)} file(s) were unassigned → auto-assigned[/yellow]"
        )
    return plan


@dataclass(frozen=True)
class _SourceScanResult:
    rel_path: str
    content: str | None
    content_hash: str
    line_count: int
    language: str
    frameworks: tuple[str, ...]
    parsed: ParsedFile | None
    summary: str
    endpoints: tuple[APIEndpoint, ...]
    source_bytes: int
    timings: dict[str, float]
    python_fact_cache_hit: bool | None = None


# Generated/minified/vendored path signals — skip rather than LLM-cluster.
# node_modules and common build dirs are usually already in `exclude`, but this
# guards files that escape user config (a stray vendored bundle, a checked-in
# `dist/`, etc).
_GENERATED_PATH_SEGMENTS = ("/dist/", "/build/", "/vendor/", "/node_modules/", "/.min/")


def _skip_reason_for_source_file(
    fpath: Path, rel_path: str, max_source_bytes: int
) -> str | None:
    """Return a skip reason for a file that should not be read/parsed, or None."""
    fname_lower = fpath.name.lower()
    if ".min." in fname_lower:
        return "minified"
    rel_lower = f"/{rel_path.lower()}/"
    if any(segment in rel_lower for segment in _GENERATED_PATH_SEGMENTS):
        return "generated_or_vendored"
    try:
        size = fpath.stat().st_size
    except OSError:
        return None
    if size > max_source_bytes:
        return "oversized"
    try:
        with open(fpath, "rb") as fh:
            chunk = fh.read(8192)
    except OSError:
        return None
    if b"\x00" in chunk:
        return "binary"
    return None


def _scan_one_source_file(
    fpath: Path,
    rel_path: str,
    language: str,
    fact_reader: PythonFactReader | None = None,
) -> _SourceScanResult:
    """Read, parse, and inspect one source without mutating shared scan state."""
    timings: dict[str, float] = {}
    started = time.perf_counter()
    try:
        content = fpath.read_text(encoding="utf-8", errors="replace")
    except Exception:
        timings["source_reads"] = time.perf_counter() - started
        return _SourceScanResult(
            rel_path=rel_path,
            content=None,
            content_hash="",
            line_count=0,
            language=language,
            frameworks=(),
            parsed=None,
            summary="",
            endpoints=(),
            source_bytes=0,
            timings=timings,
        )
    timings["source_reads"] = time.perf_counter() - started
    line_count = len(content.splitlines())

    started = time.perf_counter()
    # Java controller annotations share names with NestJS. Use Java's
    # import-resolved endpoint evidence below for framework identification.
    matched_frameworks = (
        []
        if language == "java"
        else [
            framework
            for framework, indicators in FRAMEWORK_INDICATORS.items()
            if any(indicator in content for indicator in indicators)
        ]
    )
    if language == "go":
        matched_frameworks.append("go")
    if fpath.suffix.lower() == ".vue":
        matched_frameworks.append("vue")
    timings["framework_detection"] = time.perf_counter() - started

    started = time.perf_counter()
    cache_hit = None
    cached = None
    if fact_reader is not None and fpath.suffix.lower() == ".py":
        cached = fact_reader.lookup(rel_path, content)
        cache_hit = cached is not None
    parsed = (
        parse_file(fpath, content=content, cached_python_facts=cached)
        if cached is not None
        else parse_file(fpath, content=content)
    )
    summary = ""
    if parsed:
        summary_parts = []
        if parsed.symbols:
            symbol_names = [
                f"{symbol.kind}:{symbol.name}" for symbol in parsed.symbols[:15]
            ]
            summary_parts.append(f"symbols=[{', '.join(symbol_names)}]")
        if parsed.imports:
            summary_parts.append(f"imports={len(parsed.imports)}")
        summary_parts.append(f"lines={line_count}")
        summary = " | ".join(summary_parts)
    timings["parsing"] = time.perf_counter() - started

    started = time.perf_counter()
    endpoints = tuple(detect_endpoints(fpath, content, language)) if language else ()
    if language == "java":
        matched_frameworks.extend(ep.framework for ep in endpoints)
    timings["endpoint_detection"] = time.perf_counter() - started
    return _SourceScanResult(
        rel_path=rel_path,
        content=content,
        content_hash=file_hash(content),
        line_count=line_count,
        language=language,
        frameworks=tuple(sorted(set(matched_frameworks))),
        parsed=parsed,
        summary=summary,
        endpoints=endpoints,
        source_bytes=len(content.encode("utf-8")),
        timings=timings,
        python_fact_cache_hit=cache_hit,
    )


def scan_repo(
    repo_root: Path,
    cfg: dict[str, Any],
    telemetry: RunTelemetry | None = None,
    *,
    scan_paths: set[str] | None = None,
) -> RepoScan:
    """Scan the entire repo without making any LLM calls.

    Enhanced from v1: also records line counts and parsed files for
    giant-file detection and symbol-level bucket assignment.
    """
    exclude = list(cfg.get("exclude", []))
    include = cfg.get("include", [])
    extensions = supported_extensions()
    normalized_scan_paths = {
        Path(path).as_posix().removeprefix("./")
        for path in (scan_paths or set())
        if path
    }

    # Always exclude DeepDoc's own generated/state directories regardless of
    # user config — scanning these produces noise and giant-file false positives.
    output_dir_str = str(cfg.get("output_dir") or "deepdoc-docs")
    site_dir_str = str(cfg.get("site_dir") or "deepdoc-site")
    _DEEPDOC_GENERATED = {
        ".deepdoc",
        # DeepDoc's own config. Scanning it produced a "Documentation Generation
        # Configuration" page about DeepDoc inside the user's docs.
        ".deepdoc.yaml",
        # Legacy state copies persistence_v2 still writes to the repo root.
        ".deepdoc_plan.json",
        ".deepdoc_file_map.json",
        site_dir_str,
        "chatbot_backend",
        output_dir_str,
    }
    for _d in _DEEPDOC_GENERATED:
        if _d not in exclude:
            exclude.append(_d)

    file_tree: dict[str, list[str]] = defaultdict(list)
    file_summaries: dict[str, str] = {}
    raw_api_endpoints: list[APIEndpoint] = []
    api_endpoints: list[dict] = []
    lang_counts: dict[str, int] = defaultdict(int)
    frameworks: set[str] = set()
    entry_points: list[str] = []
    config_files: list[str] = []
    openapi_paths: list[str] = []
    file_line_counts: dict[str, int] = {}
    parsed_files: dict[str, ParsedFile] = {}
    file_contents: dict[str, str] = {}
    file_content_hashes: dict[str, str] = {}
    doc_contexts: dict[str, str] = {}
    research_contexts: list[dict[str, Any]] = []
    source_kind_by_file: dict[str, str] = {}
    doc_role_by_file: dict[str, str] = {}
    ai_derived_exports: list[str] = []
    built_outputs: list[str] = []
    file_frameworks: dict[str, list[str]] = {}
    unsupported_extensions: dict[str, int] = {}
    skipped_source_reasons: dict[str, str] = {}
    scan_cfg = cfg.get("scan", {}) or {}
    max_source_bytes = int(scan_cfg.get("max_source_bytes", 1_000_000))
    max_repo_files = int(scan_cfg.get("max_repo_files", 0))
    timeout_seconds = float(scan_cfg.get("timeout_seconds", 0))
    scan_timings: dict[str, float] = {}
    step_start = time.perf_counter()
    from ..scale_utils import TimeoutGuard

    timeout_guard = TimeoutGuard(timeout_seconds) if timeout_seconds > 0 else None
    scan_partial = False
    service_boundaries = _detect_service_boundaries(repo_root, cfg)
    _record_scan_timing(
        scan_timings,
        telemetry,
        "service_boundaries",
        step_start,
    )
    file_services: dict[str, str] = {}

    # Phase 1: collect all files
    step_start = time.perf_counter()
    all_files_to_scan: list[Path] = []
    for root, dirs, files in os.walk(repo_root):
        root_path = Path(root)
        dirs[:] = sorted(d for d in dirs if not _matches_any(d, exclude))
        if normalized_scan_paths:
            rel_root = (
                root_path.relative_to(repo_root).as_posix()
                if root_path != repo_root
                else ""
            )
            dirs[:] = [
                directory
                for directory in dirs
                if any(
                    path == "/".join(filter(None, (rel_root, directory)))
                    or path.startswith(
                        "/".join(filter(None, (rel_root, directory))) + "/"
                    )
                    for path in normalized_scan_paths
                )
            ]
        for fname in sorted(files):
            fpath = root_path / fname
            rel = fpath.relative_to(repo_root).as_posix()
            if normalized_scan_paths and rel not in normalized_scan_paths:
                continue
            if not _matches_any(rel, exclude) and not _matches_any(fname, exclude):
                all_files_to_scan.append(fpath)
    all_files_to_scan.sort(key=lambda path: path.relative_to(repo_root).as_posix())
    _record_scan_timing(scan_timings, telemetry, "file_walk", step_start)
    if telemetry is not None:
        telemetry.counter("scan.files_discovered", len(all_files_to_scan))

    source_work: list[tuple[Path, str, str]] = []
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
        transient=True,
    ) as progress:
        task = progress.add_task(
            "[dim]Scanning files...[/dim]", total=len(all_files_to_scan)
        )

        if max_repo_files > 0 and len(all_files_to_scan) > max_repo_files:
            console.print(
                f"[yellow]⚠ {len(all_files_to_scan)} files discovered, "
                f"exceeding scan.max_repo_files limit of {max_repo_files}. "
                f"Scan will proceed but may use significant memory.[/yellow]"
            )

        for fpath in all_files_to_scan:
            if timeout_guard is not None and timeout_guard.check():
                console.print(
                    "[yellow]⚠ Scan timeout reached — returning partial results.[/yellow]"
                )
                scan_partial = True
                break
            fname = fpath.name
            rel = fpath.relative_to(repo_root).as_posix()
            rel_dir = (
                fpath.parent.relative_to(repo_root).as_posix()
                if fpath.parent != repo_root
                else "."
            )

            progress.update(task, description=f"[dim]Scanning {rel}[/dim]")
            source_kind_by_file[rel] = classify_source_kind(rel)
            doc_role = classify_doc_role(
                rel,
                source_kind=source_kind_by_file[rel],
                output_dir=output_dir_str,
                site_dir=site_dir_str,
            )
            if doc_role:
                doc_role_by_file[rel] = doc_role
            service = _service_for_path(rel, service_boundaries)
            if service:
                file_services[rel] = service

            # Detect config files
            if fname in CONFIG_FILE_PATTERNS or any(
                p in rel for p in CONFIG_FILE_PATTERNS
            ):
                config_files.append(rel)

            # Detect OpenAPI/Swagger specs
            if fname.lower() in (
                "openapi.json",
                "openapi.yaml",
                "openapi.yml",
                "swagger.json",
                "swagger.yaml",
                "swagger.yml",
            ):
                openapi_paths.append(rel)

            # Read documentation candidates before accepting them as evidence.
            # Content markers can identify DeepDoc/DeepWiki exports that path-only
            # classification would otherwise mistake for authored documentation.
            if _is_doc_context_candidate(rel, fname) or doc_role == DocRole.DOCS_CONFIG:
                step_start = time.perf_counter()
                try:
                    doc_content = fpath.read_text(encoding="utf-8", errors="replace")
                    if telemetry is not None:
                        telemetry.counter("scan.doc_files_read")
                        telemetry.counter(
                            "scan.doc_bytes_read",
                            len(doc_content.encode("utf-8")),
                        )
                    refined_role = classify_doc_role(
                        rel,
                        content=doc_content,
                        source_kind=source_kind_by_file[rel],
                        output_dir=output_dir_str,
                        site_dir=site_dir_str,
                    )
                    if refined_role:
                        doc_role_by_file[rel] = refined_role
                    final_role = doc_role_by_file.get(rel, "")
                    if final_role == DocRole.AI_DERIVED:
                        ai_derived_exports.append(rel)
                    elif final_role == DocRole.BUILT_SITE:
                        built_outputs.append(rel)
                    elif final_role in {DocRole.AUTHORED, DocRole.DOCS_CONFIG}:
                        if fname.lower().endswith(".ipynb"):
                            summary, context = _summarize_notebook_context(
                                rel, doc_content
                            )
                        else:
                            summary, context = _summarize_doc_context(rel, doc_content)
                        if summary:
                            doc_contexts[rel] = summary
                        if context:
                            research_contexts.append(context)
                except Exception:
                    pass
                finally:
                    _record_scan_timing(
                        scan_timings,
                        telemetry,
                        "documentation",
                        step_start,
                    )

            if fpath.suffix.lower() not in extensions:
                file_tree[rel_dir].append(fname)
                ext = fpath.suffix.lower() if fpath.suffix else ""
                if ext:
                    unsupported_extensions[ext] = unsupported_extensions.get(ext, 0) + 1

                skip_reason = _skip_reason_for_source_file(fpath, rel, max_source_bytes)
                if skip_reason:
                    skipped_source_reasons[rel] = f"unsupported_{skip_reason}"
                    progress.advance(task)
                    continue

                # Read unsupported file for inventory — no parsing
                try:
                    content = fpath.read_text(encoding="utf-8", errors="replace")
                    file_contents[rel] = content
                    file_line_counts[rel] = content.count("\n") + 1
                    content_hash = file_hash(content)
                    file_content_hashes[rel] = content_hash
                    lang_name = (
                        KNOWN_UNSUPPORTED_LANGUAGE_EXTENSIONS.get(ext, ext.lstrip("."))
                        if ext
                        else "unknown"
                    )
                    file_summaries[rel] = (
                        f"Unsupported file ({lang_name}) — inventory only\n"
                        f"Lines: {file_line_counts[rel]}\n"
                        f"Size: {len(content)} bytes\n"
                    )
                    if telemetry is not None:
                        telemetry.counter("scan.unsupported_files_read")
                        telemetry.counter(
                            "scan.unsupported_bytes_read", len(content.encode("utf-8"))
                        )
                except OSError:
                    skipped_source_reasons[rel] = "unsupported_unreadable"
                progress.advance(task)
                continue

            if include and not _matches_any(rel, include):
                progress.advance(task)
                continue

            file_tree[rel_dir].append(fname)

            skip_reason = _skip_reason_for_source_file(fpath, rel, max_source_bytes)
            if skip_reason:
                skipped_source_reasons[rel] = skip_reason
                progress.advance(task)
                continue

            lang = language_name_for_extension(fpath.suffix.lower())
            if lang:
                lang_counts[lang] += 1

            # Detect entry points
            if fname.lower() in ENTRY_POINT_NAMES or Path(fname).stem.lower() in {
                "main",
                "app",
                "server",
                "index",
            }:
                entry_points.append(rel)

            source_work.append((fpath, rel, lang))

        configured_workers = max(1, min(32, int(scan_cfg.get("max_workers", 8))))
        effective_workers = (
            min(configured_workers, len(source_work)) if source_work else 0
        )
        stage_started = time.perf_counter()
        fact_misses: set[str] = set()
        reader_context = (
            PythonFactReader(repo_root)
            if scan_cfg.get("persistent_index", True)
            else nullcontext(None)
        )
        with reader_context as fact_reader:
            if effective_workers > 1 and len(source_work) >= 8:

                def _parallel_results():
                    with ThreadPoolExecutor(max_workers=effective_workers) as executor:
                        yield from executor.map(
                            lambda item: _scan_one_source_file(*item, fact_reader),
                            source_work,
                        )

                source_results = _parallel_results()
            else:
                source_results = (
                    _scan_one_source_file(*item, fact_reader) for item in source_work
                )

            for result in source_results:
                if result.python_fact_cache_hit is False:
                    fact_misses.add(result.rel_path)
                if result.python_fact_cache_hit is not None and telemetry is not None:
                    outcome = "hit" if result.python_fact_cache_hit else "miss"
                    telemetry.counter(f"scan.python_facts_cache.{outcome}")
                progress.update(
                    task, description=f"[dim]Scanning {result.rel_path}[/dim]"
                )
                for phase_name, duration in result.timings.items():
                    scan_timings[phase_name] = (
                        scan_timings.get(phase_name, 0.0) + duration
                    )
                    if telemetry is not None:
                        telemetry.counter(f"scan.{phase_name}_work_seconds", duration)
                if result.content is None:
                    skipped_source_reasons[result.rel_path] = "unreadable"
                    progress.advance(task)
                    continue
                file_line_counts[result.rel_path] = result.line_count
                file_contents[result.rel_path] = result.content
                file_content_hashes[result.rel_path] = result.content_hash
                if telemetry is not None:
                    telemetry.counter("scan.source_files_read")
                    telemetry.counter("scan.source_bytes_read", result.source_bytes)
                if result.frameworks:
                    file_frameworks[result.rel_path] = list(result.frameworks)
                    frameworks.update(result.frameworks)
                if result.parsed:
                    parsed_files[result.rel_path] = result.parsed
                    file_summaries[result.rel_path] = result.summary
                raw_api_endpoints.extend(result.endpoints)
                progress.advance(task)

        stage_elapsed = time.perf_counter() - stage_started
        scan_timings["parallel_file_stage"] = stage_elapsed
        if telemetry is not None:
            telemetry.record_duration("scan.parallel_file_stage", stage_elapsed)
            telemetry.counter("scan.worker_limit", effective_workers)
            for phase_name in (
                "source_reads",
                "framework_detection",
                "parsing",
                "endpoint_detection",
            ):
                telemetry.record_duration(
                    f"scan.{phase_name}", scan_timings.get(phase_name, 0.0)
                )

    if raw_api_endpoints:
        step_start = time.perf_counter()
        resolved_endpoints = resolve_repo_endpoints(
            repo_root, raw_api_endpoints, file_contents
        )
        for ep in resolved_endpoints:
            if ep.path and ep.path.startswith("(see add_route for "):
                continue
            route_file = _normalize_repo_rel_path(repo_root, ep.route_file or ep.file)
            handler_file = _normalize_repo_rel_path(
                repo_root, ep.handler_file or ep.file or route_file
            )
            publication_ready, confidence, reason = endpoint_publication_decision(
                ep.path,
                route_file=route_file,
                handler_file=handler_file or route_file,
                framework=ep.framework,
                source_kind_by_file=source_kind_by_file,
            )
            api_endpoints.append(
                {
                    "method": ep.method,
                    "path": ep.path,
                    "handler": ep.handler,
                    "file": handler_file or route_file,
                    "route_file": route_file,
                    "handler_file": handler_file or route_file,
                    "line": ep.line,
                    "middleware": list(ep.middleware or []),
                    "request_body": ep.request_body,
                    "response_type": ep.response_type,
                    "raw_path": ep.raw_path,
                    "framework": ep.framework,
                    "provenance": ep.provenance,
                    "source_kind": source_kind_by_file.get(
                        handler_file or route_file,
                        classify_source_kind(handler_file or route_file),
                    ),
                    "publication_ready": publication_ready,
                    "publication_confidence": confidence,
                    "publication_reason": reason,
                }
            )
        _record_scan_timing(
            scan_timings,
            telemetry,
            "route_resolution",
            step_start,
        )

    if telemetry is not None:
        telemetry.counter("scan.source_files_parsed", len(parsed_files))
        for status, count in Counter(
            p.parse_status for p in parsed_files.values()
        ).items():
            telemetry.counter(f"scan.parse_status.{status.value}", count)
        telemetry.counter("scan.endpoints_detected", len(api_endpoints))
    for phase_name in (
        "service_boundaries",
        "file_walk",
        "documentation",
        "source_reads",
        "framework_detection",
        "parsing",
        "endpoint_detection",
        "route_resolution",
    ):
        if phase_name not in scan_timings:
            scan_timings[phase_name] = 0.0
            if telemetry is not None:
                telemetry.record_duration(f"scan.{phase_name}", 0.0)

    # Post-scan refinement covers document-like files captured through the
    # general inventory path. Never admit excluded roles as factual evidence.
    for rel, content in file_contents.items():
        doc_role = classify_doc_role(
            rel,
            content=content,
            source_kind=source_kind_by_file.get(rel, "product"),
            output_dir=output_dir_str,
            site_dir=site_dir_str,
        )
        if doc_role:
            doc_role_by_file[rel] = doc_role
            if doc_role == DocRole.AI_DERIVED and rel not in ai_derived_exports:
                ai_derived_exports.append(rel)
            elif doc_role == DocRole.BUILT_SITE and rel not in built_outputs:
                built_outputs.append(rel)

    repo_scan = RepoScan(
        file_tree=dict(file_tree),
        file_summaries=file_summaries,
        api_endpoints=api_endpoints,
        languages=dict(lang_counts),
        has_openapi=len(openapi_paths) > 0,
        openapi_paths=openapi_paths,
        total_files=sum(len(files) for files in file_tree.values()),
        frameworks_detected=sorted(frameworks),
        entry_points=entry_points,
        config_files=config_files,
        file_line_counts=file_line_counts,
        parsed_files=parsed_files,
        file_contents=file_contents,
        file_content_hashes=file_content_hashes,
        doc_contexts=doc_contexts,
        research_contexts=research_contexts,
        scan_timings=scan_timings,
        source_kind_by_file=source_kind_by_file,
        file_frameworks=file_frameworks,
        service_boundaries=service_boundaries,
        file_services=file_services,
        scan_scope=sorted(normalized_scan_paths),
        unsupported_extensions=dict(unsupported_extensions),
        skipped_source_files=dict(Counter(skipped_source_reasons.values())),
        skipped_source_reasons=skipped_source_reasons,
        partial=scan_partial,
        doc_role_by_file=doc_role_by_file,
        ai_derived_exports=ai_derived_exports,
        built_outputs=built_outputs,
    )

    _build_repo_model_if_wanted(repo_scan, str(repo_root), cfg)

    _persist_scan_index(repo_root, repo_scan, cfg, fact_misses=fact_misses)

    return repo_scan


def _detect_service_boundaries(
    repo_root: Path, cfg: dict[str, Any]
) -> list[dict[str, Any]]:
    """Detect or load monorepo service roots for service-aware planning."""
    configured = cfg.get("services") or []
    boundaries: list[dict[str, Any]] = []
    for item in configured:
        if isinstance(item, str):
            root = item.strip().strip("/")
            if root:
                boundaries.append(
                    {"name": Path(root).name, "root": root, "source": "config"}
                )
        elif isinstance(item, dict):
            root = str(item.get("root") or item.get("path") or "").strip().strip("/")
            if root:
                boundaries.append(
                    {
                        "name": str(item.get("name") or Path(root).name),
                        "root": root,
                        "source": "config",
                    }
                )
    if boundaries:
        return boundaries

    candidates: list[dict[str, Any]] = []
    marker_names = {
        "pyproject.toml",
        "package.json",
        "go.mod",
        "composer.json",
        "manage.py",
        "Dockerfile",
    }
    for parent_name in ("services", "apps", "packages"):
        parent = repo_root / parent_name
        if not parent.exists() or not parent.is_dir():
            continue
        for child in sorted(p for p in parent.iterdir() if p.is_dir()):
            if any((child / marker).exists() for marker in marker_names):
                root = child.relative_to(repo_root).as_posix()
                candidates.append({"name": child.name, "root": root, "source": "auto"})
            else:
                # depth-2: e.g. apps/web/packages/ui
                for grandchild in sorted(p for p in child.iterdir() if p.is_dir()):
                    if any((grandchild / marker).exists() for marker in marker_names):
                        root = grandchild.relative_to(repo_root).as_posix()
                        candidates.append(
                            {"name": grandchild.name, "root": root, "source": "auto"}
                        )
    return candidates


def _service_for_path(rel_path: str, boundaries: list[dict[str, Any]]) -> str:
    for service in sorted(boundaries, key=lambda item: -len(str(item.get("root", "")))):
        root = str(service.get("root", "")).rstrip("/")
        if rel_path == root or rel_path.startswith(root + "/"):
            return str(service.get("name") or Path(root).name)
    return ""


def run_phase2_scans(
    scan: RepoScan, cfg: dict[str, Any], llm: LLMClient, repo_root: Path = Path(".")
) -> RepoScan:
    """Enrich the basic scan with Phase 2 capabilities.

    Runs giant-file clustering, endpoint bundle building, integration discovery,
    and artifact discovery. Mutates and returns the scan object.
    """
    from ..scanner import (
        build_endpoint_bundles,
        cluster_giant_file,
        discover_artifacts,
        discover_config_impacts,
        discover_integrations,
        discover_runtime_surfaces,
    )

    giant_threshold = cfg.get("giant_file_lines", 2000)
    integration_mode = cfg.get("integration_detection", "auto")
    telemetry = getattr(llm, "telemetry", None)

    # 2.1 Giant-file clustering (parallelized)
    step_start = time.perf_counter()
    giant_files = {
        path: lc
        for path, lc in scan.file_line_counts.items()
        if lc >= giant_threshold and path in scan.parsed_files
    }
    if giant_files:
        from concurrent.futures import ThreadPoolExecutor, as_completed

        max_workers = min(cfg.get("max_parallel_workers", 6), len(giant_files))
        console.print(
            f"  [bold]Clustering {len(giant_files)} giant file(s) "
            f"({max_workers} workers)...[/bold]"
        )
        for path, lc in sorted(giant_files.items(), key=lambda x: -x[1]):
            console.print(f"    [dim]{path} ({lc} lines)[/dim]")

        def _cluster_one(path: str) -> tuple[str, object]:
            parsed = scan.parsed_files[path]
            content = scan.file_contents.get(path, "")
            return path, cluster_giant_file(path, parsed, content, llm)

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {
                executor.submit(_cluster_one, path): path for path in giant_files
            }
            for future in as_completed(futures):
                path = futures[future]
                try:
                    _, analysis = future.result()
                except Exception as exc:
                    console.print(f"    [yellow]⚠ Skipping {path}: {exc}[/yellow]")
                    continue
                scan.giant_file_clusters[path] = analysis
                cluster_names = [c.cluster_name for c in analysis.clusters]
                console.print(
                    f"    [green]✓[/green] {path}: {len(analysis.clusters)} clusters: "
                    f"{', '.join(cluster_names)}"
                )
    _record_scan_timing(
        scan.scan_timings,
        telemetry,
        "giant_file_clustering",
        step_start,
    )

    # 2.2 Endpoint evidence bundles
    step_start = time.perf_counter()
    published_api_endpoints = scan.published_api_endpoints
    if published_api_endpoints and cfg.get("include_endpoint_pages", True):
        console.print("  [bold]Building endpoint evidence bundles...[/bold]")
        scan.endpoint_bundles = build_endpoint_bundles(
            published_api_endpoints,
            scan.parsed_files,
            scan.file_summaries,
            repo_root,
        )
        console.print(
            f"  [green]✓[/green] {len(scan.endpoint_bundles)} endpoint bundle(s)"
        )
        for b in scan.endpoint_bundles:
            console.print(
                f"    • {b.endpoint_family}: {len(b.evidence)} evidence files, {len(b.methods_paths)} routes"
            )
    _record_scan_timing(
        scan.scan_timings,
        telemetry,
        "endpoint_bundles",
        step_start,
    )

    # 2.3 Integration discovery
    step_start = time.perf_counter()
    if integration_mode == "auto" and cfg.get("include_integration_pages", True):
        console.print("  [bold]Discovering integrations...[/bold]")
        scan.integration_identities = discover_integrations(
            scan.parsed_files,
            scan.file_contents,
            scan.config_files,
            repo_root,
            llm=llm,
        )
        if scan.integration_identities:
            console.print(
                f"  [green]✓[/green] {len(scan.integration_identities)} integration(s) identified:"
            )
            for i in scan.integration_identities:
                marker = "📄" if i.is_substantial else "📎"
                console.print(f"    {marker} {i.display_name} ({len(i.files)} files)")
    _record_scan_timing(
        scan.scan_timings,
        telemetry,
        "integrations",
        step_start,
    )

    # 2.4 Artifact discovery
    console.print("  [bold]Scanning for setup/deploy/test artifacts...[/bold]")
    step_start = time.perf_counter()
    scan.artifact_scan = discover_artifacts(
        repo_root,
        scan.file_tree,
        scan.parsed_files,
        scan.file_contents,
    )
    _record_scan_timing(
        scan.scan_timings,
        telemetry,
        "artifacts",
        step_start,
    )
    console.print(
        "  [bold]Discovering runtime surfaces (tasks/schedulers/realtime)...[/bold]"
    )
    step_start = time.perf_counter()
    scan.runtime_scan = discover_runtime_surfaces(
        scan.parsed_files,
        scan.file_contents,
        scan.published_api_endpoints,
        source_kind_by_file=scan.source_kind_by_file,
        doc_role_by_file=scan.doc_role_by_file,
    )
    runtime_seconds = _record_scan_timing(
        scan.scan_timings,
        telemetry,
        "runtime",
        step_start,
    )
    runtime_stats = scan.runtime_scan.scan_stats
    console.print(
        f"    [dim]{runtime_stats.get('eligible_files', 0)} product file(s), "
        f"{runtime_stats.get('low_trust_files_skipped', 0)} low-trust skipped, "
        f"{runtime_stats.get('document_role_files_skipped', 0)} document-role skipped, "
        f"{runtime_stats.get('link_candidate_files', 0)} dispatch candidate(s) "
        f"in {runtime_seconds:.2f}s[/dim]"
    )

    console.print("  [bold]Mapping config/env impacts...[/bold]")
    step_start = time.perf_counter()
    scan.config_impacts = discover_config_impacts(
        scan.file_contents, scan.api_endpoints
    )
    _record_scan_timing(
        scan.scan_timings,
        telemetry,
        "config_impacts",
        step_start,
    )
    a = scan.artifact_scan
    if a and a.database_scan:
        scan.graphql_interfaces = list(a.database_scan.graphql_interfaces or [])
        scan.knex_artifacts = list(a.database_scan.knex_artifacts or [])
    db_info = ""
    if a.database_scan and a.database_scan.model_files:
        db = a.database_scan
        db_info = f", {len(db.model_files)} model files ({db.total_models} models, ORM: {db.orm_framework or '?'})"
    runtime_info = ""
    if scan.runtime_scan:
        runtime_info = (
            f", {len(scan.runtime_scan.tasks)} runtime task(s), "
            f"{len(scan.runtime_scan.schedulers)} scheduler(s), "
            f"{len(scan.runtime_scan.realtime_consumers)} realtime consumer(s)"
        )
    config_info = ""
    if scan.config_impacts:
        config_info = f", {len(scan.config_impacts)} config/env impact(s)"
    console.print(
        f"  [green]✓[/green] {len(a.setup_artifacts)} setup, {len(a.deploy_artifacts)} deploy, "
        f"{len(a.ci_artifacts)} CI, {len(a.test_artifacts)} test, {len(a.ops_artifacts)} ops{db_info}{runtime_info}{config_info}"
    )

    # 2.5 Call graph extraction
    console.print("  [bold]Building call graph...[/bold]")
    step_start = time.perf_counter()
    scan.call_graph = build_call_graph(
        scan.parsed_files, scan.file_contents, scan.api_endpoints
    )
    _record_scan_timing(
        scan.scan_timings,
        telemetry,
        "call_graph",
        step_start,
    )
    stats = scan.call_graph.stats()
    console.print(
        f"  [green]✓[/green] Call graph: {stats['total_edges']} edges "
        f"({stats['local']} local, {stats['celery_dispatch']} Celery, "
        f"{stats['signal_dispatch']} signals, {stats['event_dispatch']} events)"
    )

    # 2.5b Topology analysis (derives nav structure from call graph)
    from .topology import build_topology_map

    console.print("  [bold]Analysing call graph topology...[/bold]")
    step_start = time.perf_counter()
    scan.topology_map = build_topology_map(scan)
    _record_scan_timing(
        scan.scan_timings,
        telemetry,
        "topology",
        step_start,
    )
    tmap = scan.topology_map
    if tmap.clusters:
        non_found = [c for c in tmap.clusters if not c.is_foundational]
        console.print(
            f"  [green]✓[/green] Topology: {len(non_found)} domain cluster(s), "
            f"{len(tmap.foundational_files)} foundational file(s)"
        )
    else:
        console.print(
            "  [dim]No call graph topology detected — falling back to heuristic nav[/dim]"
        )

    # 2.6 Debug signal discovery
    console.print("  [bold]Discovering debug signals...[/bold]")
    step_start = time.perf_counter()
    scan.debug_signals = discover_debug_signals(
        scan.parsed_files,
        scan.file_contents,
        scan.api_endpoints,
    )
    _record_scan_timing(
        scan.scan_timings,
        telemetry,
        "debug_signals",
        step_start,
    )
    if scan.debug_signals:
        console.print(f"  [green]✓[/green] {len(scan.debug_signals)} debug signal(s):")
        for sig in scan.debug_signals:
            console.print(f"    • {sig.signal_type}: {sig.name}")
    else:
        console.print("  [dim]No debug signals detected[/dim]")

    # 2.8 Documentation system detection
    try:
        from ..docs_system import detect_docs_system

        scan.docs_system = detect_docs_system(
            repo_root,
            scan.file_tree,
            scan.file_contents,
            scan.source_kind_by_file,
            getattr(scan, "doc_role_by_file", {}),
            scan.config_files,
            ci_artifacts=getattr(scan.artifact_scan, "ci_artifacts", [])
            if scan.artifact_scan
            else None,
        )
    except Exception:
        scan.docs_system = None

    return scan


def _matches_any(path: str, patterns: list[str]) -> bool:
    for pattern in patterns:
        if (
            fnmatch.fnmatch(path, pattern)
            or fnmatch.fnmatch(os.path.basename(path), pattern)
            or pattern in path.split(os.sep)
        ):
            return True
    return False


from .heuristics import (
    _apply_page_contracts,
    _assign_publication_tiers,
    _attach_orphans_semantically,
    _auto_generate_endpoint_refs,
    _build_heuristic_assignment,
    _consolidate_similar_buckets,
    _decompose_buckets,
    _deduplicate_bucket_slugs,
    _fallback_plan,
    _inject_research_context_buckets,
    _inject_start_here_and_debug_buckets,
    _llm_step,
    _merge_partial_assignment,
    _merge_plan,
    _normalize_repo_profile,
    _partition_topology_assignment,
    _refine_bucket_ownership,
    _refine_proposal,
    _shape_plan_nav,
    _validate_coverage,
)
from .utils import (
    _build_named_clusters_str,
    _fix_slug_cluster_sections,
    _format_endpoints,
    _format_research_context,
    _format_summaries_compressed,
    _format_topology_clusters,
    _is_doc_context_candidate,
    _normalize_repo_rel_path,
    _print_classification_summary,
    _print_plan_summary,
    _print_proposal_summary,
    _summarize_doc_context,
    _summarize_notebook_context,
)
from .specializations import (
    _ensure_database_runtime_and_interface_buckets,
    _attach_flow_hints_to_cluster_buckets,
)
from .partitioning import (
    PlanningUnit,
    UnitNeedsSplit,
    bound_planning_unit,
    build_planning_units,
    make_sub_scan,
    next_split,
    unit_likely_fits_budget,
)
from .flow_candidates import build_flow_candidates
from .merge import merge_unit_plans, missing_files, normalize_plan_disposition
from .unit_boundaries import (
    compute_boundary_stubs,
    format_boundary_stubs,
    local_call_edges,
    refine_unit_ownership,
)
from ..plan_contract import validate_plan_contract
