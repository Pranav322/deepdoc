"""Identify authored documentation and collect context before planning."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from ..docs_system import DocRole, classify_doc_role
from ..telemetry import RunTelemetry
from ..v2_models import RepoScan
from .common import _record_scan_timing

DOC_CONTEXT_FILENAMES = {
    "readme.md",
    "readme.mdx",
    "changelog.md",
    "history.md",
    "design.md",
    "architecture.md",
    "glossary.md",
    "notes.md",
    "experiments.md",
}


def _is_doc_context_candidate(rel_path: str, file_name: str) -> bool:
    lower_rel = rel_path.lower()
    lower_name = file_name.lower()
    if lower_name in DOC_CONTEXT_FILENAMES:
        return True
    if lower_rel.startswith("docs/") and lower_name.endswith((".md", ".mdx", ".txt")):
        return True
    if any(
        token in lower_name
        for token in (
            "readme",
            "changelog",
            "glossary",
            "design",
            "experiment",
            "notes",
            "history",
        )
    ):
        return lower_name.endswith((".md", ".mdx", ".txt"))
    return lower_name.endswith(".ipynb")


def _summarize_doc_context(
    rel_path: str, content: str
) -> tuple[str, dict[str, Any] | None]:
    lines = content.splitlines()
    headings = [
        line.strip().lstrip("# ").strip()
        for line in lines
        if line.strip().startswith("#")
    ]
    nonempty = [
        line.strip()
        for line in lines
        if line.strip() and not line.strip().startswith("#")
    ]
    summary_lines: list[str] = []
    if headings:
        summary_lines.append(f"Headings: {', '.join(headings[:8])}")
    if nonempty:
        summary_lines.append(f"Summary: {' '.join(nonempty[:3])[:300]}")
    summary = " | ".join(summary_lines)[:800]

    lower_rel = rel_path.lower()
    headings_blob = " ".join(headings).lower()
    kind = ""
    title = Path(rel_path).stem.replace("_", " ").replace("-", " ").title()
    if "glossary" in lower_rel:
        kind = "glossary"
    elif any(
        token in lower_rel for token in ("experiment", "ablation", "results")
    ) or any(token in headings_blob for token in ("experiment", "ablation", "results")):
        kind = "experiment_log"
    elif any(
        token in lower_rel for token in ("design", "architecture", "history")
    ) or any(
        token in headings_blob
        for token in ("design", "architecture history", "history")
    ):
        kind = "design_history"
    elif any(
        token in lower_rel for token in ("note", "notes", "devlog", "development")
    ) or any(token in headings_blob for token in ("development", "notes", "devlog")):
        kind = "development_notes"
    if kind:
        return summary, {
            "kind": kind,
            "title": title,
            "file_path": rel_path,
            "summary": summary,
            "headings": headings[:12],
        }
    return summary, None


def _summarize_notebook_context(
    rel_path: str, content: str
) -> tuple[str, dict[str, Any] | None]:
    try:
        notebook = json.loads(content)
    except Exception:
        return "", None
    markdown_cells: list[str] = []
    for cell in notebook.get("cells", []):
        if cell.get("cell_type") != "markdown":
            continue
        source = cell.get("source", [])
        if isinstance(source, list):
            markdown_cells.append("".join(source))
        elif isinstance(source, str):
            markdown_cells.append(source)
    if not markdown_cells:
        return "", None
    combined = "\n".join(markdown_cells[:8])
    summary, context = _summarize_doc_context(rel_path, combined)
    if context is None:
        lower_rel = rel_path.lower()
        if any(
            token in lower_rel
            for token in ("experiment", "ablation", "analysis", "notebook")
        ):
            context = {
                "kind": "experiment_log",
                "title": Path(rel_path)
                .stem.replace("_", " ")
                .replace("-", " ")
                .title(),
                "file_path": rel_path,
                "summary": summary,
                "headings": [],
            }
    return summary, context


def read_documentation(
    scan: RepoScan,
    fpath: Path,
    rel: str,
    output_dir: str,
    site_dir: str,
    telemetry: RunTelemetry | None,
) -> None:
    """Refine path-only roles before accepting any document as evidence."""
    if (
        not _is_doc_context_candidate(rel, fpath.name)
        and scan.doc_role_by_file.get(rel) != DocRole.DOCS_CONFIG
    ):
        return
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
            source_kind=scan.source_kind_by_file[rel],
            output_dir=output_dir,
            site_dir=site_dir,
        )
        if refined_role:
            scan.doc_role_by_file[rel] = refined_role
        final_role = scan.doc_role_by_file.get(rel, "")
        if final_role == DocRole.AI_DERIVED:
            scan.ai_derived_exports.append(rel)
        elif final_role == DocRole.BUILT_SITE:
            scan.built_outputs.append(rel)
        elif final_role in {DocRole.AUTHORED, DocRole.DOCS_CONFIG}:
            if fpath.name.lower().endswith(".ipynb"):
                summary, context = _summarize_notebook_context(rel, doc_content)
            else:
                summary, context = _summarize_doc_context(rel, doc_content)
            if summary:
                scan.doc_contexts[rel] = summary
            if context:
                scan.research_contexts.append(context)
    except Exception:
        pass
    finally:
        _record_scan_timing(
            scan.scan_timings,
            telemetry,
            "documentation",
            step_start,
        )


def refine_document_roles(scan: RepoScan, output_dir: str, site_dir: str) -> None:
    # Post-scan refinement covers document-like files captured through the
    # general inventory path. Never admit excluded roles as factual evidence.
    for rel, content in scan.file_contents.items():
        doc_role = classify_doc_role(
            rel,
            content=content,
            source_kind=scan.source_kind_by_file.get(rel, "product"),
            output_dir=output_dir,
            site_dir=site_dir,
        )
        if doc_role:
            scan.doc_role_by_file[rel] = doc_role
            if doc_role == DocRole.AI_DERIVED and rel not in scan.ai_derived_exports:
                scan.ai_derived_exports.append(rel)
            elif doc_role == DocRole.BUILT_SITE and rel not in scan.built_outputs:
                scan.built_outputs.append(rel)
