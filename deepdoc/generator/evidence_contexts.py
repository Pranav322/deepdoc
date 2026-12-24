"""Render specialized evidence sections from explicit scan and plan inputs."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

from ..parser.registry import language_for_extension
from ..planner import DocBucket, DocPlan, RepoScan
from .evidence_sources import product_paths
from .routes import Route

_EP_TITLE_RE = re.compile(
    r"^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|CONNECT|TRACE)\s+(/\S*)",
    re.IGNORECASE,
)


_SIGNALS = "Handler size and the number of files that use a path show how prominent a route is."


def routes_context(routes: list[Route], limit: int = 40) -> str:
    """Real routes for a page that explains a feature rather than an API."""
    if not routes:
        return ""
    lines = [route.describe() for route in routes[:limit]]
    if len(routes) > limit:
        lines.append(f"- ... and {len(routes) - limit} smaller ones in the same files")
    return "\n".join([_SIGNALS, *lines])


def endpoints_detail(
    scan: RepoScan,
    bucket: DocBucket,
    routes: list[Route] | None = None,
    near: Callable[[DocBucket, str], bool] | None = None,
) -> str:
    """Build endpoint listing relevant to this bucket.

    For endpoint buckets: use endpoint_bundles matched by family or handler file.
    For endpoint_ref buckets: match the specific endpoint via handler symbol or
        method+path in title, pull the full evidence chain from the matching bundle.
    For feature buckets: find endpoints whose handler files overlap with owned_files.
    For others: minimal or empty.
    """
    hints = bucket.generation_hints or {}
    if not hints.get("include_endpoint_detail"):
        return ""

    page_files = set(bucket.owned_files)
    page_symbols = set(bucket.owned_symbols)
    lines: list[str] = []

    # ── endpoint_ref: match specific endpoint, pull deep evidence ─────
    if hints.get("is_endpoint_ref"):
        # Extract METHOD /path from title via regex — more robust than split(" ", 1)
        # since titles may not always follow the "GET /path" convention.
        _m = _EP_TITLE_RE.match(bucket.title)
        ref_method = _m.group(1).upper() if _m else ""
        ref_path = _m.group(2) if _m else ""

        # Find matching bundle via handler symbol or method+path
        matched_bundle = None
        if scan.endpoint_bundles:
            for bundle in scan.endpoint_bundles:
                # Match by handler symbol
                if page_symbols and page_symbols & set(bundle.handler_symbols):
                    matched_bundle = bundle
                    break
                # Match by method+path in bundle's methods_paths
                for mp in bundle.methods_paths:
                    if ref_method and ref_path and ref_method in mp and ref_path in mp:
                        matched_bundle = bundle
                        break
                if matched_bundle:
                    break

        if matched_bundle:
            lines.append(f"**Endpoint: {bucket.title}**")
            lines.append(f"  Handler file: `{matched_bundle.handler_file}`")
            if matched_bundle.handler_symbols:
                lines.append(
                    f"  Handler functions: {', '.join(matched_bundle.handler_symbols)}"
                )
            lines.append(f"  Family: {matched_bundle.endpoint_family}")
            if matched_bundle.evidence:
                lines.append(
                    "\n  **Evidence chain** (files involved in this endpoint's flow):"
                )
                for eu in matched_bundle.evidence:
                    syms = (
                        f" — symbols: {', '.join(eu.symbols[:5])}" if eu.symbols else ""
                    )
                    lines.append(f"    - `{eu.file_path}` ({eu.role}){syms}")

            if matched_bundle.integration_edges:
                lines.append(
                    f"  Integrations touched: {', '.join(matched_bundle.integration_edges)}"
                )
        else:
            # Fallback: raw endpoint data matching this handler
            for ep in scan.published_api_endpoints:
                ep_handler = ep.get("handler", "")
                ep_method = ep.get("method", "").upper()
                ep_path = ep.get("path", "")
                if (ep_handler and ep_handler in page_symbols) or (
                    ref_method == ep_method and ref_path == ep_path
                ):
                    lines.append(
                        f"- {ep_method} {ep_path} → "
                        f"{ep_handler} (`{ep.get('file', '')}:{ep.get('line', 0)}`)"
                    )
        return "\n".join(lines) if lines else ""

    if hints.get("is_endpoint_family") and routes:
        return "\n".join([_SIGNALS, *(route.describe() for route in routes)])

    # ── endpoint / feature: family-level evidence ─────────────────────
    # Check endpoint bundles first (richer evidence)
    if scan.endpoint_bundles:
        bucket_tokens = {
            token
            for token in re.split(
                r"[^a-z0-9]+",
                f"{bucket.slug} {bucket.title}".lower().replace("_", "-"),
            )
            if token
        }
        for bundle in scan.endpoint_bundles:
            family = bundle.endpoint_family.lower().replace("_", "-")
            family_aliases = {family, family.replace("-", "_")}
            if family.endswith("s") and len(family) > 3:
                singular = family[:-1]
                family_aliases.update({singular, singular.replace("-", "_")})
            else:
                family_aliases.add(f"{family}s")
            # Match if handler is in our files or family matches slug
            if bundle.handler_file in page_files or (
                bucket_tokens & family_aliases
                and (near is None or near(bucket, bundle.handler_file))
            ):
                lines.append(f"\n**Endpoint Family: {bundle.endpoint_family}**")
                for mp in bundle.methods_paths:
                    lines.append(f"- {mp}")
                lines.append(f"  Handler: `{bundle.handler_file}`")
                if bundle.handler_symbols:
                    lines.append(f"  Symbols: {', '.join(bundle.handler_symbols[:10])}")
                if bundle.evidence:
                    lines.append("  Evidence chain:")
                    for eu in bundle.evidence[:8]:
                        lines.append(f"    - `{eu.file_path}` ({eu.role})")
                if bundle.integration_edges:
                    lines.append(
                        f"  Integrations: {', '.join(bundle.integration_edges)}"
                    )

    # Fallback: raw endpoint data from scan
    if not lines:
        relevant_eps = [
            ep
            for ep in scan.published_api_endpoints
            if ep.get("file", "") in page_files
        ]
        for ep in relevant_eps:
            lines.append(
                f"- {ep['method']} {ep['path']} → "
                f"{ep.get('handler', '?')} (`{ep.get('file', '')}:{ep.get('line', 0)}`)"
            )

    return "\n".join(lines) if lines else ""


# ── Integration context ──────────────────────────────────────────────


def integration_context(scan: RepoScan, bucket: DocBucket) -> str:
    """Build integration identity context for this bucket.

    For integration buckets: full identity detail (the bucket IS about this integration).
    For feature/endpoint buckets: which integrations their files touch.
    """
    if not scan.integration_identities:
        return ""

    page_files = set(bucket.owned_files)
    lines: list[str] = []

    hints = bucket.generation_hints or {}
    for identity in scan.integration_identities:
        if hints.get("include_integration_detail"):
            # Match if slug contains the identity name
            if (
                identity.name.lower() in bucket.slug.lower()
                or identity.display_name.lower() in bucket.title.lower()
                or any(f in page_files for f in identity.files)
            ):
                lines.append(f"\n**Integration: {identity.display_name}**")
                lines.append(f"Description: {identity.description}")
                lines.append(f"Files involved: {', '.join(identity.files[:10])}")
                lines.append(
                    f"Substantial: {'yes' if identity.is_substantial else 'no'}"
                )
                if identity.evidence:
                    lines.append("Evidence:")
                    for ev in identity.evidence[:8]:
                        if isinstance(ev, dict):
                            ev_type = ev.get("signal_type", "unknown")
                            ev_file = ev.get("file_path", "?")
                            ev_hint = ev.get("name_hint", "")
                            lines.append(f"  - [{ev_type}] {ev_hint} in `{ev_file}`")
                        else:
                            # Evidence stored as plain string
                            lines.append(f"  - {ev}")
        else:
            # For non-integration buckets, just list which integrations overlap
            overlap = set(identity.files) & page_files
            if overlap:
                lines.append(
                    f"- **{identity.display_name}**: touches "
                    f"{', '.join(f'`{f}`' for f in sorted(overlap)[:5])}"
                )

    return "\n".join(lines) if lines else ""


# ── Giant-file cluster context ───────────────────────────────────────


def cluster_context(scan: RepoScan, bucket: DocBucket) -> str:
    """If any of the bucket's files are giant-file-clustered, show the cluster breakdown."""
    if not scan.giant_file_clusters:
        return ""

    lines: list[str] = []
    for fpath in bucket.owned_files:
        analysis = scan.giant_file_clusters.get(fpath)
        if not analysis:
            continue
        lines.append(
            f"\n**Giant file: `{fpath}`** ({analysis.line_count} lines, "
            f"{analysis.total_symbols} symbols, {len(analysis.clusters)} clusters)"
        )
        for cluster in analysis.clusters:
            sym_list = ", ".join(cluster.symbols[:8])
            more = (
                f" +{len(cluster.symbols) - 8} more" if len(cluster.symbols) > 8 else ""
            )
            lines.append(f"  - **{cluster.cluster_name}**: {cluster.description}")
            lines.append(f"    Symbols: {sym_list}{more}")

    return "\n".join(lines) if lines else ""


