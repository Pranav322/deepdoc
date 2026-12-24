"""Single-page generation, quality retries, degradation and provenance."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rich.console import Console

from .. import __version__ as DEEPDOC_VERSION
from ..llm import LLMClient, PromptBudget, is_retryable_llm_error
from ..openapi import parse_openapi_spec, spec_to_context_string
from ..output_safety import write_generated_page
from ..plan_contract import bucket_output_path, page_status
from ..planner import DocBucket, DocPlan, RepoScan, tracked_bucket_files
from ..prompts import SYSTEM_V2, length_range, word_limit
from .claims import ClaimExtractor, ClaimValidation, ClaimValidator
from .evidence import AssembledEvidence, EvidenceAssembler
from .page_prompt import PageGenerator
from .post_processors import (
    build_internal_doc_link_maps,
    fix_bare_language_markers,
    fix_bare_mermaid_fences,
    fix_diagram_paths,
    fix_file_references,
    fix_frontmatter_description,
    fix_mermaid_diagrams,
    inject_source_citations,
    inject_source_files_disclosure,
    normalize_explanatory_lines_outside_fences,
    normalize_html_code_blocks,
    repair_dangling_plain_fences,
    repair_internal_doc_links,
    repair_unbalanced_code_fences,
    strip_leaked_provenance_fields,
)
from .route_text import claims_in, remove_routes, without_empty_sections
from .routes import replace_routes, shared_words
from .validation import PageValidator, ValidationResult
from .wording import drop_evidence_talk

console = Console()

RATE_LIMIT_BACKOFF = 3.0  # initial backoff on 429; doubles each retry
MAX_RETRIES = 3
_MAX_DIFF_CHARS = 40_000


@dataclass
class GenerationResult:
    """Result of generating a single page."""

    bucket: DocBucket
    content: str | None = None
    validation: ValidationResult | None = None
    error: str | None = None
    elapsed_seconds: float = 0.0
    retries: int = 0
    degraded: bool = False


def _validation_reason(v: "ValidationResult") -> str:
    """Return a compact one-liner explaining why validation failed."""
    parts: list[str] = []
    if v.missing_sections:
        parts.append(f"missing sections: {', '.join(v.missing_sections[:3])}")
    if v.missing_file_refs:
        parts.append(f"uncited files: {', '.join(v.missing_file_refs[:3])}")
    if v.hallucinated_paths:
        parts.append(f"hallucinated paths: {', '.join(v.hallucinated_paths[:2])}")
    if v.hallucinated_symbols:
        parts.append(f"hallucinated symbols: {', '.join(v.hallucinated_symbols[:2])}")
    if v.placeholder_sections:
        parts.append(f"placeholder text in: {', '.join(v.placeholder_sections[:2])}")
    if v.unmatched_routes:
        parts.append(f"unmatched routes: {len(v.unmatched_routes)}")
    if v.missing_integrations:
        parts.append(f"missing integrations: {', '.join(v.missing_integrations[:2])}")
    if v.word_count < 100:
        parts.append(f"too short ({v.word_count} words)")
    if not parts and v.warnings:
        parts.append(v.warnings[0])
    return "; ".join(parts) if parts else "validation failed"


def _merge_frontmatter_fields(content: str, fields: dict[str, Any]) -> str:
    """Merge generated provenance fields without dropping existing frontmatter."""
    if not content:
        content = ""
    stripped = content.lstrip()
    prefix = content[: len(content) - len(stripped)]
    body = stripped
    existing_lines: list[str] = []
    if stripped.startswith("---"):
        lines = stripped.splitlines()
        try:
            end_idx = lines.index("---", 1)
        except ValueError:
            end_idx = -1
        if end_idx > 0:
            existing_lines = lines[1:end_idx]
            body = "\n".join(lines[end_idx + 1 :]).lstrip()

    managed = set(fields)
    kept = [
        line for line in existing_lines if line.strip().split(":", 1)[0] not in managed
    ]
    merged = ["---", *kept]
    for key, value in fields.items():
        if isinstance(value, list):
            if value:
                merged.append(f"{key}:")
                merged.extend(f"  - {json.dumps(item)}" for item in value)
            else:
                merged.append(f"{key}: []")
        else:
            merged.append(f"{key}: {json.dumps(value)}")
    merged.append("---")
    return prefix + "\n".join(merged) + "\n\n" + body


def _published_body(doc_path: Path) -> str:
    """The published page without what DeepDoc adds around the model's text."""
    if not _holds_a_page(doc_path):
        return ""
    text = doc_path.read_text(encoding="utf-8", errors="replace")
    text = re.sub(r"\A\s*---\n.*?\n---\n", "", text, count=1, flags=re.DOTALL)
    text = re.sub(
        r"<details>\s*<summary>Relevant source files</summary>.*?</details>\n*",
        "",
        text,
        count=1,
        flags=re.DOTALL,
    )
    # Citation links are added again for the new commit.
    return re.sub(
        r"\[(`[^`\n]+`)\]\(https://github\.com/[^)\s]+/blob/[^)\s]+\)", r"\1", text
    ).strip()


