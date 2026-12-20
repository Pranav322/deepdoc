"""Coordinate page checks in publication order and validate source and route references."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..planner import DocBucket, RepoScan
from . import grounding_rules, page_rules
from .evidence import AssembledEvidence

# Scripts that do not separate words with whitespace: hiragana, katakana, and
# CJK ideographs (incl. extension A). Korean is excluded — Hangul is spaced.
_CJK_RE = re.compile(r"[぀-ヿ㐀-䶿一-鿿]")


def _count_words(content: str) -> int:
    """Count words, treating each CJK/kana character as one word.

    ``str.split()`` alone undercounts non-spaced scripts by roughly 5-10x, which
    would drive every page below the minimum-word-count validity gate and burn a
    quality retry plus a full rewrite on each one. Purely additive for content
    without CJK, so English counts are unchanged.
    """
    return len(content.split()) + len(_CJK_RE.findall(content))


@dataclass
class ValidationResult:
    """Result of validating a generated page against bucket requirements."""

    is_valid: bool
    missing_sections: list[str] = field(default_factory=list)
    missing_file_refs: list[str] = field(default_factory=list)
    hallucinated_paths: list[str] = field(default_factory=list)
    hallucinated_symbols: list[str] = field(default_factory=list)
    mermaid_block_count: int = 0
    word_count: int = 0
    warnings: list[str] = field(default_factory=list)
    missing_sibling_links: list[str] = field(default_factory=list)
    missing_contract_concepts: list[str] = field(default_factory=list)
    unmatched_routes: list[str] = field(default_factory=list)
    out_of_evidence_refs: list[str] = field(default_factory=list)
    missing_runtime_entities: list[str] = field(default_factory=list)
    missing_config_keys: list[str] = field(default_factory=list)
    missing_integrations: list[str] = field(default_factory=list)
    placeholder_sections: list[str] = field(default_factory=list)
    missing_flow_entrypoints: list[str] = field(default_factory=list)
    missing_flow_edges: list[str] = field(default_factory=list)


class PageValidator:
    """Validates generated markdown against bucket requirements."""

    def __init__(self, repo_root: Path, scan: RepoScan):
        self.repo_root = repo_root
        self.scan = scan
        self.known_files = set(scan.file_summaries.keys())
        self.known_route_paths = {
            self._normalize_route_path(ep.get("path", ""))
            for ep in scan.published_api_endpoints
            if ep.get("path")
        }

    def validate(
        self,
        content: str,
        bucket: DocBucket,
        evidence: AssembledEvidence | None = None,
    ) -> ValidationResult:
        """Run all validation checks on generated content."""
        result = ValidationResult(is_valid=True)
        result.word_count = _count_words(content)

        # 1. Check required sections appear as headings
        page_rules.check_sections(content, bucket, result)

        # 2. Check that owned files are referenced
        self._check_file_refs(content, bucket, result, evidence)

        # 3. Check for hallucinated file paths
        self._check_hallucinated_paths(content, bucket, result)

        # 4. Check references against assembled evidence when available
        self._check_evidence_backed_refs(content, bucket, evidence, result)

        # 5. Check symbol references against parsed symbols
        self._check_hallucinated_symbols(content, bucket, evidence, result)

        # 6. Check route/path claims for API and operations-heavy pages
        self._check_route_claims(content, bucket, result, evidence)

        # 7. Count mermaid diagrams
        result.mermaid_block_count = len(re.findall(r"```mermaid", content))

        # 7a. Check specialized evidence grounding
        grounding_rules.check_runtime_grounding(
            self.scan, content, bucket, evidence, result
        )
        grounding_rules.check_config_grounding(
            self.scan, content, bucket, evidence, result
        )
        grounding_rules.check_integration_grounding(
            self.scan, content, bucket, evidence, result
        )
        grounding_rules.check_flow_grounding(content, bucket, evidence, result)

        # 7b. Refuse unresolved placeholder sections in publishable docs
        page_rules.check_placeholder_sections(content, result)

        # 8. Minimum content check
        if result.word_count < 100:
            result.warnings.append("Very short page (<100 words) — may be incomplete")
            result.is_valid = False

        # 9. Check for required diagrams
        if bucket.required_diagrams and result.mermaid_block_count == 0:
            result.warnings.append(
                f"No Mermaid diagrams found but required: {', '.join(bucket.required_diagrams)}"
            )

        # 10. Check page contract
        page_rules.check_page_contract(content, bucket, result)

        # 11. Check overview grounding depth
        page_rules.check_overview_grounding(content, bucket, result)

        # 12. Warn on low citation coverage
        page_rules.check_citation_coverage(content, bucket, result)

        return result

    def _check_file_refs(
        self,
        content: str,
        bucket: DocBucket,
        result: ValidationResult,
        evidence: AssembledEvidence | None = None,
    ):
        """Check that at least some of the bucket's owned files are referenced.

        Only files the LLM actually received full source for are checked — files
        that were compressed to evidence cards are excluded from the coverage
        threshold because the LLM cannot be expected to cite paths it never saw
        in full.
        """
        if not bucket.owned_files:
            return

        # Scope the check to files the LLM actually received full source for.
        compressed_paths: set[str] = (
            evidence.compressed_file_paths
            if evidence is not None and evidence.compressed_file_paths
            else set()
        )
        checkable_files = [f for f in bucket.owned_files if f not in compressed_paths]
        if not checkable_files:
            # All files were compressed — the LLM had no full source to cite from.
            return

        content_lower = content.lower()
        referenced = 0
        for f in checkable_files:
            if f.lower() in content_lower:
                referenced += 1

        coverage = referenced / len(checkable_files)
        unreferenced = [f for f in checkable_files if f.lower() not in content_lower]

        hints = bucket.generation_hints or {}
        is_intro = hints.get("is_introduction_page") or bucket.section == "Start Here"
        strict_types = {"feature", "system", "runtime", "integration"}
        is_strict = (
            bucket.bucket_type in strict_types
            or hints.get("is_endpoint_family")
            or hints.get("include_endpoint_detail")
            or hints.get("include_runtime_context")
            or hints.get("include_integration_detail")
        )
        threshold = 0.4 if is_strict else 0.25

        if coverage < threshold and len(unreferenced) > 2:
            result.missing_file_refs = unreferenced[:5]
            compressed_note = (
                f"; {len(compressed_paths)} compressed files excluded"
                if compressed_paths
                else ""
            )
            result.warnings.append(
                f"Low file coverage: {referenced}/{len(checkable_files)} full-source files referenced "
                f"({coverage:.0%}; expected at least {threshold:.0%}{compressed_note})"
            )
            # Warning-only: low coverage almost always means the bucket is
            # oversized and most files were compressed out of the evidence
            # pack — retrying with the same compressed pack cannot fix it.
            # See docs/validator_demotions.md.
            _ = is_intro  # retained for future re-enable

    def _check_hallucinated_paths(
        self, content: str, bucket: "DocBucket", result: ValidationResult
    ):
        """Find file paths in backticks that don't exist in the repo.

        Thresholds are tightened by bucket type:
        - intro/overview pages: >3 allowed (they cite many files by name in passing)
        - feature/endpoint/system pages: >1 allowed (one is already a problem)
        - all others: >2 allowed
        Any violation marks the page invalid and triggers a retry.
        """
        # Match `path/to/file.ext` or `path/to/file.ext:123`
        refs = re.findall(
            r"`([a-zA-Z][a-zA-Z0-9_./-]*\.[a-zA-Z]{1,8})(?::\d+)?`", content
        )
        hallucinated = []
        for ref in refs:
            # Skip common non-path patterns
            if ref.startswith("http") or ref.startswith("www."):
                continue
            if "." not in ref.split("/")[-1]:
                continue
            # Check if it looks like a file path and doesn't exist
            if "/" in ref and ref not in self.known_files:
                if not (self.repo_root / ref).exists():
                    hallucinated.append(ref)

        if not hallucinated:
            return

        # Determine threshold by bucket type / generation hints
        hints = bucket.generation_hints or {}
        is_intro = hints.get("is_introduction_page") or bucket.section == "Start Here"
        is_strict = bucket.bucket_type in (
            "feature",
            "endpoint",
            "system",
        ) or hints.get("is_endpoint_ref")

        if is_intro:
            threshold = 3
        elif is_strict:
            threshold = 1
        else:
            threshold = 2

        if len(hallucinated) > threshold:
            result.hallucinated_paths = hallucinated[:10]
            result.warnings.append(
                f"{len(hallucinated)} potentially hallucinated file paths found "
                f"(threshold: {threshold} for {bucket.bucket_type} pages)"
            )
            result.is_valid = False

    def _check_evidence_backed_refs(
        self,
        content: str,
        bucket: DocBucket,
        evidence: AssembledEvidence | None,
        result: ValidationResult,
    ) -> None:
        if evidence is None or not evidence.evidence_file_paths:
            return

        referenced_files = set(
            re.findall(r"`([a-zA-Z][a-zA-Z0-9_./-]*\.[a-zA-Z]{1,8})(?::\d+)?`", content)
        )
        violations = sorted(
            ref
            for ref in referenced_files
            if ref in self.known_files and ref not in evidence.evidence_file_paths
        )
        if violations:
            result.out_of_evidence_refs = violations[:10]
            result.warnings.append(
                f"References files outside assembled evidence: {', '.join(violations[:4])}"
            )
            # Warning-only: out-of-evidence refs usually trace back to
            # bucket bloat (legitimate symbols the LLM picked up via cross-
            # file context), not invented files. _check_hallucinated_paths
            # still hard-fails for actually invented paths.
            # See docs/validator_demotions.md.

    def _check_hallucinated_symbols(
        self,
        content: str,
        bucket: DocBucket,
        evidence: AssembledEvidence | None,
        result: ValidationResult,
    ) -> None:
        """Flag symbol-like inline references that are not in bucket evidence."""
        known_symbols = self._known_symbols_for_bucket(bucket, evidence)
        if not known_symbols:
            return

        candidates: set[str] = set()
        for inline in re.findall(r"`([^`]+)`", content):
            if "\n" in inline or "/" in inline or "." in inline:
                continue
            token = inline.strip()
            if token.endswith("()"):
                token = token[:-2]
            if not self._looks_like_symbol_reference(token):
                continue
            if self._is_allowed_symbol_like_token(token, bucket):
                continue
            candidates.add(token)

        violations = sorted(token for token in candidates if token not in known_symbols)
        if not violations:
            return

        result.hallucinated_symbols = violations[:10]
        result.warnings.append(
            f"Potentially hallucinated symbols: {', '.join(result.hallucinated_symbols[:4])}"
        )
        # Warning-only: the known-symbols set excludes parameters, attributes,
        # imported names, dict keys, and language literals, so this check
        # false-positives often. File-path hallucinations (a much higher-impact
        # failure mode) are still hard-failed by _check_hallucinated_paths.

    def _known_symbols_for_bucket(
        self,
        bucket: DocBucket,
        evidence: AssembledEvidence | None,
    ) -> set[str]:
        file_scope = set(bucket.owned_files)
        if evidence is not None and evidence.evidence_file_paths:
            file_scope |= set(evidence.evidence_file_paths)
        symbols = set(bucket.owned_symbols or [])
        for file_path in file_scope:
            parsed = self.scan.parsed_files.get(file_path)
            if not parsed:
                continue
            for symbol in parsed.symbols:
                if symbol.name:
                    symbols.add(symbol.name)
        for impact in getattr(self.scan, "config_impacts", []) or []:
            key = (
                impact.get("key", "")
                if isinstance(impact, dict)
                else getattr(impact, "key", "")
            )
            if key:
                symbols.add(str(key))
        # For integration pages, also treat any symbol-like token that appears in
        # the integration context evidence as known-good. These are external SDK
        # symbols (e.g. S3Client, GupshupMessage) that are real but not in the
        # repo's parsed files — they should not be flagged as hallucinations.
        if evidence is not None and evidence.integration_context:
            for token in re.findall(
                r"\b([A-Za-z_][A-Za-z0-9_]{2,})\b", evidence.integration_context
            ):
                if self._looks_like_symbol_reference(token):
                    symbols.add(token)
        return symbols

    @staticmethod
    def _looks_like_symbol_reference(token: str) -> bool:
        if not token or len(token) > 80 or " " in token:
            return False
        return bool(
            re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", token)
            and (
                "_" in token
                or re.match(r"^[A-Z][A-Za-z0-9]*$", token)
                or re.search(r"[a-z][A-Z]", token)
            )
        )

    @staticmethod
    def _is_allowed_symbol_like_token(token: str, bucket: DocBucket) -> bool:
        if token.isupper():
            return True
        if token in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}:
            return True
        lower = token.lower()
        allowed = {
            "api",
            "json",
            "yaml",
            "http",
            "https",
            "url",
            "uri",
            "id",
            "uuid",
            "cli",
            "sql",
            "html",
            "css",
            "mdx",
            "docker",
            "makefile",
            "readme",
            "callout",
            "card",
            "tabs",
            "steps",
            "overview",
            "configuration",
            "environment",
        }
        if lower in allowed:
            return True
        bucket_text = " ".join(
            [bucket.title, bucket.slug, bucket.description, bucket.section]
        ).lower()
        return lower in bucket_text

    def _check_route_claims(
        self,
        content: str,
        bucket: DocBucket,
        result: ValidationResult,
        evidence: "AssembledEvidence | None" = None,
    ) -> None:
        if not self.known_route_paths:
            return

        hints = bucket.generation_hints or {}
        title_lower = bucket.title.lower()
        if not (
            hints.get("include_endpoint_detail")
            or hints.get("is_endpoint_ref")
            or hints.get("is_endpoint_family")
            or bucket.section == "API Reference"
            or "health" in title_lower
            or "deployment" in title_lower
            or "api" in title_lower
        ):
            return

        # Build the set of valid routes for this page: internal routes + any routes
        # that appear verbatim in the integration context evidence. The second set
        # covers external service API paths (e.g. WhatsApp /messages, AWS /putObject)
        # that the LLM received in evidence and is correct to reference.
        valid_routes = set(self.known_route_paths)
        if evidence is not None and evidence.integration_context:
            for token in re.findall(
                r"(\/[A-Za-z0-9{}_<>\-.:/~]+)", evidence.integration_context
            ):
                normalized = self._normalize_route_path(token)
                if normalized and not self._is_markup_path_noise(normalized):
                    valid_routes.add(normalized)

        candidate_tokens: list[str] = []
        for inline in re.findall(r"`([^`]+)`", content):
            candidate_tokens.extend(re.findall(r"(\/[A-Za-z0-9{}_<>\-.:/~]+)", inline))
        candidate_tokens.extend(
            re.findall(
                r"\b(?:GET|POST|PUT|PATCH|DELETE|OPTIONS|HEAD)\s+(\/[A-Za-z0-9{}_<>\-.:/~]+)",
                content,
                flags=re.IGNORECASE,
            )
        )

        candidates: set[str] = set()
        for token in candidate_tokens:
            route = self._normalize_route_path(token)
            if not route or self._is_markup_path_noise(route):
                continue
            tail = route.split("/")[-1]
            if "." in tail and "{" not in tail and "<" not in tail:
                continue
            candidates.add(route)

        unmatched = sorted(route for route in candidates if route not in valid_routes)
        if unmatched:
            result.unmatched_routes = unmatched[:10]
            result.warnings.append(
                f"Unmatched route/path claims: {', '.join(unmatched[:4])}"
            )
            # Warning-only: when a bucket owns cross-domain controllers
            # (planner over-merge), this fires on 10+ routes that are real
            # but foreign to the page topic. Fixing the planner is the
            # right cure, not a retry. See docs/validator_demotions.md.

    @staticmethod
    def _normalize_route_path(path: str) -> str:
        path = path.strip()
        if not path:
            return ""
        path = re.sub(r"^https?://[^/]+", "", path)
        if path.startswith("//"):
            path = re.sub(r"^//[^/]+", "", path)
        path = path.split("?", 1)[0].split("#", 1)[0]
        if not path.startswith("/"):
            path = "/" + path.lstrip("/")
        path = re.sub(r"/{2,}", "/", path)
        if path != "/" and path.endswith("/"):
            path = path[:-1]
        return path

    @staticmethod
    def _is_markup_path_noise(path: str) -> bool:
        if not path or path == "/":
            return True
        first = path.split("/", 2)[1]
        if not first:
            return True
        if first.endswith(">") and (
            first.lower().startswith("callout")
            or first.lower().startswith("card")
            or first.lower().startswith("accordion")
            or first.lower().startswith("steps")
            or first.lower().startswith("tabs")
        ):
            return True
        if path.count("/") == 1 and first and first[0].isupper() and "{" not in first:
            return True
        if first.startswith("<") and ">" not in first and ":" not in first:
            return True
        return False
