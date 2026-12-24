"""Batch planning, concurrent page generation, coverage and manifest checkpoints."""

from __future__ import annotations

import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
)

from ..llm import LLMClient
from ..plan_contract import bucket_output_path, validate_plan_contract
from ..output_safety import record_written_pages
from ..persistence.ledger import save_generation_ledger
from ..planner import DocBucket, DocPlan, RepoScan, tracked_bucket_files
from ..scanner import _build_import_lookup, _normalize_import
from .page_lifecycle import (
    MAX_RETRIES as MAX_RETRIES,
)
from .page_lifecycle import (
    RATE_LIMIT_BACKOFF as RATE_LIMIT_BACKOFF,
)
from .page_lifecycle import (
    GenerationResult,
    PageWorker,
)
from .page_prompt import PageGenerator as PageGenerator

console = Console()

# Rate limiting constants — tuned for provisioned providers (Azure PTU, etc.)
# Override via .deepdoc.yaml: batch_size, max_parallel_workers
BATCH_SIZE = 10
RATE_LIMIT_PAUSE = 0.5  # seconds between batches (Azure rarely 429s within quota)
MAX_PARALLEL_WORKERS = 6  # LLM concurrency — safe for most Azure/OpenAI deployments


@dataclass
class GenerationSummary:
    """Aggregate summary for a generation run."""

    attempted: int = 0
    succeeded: int = 0
    failed: int = 0
    skipped: int = 0
    invalid: int = 0
    degraded: int = 0
    warnings_total: int = 0
    failed_slugs: list[str] = field(default_factory=list)
    invalid_slugs: list[str] = field(default_factory=list)
    degraded_slugs: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.failed == 0 and self.invalid == 0 and self.degraded == 0:
            return "success"
        return "partial" if self.succeeded > 0 else "failed"


def summarize_generation_results(results: list[GenerationResult]) -> GenerationSummary:
    """Summarize successful, failed, and skipped generation results."""

    summary = GenerationSummary(attempted=len(results))
    for result in results:
        if result.error:
            summary.failed += 1
            summary.failed_slugs.append(result.bucket.slug)
        elif result.content:
            summary.succeeded += 1
            validation = getattr(result, "validation", None)
            if validation:
                summary.warnings_total += len(validation.warnings)
                if not validation.is_valid:
                    summary.invalid += 1
                    summary.invalid_slugs.append(result.bucket.slug)
            if getattr(result, "degraded", False):
                summary.degraded += 1
                summary.degraded_slugs.append(result.bucket.slug)
        else:
            summary.skipped += 1
    return summary


def _coverage_entry(
    documented: int,
    total: int,
    uncovered: list[str],
) -> dict[str, Any]:
    percent = round((documented / total) * 100.0, 2) if total else 100.0
    return {
        "documented": documented,
        "total": total,
        "percent": percent,
        "uncovered": uncovered[:10],
    }


