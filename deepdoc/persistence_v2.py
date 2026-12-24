"""V2 Persistence — thin facade over deepdoc.persistence.* modules.

All files live in {repo_root}/.deepdoc/
The legacy .deepdoc_plan.json / .deepdoc_file_map.json in repo root are kept for
backwards-compatibility with the legacy updater, but the canonical source of truth is
the new .deepdoc/ directory.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .persistence.io import (
    CHANGELOG_FILE,
    CHANGELOG_MAX_ENTRIES,
    DEEPDOC_DIR,
    ENGINE_FINGERPRINT,
    FILE_MAP_FILE,
    LEDGER_FILE,
    LEGACY_FILE_MAP_FILE,
    LEGACY_PLAN_FILE,
    LOCK_FILE,
    PLAN_FILE,
    SCAN_CACHE_FILE,
    STATE_FILE,
    SYNC_RECEIPT_FILE,
    _LOCKED_REPOS,
    _now_iso,
    _state_dir,
    atomic_write_json,
    atomic_write_text,
    deepdoc_state_lock,
)
from .persistence.ledger import (
    begin_generation,
    finished_pages,
    pending_pages,
    _doc_quality_requires_regeneration,
    _fallback_doc_path,
    _prune_empty_parents,
    cleanup_stale_generated_files,
    find_stale_buckets,
    ledger_summary,
    load_generation_ledger,
    prune_generation_ledger,
    save_generation_ledger,
)
from .persistence.plan_store import (
    _LEGACY_TYPE_HINTS,
    DocPage,
    LegacyDocPlan,
    _bucket_to_dict,
    _dict_to_bucket,
    _load_bucket_plan,
    _load_legacy_plan,
    load_file_map,
    load_plan,
    save_file_map,
    save_plan,
)
from .persistence.scan_cache import load_scan_cache, save_scan_cache
from .persistence.sync_state import (
    append_changelog_entry,
    load_changelog,
    load_sync_receipt,
    load_sync_state,
    save_sync_receipt,
    save_sync_state,
    unfinished_commit,
)


def save_all(
    plan: Any, scan: Any, results: list[Any], repo_root: Path, output_dir: Path
) -> None:
    """Save plan + file map + scan cache + generation ledger in one call."""
    save_plan(plan, repo_root)
    save_file_map(plan, repo_root)
    if scan is not None:
        try:
            save_scan_cache(scan, repo_root)
        except Exception:
            pass  # scan cache is best-effort
    if results:
        save_generation_ledger(
            results,
            repo_root,
            output_dir,
            file_content_hashes=(
                getattr(scan, "file_content_hashes", {}) if scan is not None else {}
            ),
        )


__all__ = [
    "CHANGELOG_FILE",
    "CHANGELOG_MAX_ENTRIES",
    "DEEPDOC_DIR",
    "ENGINE_FINGERPRINT",
    "FILE_MAP_FILE",
    "LEDGER_FILE",
    "LEGACY_FILE_MAP_FILE",
    "LEGACY_PLAN_FILE",
    "LOCK_FILE",
    "PLAN_FILE",
    "SCAN_CACHE_FILE",
    "STATE_FILE",
    "SYNC_RECEIPT_FILE",
    "DocPage",
    "LegacyDocPlan",
    "_LEGACY_TYPE_HINTS",
    "_LOCKED_REPOS",
    "_bucket_to_dict",
    "_dict_to_bucket",
    "_doc_quality_requires_regeneration",
    "_fallback_doc_path",
    "_load_bucket_plan",
    "_load_legacy_plan",
    "_now_iso",
    "_prune_empty_parents",
    "_state_dir",
    "append_changelog_entry",
    "atomic_write_json",
    "atomic_write_text",
    "cleanup_stale_generated_files",
    "deepdoc_state_lock",
    "find_stale_buckets",
    "ledger_summary",
    "load_changelog",
    "load_file_map",
    "load_generation_ledger",
    "load_plan",
    "load_scan_cache",
    "load_sync_receipt",
    "load_sync_state",
    "prune_generation_ledger",
    "save_all",
    "save_file_map",
    "save_generation_ledger",
    "save_plan",
    "save_scan_cache",
    "save_sync_receipt",
    "save_sync_state",
]
