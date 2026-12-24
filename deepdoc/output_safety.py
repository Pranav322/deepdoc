"""Ownership-aware output directory safety.

DeepDoc must never treat a parent directory as disposable merely because it
was configured as an output root. This module validates configured paths,
records generated paths, and classifies roots before writes or cleanup.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import subprocess
import threading
from typing import Any

import click

from .persistence.io import atomic_write_text


OWNERSHIP_FILE = "output_ownership.json"
_RECORDS_LOCK = threading.Lock()
# Version 1 records were not refreshed by `deepdoc update`; see _rewritten_by_update.
_OWNERSHIP_SCHEMA_VERSION = 2

_CHANGELOG_PAGE_MARKER = "`deepdoc update`, this page is regenerated automatically"

# Build output and dependencies. Never DeepDoc's files, and too many to walk.
_BUILD_ARTIFACT_DIRS = frozenset(
    {".next", "node_modules", "out", ".turbo", ".cache", "__pycache__"}
)

_DEEPDOC_MARKERS = (
    "deepdoc_generated_at:",
    "deepdoc_generated_version:",
)


@dataclass(frozen=True)
class OutputPaths:
    output_dir: Path
    site_dir: Path


@dataclass
class RootInspection:
    root: Path
    owned_files: set[Path] = field(default_factory=set)
    unmanaged_files: set[Path] = field(default_factory=set)
    tracked_files: set[Path] = field(default_factory=set)
    # Generated files whose content changed since DeepDoc recorded them.
    modified_files: set[Path] = field(default_factory=set)
    # True when an earlier run recorded this directory as its own output.
    claimed: bool = False

    @property
    def state(self) -> str:
        if not self.root.exists():
            return "missing"
        if not any(self.root.iterdir()):
            return "empty"
        if self.tracked_files:
            return "tracked_authored"
        if self.unmanaged_files:
            return "mixed" if self.owned_files else "unmanaged"
        return "deepdoc_only"

    @property
    def safe_for_generation(self) -> bool:
        if self.state in {"missing", "empty", "deepdoc_only"}:
            return True
        # Pages and components people add to DeepDoc's own directory are never
        # written to, so only edits to generated files are at risk.
        return self.claimed and not self.modified_files

    @property
    def foreign_files(self) -> set[Path]:
        """Files that DeepDoc did not write and must not overwrite."""
        return self.unmanaged_files | self.tracked_files


def resolve_output_paths(repo_root: Path, cfg: dict[str, Any]) -> OutputPaths:
    """Return validated repository-contained output and site paths."""
    output_dir = _resolve_repo_relative(
        repo_root, str(cfg.get("output_dir") or "deepdoc-docs"), "output_dir"
    )
    site_dir = _resolve_repo_relative(
        repo_root, str(cfg.get("site_dir") or "deepdoc-site"), "site_dir"
    )
    if _overlaps(output_dir, site_dir):
        raise click.ClickException(
            "output_dir and site_dir must be separate, non-overlapping "
            "repository-relative directories."
        )
    return OutputPaths(output_dir=output_dir, site_dir=site_dir)


def inspect_output_root(
    repo_root: Path,
    root: Path,
    *,
    kind: str,
) -> RootInspection:
    """Classify files below one generated-output root.

    Ownership is exact-path based. Legacy generated Markdown is adopted only
    when it has DeepDoc provenance frontmatter; unknown files stay preserved.
    """
    inspection = RootInspection(root=root)
    if not root.exists() or not root.is_dir():
        return inspection

    ownership = _load_ownership(repo_root)
    expected_root = ownership.get(f"{kind}_dir")
    owned_rel = (
        set(ownership.get(f"{kind}_files", []))
        if expected_root == _repo_relative(repo_root, root)
        else set()
    )
    inspection.claimed = expected_root == _repo_relative(repo_root, root)
    owned_hashes = ownership.get(f"{kind}_hashes", {}) if owned_rel else {}
    complete = inspection.claimed and _has_complete_records(ownership)
    legacy_owned = (
        _legacy_owned_output_paths(repo_root, root) if kind == "output" else set()
    )
    rewritten = (
        _rewritten_by_update(repo_root, root, ownership) if kind == "output" else set()
    )
    for path in _iter_output_files(root):
        rel = _repo_relative(repo_root, path)
        has_ownership_record = rel in owned_rel
        expected_hash = owned_hashes.get(rel)
        owned = has_ownership_record and (
            not expected_hash
            or expected_hash == _file_hash(path)
            or path.relative_to(root).as_posix() in rewritten
        )
        # A recorded file whose hash changed was modified after generation.
        # Do not let legacy provenance markers override that evidence.
        # With complete records, an unrecorded page is a copy that someone made of a
        # generated one, usually to keep an edit. It still carries the markers.
        if not complete and not has_ownership_record and path in legacy_owned:
            owned = True
        if (
            not has_ownership_record
            and not owned
            and kind == "output"
            and _is_legacy_deepdoc_markdown(path)
            # Older records can miss pages, but then the ledger lists them (above).
            and (not inspection.claimed or path.name == "whats-changed.md")
        ):
            owned = True
        if not owned and kind == "output" and path.name == ".deepdoc_manifest.json":
            owned = True
        if not owned and kind == "site" and path.name == "deepdoc.config.json":
            owned = True
        if not owned and kind == "site" and _is_legacy_deepdoc_site_file(root, path):
            owned = True
        if owned:
            inspection.owned_files.add(path)
        else:
            inspection.unmanaged_files.add(path)
            relative = path.relative_to(root)
            if (
                has_ownership_record
                or (kind == "site" and _is_template_path(relative))
                or (kind == "output" and relative == Path("index.md"))
            ):
                # Every run writes this path, so running would destroy the file.
                inspection.modified_files.add(path)

    tracked = _git_tracked_paths(repo_root, root)
    inspection.tracked_files = {
        path
        for path in tracked
        # Git also lists files that are deleted but not committed yet.
        if path not in inspection.owned_files and path.is_file()
    }
    return inspection


def _iter_output_files(root: Path) -> Iterator[Path]:
    """Yield files below an output root without entering build directories."""
    for directory, names, files in os.walk(root):
        names[:] = [name for name in names if name not in _BUILD_ARTIFACT_DIRS]
        for name in files:
            path = Path(directory, name)
            if path.is_file():
                yield path


def assert_safe_for_generation(repo_root: Path, cfg: dict[str, Any]) -> OutputPaths:
    """Refuse to write into roots containing unowned or tracked content.

    Auto-migrates config to safe defaults when the collision is recoverable
    (e.g. tracked docs, build-cache pollution).
    """
    paths = resolve_output_paths(repo_root, cfg)
    inspections = (
        inspect_output_root(repo_root, paths.output_dir, kind="output"),
        inspect_output_root(repo_root, paths.site_dir, kind="site"),
    )
    unsafe = [
        inspection for inspection in inspections if not inspection.safe_for_generation
    ]
    if not unsafe:
        return paths

    output_state = output_dir_collision_reason(inspections[0])
    site_state = output_dir_collision_reason(inspections[1])

    migrated = False
    allow_auto_migrate = not cfg.get("_deepdoc_explicit_output_paths", False)

    if (
        allow_auto_migrate
        and output_state in ("tracked_authored", "unmanaged")
        and cfg.get("output_dir") in (None, "docs")
    ):
        cfg["output_dir"] = "deepdoc-docs"
        migrated = True

    if (
        allow_auto_migrate
        and site_state in ("tracked_authored", "unmanaged")
        and cfg.get("site_dir") in (None, "site")
    ):
        cfg["site_dir"] = "deepdoc-site"
        migrated = True

    if migrated:
        _save_migrated_config(repo_root, cfg)
        paths = resolve_output_paths(repo_root, cfg)
        inspections = (
            inspect_output_root(repo_root, paths.output_dir, kind="output"),
            inspect_output_root(repo_root, paths.site_dir, kind="site"),
        )
        unsafe = [
            inspection
            for inspection in inspections
            if not inspection.safe_for_generation
        ]
        if not unsafe:
            return paths

    modified = sorted(
        _repo_relative(repo_root, path)
        for inspection in unsafe
        if inspection.claimed
        for path in inspection.modified_files
    )
    if modified:
        raise click.ClickException(
            "These files were edited or added by hand, and DeepDoc would overwrite "
            "them:\n\n"
            + "\n".join(f"- {path}" for path in modified[:20])
            + (f"\n- and {len(modified) - 20} more" if len(modified) > 20 else "")
            + "\n\nTo keep an edit, rename the file. It becomes a page of your own that "
            "DeepDoc never changes. To drop it, delete the file. Then run the command "
            "again. Nothing was changed."
        )

    details: list[str] = []
    for inspection in unsafe:
        examples = sorted(
            {
                _repo_relative(repo_root, p)
                for p in inspection.tracked_files | inspection.unmanaged_files
            }
        )[:5]
        detail = f"{_repo_relative(repo_root, inspection.root)}/ ({inspection.state})"
        if examples:
            detail += "\n  " + "\n  ".join(f"- {path}" for path in examples)
        details.append(detail)

    raise click.ClickException(
        "Refusing to write DeepDoc output into existing repository content.\n\n"
        + "\n\n".join(details)
        + "\n\nMove these files out for the first run and back afterwards, or use "
        + "directories that do not exist yet, for example:\n"
        + "  deepdoc config set output_dir "
        + _unused_directory(repo_root, "deepdoc-docs")
        + "\n  deepdoc config set site_dir "
        + _unused_directory(repo_root, "deepdoc-site")
    )


def _unused_directory(repo_root: Path, name: str) -> str:
    candidate, count = name, 2
    while (repo_root / candidate).exists():
        candidate, count = f"{name}-{count}", count + 1
    return candidate


def output_dir_collision_reason(inspection: RootInspection) -> str:
    """Return the collision reason for an output root inspection."""
    return inspection.state


def clean_owned_outputs(
    repo_root: Path,
    cfg: dict[str, Any],
) -> tuple[list[Path], list[Path]]:
    """Delete exact owned generated files and return (removed, preserved)."""
    paths = resolve_output_paths(repo_root, cfg)
    removed: list[Path] = []
    preserved: list[Path] = []
    for root, kind in ((paths.output_dir, "output"), (paths.site_dir, "site")):
        inspection = inspect_output_root(repo_root, root, kind=kind)
        preserved.extend(sorted(inspection.unmanaged_files | inspection.tracked_files))
        for path in sorted(inspection.owned_files, reverse=True):
            try:
                path.unlink()
                removed.append(path)
            except OSError:
                continue
        _remove_empty_directories(root)
    return removed, preserved


def _has_complete_records(ownership: dict[str, Any]) -> bool:
    return int(ownership.get("schema_version") or 0) >= _OWNERSHIP_SCHEMA_VERSION


def generated_output_files(repo_root: Path, output_dir: Path) -> set[Path]:
    """Return the Markdown and manifest files DeepDoc itself wrote."""
    ownership = _load_ownership(repo_root)
    files = {
        path for path in output_dir.rglob("*.md") if _is_legacy_deepdoc_markdown(path)
    }
    if ownership.get("output_dir") == _repo_relative(repo_root, output_dir):
        recorded = set(ownership.get("output_files", []))
        known = (
            set()
            if _has_complete_records(ownership)
            else _legacy_owned_output_paths(repo_root, output_dir)
        )
        files = {
            p
            for p in files
            if _repo_relative(repo_root, p) in recorded or p.resolve() in known
        }
    for name in (".deepdoc_manifest.json", "whats-changed.md"):
        if (output_dir / name).exists():
            files.add(output_dir / name)
    return files


def record_written_pages(repo_root: Path, output_dir: Path, pages: set[Path]) -> None:
    """Update the records of pages that a run in progress has just written.

    Without this, a run that is interrupted leaves pages that no longer match their
    record, and the next command takes them for edits made by hand.
    """
    with _RECORDS_LOCK:  # Pages are written by several threads.
        ownership = _load_ownership(repo_root)
        root = _repo_relative(repo_root, output_dir)
        if ownership.get("output_dir") != root:
            # Pages from before the records existed are still DeepDoc's own.
            pages = (
                pages
                | inspect_output_root(repo_root, output_dir, kind="output").owned_files
            )
            ownership = {
                "schema_version": _OWNERSHIP_SCHEMA_VERSION,
                **{k: v for k, v in ownership.items() if k.startswith("site_")},
                "output_dir": root,
            }
        hashes = dict(ownership.get("output_hashes") or {})
        hashes.update(
            {_repo_relative(repo_root, p): _file_hash(p) for p in pages if p.is_file()}
        )
        ownership["output_hashes"] = hashes
        ownership["output_files"] = sorted(
            {*ownership.get("output_files", []), *hashes}
        )
        _save_ownership(repo_root, ownership)


def write_generated_page(
    repo_root: Path, output_dir: Path, path: Path, content: str
) -> None:
    """Write a page and record it at once.

    Every step that changes a published page goes through here. A run that stops in
    between must not leave pages that look edited by hand.
    """
    atomic_write_text(path, content)
    record_written_pages(repo_root, output_dir, {path})


def _save_ownership(repo_root: Path, payload: dict[str, Any]) -> None:
    path = _ownership_path(repo_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def record_output_ownership(
    repo_root: Path,
    paths: OutputPaths,
    *,
    output_files: set[Path],
    site_files: set[Path],
) -> None:
    """Persist exact generated paths for future safe cleanup."""
    state_dir = repo_root / ".deepdoc"
    state_dir.mkdir(parents=True, exist_ok=True)
    previous = _load_ownership(repo_root)
    output_files = _retained_owned_files(
        repo_root, previous, "output", paths.output_dir, output_files
    )
    site_files = _retained_owned_files(
        repo_root, previous, "site", paths.site_dir, site_files
    )
    output_existing = {
        path for path in output_files if path.exists() and path.is_file()
    }
    site_existing = {path for path in site_files if path.exists() and path.is_file()}
    # Files edited by hand keep their old hash, which is what marks them as edited.
    edited = {
        kind: _edited_records(previous, kind, repo_root, root, owned)
        for kind, root, owned in (
            ("output", paths.output_dir, output_existing),
            ("site", paths.site_dir, site_existing),
        )
    }
    payload = {
        "schema_version": _OWNERSHIP_SCHEMA_VERSION,
        "output_dir": _repo_relative(repo_root, paths.output_dir),
        "site_dir": _repo_relative(repo_root, paths.site_dir),
        "output_files": sorted(
            {_repo_relative(repo_root, path) for path in output_existing}
            | set(edited["output"])
        ),
        "site_files": sorted(
            {_repo_relative(repo_root, path) for path in site_existing}
            | set(edited["site"])
        ),
        "output_hashes": {
            **edited["output"],
            **{_repo_relative(repo_root, p): _file_hash(p) for p in output_existing},
        },
        "site_hashes": {
            **edited["site"],
            **{_repo_relative(repo_root, p): _file_hash(p) for p in site_existing},
        },
    }
    _save_ownership(repo_root, payload)


def _edited_records(
    previous: dict[str, Any], kind: str, repo_root: Path, root: Path, owned: set[Path]
) -> dict[str, str]:
    if previous.get(f"{kind}_dir") != _repo_relative(repo_root, root):
        return {}
    current = {_repo_relative(repo_root, path) for path in owned}
    return {
        rel: recorded
        for rel, recorded in previous.get(f"{kind}_hashes", {}).items()
        if rel not in current and (repo_root / rel).is_file()
    }


def _load_ownership(repo_root: Path) -> dict[str, Any]:
    try:
        return json.loads(_ownership_path(repo_root).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}


def _ownership_path(repo_root: Path) -> Path:
    return repo_root / ".deepdoc" / OWNERSHIP_FILE


def _retained_owned_files(
    repo_root: Path,
    ownership: dict[str, Any],
    kind: str,
    root: Path,
    newly_written: set[Path],
) -> set[Path]:
    """Keep prior generated files only while their recorded hashes still match."""
    retained = {path for path in newly_written if path.exists() and path.is_file()}
    if ownership.get(f"{kind}_dir") != _repo_relative(repo_root, root):
        return retained
    hashes = ownership.get(f"{kind}_hashes", {})
    for rel in ownership.get(f"{kind}_files", []):
        expected = hashes.get(rel)
        if not expected:
            continue
        path = repo_root / rel
        if path.is_file() and _file_hash(path) == expected:
            retained.add(path)
    return retained


def _resolve_repo_relative(repo_root: Path, value: str, field: str) -> Path:
    raw = Path(value.strip())
    if not value.strip() or raw.is_absolute() or ".." in raw.parts:
        raise click.ClickException(
            f"{field} must be a non-empty repository-relative directory without '..'."
        )
    root = repo_root.resolve()
    candidate = (root / raw).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise click.ClickException(
            f"{field} must remain inside the repository."
        ) from exc
    if candidate == root or candidate.name in {".git", ".deepdoc", "chatbot_backend"}:
        raise click.ClickException(
            f"{field} cannot target {candidate.name or 'the repository root'}."
        )
    return candidate


def _overlaps(first: Path, second: Path) -> bool:
    return first == second or first in second.parents or second in first.parents


def _repo_relative(repo_root: Path, path: Path) -> str:
    return path.resolve().relative_to(repo_root.resolve()).as_posix()


def _rewritten_by_update(
    repo_root: Path, output_root: Path, ownership: dict[str, Any]
) -> set[str]:
    """Pages that an update by DeepDoc 0.7.3 or older rewrote without recording it.

    Their recorded hash is out of date although nobody edited them, which would block
    every later run. The changelog names the pages, and the ledger holds the size of
    what was written, so a page that was edited afterwards stays protected.
    """
    if _has_complete_records(ownership):
        return set()
    state_dir = repo_root / ".deepdoc"
    try:
        entries = json.loads((state_dir / "changelog.json").read_text("utf-8"))
        ledger = json.loads((state_dir / "ledger.json").read_text("utf-8"))
    except (OSError, ValueError):
        return set()
    updated: set[str] = set()
    for entry in entries:  # Newest first; a full run records every page it writes.
        if entry.get("strategy") == "full_generate":
            break
        updated.update(entry.get("pages_updated", []))

    # This page is rebuilt from the changelog on every run.
    rewritten = {"whats-changed.md"}
    for slug in updated:
        record = ledger.get(slug) or {}
        page = output_root / str(record.get("doc_path") or f"{slug}.md")
        if not page.is_file():
            continue
        content = page.read_text(encoding="utf-8", errors="replace")
        written = (record.get("word_count"), record.get("mermaid_block_count"))
        if written == (len(content.split()), content.count("```mermaid")):
            rewritten.add(page.relative_to(output_root).as_posix())
    return rewritten


def _is_legacy_deepdoc_markdown(path: Path) -> bool:
    if path.suffix.lower() not in {".md", ".mdx"}:
        return False
    try:
        header = path.read_text(encoding="utf-8", errors="replace")[:20_000]
    except OSError:
        return False
    if path.name == "whats-changed.md" and _CHANGELOG_PAGE_MARKER in header:
        return True
    return any(marker in header for marker in _DEEPDOC_MARKERS)


def _legacy_owned_output_paths(repo_root: Path, output_root: Path) -> set[Path]:
    """Read legacy ledger doc_path entries without trusting paths outside output."""
    try:
        ledger = json.loads(
            (repo_root / ".deepdoc" / "ledger.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError, TypeError):
        return set()
    owned: set[Path] = set()
    for record in ledger.values() if isinstance(ledger, dict) else []:
        if not isinstance(record, dict):
            continue
        doc_paths = record.get("doc_paths") or [record.get("doc_path", "")]
        for value in doc_paths:
            if not value:
                continue
            candidate = (output_root / str(value)).resolve()
            try:
                candidate.relative_to(output_root.resolve())
            except ValueError:
                continue
            if candidate.is_file():
                owned.add(candidate)
    return owned


def _is_template_path(relative: Path) -> bool:
    from .site.builder.next_builder import _TEMPLATE_DIR

    return (_TEMPLATE_DIR / relative).is_file()


def _is_legacy_deepdoc_site_file(root: Path, path: Path) -> bool:
    """Adopt known scaffold files from pre-ownership-manifest sites.

    Only shipped template paths and specifically named DeepDoc assets are
    adopted; arbitrary custom files below a legacy scaffold remain unowned.
    """
    if not (root / "deepdoc.config.json").is_file():
        return False
    rel = path.relative_to(root).as_posix()
    if rel == "deepdoc.config.json":
        return True
    if rel == ".env.local":
        try:
            return path.read_text(encoding="utf-8", errors="replace").startswith(
                "DEEPDOC_DOCS_DIR="
            )
        except OSError:
            return False
    if rel == "app/globals.css":
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        if "Brand colors — overwritten by `deepdoc generate`" in text:
            return True
    if rel.startswith("openapi/deepdoc-openapi-") or rel == "openapi/manifest.json":
        return True
    from .site.builder.next_builder import _TEMPLATE_DIR

    if not (_TEMPLATE_DIR / rel).is_file():
        return False
    try:
        return path.read_bytes() == (_TEMPLATE_DIR / rel).read_bytes()
    except OSError:
        return False


def _git_tracked_paths(repo_root: Path, root: Path) -> set[Path]:
    try:
        rel = _repo_relative(repo_root, root)
        result = subprocess.run(
            ["git", "ls-files", "-z", "--", rel],
            cwd=repo_root,
            capture_output=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    return {
        repo_root / item.decode("utf-8", errors="replace")
        for item in result.stdout.split(b"\0")
        if item
    }


def _remove_empty_directories(root: Path) -> None:
    if not root.exists():
        return
    directories: list[Path] = []
    for parent, names, _files in os.walk(root):
        names[:] = [name for name in names if name not in _BUILD_ARTIFACT_DIRS]
        directories.extend(Path(parent, name) for name in names)
    for directory in sorted(
        directories, key=lambda path: len(path.parts), reverse=True
    ):
        try:
            directory.rmdir()
        except OSError:
            continue
    try:
        root.rmdir()
    except OSError:
        pass


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _save_migrated_config(repo_root: Path, cfg: dict[str, Any]) -> None:
    """Persist auto-migrated output_dir/site_dir to .deepdoc.yaml."""
    try:
        from .config import (
            find_config as _find,
            load_config as _load,
            save_config as _save,
        )
    except ImportError:
        return
    config_path = _find(repo_root)
    if config_path is None or not config_path.exists():
        return
    saved = _load(config_path)
    if saved.get("output_dir") != cfg.get("output_dir"):
        saved["output_dir"] = cfg["output_dir"]
    if saved.get("site_dir") != cfg.get("site_dir"):
        saved["site_dir"] = cfg["site_dir"]
    _save(saved, config_path)


__all__ = [
    "RootInspection",
    "OutputPaths",
    "assert_safe_for_generation",
    "clean_owned_outputs",
    "inspect_output_root",
    "generated_output_files",
    "record_output_ownership",
    "record_written_pages",
    "write_generated_page",
    "resolve_output_paths",
]
