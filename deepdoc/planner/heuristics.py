from contextlib import nullcontext
import time

from .common import (
    Any,
    DocBucket,
    DocPlan,
    LLMClient,
    LLMOutputTruncatedError,
    RepoScan,
    _normalize_tokens,
    classify_source_kind,
    console,
    defaultdict,
    endpoint_owned_files,
    json,
)
from ..llm import is_retryable_llm_error
from ..v2_models import build_bucket_semantic_id
from .bucket_refinement import (
    _central_files,
    _proposal_bucket_tokens,
    _is_low_value_utility_bucket,
    _is_incidental_http_bucket,
    _best_proposal_merge_target,
    _remove_slug_from_nav,
    _refine_proposal,
    _file_semantic_tokens,
    _bucket_semantic_tokens,
    _attach_file_to_best_bucket,
    _summary_file_score,
    _refine_bucket_ownership,
    _attach_orphans_semantically,
    _apply_page_contracts,
    _should_decompose,
    _decompose_buckets,
    _consolidate_similar_buckets,
)
from .bucket_injection import (
    _inject_start_here_and_debug_buckets,
    _is_high_trust_path,
    _inject_research_context_buckets,
    _assign_publication_tiers,
    _canonical_section_for_bucket,
)
from .nav_shaping import (
    _shape_plan_nav,
    _merge_duplicate_setup_bucket,
    _normalize_nav_section,
    _build_endpoint_reference_nav,
    _append_nav_slug,
    _section_top,
    _default_section_for_primary as _nav_default_section,
)
from .page_groups import (
    GENERIC_FOLDER_NAMES,
    descriptive_title,
    group_files_into_pages,
    page_slug,
)
from .endpoint_refs import _auto_generate_endpoint_refs, _stable_specialized_slug


def _normalize_repo_profile(
    classification: dict[str, Any], scan: RepoScan
) -> dict[str, Any]:
    """Normalize repo profile: synonym aliases + framework trait annotation only."""
    profile = dict(classification.get("repo_profile", {}) or {})
    primary = profile.get("primary_type", "other")
    frameworks = set(scan.frameworks_detected)
    secondary_traits = set(profile.get("secondary_traits", []))

    # Annotate secondary traits from detected frameworks (informational, no classification override)
    framework_traits = {
        "falcon": "uses_falcon",
        "django": "uses_django",
        "express": "uses_express",
        "fastify": "uses_fastify",
        "laravel": "uses_laravel",
        "vue": "uses_vue",
        "react": "uses_react",
        "flask": "uses_flask",
        "fastapi": "uses_fastapi",
    }
    for framework, trait in framework_traits.items():
        if framework in frameworks:
            secondary_traits.add(trait)

    # Alias normalization only — collapse synonym spellings, don't override LLM classification
    _aliases: dict[str, str] = {
        "backend_api": "backend_service",
        "monorepo_product": "platform_monorepo",
    }
    normalized_primary = _aliases.get(primary, primary)

    profile["primary_type"] = normalized_primary
    profile["secondary_traits"] = sorted(secondary_traits)
    if not profile.get("confidence"):
        profile["confidence"] = "medium"
    classification["repo_profile"] = profile
    return classification


# A failed planning step costs the whole site its structure, so it is worth retrying.
_PLANNER_ATTEMPTS = 3
_PLANNER_RETRY_SECONDS = 3.0


