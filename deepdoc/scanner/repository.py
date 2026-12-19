"""Coordinate a repository scan without invoking the planner or an LLM."""

from __future__ import annotations

import time
from collections import Counter
from pathlib import Path
from typing import Any

from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
)

from ..parser.api_detector import APIEndpoint
from ..parser.routes import resolve_repo_endpoints
from ..scale_utils import TimeoutGuard
from ..source_metadata import classify_source_kind, endpoint_publication_decision
from ..telemetry import RunTelemetry
from ..v2_models import RepoScan
from .common import _record_scan_timing, console
from .documentation import refine_document_roles
from .indexing import _build_repo_model_if_wanted, _persist_scan_index
from .inventory import (
    InventoryOptions,
    collect_inventory,
    detect_service_boundaries,
    discover_files,
)
from .sources import scan_sources


def scan_repo(
    repo_root: Path,
    cfg: dict[str, Any],
    telemetry: RunTelemetry | None = None,
    *,
    scan_paths: set[str] | None = None,
) -> RepoScan:
    """Build the inventory, then resolve routes and persist the completed scan."""
    options = InventoryOptions.from_config(cfg)
    scan_cfg = cfg.get("scan", {}) or {}
    scope = {
        Path(path).as_posix().removeprefix("./")
        for path in (scan_paths or set())
        if path
    }
    scan = RepoScan(
        file_tree={},
        file_summaries={},
        api_endpoints=[],
        languages={},
        has_openapi=False,
        openapi_paths=[],
        total_files=0,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        scan_scope=sorted(scope),
    )
    timeout_seconds = float(scan_cfg.get("timeout_seconds", 0))
    step_start = time.perf_counter()
    timeout_guard = TimeoutGuard(timeout_seconds) if timeout_seconds > 0 else None
    scan.service_boundaries = detect_service_boundaries(repo_root, cfg)
    _record_scan_timing(scan.scan_timings, telemetry, "service_boundaries", step_start)

    step_start = time.perf_counter()
    files = discover_files(repo_root, options, scope)
    _record_scan_timing(scan.scan_timings, telemetry, "file_walk", step_start)
    if telemetry is not None:
        telemetry.counter("scan.files_discovered", len(files))

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
        transient=True,
    ) as progress:
        task = progress.add_task("[dim]Scanning files...[/dim]", total=len(files))

        work = collect_inventory(
            repo_root,
            scan,
            files,
            options,
            timeout_guard=timeout_guard,
            telemetry=telemetry,
            progress=progress,
            task=task,
        )
        endpoints, fact_misses = scan_sources(
            repo_root,
            scan,
            work,
            max_workers=int(scan_cfg.get("max_workers", 8)),
            persistent_index=scan_cfg.get("persistent_index", True),
            telemetry=telemetry,
            progress=progress,
            task=task,
        )

    if endpoints:
        step_start = time.perf_counter()
        _resolve_routes(repo_root, scan, endpoints)
        _record_scan_timing(
            scan.scan_timings, telemetry, "route_resolution", step_start
        )
    _finish_metrics(scan, telemetry)
    refine_document_roles(scan, options.output_dir, options.site_dir)
    scan.skipped_source_files = dict(Counter(scan.skipped_source_reasons.values()))
    _build_repo_model_if_wanted(scan, str(repo_root), cfg)
    _persist_scan_index(repo_root, scan, cfg, fact_misses=fact_misses)
    return scan


def _normalize_repo_rel_path(repo_root: Path, file_path: str) -> str:
    if not file_path:
        return ""
    path = Path(file_path)
    if not path.is_absolute():
        return path.as_posix()
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return path.as_posix()


def _resolve_routes(
    repo_root: Path, scan: RepoScan, raw_api_endpoints: list[APIEndpoint]
) -> None:
    """Resolve across all files before annotating each route for publication."""
    resolved_endpoints = resolve_repo_endpoints(
        repo_root, raw_api_endpoints, scan.file_contents
    )
    for ep in resolved_endpoints:
        if ep.path and ep.path.startswith("(see add_route for "):
            continue
        route_file = _normalize_repo_rel_path(repo_root, ep.route_file or ep.file)
        handler_file = _normalize_repo_rel_path(
            repo_root, ep.handler_file or ep.file or route_file
        )
        publication_ready, confidence, reason = endpoint_publication_decision(
            ep.path,
            route_file=route_file,
            handler_file=handler_file or route_file,
            framework=ep.framework,
            source_kind_by_file=scan.source_kind_by_file,
        )
        scan.api_endpoints.append(
            {
                "method": ep.method,
                "path": ep.path,
                "handler": ep.handler,
                "file": handler_file or route_file,
                "route_file": route_file,
                "handler_file": handler_file or route_file,
                "line": ep.line,
                "middleware": list(ep.middleware or []),
                "request_body": ep.request_body,
                "response_type": ep.response_type,
                "raw_path": ep.raw_path,
                "framework": ep.framework,
                "provenance": ep.provenance,
                "source_kind": scan.source_kind_by_file.get(
                    handler_file or route_file,
                    classify_source_kind(handler_file or route_file),
                ),
                "publication_ready": publication_ready,
                "publication_confidence": confidence,
                "publication_reason": reason,
            }
        )


def _finish_metrics(scan: RepoScan, telemetry: RunTelemetry | None) -> None:
    if telemetry is not None:
        telemetry.counter("scan.source_files_parsed", len(scan.parsed_files))
        for status, count in Counter(
            p.parse_status for p in scan.parsed_files.values()
        ).items():
            telemetry.counter(f"scan.parse_status.{status.value}", count)
        telemetry.counter("scan.endpoints_detected", len(scan.api_endpoints))
    for phase_name in (
        "service_boundaries",
        "file_walk",
        "documentation",
        "source_reads",
        "framework_detection",
        "parsing",
        "endpoint_detection",
        "route_resolution",
    ):
        if phase_name not in scan.scan_timings:
            scan.scan_timings[phase_name] = 0.0
            if telemetry is not None:
                telemetry.record_duration(f"scan.{phase_name}", 0.0)
