from __future__ import annotations

from pathlib import Path

from deepdoc.parser.base import ParsedFile, Symbol
from deepdoc.planner import RepoScan


def _make_scan(
    *,
    file_summaries: dict[str, str] | None = None,
    api_endpoints: list[dict] | None = None,
    file_line_counts: dict[str, int] | None = None,
    parsed_files: dict[str, ParsedFile] | None = None,
    giant_file_clusters: dict[str, object] | None = None,
) -> RepoScan:
    summaries = file_summaries or {}
    return RepoScan(
        file_tree={},
        file_summaries=summaries,
        api_endpoints=api_endpoints or [],
        languages={"python": max(len(summaries), 1)},
        has_openapi=False,
        openapi_paths=[],
        total_files=len(summaries),
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts=file_line_counts or {},
        parsed_files=parsed_files or {},
        file_contents={},
        giant_file_clusters=giant_file_clusters or {},
    )


def _parsed_file(path: str, *, imports: list[str], symbols: list[Symbol]) -> ParsedFile:
    return ParsedFile(
        path=Path(path), language="python", imports=imports, symbols=symbols
    )
