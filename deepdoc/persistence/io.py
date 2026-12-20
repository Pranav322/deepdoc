"""Atomic state I/O, locking, and path constants for .deepdoc/."""

from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from typing import Any

DEEPDOC_DIR = ".deepdoc"
PLAN_FILE = "plan.json"
SCAN_CACHE_FILE = "scan_cache.json"
LEDGER_FILE = "ledger.json"
FILE_MAP_FILE = "file_map.json"
STATE_FILE = "state.json"
SYNC_RECEIPT_FILE = "sync_receipt.json"
CHANGELOG_FILE = "changelog.json"
CHANGELOG_MAX_ENTRIES = 50
ENGINE_FINGERPRINT = "planning_units_namespaced_routes_semantic_boundaries_runtime_evidence_src_layout_imports_polyglot_routes_orm_vue_v15"
LOCK_FILE = "run.lock"

# Legacy top-level files (kept for backwards-compat)
LEGACY_PLAN_FILE = ".deepdoc_plan.json"
LEGACY_FILE_MAP_FILE = ".deepdoc_file_map.json"

_LOCKED_REPOS: set[Path] = set()


def _state_dir(repo_root: Path) -> Path:
    """Return the .deepdoc state directory, creating it if necessary."""
    d = repo_root / DEEPDOC_DIR
    d.mkdir(exist_ok=True)
    return d


def _now_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> None:
    """Write text atomically by replacing the target after fsync."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        with contextlib.suppress(FileNotFoundError):
            tmp_path.unlink()
        raise


def atomic_write_json(path: Path, data: Any, *, trailing_newline: bool = False) -> None:
    """Write JSON atomically with DeepDoc's standard indentation."""
    text = json.dumps(data, indent=2)
    if trailing_newline:
        text += "\n"
    atomic_write_text(path, text)


@contextlib.contextmanager
def deepdoc_state_lock(repo_root: Path):
    """Exclusive process/file lock for generate/update state mutation."""
    state = _state_dir(repo_root)
    lock_path = state / LOCK_FILE
    resolved = state.resolve()
    if resolved in _LOCKED_REPOS:
        yield
        return

    lock_file = lock_path.open("a+")
    try:
        try:
            import fcntl

            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError(
                    "Another DeepDoc generate/update run is already active for this repository. "
                    "Wait for it to finish, then retry."
                ) from exc
        except ImportError:
            pass  # fcntl not available on Windows — skip file locking
        _LOCKED_REPOS.add(resolved)
        try:
            yield
        finally:
            _LOCKED_REPOS.discard(resolved)
            with contextlib.suppress(Exception):
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    finally:
        lock_file.close()