def _llm_step(llm: LLMClient, system: str, prompt: str, step_name: str) -> dict | None:
    """Run one planning step, retrying transient errors and unusable responses.

    Long plans tend to repeat the same JSON mistake, so a malformed answer is retried
    in the provider's JSON mode instead of simply being asked for again.
    """
    complete = llm.complete
    for attempt in range(1, _PLANNER_ATTEMPTS + 1):
        last = attempt == _PLANNER_ATTEMPTS
        telemetry = getattr(llm, "telemetry", None)
        operation = (
            telemetry.operation(f"planner.{step_name}")
            if telemetry is not None
            else nullcontext()
        )
        try:
            with operation:
                response = complete(system, prompt)
        except LLMOutputTruncatedError:
            raise
        except Exception as e:
            console.print(f"[red]✗ LLM call failed for {step_name}: {e}[/red]")
            if last or not is_retryable_llm_error(e):
                return None
            time.sleep(_PLANNER_RETRY_SECONDS * attempt)
        else:
            try:
                parsed = _parse_json_response(response or "")
                if isinstance(parsed, dict) and parsed:
                    return parsed
                problem = "expected a non-empty JSON object"
            except Exception as e:
                problem = str(e)
            console.print(
                f"[red]✗ Could not parse {step_name} response: {problem}[/red]"
            )
            if last:
                return None
            complete = getattr(llm, "complete_json", llm.complete)
        if telemetry is not None:
            telemetry.counter("planner.retries")
        console.print(
            f"[yellow]  Retrying {step_name} "
            f"({attempt + 1}/{_PLANNER_ATTEMPTS})...[/yellow]"
        )
    return None


def _unique_top_level_slug(base_slug: str, existing_slugs: set[str]) -> str:
    """Make a top-level bucket slug unique against slugs already claimed."""
    slug = base_slug
    suffix = 2
    while slug in existing_slugs:
        slug = f"{base_slug}-{suffix}"
        suffix += 1
    existing_slugs.add(slug)
    return slug


def _deduplicate_bucket_slugs(plan: DocPlan) -> DocPlan:
    """Globally uniquify bucket slugs, called before nav is built from the plan.

    LLM-proposed top-level buckets (e.g. two monorepo modules both proposing
    "auth") can collide on slug; _unique_slug already handles this for
    endpoint-family buckets but nothing uniquifies the full bucket namespace,
    so `validate_plan_contract` hard-aborts on the collision. Must run before
    `_shape_plan_nav` so nav entries are built against already-unique slugs.

    Recomputes `semantic_id` via the canonical `build_bucket_semantic_id`
    whenever a slug is rewritten here — `semantic_id` falls back to
    slug-derived when a bucket has no owned files/parent, so a stale
    semantic_id left over from the pre-rename slug would silently persist
    otherwise.
    """
    existing_slugs: set[str] = set()
    for bucket in plan.buckets:
        if bucket.slug in existing_slugs:
            bucket.slug = _unique_top_level_slug(bucket.slug, existing_slugs)
            bucket.semantic_id = build_bucket_semantic_id(bucket)
        else:
            existing_slugs.add(bucket.slug)
    return plan


def _merge_plan(
    proposal: dict,
    assignment: dict,
    classification: dict,
    scan: RepoScan,
) -> DocPlan:
    """Combine the proposal (bucket definitions) with the assignment (file mapping)."""
    # Index proposed buckets by slug
    proposed_by_slug: dict[str, dict] = {}
    for b in proposal.get("buckets", []):
        proposed_by_slug[b["slug"]] = b

    # Index assignments by slug
    assigned_by_slug: dict[str, dict] = {}
    for a in assignment.get("buckets", []):
        assigned_by_slug[a["slug"]] = a

    buckets: list[DocBucket] = []
    for slug, prop in proposed_by_slug.items():
        assign = assigned_by_slug.get(slug, {})

        bucket = DocBucket(
            bucket_type=prop.get("bucket_type", "general"),
            title=prop.get("title", slug),
            slug=slug,
            section=prop.get("section", ""),
            description=prop.get("description", ""),
            depends_on=prop.get("depends_on", []),
            owned_files=assign.get("owned_files", prop.get("candidate_files", [])),
            owned_symbols=assign.get("owned_symbols", []),
            artifact_refs=assign.get("artifact_refs", []),
            required_sections=prop.get(
                "required_sections",
                ["overview", "details", "diagrams"],
            ),
            required_diagrams=prop.get("required_diagrams", []),
            coverage_targets=prop.get("coverage_targets", []),
            generation_hints=prop.get("generation_hints", {}),
            priority=assign.get("priority", 0),
            publication_tier=prop.get("publication_tier", "core"),
            source_kind_summary=prop.get("source_kind_summary", {}),
        )
        buckets.append(bucket)

    # Sort by priority
    buckets.sort(key=lambda b: b.priority)

    nav_structure = proposal.get("nav_structure", {})
    skipped_files = assignment.get("skipped_files", [])

    return DocPlan(
        buckets=buckets,
        nav_structure=nav_structure,
        skipped_files=skipped_files,
        classification=classification,
        integration_candidates=classification.get("integration_signals", []),
    )


