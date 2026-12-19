"""Parse source files independently and reduce their results in inventory order."""

from __future__ import annotations

import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

from rich.progress import Progress, TaskID

from ..manifest import file_hash
from ..parser import ParsedFile, parse_file
from ..parser.api_detector import APIEndpoint, detect_endpoints
from ..python_fact_cache import PythonFactReader
from ..telemetry import RunTelemetry
from ..v2_models import RepoScan

SourceWork = tuple[Path, str, str]  # path, repo-relative path, language

FRAMEWORK_INDICATORS = {
    "fastapi": ["FastAPI()", "from fastapi", "APIRouter()", "@app.get", "@router.get"],
    "express": ["express()", "require('express')", "from 'express'"],
    "fastify": ["fastify()", "require('fastify')", "from 'fastify'"],
    "nestjs": ["@nestjs/", "@Controller", "@Injectable"],
    "vue": ["from 'vue'", 'from "vue"', "createApp(", "defineComponent(", "<template"],
    "django": ["django.conf", "urlpatterns", "INSTALLED_APPS"],
    "laravel": ["Route::", "Illuminate\\", "artisan"],
    "gin": ["gin.Default()", "gin.New()", "gin.Engine"],
    "echo": ["echo.New()", "echo.Echo"],
    "fiber": ["fiber.New()", "fiber.App"],
    "falcon": ["falcon.App", "falcon.API"],
}


@dataclass(frozen=True)
class _SourceScanResult:
    rel_path: str
    content: str | None
    content_hash: str
    line_count: int
    language: str
    frameworks: tuple[str, ...]
    parsed: ParsedFile | None
    summary: str
    endpoints: tuple[APIEndpoint, ...]
    source_bytes: int
    timings: dict[str, float]
    python_fact_cache_hit: bool | None = None


def _scan_one_source_file(
    fpath: Path,
    rel_path: str,
    language: str,
    fact_reader: PythonFactReader | None = None,
) -> _SourceScanResult:
    """Read, parse, and inspect one source without mutating shared scan state."""
    timings: dict[str, float] = {}
    started = time.perf_counter()
    try:
        content = fpath.read_text(encoding="utf-8", errors="replace")
    except Exception:
        timings["source_reads"] = time.perf_counter() - started
        return _SourceScanResult(
            rel_path=rel_path,
            content=None,
            content_hash="",
            line_count=0,
            language=language,
            frameworks=(),
            parsed=None,
            summary="",
            endpoints=(),
            source_bytes=0,
            timings=timings,
        )
    timings["source_reads"] = time.perf_counter() - started
    line_count = len(content.splitlines())

    started = time.perf_counter()
    # Java controller annotations share names with NestJS. Use Java's
    # import-resolved endpoint evidence below for framework identification.
    matched_frameworks = (
        []
        if language == "java"
        else [
            framework
            for framework, indicators in FRAMEWORK_INDICATORS.items()
            if any(indicator in content for indicator in indicators)
        ]
    )
    if language == "go":
        matched_frameworks.append("go")
    if fpath.suffix.lower() == ".vue":
        matched_frameworks.append("vue")
    timings["framework_detection"] = time.perf_counter() - started

    started = time.perf_counter()
    cache_hit = None
    cached = None
    if fact_reader is not None and fpath.suffix.lower() == ".py":
        cached = fact_reader.lookup(rel_path, content)
        cache_hit = cached is not None
    parsed = (
        parse_file(fpath, content=content, cached_python_facts=cached)
        if cached is not None
        else parse_file(fpath, content=content)
    )
    summary = ""
    if parsed:
        summary_parts = []
        if parsed.symbols:
            symbol_names = [
                f"{symbol.kind}:{symbol.name}" for symbol in parsed.symbols[:15]
            ]
            summary_parts.append(f"symbols=[{', '.join(symbol_names)}]")
        if parsed.imports:
            summary_parts.append(f"imports={len(parsed.imports)}")
        summary_parts.append(f"lines={line_count}")
        summary = " | ".join(summary_parts)
    timings["parsing"] = time.perf_counter() - started

    started = time.perf_counter()
    endpoints = tuple(detect_endpoints(fpath, content, language)) if language else ()
    if language == "java":
        matched_frameworks.extend(ep.framework for ep in endpoints)
    timings["endpoint_detection"] = time.perf_counter() - started
    return _SourceScanResult(
        rel_path=rel_path,
        content=content,
        content_hash=file_hash(content),
        line_count=line_count,
        language=language,
        frameworks=tuple(sorted(set(matched_frameworks))),
        parsed=parsed,
        summary=summary,
        endpoints=endpoints,
        source_bytes=len(content.encode("utf-8")),
        timings=timings,
        python_fact_cache_hit=cache_hit,
    )