class BucketGenerationEngine(PageWorker):
    """Orchestrates parallel generation of all bucket pages with evidence assembly,
    single-pass generation, validation, post-processing, and graceful degradation.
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
        super().__init__(repo_root, cfg, llm, scan, plan, output_dir)
        self.contract_plan = plan
        self.max_workers = cfg.get("max_parallel_workers", MAX_PARALLEL_WORKERS)
        self.batch_size = cfg.get("batch_size", BATCH_SIZE)
        self.rate_limit_pause = cfg.get("rate_limit_pause", RATE_LIMIT_PAUSE)
        self.coverage_report: dict[str, Any] = {}
        self.local_dev_warnings: list[str] = []
        self._import_lookup = _build_import_lookup(set(self.scan.file_summaries.keys()))

    def generate_all(
        self, force: bool = False, retry: set[str] | None = None
    ) -> list[GenerationResult]:
        """Generate all pages. Returns results for each bucket.

        Strategy:
        - Sort buckets by priority
        - Within each priority group, generate pages in parallel
        - Apply rate limiting between batches
        - Validate and post-process each result

        ``retry`` names pages to write even when their sources are unchanged.
        """
        retry = retry or set()
        results_by_slug: dict[str, GenerationResult] = {}
        validate_plan_contract(self.contract_plan)
        buckets = sorted(self.plan.buckets, key=lambda b: b.priority)

        # Pre-build sitemap context (shared across all pages)
        sitemap_by_slug = self._precompute_sitemaps()

        total = len(buckets)
        generated_count = 0
        failed_count = 0
        stub_slugs: list[str] = []  # track pages that fell back to stubs

        from ..manifest import Manifest

        _manifest = Manifest(self.output_dir)
        checkpoint_pages = max(1, int(self.cfg.get("manifest_checkpoint_pages", 10)))
        checkpoint_seconds = max(
            1.0,
            float(self.cfg.get("manifest_checkpoint_seconds", 15.0)),
        )
        pending_manifest_pages = 0
        unsaved: list[GenerationResult] = []
        last_manifest_save = time.monotonic()

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            console=console,
        ) as progress:
            task = progress.add_task("Generating pages...", total=total)

            futures = {}
            submitted = 0
            with ThreadPoolExecutor(max_workers=max(1, self.max_workers)) as executor:
                for bucket_index, bucket in enumerate(buckets):
                    progress.update(
                        task, description=f"[dim]Queuing {bucket.title}...[/dim]"
                    )

                    if (
                        not force
                        and bucket.slug not in retry
                        and not self._bucket_is_stale(bucket, _manifest)
                    ):
                        results_by_slug[bucket.slug] = GenerationResult(
                            bucket=bucket,
                            content=None,
                        )
                        progress.advance(task)
                        continue

                    future = executor.submit(
                        self._generate_one,
                        bucket,
                        sitemap_by_slug.get(bucket.slug, ("", "")),
                    )
                    futures[future] = bucket
                    submitted += 1
                    if (
                        self.rate_limit_pause > 0
                        and submitted % self.batch_size == 0
                        and bucket_index < total - 1
                    ):
                        time.sleep(self.rate_limit_pause)

                for future in as_completed(futures):
                    bucket = futures[future]
                    try:
                        result = future.result()
                        results_by_slug[bucket.slug] = result
                        if result.content is not None:
                            page = self.output_dir / bucket_output_path(bucket)
                            record_written_pages(
                                self.repo_root, self.output_dir, {page}
                            )

                        if result.error:
                            failed_count += 1
                            console.print(
                                f"  [red]✗[/red] [bold]{bucket.title}[/bold]: {result.error}"
                            )
                            if "stub" in (result.error or "").lower():
                                stub_slugs.append(bucket.slug)
                        elif result.content:
                            generated_count += 1
                            word_count = len(result.content.split())
                            v = result.validation
                            warnings = ""
                            if v and v.warnings:
                                warnings = (
                                    f" [yellow]⚠ {len(v.warnings)} warning(s)[/yellow]"
                                )
                            if result.degraded:
                                warnings += " [yellow]degraded[/yellow]"
                            if v and not v.is_valid:
                                warnings += " [red]invalid[/red]"
                            diagrams = f" {v.mermaid_block_count}🔀" if v else ""
                            console.print(
                                f"  [green]✓[/green] [bold]{bucket.title}[/bold] "
                                f"[dim]({bucket.bucket_type} · "
                                f"{len(bucket.owned_files)} files · "
                                f"~{word_count} words{diagrams} · "
                                f"{result.elapsed_seconds:.1f}s)[/dim]{warnings}"
                            )
                            self._checkpoint_manifest(_manifest, result)
                            unsaved.append(result)
                            pending_manifest_pages += 1
                            if (
                                pending_manifest_pages >= checkpoint_pages
                                or time.monotonic() - last_manifest_save
                                >= checkpoint_seconds
                            ):
                                self._save_progress(_manifest, unsaved)
                                pending_manifest_pages = 0
                                last_manifest_save = time.monotonic()
                    except Exception as e:
                        failed_count += 1
                        results_by_slug[bucket.slug] = GenerationResult(
                            bucket=bucket,
                            error=str(e),
                        )
                        console.print(
                            f"  [red]✗[/red] [bold]{bucket.title}[/bold]: {e}"
                        )

                    progress.advance(task)

        if pending_manifest_pages:
            self._save_progress(_manifest, unsaved)

        results = [
            results_by_slug[bucket.slug]
            for bucket in buckets
            if bucket.slug in results_by_slug
        ]

        if failed_count > 0:
            console.print(f"[yellow]⚠ {failed_count} page(s) failed[/yellow]")

        console.print(f"[green]✓ Generated {generated_count}/{total} pages[/green]")

        # ── Stub page warning ─────────────────────────────────────────────
        # Collect stubs from all results (catches both LLM-failed stubs and
        # degraded pages that ended up as stubs after retry).
        all_stub_slugs = stub_slugs + [
            r.bucket.slug
            for r in results
            if r.error
            and "stub" in (r.error or "").lower()
            and r.bucket.slug not in stub_slugs
        ]
        if all_stub_slugs:
            console.print(
                Panel(
                    "[bold red]⚠  STUB PAGES DETECTED — DO NOT PUBLISH[/bold red]\n\n"
                    "The following pages failed to generate and contain stub content only.\n"
                    "They are marked with [bold]stub: true[/bold] in their frontmatter.\n\n"
                    + "\n".join(
                        f"  • [yellow]{slug}[/yellow]" for slug in all_stub_slugs
                    )
                    + "\n\n[dim]Run [bold]deepdoc generate[/bold] again to retry only these pages.[/dim]",
                    title="[red]Stub Pages",
                    border_style="red",
                )
            )

        self.local_dev_warnings = self._verify_local_dev_bucket()
        self.coverage_report = self._build_coverage_report(results)
        self._print_coverage_report(self.coverage_report)

        return results

    def _save_progress(self, manifest: Any, unsaved: list[GenerationResult]) -> None:
        """Record finished pages, so that an interrupted run can continue."""
        manifest.save()
        save_generation_ledger(
            unsaved,
            self.repo_root,
            self.output_dir,
            file_content_hashes=getattr(self.scan, "file_content_hashes", {}),
        )
        unsaved.clear()

    def _verify_local_dev_bucket(self) -> list[str]:
        setup_signals = [
            path
            for path in self.scan.file_summaries
            if any(
                token in path.lower()
                for token in (
                    "dockerfile",
                    "docker-compose",
                    "makefile",
                    ".env",
                    "package.json",
                    "requirements",
                    "pyproject.toml",
                    "settings",
                    "config",
                )
            )
        ]
        if not setup_signals:
            return []
        bucket = next(
            (b for b in self.plan.buckets if b.slug == "local-development-setup"),
            None,
        )
        warnings: list[str] = []
        if bucket is None:
            warnings.append("Missing Start Here local-development-setup page")
            return warnings
        if bucket.section != "Start Here":
            warnings.append("local-development-setup is not in the Start Here section")
        tracked = set(bucket.owned_files) | set(bucket.artifact_refs)
        if not tracked.intersection(setup_signals):
            warnings.append(
                "local-development-setup has no setup/config evidence files attached"
            )
        if warnings:
            console.print(
                "[yellow]⚠ Local development setup verification: "
                + "; ".join(warnings)
                + "[/yellow]"
            )
        return warnings

    def _build_coverage_report(
        self,
        results: list[GenerationResult],
    ) -> dict[str, Any]:
        generated_text = "\n".join(result.content or "" for result in results)
        generated_lower = generated_text.lower()

        endpoints = self.scan.published_api_endpoints
        documented_endpoints: list[str] = []
        undocumented_endpoints: list[str] = []
        for endpoint in endpoints:
            method = str(endpoint.get("method", "")).upper()
            path = str(endpoint.get("path", ""))
            label = f"{method} {path}".strip()
            if path and (
                path.lower() in generated_lower or label.lower() in generated_lower
            ):
                documented_endpoints.append(label)
            elif label:
                undocumented_endpoints.append(label)

        tracked_files = sorted(
            {
                file_path
                for bucket in self.plan.buckets
                for file_path in tracked_bucket_files(bucket)
            }
        )
        documented_files = [
            file_path
            for file_path in tracked_files
            if file_path.lower() in generated_lower
        ]
        undocumented_files = [
            file_path
            for file_path in tracked_files
            if file_path not in documented_files
        ]

        public_symbols = sorted(self._public_symbol_names())
        referenced_symbols = [
            name
            for name in public_symbols
            if re.search(rf"`?{re.escape(name)}(?:\(\))?`?", generated_text)
        ]
        unreferenced_symbols = [
            name for name in public_symbols if name not in referenced_symbols
        ]

        report = {
            "api_endpoints": _coverage_entry(
                len(documented_endpoints),
                len(endpoints),
                undocumented_endpoints,
            ),
            "source_files": _coverage_entry(
                len(documented_files),
                len(tracked_files),
                undocumented_files,
            ),
            "public_symbols": _coverage_entry(
                len(referenced_symbols),
                len(public_symbols),
                unreferenced_symbols,
            ),
        }
        if self.local_dev_warnings:
            report["local_dev_warnings"] = self.local_dev_warnings
        return report

    def _public_symbol_names(self) -> set[str]:
        names: set[str] = set()
        for parsed in self.scan.parsed_files.values():
            for symbol in parsed.symbols:
                name = symbol.name
                if not name or name.startswith("_"):
                    continue
                names.add(name)
        return names

    def _print_coverage_report(self, report: dict[str, Any]) -> None:
        if not report:
            return
        lines = ["[bold]Coverage Report[/bold]"]
        for label, key in (
            ("API endpoints", "api_endpoints"),
            ("Source files", "source_files"),
            ("Public symbols", "public_symbols"),
        ):
            entry = report.get(key, {})
            lines.append(
                f"  {label}: [cyan]{entry.get('documented', 0)}/"
                f"{entry.get('total', 0)}[/cyan] documented "
                f"({entry.get('percent', 100.0):.0f}%)"
            )
            uncovered = entry.get("uncovered", [])
            if uncovered:
                lines.append(
                    "    [yellow]Uncovered:[/yellow] "
                    + ", ".join(f"`{item}`" for item in uncovered[:10])
                )
        if report.get("local_dev_warnings"):
            lines.append(
                "  [yellow]Local setup warnings:[/yellow] "
                + "; ".join(report["local_dev_warnings"])
            )
        console.print(
            Panel("\n".join(lines), title="DeepDoc Quality", border_style="cyan")
        )

    # ── Helpers ──────────────────────────────────────────────────────────

    def _precompute_sitemaps(self) -> dict[str, tuple[str, str]]:
        """Pre-build sitemap + dependency context for each bucket slug."""
        result: dict[str, tuple[str, str]] = {}

        # Build sitemap by section
        for bucket in self.plan.buckets:
            sitemap = self._build_sitemap_for(bucket.slug)
            deps = self._build_dependency_links_for(bucket)
            result[bucket.slug] = (sitemap, deps)

        return result

    def _bucket_url(self, b: DocBucket) -> str:
        """Return the site URL for a bucket, respecting endpoint_ref /api/* routing."""
        hints = b.generation_hints or {}
        if hints.get("is_introduction_page"):
            return "/"
        if self.scan.has_openapi and (
            hints.get("is_endpoint_ref")
            or hints.get("prompt_style") == "endpoint_ref"
            or b.bucket_type == "endpoint_ref"
        ):
            return f"/api/{b.slug}"
        return f"/{b.slug}"

    def _build_sitemap_for(self, current_slug: str) -> str:
        """Build formatted sitemap ordered by nav_structure, excluding current page."""
        slug_to_bucket = {
            b.slug: b for b in self.plan.buckets if b.slug != current_slug
        }
        lines: list[str] = []
        seen: set[str] = set()

        for section, entries in self.plan.nav_structure.items():
            section_lines: list[str] = []
            for entry in entries:
                item_slugs: list[str] = []
                if isinstance(entry, dict):
                    item_slugs.append(entry["parent_slug"])
                    item_slugs.extend(entry.get("children", []))
                else:
                    item_slugs.append(entry)
                for slug in item_slugs:
                    b = slug_to_bucket.get(slug)
                    if not b:
                        continue
                    seen.add(slug)
                    page_path = self._bucket_url(b)
                    key_files = ", ".join(f"`{f}`" for f in b.owned_files[:4])
                    if len(b.owned_files) > 4:
                        key_files += f" +{len(b.owned_files) - 4} more"
                    section_lines.append(
                        f"- [{b.title}]({page_path}) — {b.description}"
                    )
                    if key_files:
                        section_lines.append(f"  *Covers: {key_files}*")
            if section_lines:
                lines.append(f"**{section}**")
                lines.extend(section_lines)

        # Buckets not referenced by nav_structure — group by section
        orphans_by_section: dict[str, list] = defaultdict(list)
        for slug, b in slug_to_bucket.items():
            if slug not in seen:
                orphans_by_section[b.section or "Other"].append(b)
        for section, orphan_buckets in orphans_by_section.items():
            lines.append(f"**{section}**")
            for b in orphan_buckets:
                lines.append(f"- [{b.title}]({self._bucket_url(b)}) — {b.description}")

        return "\n".join(lines) if lines else "(no other pages)"

    def _build_dependency_links_for(self, bucket: DocBucket) -> str:
        """Build dependency links from explicit depends_on + import analysis."""
        slug_to_bucket = {b.slug: b for b in self.plan.buckets}
        related: dict[str, DocBucket] = {}
        bucket_files = set(bucket.owned_files)

        # Explicit depends_on
        for dep_slug in bucket.depends_on:
            if dep_slug in slug_to_bucket and dep_slug != bucket.slug:
                related[dep_slug] = slug_to_bucket[dep_slug]

        # Import-based: find buckets whose files are imported by this bucket's files.
        # Uses the pre-built import lookup (O(imports) per file) instead of scanning
        # all repo files for each import string.
        file_to_buckets: dict[str, list[DocBucket]] = defaultdict(list)
        for b in self.plan.buckets:
            for f in b.owned_files:
                file_to_buckets[f].append(b)

        for src_file in bucket.owned_files[:15]:
            parsed = self.scan.parsed_files.get(src_file)
            if not parsed or not parsed.imports:
                continue
            for imp in parsed.imports:
                for hint in _normalize_import(imp):
                    key = hint.replace(".", "/").lower().strip("/")
                    if not key:
                        continue
                    matched_files = self._import_lookup.get(key, set())
                    if len(matched_files) > 5:
                        continue  # ambiguous — too many matches to be useful
                    for matched_file in matched_files:
                        for linked_bucket in file_to_buckets.get(matched_file, []):
                            if linked_bucket.slug != bucket.slug:
                                related[linked_bucket.slug] = linked_bucket

        # Strong overlap-based links for database/runtime/interface pages
        for candidate in self.plan.buckets:
            if candidate.slug == bucket.slug:
                continue
            hints = candidate.generation_hints or {}
            if not (
                hints.get("is_database_overview")
                or hints.get("is_database_group")
                or hints.get("is_runtime_overview")
                or hints.get("runtime_group_kind")
                or hints.get("prompt_style") == "graphql"
            ):
                continue
            if bucket_files & set(candidate.owned_files):
                related[candidate.slug] = candidate

        if not related:
            return ""

        lines = [
            "**Dependency Links** (pages this module imports from — MUST link to these):"
        ]
        for b in related.values():
            lines.append(f"- [{b.title}]({self._bucket_url(b)}) — {b.description}")

        return "\n".join(lines)

    def _bucket_is_stale(self, bucket: DocBucket, manifest: Any = None) -> bool:
        """Check if any source file for this bucket has changed since last generation."""
        from ..manifest import Manifest

        if manifest is None:
            manifest = Manifest(self.output_dir)

        output_path = bucket_output_path(bucket)
        if not (self.output_dir / output_path).exists():
            return True

        for src_file in tracked_bucket_files(bucket):
            try:
                current_hash = self._source_hash(src_file)
                if current_hash is None:
                    continue
                if manifest.is_doc_stale(src_file, current_hash, output_path):
                    return True
            except Exception:
                return True
        return False

    def _source_hash(self, src_file: str) -> str | None:
        cached = self.scan.file_content_hashes.get(src_file)
        if cached:
            return cached
        src_path = self.repo_root / src_file
        if not src_path.exists():
            return None
        try:
            from ..manifest import file_hash as compute_hash

            content = src_path.read_text(encoding="utf-8", errors="replace")
            return compute_hash(content)
        except Exception:
            return None

    def _checkpoint_manifest(self, manifest: Any, result: "GenerationResult") -> None:
        """Write the manifest for one completed page so a cancelled run can resume."""
        try:
            for src_file in tracked_bucket_files(result.bucket):
                content_hash = self._source_hash(src_file)
                if content_hash:
                    manifest.update(
                        src_file,
                        content_hash,
                        bucket_output_path(result.bucket),
                    )
        except Exception:
            pass
