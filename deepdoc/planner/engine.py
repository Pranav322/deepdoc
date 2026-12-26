from __future__ import annotations

import dataclasses

import click

from ..llm import fit_prompt_sections
from ..plan_contract import validate_plan_contract
from ..scanner.common import _record_scan_timing
from ..scanner.indexing import (
    _build_repo_model_if_wanted as _build_repo_model_if_wanted,
)
from ..scanner.repository import scan_repo as _scan_repo
from ..telemetry import RunTelemetry
from .common import (
    Any,
    DocBucket,
    DocPlan,
    LLMClient,
    Panel,
    Path,
    RepoScan,
    build_call_graph,
    console,
    discover_debug_signals,
    time,
)
from .flow_candidates import build_flow_candidates
from .heuristics import (
    _apply_page_contracts,
    _assign_publication_tiers,
    _attach_orphans_semantically,
    _auto_generate_endpoint_refs,
    _consolidate_similar_buckets,
    _decompose_buckets,
    _deduplicate_bucket_slugs,
    _fallback_plan,
    _inject_research_context_buckets,
    _inject_start_here_and_debug_buckets,
    _llm_step,
    _merge_plan,
    _refine_bucket_ownership,
    _shape_plan_nav,
    _validate_coverage,
)
from .local_steps import LocalPlanningSteps, format_giant_files
from .merge import merge_unit_plans, missing_files, normalize_plan_disposition
from .partitioning import (
    PlanningUnit,
    UnitNeedsSplit,
    bound_planning_unit,
    build_planning_units,
    make_sub_scan,
    next_split,
    unit_likely_fits_budget,
)
from .specializations import (
    _attach_flow_hints_to_cluster_buckets,
    _ensure_database_runtime_and_interface_buckets,
)
from .bucket_injection import _canonical_section_for_bucket
from .outline_review import review_outline
from .page_budget import fit_page_budget
from .page_budget import page_budget as repository_page_budget
from .page_groups import (
    SECTION_NAMES,
    descriptive_title,
    file_lines,
    is_folder_title,
    path_slugs,
    reader_section,
)
from .plan_edits import keep_single_introduction
from .unit_boundaries import (
    compute_boundary_stubs,
    local_call_edges,
    refine_unit_ownership,
)
from .utils import _print_plan_summary


def scan_repo(
    repo_root: Path,
    cfg: dict[str, Any],
    telemetry: RunTelemetry | None = None,
    *,
    scan_paths: set[str] | None = None,
) -> RepoScan:
    """Scan a repository or selected paths without making any LLM calls."""
    return _scan_repo(repo_root, cfg, telemetry, scan_paths=scan_paths)


def plan_docs(
    scan: RepoScan,
    cfg: dict[str, Any],
    llm: LLMClient,
    repo_root: Path = Path("."),
    review: bool = True,
) -> DocPlan:
    """Run the multi-step planner.

    ``review`` lets the model improve the finished outline. An update turns it off,
    because it matches new pages to published ones that must keep their names.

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
            return _plan_local(
                scan, cfg, llm, repo_root, unit=raw_units[0], review=review
            )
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
    # Without a cap from the user, every unit still gets at least one page here. The
    # merged plan is brought down to its budget afterwards.
    repository_max_pages = int(cfg.get("max_pages", 0) or 0) or max(
        repository_page_budget(scan, cfg), len(seeded_units)
    )
    unit_page_budgets = _allocate_page_budgets(
        seeded_units, repository_max_pages, scan.file_line_counts
    )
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
    plan = _apply_global_plan_stage(
        plan,
        scan,
        cfg,
        plan.classification,
        llm,
        units=unit_files_by_slug,
        review=review,
    )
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


def _allocate_page_budgets(
    units: list[PlanningUnit],
    total_pages: int,
    line_counts: dict[str, int] | None = None,
) -> list[int]:
    """Allocate a finite repository page budget across units deterministically.

    Every independently planned unit needs at least one page. Unlimited
    repositories return ``0`` for each unit. Extra pages are distributed
    by source lines with stable unit-order tie breaking.
    """
    if total_pages <= 0:
        return [0] * len(units)
    if total_pages < len(units):
        raise click.ClickException(
            f"max_pages={total_pages} cannot cover {len(units)} planning units; "
            "increase max_pages, or use 0 to size the docs by the amount of code"
        )

    budgets: list[int] = [1] * len(units)
    remaining = total_pages - len(units)
    weights = [
        max(1, sum(file_lines(path, line_counts or {}) for path in unit.files))
        for unit in units
    ]
    total_weight = sum(weights)
    shares = [remaining * weight / total_weight for weight in weights]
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
        child_budgets = _allocate_page_budgets(
            parts, page_budget or 0, scan.file_line_counts
        )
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
    review: bool = True,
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

    The unit supplies boundary context and identifies which files to retry
    when a required prompt overflows. Direct callers may omit it to plan
    the whole scan.
    """
    current_unit = unit or PlanningUnit(
        slug="__scan__", label="scan", files=tuple(sorted(scan.file_summaries))
    )

    phase_start = time.perf_counter()

    # The no-model plan returns before the budget is applied to the whole plan.
    fallback_cfg = {**cfg, "max_pages": repository_page_budget(scan, cfg)}

    # Keep the model and prompt-fitting entry points shared across all attempts.
    steps = LocalPlanningSteps(
        scan, current_unit, llm, fit_prompt=fit_prompt_sections, llm_step=_llm_step
    )
    classification = steps.classify(cfg.get("giant_file_lines", 2000))
    if classification is None:
        return _fallback_plan(scan, fallback_cfg)

    giant_files = format_giant_files(scan, classification)
    proposal = steps.propose(
        classification,
        giant_files,
        max_pages=repository_page_budget(scan, cfg),
        apply_global_stage=apply_global_stage,
    )
    if proposal is None:
        return _fallback_plan(scan, fallback_cfg)

    assignment = steps.assign(proposal, giant_files)
    if assignment is None:
        return _fallback_plan(scan, fallback_cfg)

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
        plan = _apply_global_plan_stage(
            plan, scan, cfg, classification, llm, review=review
        )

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