def flow_context(scan: RepoScan, bucket: DocBucket) -> str:
    flow_id = (bucket.generation_hints or {}).get("flow_id")
    if not flow_id:
        return ""
    flow_candidates = getattr(scan, "flow_candidates", []) or []
    candidate = next(
        (c for c in flow_candidates if getattr(c, "flow_id", "") == flow_id),
        None,
    )
    if not candidate:
        return ""

    lines: list[str] = ["## Call Flow"]
    if candidate.entry_points:
        entry_lines = [
            f"- {ep.kind}: {ep.label} ({ep.handler_file}:{ep.handler_symbol})"
            if ep.handler_symbol
            else f"- {ep.kind}: {ep.label} ({ep.handler_file})"
            for ep in candidate.entry_points[:6]
        ]
        lines.append("### Entrypoints")
        lines.extend(entry_lines)

    if candidate.call_chain_edges:
        lines.append("### Call Chain")
        for depth, edge in candidate.call_chain_edges[:40]:
            target = (
                f"{edge.callee_file}:{edge.callee_symbol}"
                if edge.callee_file
                else edge.callee_symbol
            )
            lines.append(
                f"- d{depth}: {edge.caller_file}:{edge.caller_symbol} -> {target} ({edge.call_kind})"
            )

    if candidate.side_effects:
        lines.append("### Side Effects")
        for effect in candidate.side_effects[:12]:
            lines.append(f"- {effect}")

    if candidate.external_touchpoints:
        lines.append("### External Touchpoints")
        for ext in candidate.external_touchpoints[:10]:
            lines.append(f"- {ext}")

    return "\n".join(lines)


