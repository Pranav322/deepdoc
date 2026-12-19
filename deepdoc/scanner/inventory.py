"""Ordered file discovery, service ownership, inventory and source guards."""

from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.progress import Progress, TaskID

from ..docs_system import classify_doc_role
from ..language_support import language_name_for_extension
from ..manifest import file_hash
from ..parser import supported_extensions
from ..scale_utils import TimeoutGuard
from ..source_metadata import (
    KNOWN_UNSUPPORTED_LANGUAGE_EXTENSIONS,
    classify_source_kind,
)
from ..telemetry import RunTelemetry
from ..v2_models import RepoScan
from .common import console
from .documentation import read_documentation
from .sources import SourceWork

ENTRY_POINT_NAMES = {
    "main.py",
    "app.py",
    "server.py",
    "manage.py",
    "wsgi.py",
    "asgi.py",
    "index.ts",
    "index.js",
    "server.ts",
    "server.js",
    "app.ts",
    "app.js",
    "main.go",
    "cmd",
    "main.ts",
    "main.js",
    "artisan",
    "index.php",
}

CONFIG_FILE_PATTERNS = {
    "Dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    ".env.example",
    ".env.sample",
    "Makefile",
    "Taskfile.yml",
    "package.json",
    "tsconfig.json",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "go.mod",
    "composer.json",
    ".github",
    "Procfile",
    "vercel.json",
    "netlify.toml",
    "nginx.conf",
    "supervisord.conf",
    "requirements.txt",
    "requirements-dev.txt",
}


@dataclass(frozen=True)
class InventoryOptions:
    """Path and size rules shared by discovery and inventory collection."""

    include: list[str]
    exclude: list[str]
    output_dir: str
    site_dir: str
    max_source_bytes: int
    max_repo_files: int

    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> InventoryOptions:
        scan_cfg = cfg.get("scan", {}) or {}
        output_dir = str(cfg.get("output_dir") or "deepdoc-docs")
        site_dir = str(cfg.get("site_dir") or "deepdoc-site")
        # Never scan our own config, state, legacy copies or generated output.
        exclude = list(cfg.get("exclude", []))
        for path in (
            ".deepdoc",
            ".deepdoc.yaml",
            ".deepdoc_plan.json",
            ".deepdoc_file_map.json",
            site_dir,
            "chatbot_backend",
            output_dir,
        ):
            if path not in exclude:
                exclude.append(path)
        return cls(
            include=cfg.get("include", []),
            exclude=exclude,
            output_dir=output_dir,
            site_dir=site_dir,
            max_source_bytes=int(scan_cfg.get("max_source_bytes", 1_000_000)),
            max_repo_files=int(scan_cfg.get("max_repo_files", 0)),
        )


def detect_service_boundaries(
    repo_root: Path, cfg: dict[str, Any]
) -> list[dict[str, Any]]:
    """Detect or load monorepo service roots for service-aware planning."""
    configured = cfg.get("services") or []
    boundaries: list[dict[str, Any]] = []
    for item in configured:
        if isinstance(item, str):
            root = item.strip().strip("/")
            if root:
                boundaries.append(
                    {"name": Path(root).name, "root": root, "source": "config"}
                )
        elif isinstance(item, dict):
            root = str(item.get("root") or item.get("path") or "").strip().strip("/")
            if root:
                boundaries.append(
                    {
                        "name": str(item.get("name") or Path(root).name),
                        "root": root,
                        "source": "config",
                    }
                )
    if boundaries:
        return boundaries

    candidates: list[dict[str, Any]] = []
    marker_names = {
        "pyproject.toml",
        "package.json",
        "go.mod",
        "composer.json",
        "manage.py",
        "Dockerfile",
    }
    for parent_name in ("services", "apps", "packages"):
        parent = repo_root / parent_name
        if not parent.exists() or not parent.is_dir():
            continue
        for child in sorted(p for p in parent.iterdir() if p.is_dir()):
            if any((child / marker).exists() for marker in marker_names):
                root = child.relative_to(repo_root).as_posix()
                candidates.append({"name": child.name, "root": root, "source": "auto"})
            else:
                # depth-2: e.g. apps/web/packages/ui
                for grandchild in sorted(p for p in child.iterdir() if p.is_dir()):
                    if any((grandchild / marker).exists() for marker in marker_names):
                        root = grandchild.relative_to(repo_root).as_posix()
                        candidates.append(
                            {"name": grandchild.name, "root": root, "source": "auto"}
                        )
    return candidates