def _source_results(
    work: list[SourceWork], workers: int, fact_reader: PythonFactReader | None
) -> Iterator[_SourceScanResult]:
    if workers > 1 and len(work) >= 8:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            yield from executor.map(
                lambda item: _scan_one_source_file(*item, fact_reader), work
            )
    else:
        for item in work:
            yield _scan_one_source_file(*item, fact_reader)


def _record_source(
    scan: RepoScan, result: _SourceScanResult, telemetry: RunTelemetry | None
) -> None:
    if result.python_fact_cache_hit is not None and telemetry is not None:
        outcome = "hit" if result.python_fact_cache_hit else "miss"
        telemetry.counter(f"scan.python_facts_cache.{outcome}")
    for phase_name, duration in result.timings.items():
        scan.scan_timings[phase_name] = (
            scan.scan_timings.get(phase_name, 0.0) + duration
        )
        if telemetry is not None:
            telemetry.counter(f"scan.{phase_name}_work_seconds", duration)
    if result.content is None:
        scan.skipped_source_reasons[result.rel_path] = "unreadable"
        return
    scan.file_line_counts[result.rel_path] = result.line_count
    scan.file_contents[result.rel_path] = result.content
    scan.file_content_hashes[result.rel_path] = result.content_hash
    if telemetry is not None:
        telemetry.counter("scan.source_files_read")
        telemetry.counter("scan.source_bytes_read", result.source_bytes)
    if result.frameworks:
        scan.file_frameworks[result.rel_path] = list(result.frameworks)
    if result.parsed:
        scan.parsed_files[result.rel_path] = result.parsed
        scan.file_summaries[result.rel_path] = result.summary


def scan_sources(
    repo_root: Path,
    scan: RepoScan,
    work: list[SourceWork],
    *,
    max_workers: int,
    persistent_index: bool,
    telemetry: RunTelemetry | None,
    progress: Progress,
    task: TaskID,
) -> tuple[list[APIEndpoint], set[str]]:
    """Only the caller thread updates the scan, progress and cache miss set."""
    effective_workers = min(max(1, min(32, max_workers)), len(work))
    stage_started = time.perf_counter()
    fact_misses: set[str] = set()
    raw_api_endpoints: list[APIEndpoint] = []
    frameworks: set[str] = set()
    reader_context = (
        PythonFactReader(repo_root) if persistent_index else nullcontext(None)
    )
    with reader_context as fact_reader:
        for result in _source_results(work, effective_workers, fact_reader):
            if result.python_fact_cache_hit is False:
                fact_misses.add(result.rel_path)
            progress.update(task, description=f"[dim]Scanning {result.rel_path}[/dim]")
            _record_source(scan, result, telemetry)
            frameworks.update(result.frameworks)
            raw_api_endpoints.extend(result.endpoints)
            progress.advance(task)
    scan.frameworks_detected = sorted(frameworks)
    stage_elapsed = time.perf_counter() - stage_started
    scan.scan_timings["parallel_file_stage"] = stage_elapsed
    if telemetry is not None:
        telemetry.record_duration("scan.parallel_file_stage", stage_elapsed)
        telemetry.counter("scan.worker_limit", effective_workers)
        for phase_name in (
            "source_reads",
            "framework_detection",
            "parsing",
            "endpoint_detection",
        ):
            telemetry.record_duration(
                f"scan.{phase_name}", scan.scan_timings.get(phase_name, 0.0)
            )

    return raw_api_endpoints, fact_misses