# ── Artifact context ─────────────────────────────────────────────────


def artifact_context(repo_root: Path, budget: int, bucket: DocBucket) -> str:
    """Include content from artifact_refs (config, deploy, test files)."""
    if not bucket.artifact_refs:
        return ""

    lines: list[str] = []
    used = 0

    for ar in bucket.artifact_refs:
        ar_path = repo_root / ar
        if not ar_path.exists():
            continue
        try:
            content = ar_path.read_text(encoding="utf-8", errors="replace")
            if used + len(content) > budget:
                # Truncate
                content = content[: budget - used] + "\n... [truncated]"
            lines.append(f"\n### Artifact: `{ar}`\n```\n{content}\n```")
            used += len(content)
            if used >= budget:
                break
        except Exception:
            continue

    return "\n".join(lines) if lines else ""


# ── Graph-lite context (static edges) ────────────────────────────────


def graph_context(scan: RepoScan, bucket: DocBucket) -> str:
    """Build a static edge summary for diagram seeding.

    Edges come from:
    - Import relationships between bucket files and other files
    - Endpoint → handler → service chains
    - Integration edges from bundles
    """
    edges: list[str] = []
    page_files = set(bucket.owned_files)

    # Import edges
    for src_file in bucket.owned_files:
        parsed = scan.parsed_files.get(src_file)
        if not parsed or not parsed.imports:
            continue
        for imp in parsed.imports[:20]:
            # Simplify: just show the import as an edge
            edges.append(f"`{src_file}` → imports → `{imp}`")

    # Endpoint routing edges
    if scan.endpoint_bundles:
        for bundle in scan.endpoint_bundles:
            if bundle.handler_file in page_files:
                for eu in bundle.evidence:
                    if eu.file_path != bundle.handler_file:
                        edges.append(
                            f"`{bundle.handler_file}` → {eu.role} → `{eu.file_path}`"
                        )

    if not edges:
        return ""

    # Deduplicate and cap
    seen: set[str] = set()
    unique: list[str] = []
    for e in edges:
        if e not in seen:
            seen.add(e)
            unique.append(e)
    unique = unique[:30]  # cap

    return (
        "**Static dependency edges** (use these to seed your Mermaid diagrams):\n"
        + "\n".join(f"- {e}" for e in unique)
    )