def _service_for_path(rel_path: str, boundaries: list[dict[str, Any]]) -> str:
    for service in sorted(boundaries, key=lambda item: -len(str(item.get("root", "")))):
        root = str(service.get("root", "")).rstrip("/")
        if rel_path == root or rel_path.startswith(root + "/"):
            return str(service.get("name") or Path(root).name)
    return ""


def _matches_any(path: str, patterns: list[str]) -> bool:
    for pattern in patterns:
        if (
            fnmatch.fnmatch(path, pattern)
            or fnmatch.fnmatch(os.path.basename(path), pattern)
            or pattern in path.split(os.sep)
        ):
            return True
    return False


def discover_files(
    repo_root: Path,
    options: InventoryOptions,
    scope: set[str],
) -> list[Path]:
    """Prune excluded and out-of-scope directories before reading any files."""
    exclude = options.exclude
    all_files_to_scan: list[Path] = []
    for root, dirs, files in os.walk(repo_root):
        root_path = Path(root)
        dirs[:] = sorted(d for d in dirs if not _matches_any(d, exclude))
        if scope:
            rel_root = root_path.relative_to(repo_root)
            dirs[:] = [
                directory
                for directory in dirs
                if _in_scope((rel_root / directory).as_posix(), scope)
            ]
        for fname in sorted(files):
            fpath = root_path / fname
            rel = fpath.relative_to(repo_root).as_posix()
            if scope and rel not in scope:
                continue
            if not _matches_any(rel, exclude) and not _matches_any(fname, exclude):
                all_files_to_scan.append(fpath)
    all_files_to_scan.sort(key=lambda path: path.relative_to(repo_root).as_posix())

    return all_files_to_scan


def _in_scope(directory: str, scope: set[str]) -> bool:
    return directory in scope or any(path.startswith(directory + "/") for path in scope)


# Generated/minified/vendored path signals — skip rather than LLM-cluster.
# node_modules and common build dirs are usually already in `exclude`, but this
# guards files that escape user config (a stray vendored bundle, a checked-in
# `dist/`, etc).
_GENERATED_PATH_SEGMENTS = ("/dist/", "/build/", "/vendor/", "/node_modules/", "/.min/")


def _skip_reason_for_source_file(
    fpath: Path, rel_path: str, max_source_bytes: int
) -> str | None:
    """Return a skip reason for a file that should not be read/parsed, or None."""
    fname_lower = fpath.name.lower()
    if ".min." in fname_lower:
        return "minified"
    rel_lower = f"/{rel_path.lower()}/"
    if any(segment in rel_lower for segment in _GENERATED_PATH_SEGMENTS):
        return "generated_or_vendored"
    try:
        size = fpath.stat().st_size
    except OSError:
        return None
    if size > max_source_bytes:
        return "oversized"
    try:
        with open(fpath, "rb") as fh:
            chunk = fh.read(8192)
    except OSError:
        return None
    if b"\x00" in chunk:
        return "binary"
    return None


def _record_metadata(
    scan: RepoScan,
    rel: str,
    fname: str,
    output_dir: str,
    site_dir: str,
) -> None:
    scan.source_kind_by_file[rel] = classify_source_kind(rel)
    doc_role = classify_doc_role(
        rel,
        source_kind=scan.source_kind_by_file[rel],
        output_dir=output_dir,
        site_dir=site_dir,
    )
    if doc_role:
        scan.doc_role_by_file[rel] = doc_role
    service = _service_for_path(rel, scan.service_boundaries)
    if service:
        scan.file_services[rel] = service

    # Detect config files
    if fname in CONFIG_FILE_PATTERNS or any(p in rel for p in CONFIG_FILE_PATTERNS):
        scan.config_files.append(rel)

    # Detect OpenAPI/Swagger specs
    if fname.lower() in (
        "openapi.json",
        "openapi.yaml",
        "openapi.yml",
        "swagger.json",
        "swagger.yaml",
        "swagger.yml",
    ):
        scan.openapi_paths.append(rel)