def _build_heuristic_assignment(
    proposal: dict[str, Any], scan: RepoScan
) -> dict[str, Any]:
    """Build deterministic file assignments when the LLM assign JSON is invalid."""
    buckets = list(proposal.get("buckets", []))
    if not buckets:
        return {"buckets": [], "skipped_files": [], "file_to_buckets": {}}

    source_files = set(scan.file_summaries)
    assigned_files: set[str] = set()
    assignment_by_slug: dict[str, dict[str, Any]] = {}
    bucket_tokens: dict[str, set[str]] = {}

    for idx, bucket in enumerate(buckets):
        slug = bucket.get("slug", f"bucket-{idx}")
        candidate_files = [
            file_path
            for file_path in bucket.get("candidate_files", [])
            if file_path in source_files
        ]
        artifact_refs = [
            file_path
            for file_path in bucket.get("candidate_files", [])
            if file_path in set(scan.config_files)
        ]
        assignment_by_slug[slug] = {
            "slug": slug,
            "owned_files": list(dict.fromkeys(candidate_files)),
            "owned_symbols": [],
            "artifact_refs": list(dict.fromkeys(artifact_refs)),
            "priority": idx,
        }
        assigned_files.update(candidate_files)
        bucket_tokens[slug] = _proposal_bucket_tokens(bucket)

    def _file_tokens(file_path: str) -> set[str]:
        parsed = scan.parsed_files.get(file_path)
        imports = parsed.imports[:12] if parsed else []
        symbols = [symbol.name for symbol in parsed.symbols[:20]] if parsed else []
        return _normalize_tokens(
            file_path,
            scan.file_summaries.get(file_path, ""),
            " ".join(imports),
            " ".join(symbols),
            scan.source_kind_by_file.get(file_path, ""),
        )

    skipped_files: list[str] = []
    for file_path in sorted(source_files - assigned_files):
        lower_parts = set(file_path.lower().split("/"))
        if lower_parts & {"tests", "test", "__tests__", "spec"}:
            skipped_files.append(file_path)
            continue

        tokens = _file_tokens(file_path)
        best_slug = ""
        best_score = 0
        for slug, tokens_for_bucket in bucket_tokens.items():
            score = len(tokens & tokens_for_bucket)
            if scan.source_kind_by_file.get(file_path) in tokens_for_bucket:
                score += 1
            if score > best_score:
                best_score = score
                best_slug = slug

        if best_slug and best_score > 0:
            assignment_by_slug[best_slug]["owned_files"].append(file_path)
        else:
            skipped_files.append(file_path)

    file_to_buckets: dict[str, list[str]] = {}
    for assignment in assignment_by_slug.values():
        assignment["owned_files"] = list(dict.fromkeys(assignment["owned_files"]))
        for file_path in assignment["owned_files"]:
            file_to_buckets.setdefault(file_path, []).append(assignment["slug"])

    return {
        "buckets": list(assignment_by_slug.values()),
        "skipped_files": sorted(set(skipped_files)),
        "file_to_buckets": file_to_buckets,
    }