# ── Cross-reference context ──────────────────────────────────────────


def cross_ref_context(
    file_to_buckets: dict[str, list[str]],
    slug_to_bucket: dict[str, DocBucket],
    bucket: DocBucket,
) -> str:
    """Find other buckets that share files with this one."""
    refs: dict[str, set[str]] = defaultdict(set)  # other_slug → shared files

    for f in bucket.owned_files:
        for slug in file_to_buckets.get(f, []):
            if slug != bucket.slug:
                refs[slug].add(f)

    if not refs:
        return ""

    lines = ["**Cross-references** (other doc pages sharing files with this one):"]
    for slug, shared in sorted(refs.items(), key=lambda x: -len(x[1])):
        other = slug_to_bucket.get(slug)
        if other:
            shared_list = ", ".join(f"`{f}`" for f in sorted(shared)[:4])
            lines.append(f"- [{other.title}](/{slug}) via {shared_list}")

    return "\n".join(lines)


# ── Database/Schema context ──────────────────────────────────────────


def database_context(scan: RepoScan, repo_root: Path, bucket: DocBucket) -> str:
    """Build database schema context for database-tagged buckets.

    Extracts model definitions, table structures, relationships, and
    migration info from the DatabaseScan attached to the artifact_scan.
    Only activates for buckets that look like database/model documentation.
    """
    # Only enrich buckets with database context hint
    hints = bucket.generation_hints or {}
    if not hints.get("include_database_context"):
        return ""

    # Get the database scan from artifact_scan
    artifact_scan = getattr(scan, "artifact_scan", None)
    if artifact_scan is None:
        return ""
    db_scan = getattr(artifact_scan, "database_scan", None)
    if db_scan is None or not (
        db_scan.model_files
        or db_scan.schema_files
        or getattr(db_scan, "knex_artifacts", [])
    ):
        return ""

    lines: list[str] = ["**Database Schema Information**\n"]
    hints = bucket.generation_hints or {}
    group_key = hints.get("database_group_key", "")

    # ORM framework
    if db_scan.orm_framework:
        lines.append(f"ORM Framework: **{db_scan.orm_framework}**")
        lines.append(f"Total Models Detected: **{db_scan.total_models}**\n")

    # Group overview for overview pages
    if hints.get("is_database_overview"):
        if getattr(db_scan, "groups", None):
            lines.append("### Database Groups\n")
            for group in db_scan.groups:
                group_slug = f"database-{group.key}"
                lines.append(
                    f"- [{group.label} Data Model](/{group_slug}): "
                    f"{len(group.file_paths)} file(s), "
                    f"{len(group.model_names)} model(s)"
                )
                if group.external_refs:
                    lines.append(
                        f"  External refs: {', '.join(f'`{ref}`' for ref in group.external_refs[:8])}"
                    )
        if db_scan.migration_files:
            lines.append("\n### Migration Files\n")
            for mig in db_scan.migration_files[:15]:
                lines.append(f"- `{mig}`")
        if getattr(db_scan, "knex_artifacts", None):
            lines.append("\n### Knex Artifacts\n")
            for artifact in db_scan.knex_artifacts[:15]:
                descriptor = artifact.table_name or artifact.file_path
                lines.append(
                    f"- `{artifact.file_path}` ({artifact.artifact_type}: {descriptor})"
                )
        if getattr(db_scan, "graphql_interfaces", None):
            lines.append("\n### GraphQL Interfaces Touching The Data Layer\n")
            for interface in db_scan.graphql_interfaces[:15]:
                lines.append(f"- `{interface.name}` (`{interface.file_path}`)")
        return "\n".join(lines)

    group_files = set(bucket.owned_files)
    if hints.get("is_database_group") and group_key:
        for group in getattr(db_scan, "groups", []) or []:
            if group.key == group_key:
                group_files = set(group.file_paths)
                if group.external_refs:
                    lines.append("### Cross-Group References\n")
                    lines.extend(
                        f"- Related group: `{ref}`" for ref in group.external_refs[:12]
                    )
                break

    # Model files with extracted model names
    lines.append("### Model Definitions\n")
    for mf in db_scan.model_files:
        if mf.is_migration:
            continue
        if hints.get("is_database_group") and mf.file_path not in group_files:
            continue
        model_list = (
            ", ".join(mf.model_names[:20])
            if mf.model_names
            else "(no models extracted)"
        )
        lines.append(f"- `{mf.file_path}` ({mf.orm_framework}): {model_list}")

        # Syntax-backed models carry bounded declaration text from the scan.
        src_path = repo_root / mf.file_path
        declarations = getattr(mf, "model_snippets", ())
        if declarations:
            lang = language_for_extension(src_path.suffix)
            model_snippets = "\n\n".join(declarations)[:15_000]
            lines.append(f"\n```{lang}\n{model_snippets}\n```\n")
            continue
        if src_path.suffix.lower() == ".vue":
            continue

        # Legacy model records can still use the existing source fallback.
        if src_path.exists():
            try:
                content = src_path.read_text(encoding="utf-8", errors="replace")
                line_count = len(content.splitlines())
                # Include full source for small files, summary for large
                if line_count <= 300:
                    lines.append(f"\n```python\n# {mf.file_path}\n{content}\n```\n")
                else:
                    # Extract class/model definitions only (first 50 lines of each class)
                    model_snippets = _extract_model_snippets(content, mf.model_names)
                    if model_snippets:
                        lines.append(
                            f"\n```python\n# {mf.file_path} (key models)\n{model_snippets}\n```\n"
                        )
            except Exception:
                pass

    # Knex artifacts relevant to the current page
    page_knex = [
        artifact
        for artifact in getattr(db_scan, "knex_artifacts", []) or []
        if artifact.file_path in set(bucket.owned_files)
    ]
    if page_knex:
        lines.append("\n### Knex Schema & Query Evidence\n")
        for artifact in page_knex[:20]:
            table_display = artifact.table_name or "(unknown table)"
            lines.append(
                f"- `{artifact.file_path}` [{artifact.artifact_type}] table={table_display}"
            )
            if artifact.columns:
                lines.append(f"  Columns: {', '.join(artifact.columns[:12])}")
            if artifact.foreign_keys:
                lines.append(f"  Foreign keys: {', '.join(artifact.foreign_keys[:8])}")
            if artifact.query_patterns:
                lines.append(
                    f"  Query patterns: {', '.join(artifact.query_patterns[:4])}"
                )

    # Migration files
    if db_scan.migration_files:
        lines.append("\n### Migrations\n")
        for mig in db_scan.migration_files[:15]:
            lines.append(f"- `{mig}`")

    # Schema definition files (Prisma, GraphQL, etc.)
    if db_scan.schema_files:
        lines.append("\n### Schema Definition Files\n")
        for sf in db_scan.schema_files:
            lines.append(f"- `{sf}`")
            src_path = repo_root / sf
            if src_path.exists():
                try:
                    content = src_path.read_text(encoding="utf-8", errors="replace")
                    if len(content) < 10_000:
                        lines.append(f"\n```\n{content}\n```\n")
                except Exception:
                    pass

    return "\n".join(lines)


