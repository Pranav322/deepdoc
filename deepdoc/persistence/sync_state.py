"""Sync state, changelog, and receipt persistence."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

from .io import (
    CHANGELOG_FILE,
    CHANGELOG_MAX_ENTRIES,
    ENGINE_FINGERPRINT,
    STATE_FILE,
    SYNC_RECEIPT_FILE,
    _now_iso,
    _state_dir,
    atomic_write_json,
)


def save_sync_state(
    repo_root: Path,
    *,
    commit_sha: str,
    status: str = "success",
    generator_version: str = "v2_buckets",
    engine_fingerprint: str = ENGINE_FINGERPRINT,
    advance_baseline: bool = True,
) -> None:
    """Write .deepdoc/state.json to track the last synced commit.

    Args:
        repo_root: Repository root path.
        commit_sha: The HEAD commit SHA at the time of this generate/update.
        status: "success" | "partial" | "failed".
        generator_version: Plan version used ("v2_buckets" | "v1_legacy").
        advance_baseline: If True, update last_synced_commit. If False, only
            update last_attempted_commit (used for partial/failed runs).
    """
    state = _state_dir(repo_root)
    path = state / STATE_FILE

    # Load existing state to preserve fields we're not updating
    existing: dict[str, Any] = {}
    if path.exists():
        with contextlib.suppress(Exception):
            existing = json.loads(path.read_text(encoding="utf-8"))

    data = dict(existing)
    data["last_attempted_commit"] = commit_sha
    data["status"] = status
    data["generator_version"] = generator_version
    data["engine_fingerprint"] = engine_fingerprint

    if advance_baseline:
        data["last_synced_commit"] = commit_sha
        data["synced_at"] = _now_iso()

    atomic_write_json(path, data)


def load_sync_state(repo_root: Path) -> dict[str, Any] | None:
    """Read .deepdoc/state.json. Returns None if not present or corrupt."""
    path = _state_dir(repo_root) / STATE_FILE
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def append_changelog_entry(repo_root: Path, entry: dict[str, Any]) -> None:
    """Append one entry to .deepdoc/changelog.json, capped at CHANGELOG_MAX_ENTRIES."""
    path = _state_dir(repo_root) / CHANGELOG_FILE
    entries: list[dict[str, Any]] = []
    if path.exists():
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            entries = []
    if (
        entries
        and entries[0].get("commit") == entry.get("commit")
        and entries[0].get("run_at") == entry.get("run_at")
    ):
        return
    entries.insert(0, entry)
    entries = entries[:CHANGELOG_MAX_ENTRIES]
    atomic_write_json(path, entries)


def load_changelog(repo_root: Path) -> list[dict[str, Any]]:
    """Read .deepdoc/changelog.json. Returns empty list if not present or corrupt."""
    path = _state_dir(repo_root) / CHANGELOG_FILE
    if not path.exists():
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_sync_receipt(repo_root: Path, receipt: dict[str, Any]) -> None:
    """Write a top-level receipt for the latest generate/update sync run."""
    path = _state_dir(repo_root) / SYNC_RECEIPT_FILE
    atomic_write_json(path, receipt)


def load_sync_receipt(repo_root: Path) -> dict[str, Any] | None:
    """Read .deepdoc/sync_receipt.json. Returns None if not present or corrupt."""
    path = _state_dir(repo_root) / SYNC_RECEIPT_FILE
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