def _holds_a_page(doc_path: Path) -> bool:
    """True when a real page, rather than a stub, is already published there."""
    try:
        text = doc_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return page_status(text) != "stub"


class PageWorker:
    """Generate one bucket using the shared scan, evidence indexes and link maps.

    All per-attempt state stays local so parallel workers can use the same
    initialized instance. Batch scheduling and manifest writes belong to the engine.
    """

    def __init__(
        self,
        repo_root: Path,
        cfg: dict[str, Any],
        llm: LLMClient,
        scan: RepoScan,
        plan: DocPlan,
        output_dir: Path,
    ):
        self.repo_root = repo_root
        self.cfg = cfg
        self.llm = llm
        self.scan = scan
        self.plan = plan
        self.output_dir = output_dir
        # Updates edit the published page. Full runs write every page from scratch.
        self.revise_published = False
        # Commit the published pages describe, to show the model what changed since.
        self.revise_since = ""
        budget = getattr(llm, "prompt_budget", None)
        self.assembler = EvidenceAssembler(
            repo_root,
            scan,
            plan,
            cfg,
            persistent_index=self._load_persistent_index(repo_root, cfg),
            prompt_budget=budget if isinstance(budget, PromptBudget) else None,
        )
        self.generator = PageGenerator(llm, cfg, repo_root)
        self.validator = PageValidator(repo_root, scan)
        self.claim_extractor = ClaimExtractor()
        try:
            from ..repo_model import build_repo_model_from_scan

            self._repo_model = build_repo_model_from_scan(scan, str(repo_root))
        except Exception:
            self._repo_model = None
        self.claim_validator = (
            ClaimValidator(scan, self._repo_model, self.assembler.route_index)
            if self._repo_model
            else None
        )
        self._repo_file_paths = set(self.scan.file_summaries.keys())
        self._openapi_context = self._precompute_openapi_context()
        self._doc_pages = self._planned_doc_pages()
        (
            self._valid_doc_urls,
            self._doc_title_to_url,
            self._doc_alias_map,
        ) = build_internal_doc_link_maps(self._doc_pages)

    def _precompute_openapi_context(self) -> str:
        """Parse all available OpenAPI specs, accumulating up to 6 000 chars."""
        if not self.scan.has_openapi:
            return ""
        spec_count = len(self.scan.openapi_paths)
        per_spec_limit = max(2000, min(4000, 6000 // max(1, spec_count)))
        parts: list[str] = []
        total = 0
        for spec_path in self.scan.openapi_paths:
            spec = parse_openapi_spec(self.repo_root / spec_path)
            if spec:
                # Supplemental context only: a malformed spec must not abort the run.
                try:
                    rendered = spec_to_context_string(spec)[:per_spec_limit]
                except Exception:
                    continue
                chunk = f"\n## OpenAPI Spec ({spec_path}):\n{rendered}"
                parts.append(chunk)
                total += len(chunk)
                if total >= 6000:
                    break
        return "\n".join(parts)

    def _load_persistent_index(
        self, repo_root: Path, cfg: dict[str, Any]
    ) -> Any | None:
        """Open a PersistentIndex if the config allows and the DB exists.

        Returns None when the index isn't available — evidence assembly falls
        back to RepoScan dicts transparently.
        """
        if not cfg.get("scan", {}).get("persistent_index", True):
            return None
        db_path = repo_root / ".deepdoc" / "index.db"
        if not db_path.is_file():
            return None
        try:
            from ..persistent_index import PersistentIndex

            return PersistentIndex(repo_root)
        except Exception:
            return None

    def _planned_doc_pages(self) -> list[tuple[str, str]]:
        """Return planned titles mapped to their eventual site URLs."""
        pages: list[tuple[str, str]] = []
        for bucket in self.plan.buckets:
            hints = bucket.generation_hints or {}
            if hints.get("is_introduction_page"):
                url = "/"
            elif self.scan.has_openapi and (
                hints.get("is_endpoint_ref")
                or hints.get("prompt_style") == "endpoint_ref"
                or bucket.bucket_type == "endpoint_ref"
            ):
                url = f"/api/{bucket.slug}"
            else:
                url = f"/{bucket.slug}"
            pages.append((bucket.title, url))
        return pages

    def _generate_one(
        self,
        bucket: DocBucket,
        sitemap_deps: tuple[str, str],
    ) -> GenerationResult:
        """Generate, validate, and post-process a single bucket page.

        This runs in a thread pool worker.
        """
        start = time.time()
        sitemap_context, dependency_links = sitemap_deps

        try:
            # Step 1: Assemble evidence
            telemetry = getattr(self.llm, "telemetry", None)
            evidence_span = (
                telemetry.span("generation.evidence")
                if telemetry is not None
                else nullcontext()
            )
            with evidence_span:
                evidence = self.assembler.assemble(bucket)
            if telemetry is not None:
                telemetry.counter("evidence.characters", evidence.total_evidence_chars)
                telemetry.counter("evidence.files_raw", evidence.files_included_raw)
                telemetry.counter(
                    "evidence.files_compressed", evidence.files_compressed
                )
                telemetry.counter(
                    "evidence.trimmed_contexts", len(evidence.trimmed_contexts)
                )
            degraded = False

            if evidence.files_compressed > 0:
                total_files = evidence.coverage_files_total
                console.print(
                    f'[yellow]⚠ bucket "{bucket.title}": '
                    f"{evidence.files_compressed} of {total_files} tracked files "
                    f"compressed into derived evidence cards[/yellow]"
                )

            # Step 2: Build OpenAPI context for endpoint pages
            openapi_context = ""
            hints = bucket.generation_hints or {}
            if hints.get("include_openapi") and self.scan.has_openapi:
                openapi_context = self._openapi_context

            # Step 3: Generate with retry
            source_lines = sum(
                self.scan.file_line_counts.get(path, 0) for path in bucket.owned_files
            )
            page_options = {
                "source_lines": source_lines,
                "previous_page": (
                    _published_body(self.output_dir / bucket_output_path(bucket))
                    if self.revise_published
                    else ""
                ),
                "source_changes": self._source_changes(bucket),
            }
            content = self._call_with_retry(
                evidence,
                sitemap_context,
                dependency_links,
                openapi_context,
                page_options=page_options,
            )

            # Step 4: Post-process
            content = self._clean(content, bucket)
            content = self._fix_routes(content, bucket, evidence)

            # Step 5: Validate
            validation_span = (
                telemetry.span("generation.validation")
                if telemetry is not None
                else nullcontext()
            )
            with validation_span:
                validation, claim_validation = self._validate_page(
                    content, bucket, evidence
                )

            # Step 5.5: One rewrite of a page that is far longer than it should be.
            limit = word_limit(
                bucket,
                source_lines,
                has_endpoints=bool(evidence.endpoints_detail),
                routes=len(evidence.routes),
            )
            words = len(content.split())
            if (
                validation.is_valid
                and words > limit
                and not page_options["previous_page"]
            ):
                shorter = self._shorten(
                    content, words, bucket, evidence, sitemap_context, source_lines
                )
                if shorter is not None:
                    content, validation, claim_validation = shorter

            # Step 6: Retry once on weak quality before degrading.
            if not validation.is_valid:
                quality_feedback = self._quality_feedback_to_instructions(validation)
                retry_reason = _validation_reason(validation)
                console.print(
                    f"  [dim]↺ {bucket.title}: quality retry ({retry_reason})...[/dim]"
                )
                try:
                    content = self._call_with_retry(
                        evidence,
                        sitemap_context,
                        dependency_links,
                        openapi_context,
                        quality_feedback=quality_feedback,
                        page_options=page_options,
                    )
                    content = self._clean(content, bucket)
                    validation_span = (
                        telemetry.span("generation.validation")
                        if telemetry is not None
                        else nullcontext()
                    )
                    with validation_span:
                        validation, claim_validation = self._validate_page(
                            content, bucket, evidence
                        )
                except Exception:
                    pass

            # Step 6.5: Full clean regeneration with structured failure context.
            # The Step 6 retry appended feedback as a footnote ("revise this").
            # If that didn't work, start completely fresh with the failure
            # context promoted to the TOP of the prompt so the LLM cannot ignore it.
            if not validation.is_valid:
                failure_prefix = self._build_failure_prefix(validation)
                retry_reason = _validation_reason(validation)
                try:
                    console.print(
                        f"  [dim]↺ {bucket.title}: full rewrite ({retry_reason})...[/dim]"
                    )
                    content = self._call_with_retry(
                        evidence,
                        sitemap_context,
                        dependency_links,
                        openapi_context,
                        failure_prefix=failure_prefix,
                        page_options=page_options,
                    )
                    content = self._clean(content, bucket)
                    validation_span = (
                        telemetry.span("generation.validation")
                        if telemetry is not None
                        else nullcontext()
                    )
                    with validation_span:
                        validation, claim_validation = self._validate_page(
                            content, bucket, evidence
                        )
                except Exception:
                    pass

            # Step 7: If validation still fails, apply text-only degradation fixes
            if not validation.is_valid:
                degraded = True
                content = self._apply_degradation_fixes(content, bucket, validation)
                # Re-validate after fixes
                validation, claim_validation = self._validate_page(
                    content, bucket, evidence
                )

            # Step 7.5: Rewrites may have brought back endpoints that do not exist.
            content = self._fix_routes(content, bucket, evidence)

            elapsed = time.time() - start

            # Step 8: Write to disk
            content = inject_source_citations(
                content,
                self._repo_file_paths,
                git_remote=self._git_remote(),
                commit_sha=self._git_commit_short(),
            )
            content = strip_leaked_provenance_fields(content)
            if evidence is not None and evidence.evidence_file_paths:
                content = inject_source_files_disclosure(
                    content, sorted(evidence.evidence_file_paths)
                )
            validation, claim_validation = self._validate_page(
                content, bucket, evidence
            )
            content = self._add_provenance_frontmatter(
                content,
                bucket,
                validation,
                evidence,
                claim_validation=claim_validation,
            )

            doc_path = self.output_dir / bucket_output_path(bucket)
            write_generated_page(self.repo_root, self.output_dir, doc_path, content)
            if telemetry is not None:
                telemetry.counter(
                    "generation.page_bytes_written", len(content.encode("utf-8"))
                )

            if validation is not None and not validation.is_valid:
                console.print(
                    f"  [yellow]⚠ {bucket.title} still has validation issues after generation.[/yellow]"
                )

            return GenerationResult(
                bucket=bucket,
                content=content,
                validation=validation,
                elapsed_seconds=elapsed,
                degraded=degraded,
            )

        except Exception as e:
            elapsed = time.time() - start
            doc_path = self.output_dir / bucket_output_path(bucket)
            if _holds_a_page(doc_path):
                return GenerationResult(
                    bucket=bucket,
                    error=f"LLM failed, kept the previous version: {e}",
                    elapsed_seconds=elapsed,
                )
            # Graceful degradation: generate a stub page
            stub = self._generate_stub_page(bucket)
            stub = self._add_provenance_frontmatter(
                stub,
                bucket,
                None,
                None,
                status="stub",
            )
            write_generated_page(self.repo_root, self.output_dir, doc_path, stub)

            return GenerationResult(
                bucket=bucket,
                content=stub,
                error=f"LLM failed, wrote stub: {e}",
                elapsed_seconds=elapsed,
            )

    def _source_changes(self, bucket: DocBucket) -> str:
        """Diff of the page's own files since the published version."""
        if not self.revise_published or not self.revise_since or not bucket.owned_files:
            return ""
        try:
            diff = subprocess.run(
                [
                    "git",
                    "diff",
                    "--unified=2",
                    self.revise_since,
                    "HEAD",
                    "--",
                    *bucket.owned_files,
                ],
                cwd=self.repo_root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=True,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return ""
        if len(diff) > _MAX_DIFF_CHARS:
            diff = diff[:_MAX_DIFF_CHARS] + "\n(diff cut here)"
        return diff

    def _clean(self, content: str, bucket: DocBucket) -> str:
        """Repair Markdown, paths and links in a draft."""
        # The detectors' name for a handler without a name.
        content = re.sub(r"`inline_handler(?:\(\))?`", "inline function", content)
        content = without_empty_sections(drop_evidence_talk(content))
        for name in bucket.required_sections:
            # Plans name sections like "order_history", which is no heading for a reader.
            title = name.replace("_", " ").strip().capitalize()
            content = re.sub(
                rf"^(#+ ){re.escape(name)}[ \t]*$",
                rf"\g<1>{title}",
                content,
                flags=re.M,
            )
        content = fix_mermaid_diagrams(content)
        content = fix_diagram_paths(content, self.repo_root, self._repo_file_paths)
        content = fix_file_references(
            content, self.repo_root, self._repo_file_paths, bucket.owned_files
        )
        content = normalize_html_code_blocks(content)
        content = repair_unbalanced_code_fences(content)
        content = normalize_explanatory_lines_outside_fences(content)
        content = repair_dangling_plain_fences(content)
        content = fix_frontmatter_description(content)
        content = fix_bare_language_markers(content)
        content = fix_bare_mermaid_fences(content)
        return repair_internal_doc_links(
            content, self._valid_doc_urls, self._doc_title_to_url, self._doc_alias_map
        )

    def _fix_routes(
        self, content: str, bucket: DocBucket, evidence: AssembledEvidence
    ) -> str:
        """Correct routes that do not exist, and remove the ones nothing matches."""
        index = self.assembler.route_index
        source = "\n".join(
            (
                evidence.source_context,
                evidence.integration_context,
                evidence.helper_context,
                self._openapi_context,
            )
        )
        invented = index.invented(content, source)
        if not invented:
            return content
        content = index.correct(content, invented)
        invented = index.invented(content, source)
        if invented:
            mapping = self._match_routes(content, invented, evidence)
            content = replace_routes(content, mapping)
            invented = index.invented(content, source)
        if invented:
            console.print(
                f"  [dim]{bucket.title}: removed {len(invented)} endpoint(s) that the code "
                f"does not have: {', '.join(invented[:4])}[/dim]"
            )
            content = remove_routes(content, invented, bucket.title)
        return content

    def _match_routes(
        self, content: str, invented: list[str], evidence: AssembledEvidence
    ) -> dict[str, str]:
        """Ask which real route each invented one stands for. May match none."""
        routes = evidence.routes or self.assembler.route_index.routes
        paths = {label: label.split(" ", 1)[1] for label in invented}
        # The list is cut for the prompt, so the likely ones come first.
        routes = sorted(
            (r for r in routes if any(shared_words(p, r) for p in paths.values())),
            key=lambda r: -max(shared_words(p, r) for p in paths.values()),
        )
        if not routes:
            return {}
        lines = [
            line.strip()[:300]
            for line in content.splitlines()
            if any(claim.label in invented for claim in claims_in(line))
        ]
        prompt = (
            "A documentation page names API routes that do not exist. Find the real route "
            "each one stands for. Go by the handler and by what the page says about it. "
            "Use null when no real route does the same thing. Reading, changing and "
            "deleting something are never the same thing.\n\n"
            "Wrong routes:\n" + "\n".join(f"- {x}" for x in invented[:40]) + "\n\n"
            "Where the page uses them:\n" + "\n".join(lines[:60]) + "\n\n"
            "Real routes:\n"
            + "\n".join(route.describe() for route in routes[:200])
            + '\n\nReturn only JSON such as {"GET /wrong": "GET /real/path", "POST /x": null}'
        )
        try:
            answer = re.search(
                r"\{.*\}", self.llm.complete(SYSTEM_V2, prompt), re.DOTALL
            )
            mapping = json.loads(answer[0]) if answer else {}
        except Exception:
            return {}
        # Models tend to pick the closest route even when it does something else, so the
        # real one must have every word of the wrong one: "/cache/orders" is not "/orders".
        real = {
            wrong: {
                # A route without a known method keeps the one the page uses.
                f"{wrong.split(' ', 1)[0]} {route.path}"
                if route.method == "ANY"
                else route.label
                for route in routes
                if shared_words(path, route) == 1
            }
            for wrong, path in paths.items()
        }
        return {
            wrong: label
            for wrong, label in mapping.items()
            if wrong in invented and isinstance(label, str) and label in real[wrong]
        }

    def _shorten(
        self,
        content: str,
        words: int,
        bucket: DocBucket,
        evidence: AssembledEvidence,
        sitemap_context: str,
        source_lines: int,
    ) -> tuple[str, ValidationResult, Any] | None:
        """Edit a valid but overlong page down. Return None to keep the original."""
        low, high = length_range(
            bucket,
            source_lines,
            has_endpoints=bool(evidence.endpoints_detail),
            routes=len(evidence.routes),
        )
        console.print(
            f"  [dim]↺ {bucket.title}: shortening {words} words to {high}...[/dim]"
        )
        prompt = (
            f"This page has {words} words. Edit it down to {low}-{high} words and return "
            "the whole page as Markdown.\n\n"
            "Keep what most readers came for: what it is, how to use it, and the "
            "behavior that would surprise them. Remove repetition, internals that "
            "matter only to someone changing that exact code, tables that restate the "
            "text, and sections with little to say. Add no new facts. Keep the exact "
            "file paths, links and code of everything that stays.\n\n"
            f"<page>\n{content}\n</page>"
        )
        try:
            shorter = self._clean(self.llm.complete(SYSTEM_V2, prompt), bucket)
            validation, claims = self._validate_page(shorter, bucket, evidence)
        except Exception:
            return None
        if not validation.is_valid or len(shorter.split()) >= words:
            return None
        return shorter, validation, claims

    def _call_with_retry(
        self,
        evidence: AssembledEvidence,
        sitemap_context: str,
        dependency_links: str,
        openapi_context: str,
        quality_feedback: str = "",
        failure_prefix: str = "",
        page_options: dict[str, Any] | None = None,
    ) -> str:
        """Call LLM with exponential backoff + jitter on transient errors."""
        import random

        for attempt in range(MAX_RETRIES):
            try:
                return self.generator.generate(
                    evidence,
                    sitemap_context,
                    dependency_links,
                    openapi_context,
                    quality_feedback=quality_feedback,
                    failure_prefix=failure_prefix,
                    **(page_options or {}),
                )
            except Exception as e:
                is_last = attempt == MAX_RETRIES - 1

                if is_retryable_llm_error(e):
                    if is_last:
                        raise
                    # Exponential backoff with jitter to avoid thundering herd
                    wait = min(
                        RATE_LIMIT_BACKOFF * (2**attempt) + random.uniform(0, 1.5), 20.0
                    )
                    telemetry = getattr(getattr(self, "llm", None), "telemetry", None)
                    if telemetry is not None:
                        telemetry.counter("llm.retries")
                        telemetry.counter("llm.backoff_seconds", wait)
                    rate_limiter = getattr(
                        getattr(self, "llm", None),
                        "rate_limiter",
                        None,
                    )
                    if rate_limiter is not None and getattr(
                        getattr(self, "llm", None),
                        "adaptive_backoff",
                        True,
                    ):
                        rate_limiter.penalize(wait)
                    console.print(
                        f"    [yellow]⏳ Transient error ({evidence.bucket.title}) — "
                        f"waiting {wait:.1f}s (attempt {attempt + 1}/{MAX_RETRIES})...[/yellow]"
                    )
                    time.sleep(wait)
                else:
                    raise
        raise RuntimeError(f"Max retries exceeded for {evidence.bucket.title}")

    # ── Graceful degradation ─────────────────────────────────────────────

    def _apply_degradation_fixes(
        self,
        content: str,
        bucket: DocBucket,
        validation: ValidationResult,
    ) -> str:
        """Attempt to fix validation failures without re-calling the LLM.

        Strategies:
        - Remove hallucinated paths
        - Add a notice if page is very short
        - Never fabricate completion markers for missing sections
        """
        # Fix 1: Remove hallucinated file paths (replace with just path, no line num)
        for path in validation.hallucinated_paths:
            # Drop "(`path:12`)" and leave the bare file name anywhere else.
            escaped = re.escape(path)
            content = re.sub(rf" ?\(`{escaped}(?::\d+)?`\)", "", content)
            content = re.sub(
                rf"`{escaped}(?::\d+)?`", f"`{path.rsplit('/', 1)[-1]}`", content
            )

        # Fix 2: Add a notice for very short pages
        if validation.word_count < 100:
            notice = (
                "\n\n> [!WARNING]\n"
                "> Little source was available for this page, so it may be incomplete.\n\n"
            )
            content = notice + content

        return content

    def _quality_feedback_to_instructions(
        self,
        validation: ValidationResult,
    ) -> str:
        """Translate validator warnings into direct LLM repair instructions."""
        instructions: list[str] = []
        if validation.missing_sections:
            instructions.append(
                "Add grounded content for these missing required sections: "
                + ", ".join(validation.missing_sections[:6])
            )
        if validation.placeholder_sections:
            instructions.append(
                "Replace every unresolved placeholder section with grounded prose; never emit TODO markers for: "
                + ", ".join(validation.placeholder_sections[:6])
            )
        if validation.missing_file_refs:
            instructions.append(
                "Reference these assigned source files where relevant; do not omit them: "
                + ", ".join(f"`{path}`" for path in validation.missing_file_refs[:6])
            )
        if validation.hallucinated_paths:
            instructions.append(
                "Remove every reference to these non-existent paths; do not guess replacements: "
                + ", ".join(f"`{path}`" for path in validation.hallucinated_paths[:6])
            )
        if validation.hallucinated_symbols:
            instructions.append(
                "Remove or correct these symbol names unless they appear exactly in evidence: "
                + ", ".join(f"`{name}`" for name in validation.hallucinated_symbols[:6])
            )
        if validation.out_of_evidence_refs:
            instructions.append(
                "Do not mention files outside this page's evidence scope: "
                + ", ".join(f"`{path}`" for path in validation.out_of_evidence_refs[:6])
            )
        if validation.unmatched_routes:
            instructions.append(
                "Remove or correct route claims that are not in scanned endpoint evidence: "
                + ", ".join(f"`{route}`" for route in validation.unmatched_routes[:6])
            )
            sample_valid = sorted(self.validator.known_route_paths)[:12]
            if sample_valid:
                instructions.append(
                    "Only reference these registered API routes (replace invented ones): "
                    + ", ".join(f"`{r}`" for r in sample_valid)
                )
            else:
                instructions.append(
                    "Remove route claims that are not registered in the scanned endpoint list."
                )
        for warning in validation.warnings[:8]:
            if warning and not any(warning in item for item in instructions):
                instructions.append(f"Address this validation issue: {warning}")
        return "\n".join(f"- {item}" for item in instructions[:10])

    def _build_failure_prefix(self, validation: ValidationResult) -> str:
        """Build a structured failure report to prepend at the TOP of the regeneration prompt.

        Unlike Step 6 which appends quality_feedback as a revision hint, this prefix is
        placed BEFORE all evidence so the LLM encounters it first and treats this call
        as a complete fresh generation, not a patch of a previous draft.
        """
        lines: list[str] = [
            "## ⚠ PREVIOUS GENERATION FAILED — COMPLETE REGENERATION REQUIRED",
            "",
            "The documentation page you are about to generate was already attempted once.",
            "That attempt was REJECTED by an automated validator. Do NOT revise a previous",
            "draft — write this page entirely from scratch using the evidence below.",
            "",
            "### Why the previous attempt was rejected:",
            "",
        ]

        if validation.missing_sections:
            lines.append(
                "**Missing required sections** (sections were either omitted or not populated):"
            )
            for s in validation.missing_sections[:8]:
                lines.append(f"  - {s}")
            lines.append(
                "  → You MUST include ALL required sections with grounded, non-placeholder content."
            )
            lines.append("")

        if validation.placeholder_sections:
            lines.append(
                "**Placeholder / TODO sections** (forbidden — page had unresolved stubs):"
            )
            for s in validation.placeholder_sections[:8]:
                lines.append(f"  - {s}")
            lines.append(
                "  → Replace every TODO/placeholder with real content drawn from evidence."
            )
            lines.append("")

        if validation.hallucinated_paths:
            lines.append(
                "**Hallucinated file paths** (paths referenced that do not exist in the repo):"
            )
            for p in validation.hallucinated_paths[:8]:
                lines.append(f"  - `{p}`")
            lines.append(
                "  → Only reference file paths that appear verbatim in the provided evidence."
            )
            lines.append("")

        if validation.missing_file_refs:
            lines.append(
                "**Missing file references** (assigned source files never mentioned):"
            )
            for p in validation.missing_file_refs[:8]:
                lines.append(f"  - `{p}`")
            lines.append(
                "  → Reference each assigned source file at least once where it is relevant."
            )
            lines.append("")

        if validation.hallucinated_symbols:
            lines.append(
                "**Hallucinated symbols** (function/class names not found in evidence):"
            )
            for sym in validation.hallucinated_symbols[:8]:
                lines.append(f"  - `{sym}`")
            lines.append(
                "  → Only name symbols that appear exactly in the provided source evidence."
            )
            lines.append("")

        if validation.unmatched_routes:
            lines.append(
                "**Unmatched API routes** (route claims not in scanned endpoint registry):"
            )
            for route in validation.unmatched_routes[:8]:
                lines.append(f"  - `{route}`")
            sample_valid = sorted(self.validator.known_route_paths)[:8]
            if sample_valid:
                lines.append(
                    "  → Registered routes you MAY reference: "
                    + ", ".join(f"`{r}`" for r in sample_valid)
                )
            else:
                lines.append("  → Remove all invented route claims.")
            lines.append("")

        if validation.out_of_evidence_refs:
            lines.append(
                "**Out-of-scope file references** (files outside this page's evidence boundary):"
            )
            for p in validation.out_of_evidence_refs[:8]:
                lines.append(f"  - `{p}`")
            lines.append(
                "  → Only discuss files that are explicitly part of this page's evidence set."
            )
            lines.append("")

        if validation.warnings:
            remaining = [
                w
                for w in validation.warnings[:8]
                if w
                and not any(
                    kw in w
                    for kw in (
                        "missing section",
                        "placeholder",
                        "hallucinated",
                        "route",
                        "out-of-scope",
                    )
                )
            ]
            if remaining:
                lines.append("**Additional validator warnings:**")
                for w in remaining[:6]:
                    lines.append(f"  - {w}")
                lines.append("")

        lines += [
            "### What you MUST do differently this time:",
            "",
            "1. Write the page COMPLETELY from scratch — do not patch or copy a previous draft.",
            "2. Include ALL required sections listed above, each with substantive grounded content.",
            "3. Reference ONLY file paths and symbol names that appear in the evidence below.",
            "4. Never emit TODO, placeholder, or stub text.",
            "5. Stay strictly within the evidence boundary provided — do not invent facts.",
            "",
            "---",
            "",
            "Now generate the complete, corrected page:",
            "",
        ]

        return "\n".join(lines)

    def _generate_stub_page(self, bucket: DocBucket) -> str:
        """Generate a minimal stub page when LLM generation completely fails.

        Stubs are marked with ``stub: true`` in their frontmatter so the site
        builder can render a visual warning in the sidebar, and so CI/CD checks
        can refuse to publish a site that still contains stubs.
        """
        files_list = "\n".join(f"- `{f}`" for f in bucket.owned_files[:20])
        more = (
            f"\n- ... and {len(bucket.owned_files) - 20} more"
            if len(bucket.owned_files) > 20
            else ""
        )

        deps = ""
        if bucket.depends_on:
            deps = "\n## Related Pages\n" + "\n".join(
                f"- [{slug}](/{slug})" for slug in bucket.depends_on
            )

        return f"""---
stub: true
title: "{bucket.title}"
---

# {bucket.title}

/// warning
This page could not be fully generated. It contains a file listing only.
Re-run `deepdoc generate` to retry.
///

## Description

{bucket.description}

## Source Files

{files_list}{more}
{deps}
"""

    def _validate_page(
        self,
        content: str,
        bucket: DocBucket,
        evidence: AssembledEvidence | None,
    ) -> tuple[ValidationResult, ClaimValidation | None]:
        """Validate page content and propagate claim integrity in memory."""
        validation = self.validator.validate(content, bucket, evidence)
        if self.claim_validator is None:
            return validation, None

        claim_validation = self.claim_validator.validate(
            self.claim_extractor.extract(content)
        )
        if not claim_validation.is_valid:
            validation.is_valid = False
            for error in claim_validation.errors:
                warning = f"[claims] {error}"
                if warning not in validation.warnings:
                    validation.warnings.append(warning)
        return validation, claim_validation

    def _add_provenance_frontmatter(
        self,
        content: str,
        bucket: DocBucket,
        validation: ValidationResult | None,
        evidence: AssembledEvidence | None,
        *,
        status: str | None = None,
        claim_validation: ClaimValidation | None = None,
    ) -> str:
        """Add or update DeepDoc provenance fields in MDX frontmatter."""
        status_value = status or (
            "valid" if validation is not None and validation.is_valid else "invalid"
        )
        evidence_files = (
            sorted(evidence.evidence_file_paths)
            if evidence is not None and evidence.evidence_file_paths
            else tracked_bucket_files(bucket)
        )
        evidence_records = self._build_page_evidence_records(evidence_files)
        fields: dict[str, Any] = {
            "deepdoc_generated_at": datetime.now(timezone.utc).isoformat(),
            "deepdoc_generated_commit": self._git_commit_short(),
            "deepdoc_generated_version": DEEPDOC_VERSION,
            "deepdoc_status": status_value,
            "deepdoc_evidence_files": evidence_files[:50],
            "deepdoc_evidence_records": evidence_records,
            "deepdoc_prereqs": bucket.depends_on,
        }
        if evidence is not None:
            fields.update(
                {
                    "deepdoc_evidence_budget_chars": evidence.evidence_budget_chars,
                    "deepdoc_evidence_chars_used": evidence.evidence_chars_used,
                    "deepdoc_evidence_trimmed": evidence.trimmed_contexts,
                    "deepdoc_prompt_input_tokens": evidence.prompt_input_tokens,
                    "deepdoc_prompt_tokens_estimated": evidence.prompt_tokens_estimated,
                    "deepdoc_prompt_omitted_contexts": evidence.prompt_omitted_contexts,
                }
            )
        if claim_validation is not None:
            fields["deepdoc_claims"] = {
                "total": claim_validation.total_claims,
                "grounded": claim_validation.grounded_claims,
                "ungrounded_routes": claim_validation.ungrounded_route_claims,
                "ungrounded_calls": claim_validation.ungrounded_call_claims,
                "hallucinated_files": claim_validation.hallucinated_files[:10],
                "is_valid": claim_validation.is_valid,
            }
            if claim_validation.errors:
                fields["deepdoc_claim_errors"] = claim_validation.errors
            if not claim_validation.is_valid:
                fields["deepdoc_status"] = "invalid"
        return _merge_frontmatter_fields(content, fields)

    def _build_page_evidence_records(
        self, evidence_files: list[str]
    ) -> list[dict[str, Any]]:
        """Build lightweight file evidence anchors for generated-page provenance."""
        records: list[dict[str, Any]] = []
        for idx, rel_path in enumerate(evidence_files[:50], start=1):
            path = self.repo_root / rel_path
            try:
                content = self.scan.file_contents.get(rel_path) or path.read_text(
                    encoding="utf-8", errors="replace"
                )
            except Exception:
                continue
            lines = content.splitlines()
            records.append(
                {
                    "id": f"E{idx}",
                    "file_path": rel_path,
                    "start_line": 1 if lines else 0,
                    "end_line": len(lines),
                    "snippet_hash": hashlib.sha256(
                        content.encode("utf-8", errors="replace")
                    ).hexdigest()[:16],
                    "source_kind": self.scan.source_kind_by_file.get(
                        rel_path, "unknown"
                    ),
                    "reason": "bucket evidence",
                }
            )
        return records

    def _git_remote(self) -> str:
        try:
            return subprocess.check_output(
                ["git", "remote", "get-url", "origin"],
                cwd=self.repo_root,
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        except Exception:
            return ""

    def _git_commit_short(self) -> str:
        try:
            return subprocess.check_output(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=self.repo_root,
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        except Exception:
            return "unknown"
