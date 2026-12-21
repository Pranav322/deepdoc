"""Build import, symbol and call-graph evidence for the relationship corpus."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..call_graph import (
    REL_KIND_COMPONENT_EMITS,
    REL_KIND_COMPONENT_PROP,
    REL_KIND_COMPONENT_USES,
    REL_KIND_DEFINES,
    REL_KIND_IMPORTS,
    REL_KIND_REFERENCES,
    REL_KIND_ROUTE_DECLARES,
    REL_KIND_ROUTE_HANDLER,
    REL_KIND_ROUTE_MIDDLEWARE,
)
from ..source_metadata import (
    classify_source_kind,
    select_primary_framework,
)
from ..v2_models import DocPlan, RepoScan
from .chunk_context import (
    EMPTY_LINK_INFO,
    _bucket_map,
    _bucket_tier_map,
    _endpoint_index,
    _framework_context_lines,
    _hash_text,
    _related_publication_tier,
    _trust_score,
)
from .linking import build_plan_link_maps
from .types import ChunkRecord


def build_relationship_chunks(
    scan: RepoScan,
    plan: DocPlan,
    cfg: dict[str, Any],
    files: list[str] | None = None,
) -> list[ChunkRecord]:
    """Build lightweight chunks that map file relationships and symbol indexes.

    Two chunk types per file:
    1. **Import graph** — what the file imports and from where.
    2. **Symbol index** — every class, function, method defined in the file.

    These chunks are small (~200-500 chars) and cheap to embed, but they
    dramatically improve the chatbot's ability to follow imports and find
    related files.
    """
    related = _bucket_map(plan)
    plan_links = build_plan_link_maps(plan)
    endpoint_index = _endpoint_index(scan)
    bucket_tiers = _bucket_tier_map(plan)
    chunks: list[ChunkRecord] = []
    target_files = files or sorted(scan.parsed_files.keys())

    for rel_path in target_files:
        parsed = scan.parsed_files.get(rel_path)
        if not parsed:
            continue
        source_kind = scan.source_kind_by_file.get(
            rel_path, classify_source_kind(rel_path)
        )
        framework = select_primary_framework(scan.file_frameworks.get(rel_path, []))
        publication_tier = _related_publication_tier(
            related.get(rel_path, []), bucket_tiers, rel_path
        )
        related_slugs = related.get(rel_path, [])
        link_info = plan_links.file_links.get(rel_path, EMPTY_LINK_INFO)
        framework_lines = _framework_context_lines(
            scan,
            rel_path,
            parsed,
            framework=framework,
            endpoint_index=endpoint_index,
        )

        # 1. Import graph chunk
        if parsed.imports:
            import_lines = []
            for imp in parsed.imports[:30]:  # cap at 30 to stay within embedding limits
                import_lines.append(f"  - {imp}")
            text = (
                f"File: {rel_path}\n"
                f"Language: {parsed.language}\n"
                f"Type: import_graph\n\n"
                f"{Path(rel_path).name} imports:\n" + "\n".join(import_lines)
            )
            chunk_hash = _hash_text(text)
            chunks.append(
                ChunkRecord(
                    chunk_id=f"{rel_path}:imports:{chunk_hash[:8]}",
                    kind="relationship",
                    source_key=rel_path,
                    text=text,
                    chunk_hash=chunk_hash,
                    file_path=rel_path,
                    language=parsed.language,
                    framework=framework,
                    source_kind=source_kind,
                    publication_tier=publication_tier,
                    trust_score=_trust_score(source_kind, publication_tier),
                    imports_summary=list(parsed.imports[:30]),
                    related_bucket_slugs=list(related_slugs),
                    linked_file_paths=list(link_info.linked_file_paths),
                    related_doc_paths=list(link_info.related_doc_paths),
                    related_doc_urls=list(link_info.related_doc_urls),
                    related_doc_titles=list(link_info.related_doc_titles),
                    title=f"{Path(rel_path).name} :: imports",
                )
            )

        # 2. Symbol index chunk
        if parsed.symbols:
            symbol_lines = []
            for sym in parsed.symbols:
                sig = f" — {sym.signature.strip()}" if sym.signature else ""
                lines_info = ""
                normalized = sym.normalized_range()
                if normalized:
                    start_line, end_line = normalized
                    lines_info = f" (lines {start_line}-{end_line})"
                symbol_lines.append(f"  - {sym.kind}: {sym.name}{sig}{lines_info}")
            text = (
                f"File: {rel_path}\n"
                f"Language: {parsed.language}\n"
                f"Type: symbol_index\n\n"
                f"{Path(rel_path).name} defines {len(parsed.symbols)} symbols:\n"
                + "\n".join(symbol_lines)
            )
            chunk_hash = _hash_text(text)
            chunks.append(
                ChunkRecord(
                    chunk_id=f"{rel_path}:symbols:{chunk_hash[:8]}",
                    kind="relationship",
                    source_key=rel_path,
                    text=text,
                    chunk_hash=chunk_hash,
                    file_path=rel_path,
                    language=parsed.language,
                    framework=framework,
                    source_kind=source_kind,
                    publication_tier=publication_tier,
                    trust_score=_trust_score(source_kind, publication_tier),
                    symbol_names=[sym.name for sym in parsed.symbols],
                    related_bucket_slugs=list(related_slugs),
                    linked_file_paths=list(link_info.linked_file_paths),
                    related_doc_paths=list(link_info.related_doc_paths),
                    related_doc_urls=list(link_info.related_doc_urls),
                    related_doc_titles=list(link_info.related_doc_titles),
                    title=f"{Path(rel_path).name} :: symbol index",
                )
            )

        if framework_lines:
            text = (
                f"File: {rel_path}\n"
                f"Language: {parsed.language}\n"
                f"Framework: {framework or 'unknown'}\n"
                "Type: framework_context\n\n"
                + "\n".join(f"- {line}" for line in framework_lines)
            )
            chunk_hash = _hash_text(text)
            chunks.append(
                ChunkRecord(
                    chunk_id=f"{rel_path}:framework:{chunk_hash[:8]}",
                    kind="relationship",
                    source_key=rel_path,
                    text=text,
                    chunk_hash=chunk_hash,
                    file_path=rel_path,
                    language=parsed.language,
                    framework=framework,
                    source_kind=source_kind,
                    publication_tier=publication_tier,
                    trust_score=_trust_score(source_kind, publication_tier),
                    symbol_names=[framework]
                    + [line.split(":", 1)[0] for line in framework_lines[:4]],
                    related_bucket_slugs=list(related_slugs),
                    linked_file_paths=list(link_info.linked_file_paths),
                    related_doc_paths=list(link_info.related_doc_paths),
                    related_doc_urls=list(link_info.related_doc_urls),
                    related_doc_titles=list(link_info.related_doc_titles),
                    title=f"{Path(rel_path).name} :: framework context",
                    metadata={"chunk_subtype": "framework_context"},
                )
            )

    return chunks


def build_call_graph_chunks(
    call_graph: Any,
    parsed_files: dict[str, Any],
    plan: DocPlan | None = None,
    *,
    has_openapi: bool = False,
    max_chains: int = 200,
) -> list[ChunkRecord]:
    """Build retrieval chunks from the call graph.

    One chunk per function that has outgoing local calls. The chunk text
    describes the execution chain so the chatbot can answer questions like
    "what does X call?" and "what triggers Y?".

    These are stored as 'relationship' kind chunks.
    """
    if call_graph is None:
        return []

    chunks = []
    plan_links = build_plan_link_maps(plan, has_openapi=has_openapi) if plan else None

    # Collect all unique caller → callees relationships
    try:
        all_edges = list(call_graph._callees.values())
        if isinstance(all_edges[0] if all_edges else [], list):
            all_edges = [e for edges in all_edges for e in edges]
    except (AttributeError, IndexError, TypeError):
        return []

    # Filter to local calls (not external imports)
    local_edges = [e for e in all_edges if getattr(e, "call_kind", "") != "external"]

    # Group by caller
    by_caller: dict[str, list[Any]] = {}
    for edge in local_edges:
        caller_file = getattr(edge, "caller_file", "")
        caller_symbol = getattr(edge, "caller_symbol", "")
        key = f"{caller_file}::{caller_symbol}"
        if key not in by_caller:
            by_caller[key] = []
        by_caller[key].append(edge)

    processed = 0
    for _caller_key, edges in by_caller.items():
        if processed >= max_chains:
            break
        if not edges:
            continue

        caller_file = edges[0].caller_file
        caller_symbol = edges[0].caller_symbol

        # Build readable call chain text
        local_callees = [
            e
            for e in edges
            if getattr(e, "call_kind", None) == "local"
            and getattr(e, "callee_file", None)
        ]
        celery_dispatches = [
            e for e in edges if getattr(e, "call_kind", None) == "celery_dispatch"
        ]
        signal_dispatches = [
            e for e in edges if getattr(e, "call_kind", None) == "signal_dispatch"
        ]
        event_dispatches = [
            e for e in edges if getattr(e, "call_kind", None) == "event_dispatch"
        ]

        if not (
            local_callees or celery_dispatches or signal_dispatches or event_dispatches
        ):
            continue

        parts = [f"# Call graph for `{caller_symbol}` in `{caller_file}`\n"]

        if local_callees:
            parts.append("## Local calls:")
            for e in local_callees[:12]:
                callee_sym = getattr(e, "callee_symbol", "unknown")
                callee_file = getattr(e, "callee_file", "")
                parts.append(f"- `{callee_sym}` (in `{callee_file}`)")

        if celery_dispatches:
            parts.append("\n## Celery task dispatches (async side-effects):")
            for e in celery_dispatches[:6]:
                callee_sym = getattr(e, "callee_symbol", "unknown")
                callee_file = getattr(e, "callee_file", None)
                msg = f"- dispatches task `{callee_sym}`"
                if callee_file:
                    msg += f" from `{callee_file}`"
                parts.append(msg)

        if signal_dispatches:
            parts.append("\n## Django signal dispatches:")
            for e in signal_dispatches[:6]:
                callee_sym = getattr(e, "callee_symbol", "unknown")
                parts.append(f"- sends signal `{callee_sym}`")

        if event_dispatches:
            parts.append("\n## Event emissions:")
            for e in event_dispatches[:6]:
                callee_sym = getattr(e, "callee_symbol", "unknown")
                parts.append(f"- emits `{callee_sym}`")

        text = "\n".join(parts)
        chunk_hash = _hash_text(text)
        link_info = (
            plan_links.file_links.get(caller_file, EMPTY_LINK_INFO)
            if plan_links
            else EMPTY_LINK_INFO
        )

        chunks.append(
            ChunkRecord(
                chunk_id=f"callgraph_{chunk_hash}",
                kind="relationship",
                source_key=caller_file,
                text=text,
                chunk_hash=chunk_hash,
                title=f"Call graph: {caller_symbol}",
                file_path=caller_file,
                linked_file_paths=list(link_info.linked_file_paths),
                related_doc_paths=list(link_info.related_doc_paths),
                related_doc_urls=list(link_info.related_doc_urls),
                related_doc_titles=list(link_info.related_doc_titles),
                symbol_names=[caller_symbol]
                + [getattr(e, "callee_symbol", "") for e in local_callees[:5]],
                metadata={
                    "chunk_subtype": "call_graph",
                    "caller_symbol": caller_symbol,
                },
            )
        )
        processed += 1

    return chunks


def build_graph_relation_chunks(
    call_graph: Any,
    plan: DocPlan | None = None,
    *,
    has_openapi: bool = False,
    files: list[str] | None = None,
    max_chunks: int = 250,
) -> list[ChunkRecord]:
    """Build file-level graph neighbor summaries from generic graph relations."""
    if call_graph is None:
        return []

    plan_links = build_plan_link_maps(plan, has_openapi=has_openapi) if plan else None
    target_files = set(files or [])
    file_nodes = sorted(
        node_id
        for node_id in getattr(call_graph, "_relations_out", {})
        if node_id.startswith("file:")
        and (not target_files or node_id[5:] in target_files)
    )

    chunks: list[ChunkRecord] = []
    for file_node in file_nodes[:max_chunks]:
        rel_path = file_node[5:]
        outgoing = call_graph.get_outgoing_relations(file_node)
        defined_symbols = [
            relation.dst for relation in outgoing if relation.kind == REL_KIND_DEFINES
        ]
        imports = [
            _graph_node_label(relation.dst)
            for relation in outgoing
            if relation.kind == REL_KIND_IMPORTS
        ]
        route_nodes = [
            relation.dst
            for relation in outgoing
            if relation.kind == REL_KIND_ROUTE_DECLARES
        ]

        handled_routes: list[str] = []
        references: list[str] = []
        component_lines: list[str] = []
        symbol_names: list[str] = []

        for symbol_node in defined_symbols:
            symbol_label = _graph_node_label(symbol_node)
            if symbol_label and symbol_label not in symbol_names:
                symbol_names.append(symbol_label)

            incoming_routes = call_graph.get_incoming_relations(
                symbol_node, kinds={REL_KIND_ROUTE_HANDLER}
            )
            for relation in incoming_routes:
                route_label = _graph_node_label(relation.src)
                if route_label and route_label not in handled_routes:
                    handled_routes.append(route_label)

            for relation in call_graph.get_outgoing_relations(
                symbol_node, kinds={REL_KIND_REFERENCES}
            ):
                ref_label = _graph_node_label(relation.dst)
                if ref_label and ref_label not in references:
                    references.append(ref_label)

            for rel_kind, prefix in (
                (REL_KIND_COMPONENT_USES, "uses"),
                (REL_KIND_COMPONENT_PROP, "props"),
                (REL_KIND_COMPONENT_EMITS, "emits"),
            ):
                for relation in call_graph.get_outgoing_relations(
                    symbol_node, kinds={rel_kind}
                ):
                    node_label = _graph_node_label(relation.dst)
                    line = f"{prefix}: {node_label}"
                    if node_label and line not in component_lines:
                        component_lines.append(line)

        route_lines: list[str] = []
        for route_node in route_nodes:
            route_label = _graph_node_label(route_node)
            handler_labels = [
                _graph_node_label(relation.dst)
                for relation in call_graph.get_outgoing_relations(
                    route_node, kinds={REL_KIND_ROUTE_HANDLER}
                )
            ]
            middleware_labels = [
                _graph_node_label(relation.dst)
                for relation in call_graph.get_outgoing_relations(
                    route_node, kinds={REL_KIND_ROUTE_MIDDLEWARE}
                )
            ]
            line = route_label
            if handler_labels:
                line += " -> " + ", ".join(handler_labels[:2])
            if middleware_labels:
                line += " [middleware: " + ", ".join(middleware_labels[:4]) + "]"
            route_lines.append(line)

        if not (
            imports or route_lines or handled_routes or references or component_lines
        ):
            continue

        sections = [f"File graph neighbors for `{rel_path}`", ""]
        if imports:
            sections.append("## Imports")
            sections.extend(f"- `{item}`" for item in imports[:8])
        if route_lines:
            sections.append("## Declared routes")
            sections.extend(f"- `{item}`" for item in route_lines[:8])
        if handled_routes:
            sections.append("## Handled routes")
            sections.extend(f"- `{item}`" for item in handled_routes[:8])
        if references:
            sections.append("## References")
            sections.extend(f"- `{item}`" for item in references[:10])
        if component_lines:
            sections.append("## Component signals")
            sections.extend(f"- {item}" for item in component_lines[:10])

        text = "\n".join(sections).strip()
        chunk_hash = _hash_text(text)
        link_info = (
            plan_links.file_links.get(rel_path, EMPTY_LINK_INFO)
            if plan_links
            else EMPTY_LINK_INFO
        )
        chunks.append(
            ChunkRecord(
                chunk_id=f"graph_{rel_path}:{chunk_hash[:8]}",
                kind="relationship",
                source_key=rel_path,
                text=text,
                chunk_hash=chunk_hash,
                file_path=rel_path,
                linked_file_paths=list(link_info.linked_file_paths),
                related_doc_paths=list(link_info.related_doc_paths),
                related_doc_urls=list(link_info.related_doc_urls),
                related_doc_titles=list(link_info.related_doc_titles),
                symbol_names=symbol_names[:8],
                metadata={"chunk_subtype": "graph_neighbors"},
                title=f"{Path(rel_path).name} :: graph neighbors",
            )
        )

    return chunks


def _graph_node_label(node_id: str) -> str:
    if node_id.startswith("file:"):
        return node_id[5:]
    if node_id.startswith("symbol:"):
        return node_id.split("::", 1)[-1]
    if node_id.startswith("route:"):
        return node_id[6:]
    if node_id.startswith("middleware:"):
        return node_id[11:]
    if node_id.startswith("import:"):
        return node_id[7:]
    if node_id.startswith("external:vue:prop:"):
        return node_id[len("external:vue:prop:") :]
    if node_id.startswith("external:vue:emit:"):
        return node_id[len("external:vue:emit:") :]
    if node_id.startswith("external:vue:"):
        return node_id[len("external:vue:") :]
    if node_id.startswith("external:"):
        return node_id[9:]
    return node_id