def _inventory_unsupported(
    scan: RepoScan,
    fpath: Path,
    rel: str,
    max_source_bytes: int,
    telemetry: RunTelemetry | None,
) -> None:
    ext = fpath.suffix.lower() if fpath.suffix else ""
    if ext:
        scan.unsupported_extensions[ext] = scan.unsupported_extensions.get(ext, 0) + 1

    skip_reason = _skip_reason_for_source_file(fpath, rel, max_source_bytes)
    if skip_reason:
        scan.skipped_source_reasons[rel] = f"unsupported_{skip_reason}"
        return

    # Read unsupported file for inventory — no parsing
    try:
        content = fpath.read_text(encoding="utf-8", errors="replace")
        scan.file_contents[rel] = content
        scan.file_line_counts[rel] = content.count("\n") + 1
        content_hash = file_hash(content)
        scan.file_content_hashes[rel] = content_hash
        lang_name = (
            KNOWN_UNSUPPORTED_LANGUAGE_EXTENSIONS.get(ext, ext.lstrip("."))
            if ext
            else "unknown"
        )
        scan.file_summaries[rel] = (
            f"Unsupported file ({lang_name}) — inventory only\n"
            f"Lines: {scan.file_line_counts[rel]}\n"
            f"Size: {len(content)} bytes\n"
        )
        if telemetry is not None:
            telemetry.counter("scan.unsupported_files_read")
            telemetry.counter(
                "scan.unsupported_bytes_read", len(content.encode("utf-8"))
            )
    except OSError:
        scan.skipped_source_reasons[rel] = "unsupported_unreadable"


def collect_inventory(
    repo_root: Path,
    scan: RepoScan,
    all_files_to_scan: list[Path],
    options: InventoryOptions,
    *,
    timeout_guard: TimeoutGuard | None,
    telemetry: RunTelemetry | None,
    progress: Progress,
    task: TaskID,
) -> list[SourceWork]:
    """Filter supported sources only after recording metadata and documentation."""
    extensions = supported_extensions()
    source_work: list[SourceWork] = []
    max_repo_files = options.max_repo_files
    if max_repo_files > 0 and len(all_files_to_scan) > max_repo_files:
        console.print(
            f"[yellow]⚠ {len(all_files_to_scan)} files discovered, "
            f"exceeding scan.max_repo_files limit of {max_repo_files}. "
            f"Scan will proceed but may use significant memory.[/yellow]"
        )

    for fpath in all_files_to_scan:
        if timeout_guard is not None and timeout_guard.check():
            console.print(
                "[yellow]⚠ Scan timeout reached — returning partial results.[/yellow]"
            )
            scan.partial = True
            break

        fname = fpath.name
        rel = fpath.relative_to(repo_root).as_posix()
        progress.update(task, description=f"[dim]Scanning {rel}[/dim]")
        _record_metadata(scan, rel, fname, options.output_dir, options.site_dir)
        read_documentation(
            scan, fpath, rel, options.output_dir, options.site_dir, telemetry
        )

        supported = fpath.suffix.lower() in extensions
        if supported and options.include and not _matches_any(rel, options.include):
            progress.advance(task)
            continue
        rel_dir = fpath.parent.relative_to(repo_root).as_posix()
        scan.file_tree.setdefault(rel_dir, []).append(fname)
        if not supported:
            _inventory_unsupported(
                scan, fpath, rel, options.max_source_bytes, telemetry
            )
            progress.advance(task)
            continue

        skip_reason = _skip_reason_for_source_file(fpath, rel, options.max_source_bytes)
        if skip_reason:
            scan.skipped_source_reasons[rel] = skip_reason
            progress.advance(task)
            continue
        lang = language_name_for_extension(fpath.suffix.lower())
        if lang:
            scan.languages[lang] = scan.languages.get(lang, 0) + 1

        # Detect entry points
        if fname.lower() in ENTRY_POINT_NAMES or Path(fname).stem.lower() in {
            "main",
            "app",
            "server",
            "index",
        }:
            scan.entry_points.append(rel)

        source_work.append((fpath, rel, lang))

    scan.has_openapi = bool(scan.openapi_paths)
    scan.total_files = sum(len(files) for files in scan.file_tree.values())
    return source_work