def _partition_topology_assignment(
    proposal: dict[str, Any], scan: RepoScan
) -> tuple[dict[str, Any], list[str]]:
    """Preassign files only when proposal and topology ownership uniquely agree."""
    source_files = set(scan.file_summaries)
    topology = scan.topology_map
    if not topology or not topology.file_cluster_id:
        return {"buckets": [], "skipped_files": [], "file_to_buckets": {}}, sorted(
            source_files
        )

    candidates_by_file: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for bucket in proposal.get("buckets", []):
        for file_path in dict.fromkeys(bucket.get("candidate_files", [])):
            if file_path in source_files:
                candidates_by_file[file_path].append(bucket)

    endpoint_files = {
        file_path
        for endpoint in scan.published_api_endpoints
        for file_path in endpoint_owned_files(endpoint)
    }
    excluded_files = (
        set(topology.foundational_files)
        | set(scan.giant_file_clusters)
        | set(scan.config_files)
        | endpoint_files
    )
    deterministic_by_slug: dict[str, list[str]] = defaultdict(list)
    unresolved: list[str] = []
    for file_path in sorted(source_files):
        candidates = candidates_by_file.get(file_path, [])
        source_kind = scan.source_kind_by_file.get(
            file_path, classify_source_kind(file_path)
        )
        if (
            file_path in excluded_files
            or source_kind != "product"
            or len(candidates) != 1
        ):
            unresolved.append(file_path)
            continue
        bucket = candidates[0]
        cluster_id = str(bucket.get("cluster_id") or "")
        if not cluster_id or topology.file_cluster_id.get(file_path) != cluster_id:
            unresolved.append(file_path)
            continue
        deterministic_by_slug[str(bucket.get("slug") or "")].append(file_path)

    buckets = [
        {
            "slug": slug,
            "owned_files": files,
            "owned_symbols": [],
            "artifact_refs": [],
            "priority": 0,
        }
        for slug, files in deterministic_by_slug.items()
        if slug
    ]
    return (
        {
            "buckets": buckets,
            "skipped_files": [],
            "file_to_buckets": {
                file_path: [slug]
                for slug, files in deterministic_by_slug.items()
                for file_path in files
                if slug
            },
        },
        unresolved,
    )


def _merge_partial_assignment(
    proposal: dict[str, Any],
    deterministic: dict[str, Any],
    llm_assignment: dict[str, Any] | None,
    unresolved_files: list[str],
) -> dict[str, Any]:
    """Merge an ambiguous-file LLM delta with deterministic ownership."""
    unresolved = set(unresolved_files)
    deterministic_by_slug = {
        item.get("slug", ""): item for item in deterministic.get("buckets", [])
    }
    llm_by_slug = {
        item.get("slug", ""): item for item in (llm_assignment or {}).get("buckets", [])
    }
    buckets: list[dict[str, Any]] = []
    file_to_buckets: dict[str, list[str]] = defaultdict(list)

    for proposal_bucket in proposal.get("buckets", []):
        slug = str(proposal_bucket.get("slug") or "")
        deterministic_item = deterministic_by_slug.get(slug, {})
        llm_item = llm_by_slug.get(slug, {})
        owned_files = list(
            dict.fromkeys(
                list(deterministic_item.get("owned_files", []))
                + [
                    path
                    for path in llm_item.get("owned_files", [])
                    if path in unresolved
                ]
            )
        )
        for file_path in owned_files:
            file_to_buckets[file_path].append(slug)
        buckets.append(
            {
                "slug": slug,
                "owned_files": owned_files,
                "owned_symbols": list(dict.fromkeys(llm_item.get("owned_symbols", []))),
                "artifact_refs": list(dict.fromkeys(llm_item.get("artifact_refs", []))),
                "priority": int(llm_item.get("priority", 0) or 0),
            }
        )

    skipped_files = [
        path
        for path in (llm_assignment or {}).get("skipped_files", [])
        if path in unresolved
    ]
    return {
        "buckets": buckets,
        "skipped_files": list(dict.fromkeys(skipped_files)),
        "file_to_buckets": dict(file_to_buckets),
    }


def _default_section_for_primary(primary: str) -> str:
    """Preserve the legacy backend default without changing empty navigation sections."""
    if primary in {"backend_service", "falcon_backend", "hybrid"}:
        return "Core Workflows"
    return _nav_default_section(primary)


