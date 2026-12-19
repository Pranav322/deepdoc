"""Optional repository model and persistent cache writes after a scan."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ..language_support import language_name_for_extension
from ..parser.base import ParseStatus
from ..parser.python_facts import PythonFacts
from ..v2_models import RepoScan

# Keep cache diagnostics on the existing logger for consumers filtering by name.
logger = logging.getLogger("deepdoc.planner.engine")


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