def runtime_context(scan: RepoScan, bucket: DocBucket) -> str:
    hints = bucket.generation_hints or {}
    if not hints.get("include_runtime_context"):
        return ""

    runtime_scan = getattr(scan, "runtime_scan", None)
    if runtime_scan is None:
        return ""

    lines: list[str] = ["**Runtime Surface Information**\n"]
    owned_files = set(bucket.owned_files)
    group_kind = hints.get("runtime_group_kind", "")

    tasks = list(getattr(runtime_scan, "tasks", []) or [])
    schedulers = list(getattr(runtime_scan, "schedulers", []) or [])
    consumers = list(getattr(runtime_scan, "realtime_consumers", []) or [])

    if hints.get("is_runtime_overview"):
        lines.append(
            f"Tasks: **{len(tasks)}**, Schedulers: **{len(schedulers)}**, Realtime consumers: **{len(consumers)}**"
        )
    else:
        if group_kind == "celery":
            tasks = [
                task
                for task in tasks
                if task.file_path in owned_files and task.runtime_kind == "celery"
            ]
            schedulers = [
                item
                for item in schedulers
                if item.file_path in owned_files
                or item.scheduler_type in {"beat", "crontab"}
            ]
            consumers = []
        elif group_kind == "django":
            tasks = [
                task
                for task in tasks
                if task.file_path in owned_files
                and task.runtime_kind in {"django_command", "django_signal"}
            ]
            schedulers = []
            consumers = []
        elif group_kind == "laravel":
            tasks = [
                task
                for task in tasks
                if task.file_path in owned_files
                and task.runtime_kind.startswith("laravel_")
            ]
            schedulers = [
                item
                for item in schedulers
                if item.file_path in owned_files
                and item.scheduler_type == "laravel_schedule"
            ]
            consumers = []
        elif group_kind == "workers":
            tasks = [
                task
                for task in tasks
                if task.file_path in owned_files
                and task.runtime_kind
                not in {"celery", "django_command", "django_signal"}
                and not task.runtime_kind.startswith("laravel_")
            ]
            schedulers = [item for item in schedulers if item.file_path in owned_files]
            consumers = [item for item in consumers if item.file_path in owned_files]
        elif group_kind == "schedulers":
            schedulers = [item for item in schedulers if item.file_path in owned_files]
            tasks = [
                task
                for task in tasks
                if task.file_path in owned_files and task.schedule_sources
            ]
            consumers = []
        elif group_kind == "realtime":
            consumers = [item for item in consumers if item.file_path in owned_files]
            tasks = []
            schedulers = []

    if tasks:
        lines.append("\n### Tasks\n")
        for task in tasks[:40]:
            detail = [f"`{task.name}` (`{task.file_path}`)"]
            if task.queue:
                detail.append(f"queue={task.queue}")
            if task.retry_policy:
                detail.append(f"retry={task.retry_policy}")
            runtime_kind = getattr(task, "runtime_kind", "")
            if runtime_kind and runtime_kind != "celery":
                detail.append(f"kind={runtime_kind}")
            if getattr(task, "decorator", ""):
                detail.append(f"source={task.decorator}")
            if getattr(task, "schedule_sources", []):
                detail.append(f"schedule={'; '.join(task.schedule_sources[:2])}")
            if getattr(task, "triggers", []):
                detail.append(f"triggers={', '.join(task.triggers[:3])}")
            if getattr(task, "producer_files", []):
                detail.append(f"producers={', '.join(task.producer_files[:3])}")
            if getattr(task, "linked_endpoints", []):
                detail.append(f"endpoints={', '.join(task.linked_endpoints[:3])}")
            lines.append("- " + " | ".join(detail))

    if schedulers:
        lines.append("\n### Schedulers\n")
        for scheduler in schedulers[:30]:
            detail = [
                f"`{scheduler.name}` (`{scheduler.file_path}`)",
                scheduler.scheduler_type,
            ]
            if scheduler.cron:
                detail.append(f"cron={scheduler.cron}")
            if getattr(scheduler, "invoked_targets", []):
                detail.append(f"targets={', '.join(scheduler.invoked_targets[:4])}")
            if getattr(scheduler, "linked_endpoints", []):
                detail.append(f"endpoints={', '.join(scheduler.linked_endpoints[:3])}")
            lines.append("- " + " | ".join(detail))

    if consumers:
        lines.append("\n### Realtime Consumers\n")
        for consumer in consumers[:30]:
            detail = [
                f"`{consumer.name}` (`{consumer.file_path}`)",
                consumer.consumer_type,
            ]
            if consumer.routes:
                detail.append(f"routes={', '.join(consumer.routes[:3])}")
            if consumer.groups:
                detail.append(f"groups={', '.join(consumer.groups[:4])}")
            if consumer.auth_hints:
                detail.append(f"auth={', '.join(consumer.auth_hints[:3])}")
            lines.append("- " + " | ".join(detail))

    return "\n".join(lines) if len(lines) > 1 else ""