def _validate_coverage(plan: DocPlan, scan: RepoScan) -> DocPlan:
    """Ensure all important source files are assigned to at least one bucket."""
    all_assigned: set[str] = set()
    for bucket in plan.buckets:
        all_assigned.update(bucket.owned_files)
    skipped = set(plan.skipped_files)

    all_source = set(scan.file_summaries.keys())
    orphaned = all_source - all_assigned - skipped
    # Settings of editors and coding assistants, such as ".claude/". They are not part
    # of the product, so nobody misses a page about them.
    settings = {
        f for f in orphaned if f.startswith(".") and "/" in f and f[:8] != ".github/"
    }
    if settings:
        plan.skipped_files = sorted({*plan.skipped_files, *settings})
        orphaned -= settings

    if orphaned:
        orphan_groups: dict[str, list[str]] = defaultdict(list)
        for f in orphaned:
            parts = f.split("/")
            group = parts[0] if len(parts) > 1 else "root"
            orphan_groups[group].append(f)

        for group_name, files in orphan_groups.items():
            # Try to find an existing bucket that covers this directory
            matched = False
            for bucket in plan.buckets:
                if any(f.startswith(group_name + "/") for f in bucket.owned_files):
                    bucket.owned_files.extend(files)
                    matched = True
                    break

            if not matched:
                best_bucket = None
                best_overlap = 0
                orphan_imports: set[str] = set()
                for f in files:
                    pf = scan.parsed_files.get(f)
                    if pf:
                        orphan_imports.update(pf.imports)

                if orphan_imports:
                    for bucket in plan.buckets:
                        bucket_imports: set[str] = set()
                        for bf in bucket.owned_files[:10]:
                            bpf = scan.parsed_files.get(bf)
                            if bpf:
                                bucket_imports.update(bpf.imports)
                        overlap = len(orphan_imports & bucket_imports)
                        if overlap > best_overlap:
                            best_overlap = overlap
                            best_bucket = bucket

                if best_bucket and best_overlap >= 2:
                    best_bucket.owned_files.extend(files)
                    matched = True
                else:
                    representative_symbols: list[str] = []
                    for f in files[:3]:
                        pf = scan.parsed_files.get(f)
                        if pf:
                            representative_symbols.extend(
                                s.name
                                for s in pf.symbols[:3]
                                if s.kind in ("class", "function")
                            )
                    if group_name.lower() in GENERIC_FOLDER_NAMES:
                        title = descriptive_title(files, "")
                    elif representative_symbols:
                        title = f"{', '.join(representative_symbols[:3])} and Related"
                    else:
                        title = f"{group_name.replace('_', ' ').replace('-', ' ').title()} Module"

                    title = _clean_fallback_bucket_title(title, group_name)
                    base_slug = f"{group_name.lower().replace(' ', '-').replace('_', '-')}-module"
                    existing_slugs = {b.slug for b in plan.buckets}
                    slug = base_slug
                    _counter = 2
                    while slug in existing_slugs:
                        slug = f"{base_slug}-{_counter}"
                        _counter += 1
                    section = _fallback_module_section(plan)
                    plan.buckets.append(
                        DocBucket(
                            bucket_type="module",
                            title=title,
                            slug=slug,
                            section=section,
                            description=f"Documentation covering {title.lower()}",
                            owned_files=files,
                            required_sections=["overview", "details", "diagrams"],
                            generation_hints={
                                "prompt_style": "general",
                                "icon": "cube",
                            },
                            priority=50,
                        )
                    )
                    if section not in plan.nav_structure:
                        plan.nav_structure[section] = []
                    plan.nav_structure[section].append(slug)

        plan.orphaned_files = sorted(orphaned)

    return plan


def _clean_fallback_bucket_title(title: str, group_name: str) -> str:
    if title.endswith(" and Related"):
        return (
            f"{group_name.replace('_', ' ').replace('-', ' ').title()} Module Internals"
        )
    return title


def _fallback_module_section(plan: DocPlan) -> str:
    # Last-resort fallback only — use a neutral section name for any repo type
    return "Other"