def _place_supporting_pages(plan: DocPlan, classification: dict[str, Any]) -> DocPlan:
    """Move supporting pages to their area first, so that each area is one page."""
    primary = classification.get("repo_profile", {}).get("primary_type", "other")
    for bucket in plan.buckets:
        hints = bucket.generation_hints or {}
        if bucket.publication_tier == "supporting" and not hints.get(
            "preserve_section"
        ):
            bucket.section = _canonical_section_for_bucket(bucket, primary)
    return plan


def _rename_folder_pages(plan: DocPlan, scan: RepoScan) -> DocPlan:
    """Give pages and sections named after a folder a title a reader can use.

    Slugs stay as they are, because saved plans and links depend on them.
    """
    for bucket in plan.buckets:
        if (bucket.generation_hints or {}).get("is_introduction_page"):
            continue
        if is_folder_title(bucket.title):
            taken = {other.title for other in plan.buckets}
            title = descriptive_title(bucket.owned_files, bucket.section)
            bucket.title = (
                title if title not in taken else f"{title} ({bucket.title.strip('.')})"
            )
    # Section names come from clusters, which can be plain directories as well.
    slugs = path_slugs(scan.file_summaries)
    for bucket in plan.buckets:
        bucket.section = reader_section(bucket.section, slugs)
        top, separator, rest = bucket.section.partition(" > ")
        if is_folder_title(top):
            named = SECTION_NAMES.get(top.strip().lower(), "Codebase")
            bucket.section = f"{named}{separator}{rest}"
    return plan


def _apply_global_plan_stage(
    plan: DocPlan,
    scan: RepoScan,
    cfg: dict[str, Any],
    classification: dict[str, Any],
    llm: LLMClient,
    units: dict[str, set[str]] | None = None,
    review: bool = True,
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
    plan = keep_single_introduction(plan)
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
    # Sidebar groups copy the page titles, so rename before shaping them.
    plan = _place_supporting_pages(plan, classification)
    plan = fit_page_budget(plan, scan, cfg, units)
    if review:
        plan = review_outline(plan, scan, llm, units)
    plan = _rename_folder_pages(plan, scan)
    plan = _shape_plan_nav(plan, classification, scan)
    plan = _apply_page_contracts(plan, scan, classification)

    step_start = time.perf_counter()
    plan = _attach_orphans_semantically(plan, scan, classification)
    scan.planner_timings["attach_orphans"] = time.perf_counter() - step_start

    # Validate coverage
    console.print("[dim]Validating file coverage...[/dim]")
    step_start = time.perf_counter()
    known = {bucket.slug for bucket in plan.buckets}
    plan = _validate_coverage(plan, scan)
    if any(bucket.slug not in known for bucket in plan.buckets):
        # Pages for files that no other page covers get their place like all others.
        plan = _shape_plan_nav(plan, classification, scan)
    scan.planner_timings["validate_coverage"] = time.perf_counter() - step_start
    if plan.orphaned_files:
        console.print(
            f"[yellow]⚠ {len(plan.orphaned_files)} file(s) were unassigned → auto-assigned[/yellow]"
        )
    return plan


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
