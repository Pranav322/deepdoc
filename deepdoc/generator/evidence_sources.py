"""Source eligibility, loading and deterministic ranking."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..parser import parse_file
from ..parser.base import ParsedFile
from ..parser.vue_parser import executable_script_view
from ..planner import DocBucket, RepoScan, tracked_bucket_files
from ..source_metadata import LOW_TRUST_KINDS, classify_source_kind


def eligible_source(scan: RepoScan, file_path: str) -> bool:
    """Exclude AI-derived and generated document artifacts from evidence."""
    role = getattr(scan, "doc_role_by_file", {}).get(file_path, "")
    return role not in {
        "ai_derived_export",
        "generated_ref",
        "built_docs_site",
        "unknown_generated",
    }


def product_paths(scan: RepoScan, paths: list[str]) -> list[str]:
    """Drop tests, fixtures and examples, which misrepresent the product as a whole."""
    kinds = getattr(scan, "source_kind_by_file", None) or {}
    return [
        path
        for path in paths
        if (kinds.get(path) or classify_source_kind(path)) not in LOW_TRUST_KINDS
    ]


@dataclass(frozen=True)
class SourceCollection:
    """Read and rank eligible files against the same scan indexes as evidence cards."""

    repo_root: Path
    scan: RepoScan
    _file_to_endpoints: dict[str, list[dict[str, Any]]]
    _file_to_integrations: dict[str, list[str]]

    def ranked(
        self, bucket: DocBucket, owned_symbols_set: set[str]
    ) -> list[tuple[str, str, int, ParsedFile | None]]:
        files_data: list[tuple[str, str, int, ParsedFile | None]] = []
        for src_file in tracked_bucket_files(bucket):
            if not eligible_source(self.scan, src_file):
                continue
            if src_file not in {*bucket.owned_files, *bucket.artifact_refs}:
                continue  # The handlers themselves are shown in a part of their own.
            src_path = self.repo_root / src_file
            if not src_path.exists():
                continue
            try:
                content = self.scan.file_contents.get(src_file) or src_path.read_text(
                    encoding="utf-8", errors="replace"
                )
                line_count = len(content.splitlines())
                parsed = self.scan.parsed_files.get(src_file)
                if not parsed and content:
                    parsed = parse_file(src_path, content=content)
                if (bucket.generation_hints or {}).get(
                    "include_database_context"
                ) and src_path.suffix.lower() == ".vue":
                    content = executable_script_view(content)
                files_data.append((src_file, content, line_count, parsed))
            except Exception:
                continue

        return sorted(
            files_data,
            key=lambda item: (
                -self._source_priority(
                    bucket, item[0], item[2], item[3], owned_symbols_set
                ),
                item[2],
                item[0],
            ),
        )

    def _source_priority(
        self,
        bucket: DocBucket,
        src_file: str,
        line_count: int,
        parsed: ParsedFile | None,
        owned_symbols: set[str],
    ) -> int:
        """Score files for raw-source inclusion."""
        score = 0
        path_lower = src_file.lower()

        if src_file in set(self.scan.entry_points):
            score += 140
        if src_file in bucket.owned_files:
            score += 90
        if src_file in bucket.artifact_refs:
            score += 40
        if src_file in self._file_to_endpoints:
            score += 120
        if src_file in self.scan.giant_file_clusters:
            score += 80
        if src_file in self._file_to_integrations:
            score += 60
        if any(
            token in path_lower
            for token in ("middleware", "auth", "config", "settings")
        ):
            score += 45
        if any(token in path_lower for token in ("route", "controller", "handler")):
            score += 40
        if (
            owned_symbols
            and parsed
            and any(s.name in owned_symbols for s in parsed.symbols)
        ):
            score += 70
        if parsed and parsed.imports:
            score += min(len(parsed.imports), 10)

        # Prefer smaller files when priority is otherwise equal.
        score -= line_count // 50
        return score