def _fallback_plan(scan: RepoScan, cfg: dict[str, Any]) -> DocPlan:
    """Generate a reasonable bucket-based plan without LLM, using repo structure."""
    import re

    console.print(
        "[bold yellow]⚠ Planning without the model: page structure comes from the "
        "directory layout. Run `deepdoc generate --clean` to plan again.[/bold yellow]"
    )

    buckets: list[DocBucket] = []
    nav: dict[str, list[str]] = defaultdict(list)
    assigned_files: set[str] = set()

    # ── Architecture/Overview ────────────────────────────────────────────
    entry_points = [f for f in scan.entry_points if _is_high_trust_path(scan, f)]
    config_files = [f for f in scan.config_files if _is_high_trust_path(scan, f)]
    overview_files = list(
        dict.fromkeys(entry_points[:3] + _central_files(scan) + config_files[:3])
    )
    buckets.append(
        DocBucket(
            bucket_type="architecture",
            title="Architecture & Overview",
            slug="architecture",
            section="Overview",
            description="Project overview, architecture, and high-level design",
            owned_files=overview_files,
            required_sections=[
                "overview",
                "architecture",
                "key_components",
                "configuration",
                "diagrams",
            ],
            generation_hints={
                "is_introduction_page": True,
                "prompt_style": "system",
                "icon": "server",
            },
            priority=0,
        )
    )
    nav["Overview"].append("architecture")
    assigned_files.update(overview_files)

    # ── Setup ────────────────────────────────────────────────────────────
    if scan.config_files:
        buckets.append(
            DocBucket(
                bucket_type="setup",
                title="Setup & Configuration",
                slug="setup",
                section="Getting Started",
                description="Installation, environment variables, and configuration",
                owned_files=[],
                artifact_refs=scan.config_files[:10],
                required_sections=[
                    "overview",
                    "prerequisites",
                    "installation",
                    "configuration",
                    "environment_variables",
                    "verification",
                ],
                generation_hints={"prompt_style": "system", "icon": "cog"},
                priority=1,
            )
        )
        nav["Getting Started"].append("setup")

    # ── Categorize files ─────────────────────────────────────────────────
    role_by_directory = {
        "middleware": "middleware",
        "middlewares": "middleware",
        "model": "models",
        "models": "models",
        "schemas": "models",
        "entities": "models",
    }
    role_buckets_map: dict[str, list[str]] = defaultdict(list)
    feature_files: list[str] = []
    for rel_path in scan.file_summaries:
        kind = scan.source_kind_by_file.get(rel_path, classify_source_kind(rel_path))
        if kind in {"fixture", "generated", "test"}:
            continue
        directories = [part.lower() for part in rel_path.split("/")[:-1]]
        role = next(
            (role_by_directory[d] for d in directories if d in role_by_directory), None
        )
        if role:
            role_buckets_map[role].append(rel_path)
        else:
            feature_files.append(rel_path)

    # ── Database: Schema & Models ────────────────────────────────────────
    model_files = role_buckets_map.get("models", [])
    db_model_files: list[str] = list(model_files)
    if (
        scan.artifact_scan
        and hasattr(scan.artifact_scan, "database_scan")
        and scan.artifact_scan.database_scan
    ):
        db_scan = scan.artifact_scan.database_scan
        for mf in db_scan.model_files:
            if mf.file_path not in db_model_files:
                db_model_files.append(mf.file_path)
        db_model_files.extend(
            f for f in db_scan.schema_files if f not in db_model_files
        )
    if db_model_files:
        buckets.append(
            DocBucket(
                bucket_type="database",
                title="Database & Schema",
                slug="database-schema",
                section="Database",
                description="Database schemas, models, ER diagrams, relationships, and migrations",
                owned_files=db_model_files,
                required_sections=[
                    "overview",
                    "er_diagram",
                    "table_definitions",
                    "relationships",
                    "migrations",
                    "query_patterns",
                    "configuration",
                ],
                required_diagrams=["er_diagram"],
                generation_hints={
                    "include_database_context": True,
                    "prompt_style": "database",
                    "icon": "database",
                },
                priority=3,
            )
        )
        nav["Database"].append("database-schema")
        assigned_files.update(db_model_files)

    # ── Middleware & Auth ─────────────────────────────────────────────────
    mw_files = role_buckets_map.get("middleware", [])
    if mw_files:
        buckets.append(
            DocBucket(
                bucket_type="middleware",
                title="Middleware & Authentication",
                slug="middleware-auth",
                section="Architecture",
                description="Authentication, authorization, rate limiting, and middleware pipeline",
                owned_files=mw_files,
                required_sections=[
                    "overview",
                    "architecture",
                    "key_components",
                    "configuration",
                    "diagrams",
                ],
                generation_hints={"prompt_style": "system", "icon": "shield-check"},
                priority=4,
            )
        )
        nav["Architecture"].append("middleware-auth")
        assigned_files.update(mw_files)

    # ── Feature buckets, sized by code instead of one per folder ─────────
    feature_files = [f for f in feature_files if f not in assigned_files]
    max_pages = max(0, int(cfg.get("max_pages", 0) or 0))
    # The pages above are already planned, so features get what is left of the cap.
    feature_pages = max(1, max_pages - len(buckets)) if max_pages else 0
    for group in group_files_into_pages(
        feature_files, scan.file_line_counts, feature_pages
    ):
        slug = _unique_top_level_slug(
            page_slug(group.title),
            {bucket.slug for bucket in buckets},
        )
        buckets.append(
            DocBucket(
                bucket_type="feature",
                title=group.title,
                slug=slug,
                section="Features",
                description=f"What {group.title} does, its main workflows and helpers",
                owned_files=list(group.files),
                required_sections=[
                    "overview",
                    "main_workflows",
                    "core_helpers",
                    "state_transitions",
                    "edge_cases",
                    "diagrams",
                ],
                generation_hints={"prompt_style": "feature", "icon": "bolt"},
                priority=10,
            )
        )
        nav["Features"].append(slug)
        assigned_files.update(group.files)

    # A cap below the pages above folds the last ones into the overview, so that
    # no file loses its page.
    while max_pages and len(buckets) > max_pages:
        folded = buckets.pop()
        overview = buckets[0]
        overview.owned_files = list(
            dict.fromkeys([*overview.owned_files, *folded.owned_files])
        )
        overview.artifact_refs = list(
            dict.fromkeys([*overview.artifact_refs, *folded.artifact_refs])
        )
        nav[folded.section].remove(folded.slug)
        if not nav[folded.section]:
            del nav[folded.section]

    # ── Endpoint families ────────────────────────────────────────────────
    if scan.published_api_endpoints:
        resource_groups: dict[str, list[dict]] = defaultdict(list)
        for ep in scan.published_api_endpoints:
            path = ep.get("path", "")
            clean = re.sub(r"^/(?:api/)?(?:v\d+/)?", "", path)
            parts_list = [
                p
                for p in clean.split("/")
                if p and not p.startswith(":") and not p.startswith("{")
            ]
            resource = parts_list[0] if parts_list else "general"
            resource_groups[resource].append(ep)

        for resource, eps in sorted(resource_groups.items()):
            ep_files = sorted({f for ep in eps for f in endpoint_owned_files(ep)})
            slug = f"{resource}-api"
            buckets.append(
                DocBucket(
                    bucket_type="endpoint-family",
                    title=f"{resource.replace('_', ' ').replace('-', ' ').title()} API",
                    slug=slug,
                    section="API Reference",
                    description=f"API reference for {resource} endpoints ({len(eps)} endpoints)",
                    owned_files=ep_files,
                    required_sections=[
                        "route_overview",
                        "auth_validation",
                        "execution_flow",
                        "downstream_calls",
                        "state_changes",
                        "response_errors",
                        "diagrams",
                    ],
                    generation_hints={
                        "is_endpoint_family": True,
                        "include_endpoint_detail": True,
                        "include_openapi": True,
                        "prompt_style": "endpoint",
                        "icon": "globe-alt",
                    },
                    priority=20,
                )
            )
            nav["API Reference"].append(slug)
            assigned_files.update(ep_files)

    # ── Skipped files ────────────────────────────────────────────────────
    all_source = set(scan.file_summaries.keys())
    test_files = sorted(
        f
        for f in all_source
        if any(p in f.split("/") for p in ("tests", "test", "__tests__", "spec"))
    )

    plan = DocPlan(
        buckets=buckets,
        nav_structure=dict(nav),
        skipped_files=test_files,
    )
    return _ensure_database_runtime_and_interface_buckets(plan, scan, cfg)


from .utils import _parse_json_response
from .specializations import _ensure_database_runtime_and_interface_buckets