def plan_summary_context(
    scan: RepoScan,
    plan: DocPlan,
    slug_to_bucket: dict[str, DocBucket],
    bucket: DocBucket,
) -> str:
    """Build repo-wide planning context for the landing page."""
    hints = bucket.generation_hints or {}
    if not hints.get("is_introduction_page"):
        return ""

    lines: list[str] = [
        "This is the landing page. Use this summary to explain the system from end to end.",
    ]

    if scan.languages:
        languages = ", ".join(
            f"{name} ({count})" for name, count in sorted(scan.languages.items())
        )
        lines.append(f"Languages detected: {languages}")
    if scan.frameworks_detected:
        lines.append(
            "Frameworks detected: " + ", ".join(sorted(scan.frameworks_detected))
        )
    entry_points = product_paths(scan, scan.entry_points)
    if entry_points:
        lines.append(
            "Primary entry points: "
            + ", ".join(f"`{path}`" for path in entry_points[:8])
        )
    config_files = product_paths(scan, scan.config_files)
    if config_files:
        lines.append(
            "Key config files: " + ", ".join(f"`{path}`" for path in config_files[:8])
        )

    if plan.nav_structure:
        lines.append("\n## Planned Documentation Map")
        from ..planner.nav_shaping import _iter_nav_slugs

        for section, slug in _iter_nav_slugs(plan.nav_structure):
            section_lines: list[str] = []
            page = slug_to_bucket.get(slug)
            if not page:
                continue
            section_lines.append(f"- {page.title} (`/{page.slug}`): {page.description}")
            if section_lines:
                lines.append(f"\n### {section}")
                lines.extend(section_lines)

    integration_pages = [
        page
        for page in plan.buckets
        if page.bucket_type == "integration" or "integration" in page.slug
    ]
    if integration_pages:
        lines.append("\n## Major Integrations")
        for page in integration_pages[:8]:
            lines.append(f"- {page.title} (`/{page.slug}`): {page.description}")

    workflow_pages = [
        page
        for page in plan.buckets
        if page.bucket_type == "feature"
        or any(
            token in page.slug
            for token in (
                "workflow",
                "flow",
                "process",
                "management",
                "tracking",
            )
        )
    ]
    if workflow_pages:
        lines.append("\n## Major Workflows Or Domains")
        for page in workflow_pages[:10]:
            lines.append(f"- {page.title} (`/{page.slug}`): {page.description}")

    published_endpoints = [
        ep for ep in scan.api_endpoints if ep.get("publication_ready", True)
    ]
    if published_endpoints:
        lines.append("\n## Runtime API Surfaces")
        for ep in published_endpoints[:12]:
            lines.append(
                f"- {ep.get('method', '').upper()} {ep.get('path', '')} "
                f"→ `{ep.get('handler_file') or ep.get('file') or '?'}`"
            )

    return "\n".join(lines)


def _extract_model_snippets(content: str, model_names: list[str]) -> str:
    """Extract model class definitions from source for database context."""
    if not model_names:
        return ""

    src_lines = content.splitlines()
    snippets: list[str] = []
    total_chars = 0
    max_chars = 15_000

    for model_name in model_names:
        if total_chars >= max_chars:
            break
        # Find class definition
        for i, line in enumerate(src_lines):
            if f"class {model_name}" in line:
                # Grab up to 40 lines of the class body
                end = min(i + 40, len(src_lines))
                block = "\n".join(src_lines[i:end])
                snippets.append(block)
                total_chars += len(block)
                break

    return "\n\n".join(snippets)
