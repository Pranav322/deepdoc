"""Assemble ordered, budgeted evidence for a documentation page.

Keep collection, rendering and budgeting independent of the assembler and page workers.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..llm import PromptBudget
from ..parser.base import ParsedFile, Symbol
from ..planner import DocBucket, DocPlan, RepoScan, tracked_bucket_files
from ..scanner import _classify_file_role
from . import evidence_contexts as contexts
from .evidence_budget import evidence_limits, fit_contexts
from .evidence_format import FileEvidenceCard, SourceFormatter, format_compressed_cards
from .evidence_sources import SourceCollection, eligible_source, product_paths
from .routes import Route, RouteIndex


# Route handlers of one very large file that are shown with most of their code.
_MAX_HANDLERS = 20
# Share of the source budget for the handlers of an API page, and lines from each.
_HANDLER_SHARE = 0.5
_HANDLER_LINES = 60
_HANDLER_FACTS = 30
# Where a handler reads its input, fails or answers.
_HANDLER_FACT = re.compile(
    r"""\.get\(\s*['"]|\[\s*['"]\w+['"]\s*\]|get_param|\breq(?:uest)?\.(?:body|query|params)"""
    r"""|\braise\b|\bthrow\b|\babort\(|\bres(?:p|ponse)?\.\w+|\breturn\s+\S"""
)


@dataclass
class AssembledEvidence:
    """All evidence gathered for a single bucket, ready for prompt injection."""

    bucket: DocBucket
    source_context: str  # tiered source code
    endpoints_detail: str  # endpoint listing (for endpoint/feature buckets)
    integration_context: str  # integration identity info
    cluster_context: str  # giant-file cluster info
    artifact_context: str  # setup/deploy/test file content
    graph_context: str  # static edges for diagram seeds
    cross_ref_context: str  # which other buckets reference this one's files
    database_context: str = ""  # database/schema info for database-type buckets
    runtime_context: str = ""  # runtime/task/scheduler/realtime info
    plan_summary_context: str = ""  # repo-wide summary for introduction pages
    repo_docs_context: str = (
        ""  # secondary repo-authored docs context for overview/system pages
    )
    total_evidence_chars: int = 0
    compressed_cards_context: str = ""
    files_included_raw: int = 0
    files_compressed: int = 0
    compressed_file_paths: set[str] = field(default_factory=set)
    coverage_files_total: int = 0
    helper_context: str = ""  # resolved helper/utility function bodies
    flow_context: str = (
        ""  # call graph + flow evidence (entrypoints, chains, side effects)
    )
    evidence_file_paths: set[str] = field(default_factory=set)
    config_env_context: str = ""  # extracted env var names and config keys
    evidence_budget_chars: int = 0
    evidence_chars_used: int = 0
    trimmed_contexts: list[str] = field(default_factory=list)
    prompt_input_tokens: int = 0
    prompt_tokens_estimated: bool = False
    prompt_omitted_contexts: list[str] = field(default_factory=list)
    routes_context: str = ""  # real routes for pages that are not API reference
    routes: list[Route] = field(default_factory=list)  # what this page is about


class EvidenceAssembler:
    """Gathers and formats evidence for a single bucket from the full scan output.

    The assembler is bucket-type-aware: endpoint buckets get richer endpoint detail,
    integration buckets get integration identity context, etc.
    """

    # Total char budget for source context per page
    SOURCE_BUDGET = 200_000
    # How many chars to reserve for non-source evidence
    NON_SOURCE_BUDGET = 40_000
    # Soft target for compressed-card rendering before switching to compact mode
    COMPRESSED_CARD_TARGET = 60_000

    def __init__(
        self,
        repo_root: Path,
        scan: RepoScan,
        plan: DocPlan,
        cfg: dict[str, Any],
        persistent_index: Any | None = None,
        prompt_budget: PromptBudget | None = None,
    ):
        self.repo_root = repo_root
        self.scan = scan
        self.plan = plan
        self.cfg = cfg
        self._persistent_index = persistent_index
        self.evidence_budget_chars, self.source_budget = evidence_limits(
            cfg, prompt_budget
        )
        self.large_file_lines = int(cfg.get("large_file_lines", 500))
        self.giant_file_lines = int(cfg.get("giant_file_lines", 2000))
        # Pre-index: file → bucket slugs for cross-referencing
        self._file_to_buckets: dict[str, list[str]] = defaultdict(list)
        for b in plan.buckets:
            for f in b.owned_files:
                self._file_to_buckets[f].append(b.slug)
        # Pre-index: slug → bucket
        self._slug_to_bucket: dict[str, DocBucket] = {b.slug: b for b in plan.buckets}
        self.route_index = RouteIndex(scan, plan)
        # Pre-index: file → endpoint tuples
        self._file_to_endpoints: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for ep in scan.published_api_endpoints:
            for key in ("file", "handler_file", "route_file"):
                file_path = ep.get(key, "")
                if file_path:
                    self._file_to_endpoints[file_path].append(ep)
        # Pre-index: file → integration display names
        self._file_to_integrations: dict[str, list[str]] = defaultdict(list)
        for identity in scan.integration_identities or []:
            for file_path in identity.files:
                self._file_to_integrations[file_path].append(identity.display_name)
        # Immutable helper-resolution indexes shared by every bucket worker.
        self._module_file_index = self._build_module_file_index()
        self._symbol_index = self._build_symbol_index()
        self._file_lines = {
            file_path: content.splitlines()
            for file_path, content in self.scan.file_contents.items()
        }
        self._symbol_end_lines: dict[tuple[str, int], int] = {}
        for file_path, parsed in self.scan.parsed_files.items():
            lines = self._file_lines.get(file_path, [])
            symbols = parsed.symbols if parsed else []
            for idx, symbol in enumerate(symbols):
                end = len(lines)
                if idx + 1 < len(symbols):
                    end = symbols[idx + 1].start_line - 1
                self._symbol_end_lines[(file_path, symbol.start_line)] = end

    def assemble(self, bucket: DocBucket) -> AssembledEvidence:
        """Build the complete evidence package for one bucket."""
        routes = self.route_index.for_page(bucket)
        if (bucket.generation_hints or {}).get("is_endpoint_family"):
            # A change in any of these files makes the page out of date.
            files = {r.file for r in routes if r.file} - set(bucket.owned_files)
            bucket.generation_hints["handler_files"] = sorted(files)
        (
            source_ctx,
            compressed_cards_ctx,
            files_included_raw,
            compressed_file_paths,
            coverage_total,
        ) = self._build_source_context(bucket)
        endpoints_detail = contexts.endpoints_detail(
            self.scan, bucket, routes, self.route_index.near
        )
        routes_ctx = "" if endpoints_detail else contexts.routes_context(routes)
        integration_ctx = contexts.integration_context(self.scan, bucket)
        cluster_ctx = contexts.cluster_context(self.scan, bucket)
        artifact_ctx = contexts.artifact_context(
            self.repo_root, self.NON_SOURCE_BUDGET, bucket
        )
        graph_ctx = contexts.graph_context(self.scan, bucket)
        flow_ctx = contexts.flow_context(self.scan, bucket)
        cross_ref_ctx = contexts.cross_ref_context(
            self._file_to_buckets, self._slug_to_bucket, bucket
        )
        database_ctx = contexts.database_context(self.scan, self.repo_root, bucket)
        runtime_ctx = contexts.runtime_context(self.scan, bucket)
        plan_summary_ctx = contexts.plan_summary_context(
            self.scan, self.plan, self._slug_to_bucket, bucket
        )
        helper_ctx, helper_files = self._build_helper_context(bucket, source_ctx)
        repo_docs_ctx, repo_doc_files = self._build_repo_docs_context(bucket)

        evidence_files = set(tracked_bucket_files(bucket))
        evidence_files.update(helper_files)
        if (bucket.generation_hints or {}).get("is_introduction_page"):
            evidence_files.update(product_paths(self.scan, self.scan.entry_points))
            evidence_files.update(product_paths(self.scan, self.scan.config_files))
        evidence_files.update(repo_doc_files)

        config_env_ctx = self._build_config_env_context(bucket)

        fitted, trimmed = self._fit_evidence_contexts(
            {
                "source_context": source_ctx,
                "endpoints_detail": endpoints_detail,
                "routes_context": routes_ctx,
                "integration_context": integration_ctx,
                "database_context": database_ctx,
                "runtime_context": runtime_ctx,
                "flow_context": flow_ctx,
                "graph_context": graph_ctx,
                "config_env_context": config_env_ctx,
                "helper_context": helper_ctx,
                "artifact_context": artifact_ctx,
                "repo_docs_context": repo_docs_ctx,
                "plan_summary_context": plan_summary_ctx,
                "cross_ref_context": cross_ref_ctx,
                "cluster_context": cluster_ctx,
                "compressed_cards_context": compressed_cards_ctx,
            }
        )
        total = sum(len(value) for value in fitted.values())

        return AssembledEvidence(
            bucket=bucket,
            source_context=fitted["source_context"],
            compressed_cards_context=fitted["compressed_cards_context"],
            endpoints_detail=fitted["endpoints_detail"],
            routes_context=fitted["routes_context"],
            routes=routes,
            integration_context=fitted["integration_context"],
            cluster_context=fitted["cluster_context"],
            artifact_context=fitted["artifact_context"],
            graph_context=fitted["graph_context"],
            cross_ref_context=fitted["cross_ref_context"],
            database_context=fitted["database_context"],
            runtime_context=fitted["runtime_context"],
            plan_summary_context=fitted["plan_summary_context"],
            repo_docs_context=fitted["repo_docs_context"],
            helper_context=fitted["helper_context"],
            flow_context=fitted["flow_context"],
            total_evidence_chars=total,
            files_included_raw=files_included_raw,
            files_compressed=len(compressed_file_paths),
            compressed_file_paths=compressed_file_paths,
            coverage_files_total=coverage_total,
            evidence_file_paths=evidence_files,
            config_env_context=fitted["config_env_context"],
            evidence_budget_chars=self.evidence_budget_chars,
            evidence_chars_used=total,
            trimmed_contexts=trimmed,
        )

    def _fit_evidence_contexts(
        self,
        contexts: dict[str, str],
    ) -> tuple[dict[str, str], list[str]]:
        return fit_contexts(contexts, self.evidence_budget_chars)

    # ── Source context (tiered + compressed coverage) ───────────────────

    def _build_source_context(
        self, bucket: DocBucket
    ) -> tuple[str, str, int, set[str], int]:
        """Build raw-source context plus compressed evidence cards for tracked files.

        Tier 1 (≤large_file_lines): full source
        Tier 2 (large_file_lines+1..giant_file_lines): signatures + bounded body excerpts
        Tier 3 (>giant_file_lines): header + key symbol bodies with deeper owned-symbol coverage
          - If giant-file clusters exist, include only symbols from relevant clusters

        Returns (raw_source_context, compressed_cards_context, raw_count, compressed_paths, coverage_total).
        """
        max_chars = self.source_budget
        handler_source = self._handler_source(bucket)
        parts: list[str] = [handler_source] if handler_source else []
        total_chars = len(handler_source)
        included = 0
        compressed_cards: list[FileEvidenceCard] = []

        sources = SourceCollection(
            self.repo_root,
            self.scan,
            self._file_to_endpoints,
            self._file_to_integrations,
        )
        formatter = SourceFormatter(self.large_file_lines, self.giant_file_lines)
        # In a very large file, show the handlers this page is most likely to explain.
        handlers: dict[str, set[int]] = defaultdict(set)
        for route in self.route_index.for_page(bucket):
            if route.start_line and len(handlers[route.file]) < _MAX_HANDLERS:
                handlers[route.file].add(route.start_line)
        owned_symbols_set = set(bucket.owned_symbols or ())
        ranked_files = sources.ranked(bucket, owned_symbols_set)
        for src_file, content, line_count, parsed in ranked_files:
            lang = parsed.language if parsed else ""

            header, code = formatter.render(
                src_file,
                content,
                line_count,
                parsed,
                owned_symbols_set,
                handlers.get(src_file, frozenset()),
            )
            remaining = max_chars - total_chars - len(header)
            if remaining <= 80:
                compressed_cards.append(
                    self._build_file_evidence_card(
                        bucket=bucket,
                        src_file=src_file,
                        content=content,
                        line_count=line_count,
                        parsed=parsed,
                        raw_source_included=False,
                    )
                )
                continue

            if len(code) > remaining:
                code = code[:remaining] + "\n... [truncated — file continues]"

            file_section = header + f"```{lang}\n{code}\n```\n"
            parts.append(file_section)
            total_chars += len(file_section)
            included += 1

        cards_context = format_compressed_cards(
            compressed_cards, self.COMPRESSED_CARD_TARGET
        )
        compressed_paths = {card.file_path for card in compressed_cards}
        return (
            "\n".join(parts),
            cards_context,
            included,
            compressed_paths,
            len(ranked_files),
        )

    def _handler_source(self, bucket: DocBucket) -> str:
        """Code of the handlers an API page is about, the most prominent first.

        Files are fitted into the budget as a whole, so on a page with many files the
        handlers, which hold the request fields and errors, would not make it.
        """
        if not (bucket.generation_hints or {}).get("is_endpoint_family"):
            return ""
        budget = int(self.source_budget * _HANDLER_SHARE)
        by_handler: dict[tuple[str, int], list[Route]] = defaultdict(list)
        for route in self.route_index.for_page(bucket):
            if route.start_line and route.lines:
                by_handler[(route.file, route.start_line)].append(route)
        parts = ["\n## Handlers of the Most Prominent Endpoints\n"]
        for (file, start), routes in by_handler.items():
            source = self._file_lines.get(file, [])
            end = start - 1 + routes[0].lines
            cut = min(end, start - 1 + _HANDLER_LINES)
            code = source[start - 1 : cut]
            facts = [
                f"{number}: {source[number - 1].strip()}"
                for number in range(cut + 1, min(end, len(source)) + 1)
                if _HANDLER_FACT.search(source[number - 1])
            ][:_HANDLER_FACTS]
            if facts:
                code += ["# later in this handler, by line number:", *facts]
            labels = ", ".join(route.label for route in routes)
            part = (
                f"\n### {labels}\n`{routes[0].handler}` (`{file}:{start}`)\n"
                "```\n" + "\n".join(code) + "\n```\n"
            )
            if len(part) > budget:
                break
            budget -= len(part)
            parts.append(part)
        return "".join(parts) if len(parts) > 1 else ""

    # ── Helper/utility resolution ────────────────────────────────────────

    def _build_helper_context(
        self, bucket: DocBucket, source_ctx: str
    ) -> tuple[str, set[str]]:
        """Resolve imported repo-local helpers deterministically.

        Helper following is restricted to imported local modules and imported symbols.
        We do not resolve helpers by call-name alone across the whole repo.
        """
        if not self._should_follow_helpers(bucket):
            return "", set()

        helper_budget = 60_000
        bucket_files = set(tracked_bucket_files(bucket))
        called_names = self._extract_called_symbol_names(source_ctx)
        helper_sections: list[str] = []
        helper_files: set[str] = set()
        emitted_symbols: set[tuple[str, str]] = set()
        total_chars = 0

        for src_file in bucket_files:
            parsed = self.scan.parsed_files.get(src_file)
            source_content = self.scan.file_contents.get(src_file, "")
            if not parsed:
                continue

            imported_symbols, imported_files = self._resolve_import_targets(
                parsed.imports, source_content
            )
            for imported_file in imported_files:
                if imported_file in bucket_files:
                    continue
                candidates = self._symbol_index.get(imported_file, [])
                for symbol in candidates:
                    if symbol.name in self._builtin_helper_skip_names():
                        continue
                    if (
                        imported_symbols.get(imported_file)
                        and symbol.name not in imported_symbols[imported_file]
                    ):
                        continue
                    if called_names and symbol.name not in called_names:
                        continue
                    symbol_key = (imported_file, symbol.name)
                    if symbol_key in emitted_symbols:
                        continue
                    section = self._render_helper_symbol(imported_file, symbol)
                    if not section:
                        continue
                    if total_chars + len(section) > helper_budget:
                        return (
                            "## Resolved Helper Functions\n"
                            + "\n".join(helper_sections)
                            if helper_sections
                            else "",
                            helper_files,
                        )
                    helper_sections.append(section)
                    helper_files.add(imported_file)
                    emitted_symbols.add(symbol_key)
                    total_chars += len(section)

        if not helper_sections:
            return "", set()
        return "## Resolved Helper Functions\n" + "\n".join(
            helper_sections
        ), helper_files

    def _should_follow_helpers(self, bucket: DocBucket) -> bool:
        hints = bucket.generation_hints or {}
        if hints.get("is_introduction_page"):
            return False
        if bucket.bucket_type == "research-context":
            return False
        if bucket.publication_tier == "supporting" and bucket.section in {
            "Testing",
            "Examples",
            "Design & Notes",
            "CI/CD and Release",
        }:
            return False
        style = hints.get("prompt_style", "")
        return style in {
            "endpoint",
            "endpoint_ref",
            "feature",
            "system",
            "architecture_component",
        } or bucket.bucket_type in {"feature", "system", "endpoint", "endpoint-family"}

    def _build_repo_docs_context(self, bucket: DocBucket) -> tuple[str, set[str]]:
        """Build secondary context from repo-authored docs for overview/system pages."""
        hints = bucket.generation_hints or {}
        style = hints.get("prompt_style", "")
        title_tokens = {
            token.lower() for token in re.findall(r"[A-Za-z0-9]+", bucket.title)
        }
        if not (
            hints.get("is_introduction_page")
            or style == "architecture_component"
            or {"architecture", "overview", "system"} & title_tokens
        ):
            return "", set()

        lines: list[str] = [
            "Use this as secondary context only. Runtime/source evidence wins on conflicts.",
        ]
        doc_files: set[str] = set()

        for context in self.scan.research_contexts[:10]:
            file_path = context.get("file_path")
            summary = context.get("summary")
            title = context.get("title") or Path(file_path or "").stem
            if (
                not file_path
                or not summary
                or not eligible_source(self.scan, file_path)
            ):
                continue
            doc_files.add(file_path)
            lines.append(f"- {title} (`{file_path}`): {summary}")

        if self.scan.doc_contexts:
            lines.append("\nAdditional repo documentation:")
            for file_path, summary in list(self.scan.doc_contexts.items())[:10]:
                if not eligible_source(self.scan, file_path):
                    continue
                doc_files.add(file_path)
                lines.append(f"- `{file_path}`: {summary}")

        if len(lines) == 1:
            return "", set()
        return "## Internal Docs Context\n" + "\n".join(lines), doc_files

    def _extract_called_symbol_names(self, source_ctx: str) -> set[str]:
        call_pattern = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(")
        return {
            name
            for name in call_pattern.findall(source_ctx)
            if name not in self._builtin_helper_skip_names() and len(name) > 2
        }

    def _builtin_helper_skip_names(self) -> set[str]:
        return {
            "print",
            "len",
            "str",
            "int",
            "float",
            "dict",
            "list",
            "set",
            "tuple",
            "range",
            "enumerate",
            "zip",
            "map",
            "filter",
            "sorted",
            "reversed",
            "isinstance",
            "issubclass",
            "hasattr",
            "getattr",
            "setattr",
            "delattr",
            "super",
            "property",
            "staticmethod",
            "classmethod",
            "type",
            "object",
            "open",
            "round",
            "abs",
            "max",
            "min",
            "sum",
            "any",
            "all",
            "format",
            "json",
            "os",
            "sys",
            "re",
            "logging",
            "datetime",
            "time",
            "self",
            "__init__",
            "__str__",
            "__repr__",
        }

    def _build_module_file_index(self) -> dict[str, set[str]]:
        index: dict[str, set[str]] = defaultdict(set)
        for file_path in self.scan.parsed_files:
            rel = Path(file_path)
            stem = rel.with_suffix("")
            parts = stem.parts
            candidates: set[str] = set()
            if parts and parts[-1] == "__init__":
                parts = parts[:-1]
            if parts:
                dotted = ".".join(parts)
                candidates.add(dotted)
                for idx in range(1, len(parts)):
                    candidates.add(".".join(parts[idx:]))
                candidates.add(parts[-1])
            for candidate in candidates:
                index[candidate].add(file_path)
        return index

    def _build_symbol_index(self) -> dict[str, list[Symbol]]:
        index: dict[str, list[Symbol]] = {}
        for file_path, parsed in self.scan.parsed_files.items():
            if not parsed or not parsed.symbols:
                continue
            index[file_path] = [
                sym
                for sym in parsed.symbols
                if sym.kind in {"function", "method", "class"}
            ]
        return index

    def _resolve_import_targets(
        self,
        imports: list[str],
        content: str,
    ) -> tuple[dict[str, set[str]], set[str]]:
        imported_symbols: dict[str, set[str]] = defaultdict(set)
        imported_files: set[str] = set()

        for module_name in imports or []:
            module_files = self._resolve_repo_local_module(module_name)
            imported_files.update(module_files)

        for module_name, symbol_names in self._extract_explicit_import_symbols(content):
            module_files = self._resolve_repo_local_module(module_name)
            for file_path in module_files:
                imported_files.add(file_path)
                imported_symbols[file_path].update(symbol_names)

        return imported_symbols, imported_files

    def _resolve_repo_local_module(self, module_name: str) -> set[str]:
        module_name = module_name.strip().strip(".")
        if not module_name:
            return set()
        candidates = [
            module_name,
            module_name.replace("/", "."),
        ]
        resolved: set[str] = set()
        for candidate in candidates:
            resolved.update(self._module_file_index.get(candidate, set()))
        return resolved

    def _extract_explicit_import_symbols(
        self, content: str
    ) -> list[tuple[str, set[str]]]:
        results: list[tuple[str, set[str]]] = []
        for match in re.finditer(
            r"^\s*from\s+([A-Za-z0-9_./]+)\s+import\s+(.+)$", content, re.MULTILINE
        ):
            module_name = match.group(1).strip()
            raw_symbols = match.group(2).split(",")
            names = set()
            for raw in raw_symbols:
                symbol_name = raw.strip().split(" as ", 1)[0].strip()
                if symbol_name and symbol_name != "*":
                    names.add(symbol_name)
            if module_name and names:
                results.append((module_name, names))
        return results

    def _render_helper_symbol(self, file_path: str, symbol: Symbol) -> str:
        src_path = self.repo_root / file_path
        if not src_path.exists():
            return ""
        try:
            file_content = self.scan.file_contents.get(file_path) or src_path.read_text(
                encoding="utf-8", errors="replace"
            )
        except Exception:
            return ""

        file_lines = self._file_lines.get(file_path)
        if file_lines is None:
            file_lines = file_content.splitlines()
        start = max(0, symbol.start_line - 1)
        end = self._symbol_end_lines.get(
            (file_path, symbol.start_line),
            len(file_lines),
        )

        excerpt_end = min(end, start + 60)
        body = "\n".join(file_lines[start:excerpt_end])
        if excerpt_end < end:
            body += f"\n    ... [{end - excerpt_end} more lines]"
        return (
            f"\n### Helper: `{symbol.name}()` (`{file_path}:{symbol.start_line}`)\n"
            f"```python\n{body}\n```\n"
        )

    def _build_file_evidence_card(
        self,
        bucket: DocBucket,
        src_file: str,
        content: str,
        line_count: int,
        parsed: ParsedFile | None,
        *,
        raw_source_included: bool,
    ) -> FileEvidenceCard:
        """Create a compressed coverage card for one tracked file."""
        role = _classify_file_role(src_file, parsed)
        endpoint_refs = self._file_to_endpoints.get(src_file, [])
        key_routes = sorted(
            {
                f"{ep.get('method', 'ANY').upper()} {ep.get('path', '')}"
                for ep in endpoint_refs
                if ep.get("path")
            }
        )[:6]
        key_symbols = (
            [
                f"{symbol.kind}:{symbol.name}"
                for symbol in (parsed.symbols[:8] if parsed else [])
            ]
            if parsed
            else []
        )
        imports = parsed.imports[:8] if parsed and parsed.imports else []
        integration_signals = sorted(set(self._file_to_integrations.get(src_file, [])))[
            :5
        ]
        config_signals = self._build_config_signals(
            bucket, src_file, content, endpoint_refs
        )
        database_signals = self._build_database_signals(src_file)
        summary = self._summarize_file_for_card(
            src_file,
            role,
            line_count,
            parsed,
            key_routes,
            integration_signals,
            config_signals,
            database_signals,
        )
        targeted_snippet = self._targeted_card_snippet(content, parsed, key_routes)

        return FileEvidenceCard(
            file_path=src_file,
            role=role,
            summary=summary,
            key_symbols=key_symbols,
            key_routes=key_routes,
            imports=imports,
            integration_signals=integration_signals,
            config_signals=config_signals,
            database_signals=database_signals,
            raw_source_included=raw_source_included,
            targeted_snippet=targeted_snippet,
        )

    def _build_config_signals(
        self,
        bucket: DocBucket,
        src_file: str,
        content: str,
        endpoint_refs: list[dict[str, Any]],
    ) -> list[str]:
        signals: list[str] = []
        if src_file in bucket.artifact_refs:
            signals.append("artifact_ref")
        lowered = src_file.lower()
        if any(
            token in lowered
            for token in ("config", "settings", ".env", "docker", "compose")
        ):
            signals.append("config_root")
        if any(ep.get("route_file") == src_file for ep in endpoint_refs):
            signals.append("route_registration")
        if "process.env" in content or "os.environ" in content or "ENV.get(" in content:
            signals.append("environment_lookup")
        return signals[:5]

    # ── Config / env var extraction ──────────────────────────────────────

    _ENV_VAR_PATTERNS = [
        re.compile(r"""os\.environ\s*\[\s*['"]([\w]+)['"]\s*\]"""),
        re.compile(r"""os\.getenv\s*\(\s*['"]([\w]+)['"]"""),
        re.compile(r"""os\.environ\.get\s*\(\s*['"]([\w]+)['"]"""),
        re.compile(r"""process\.env\.([A-Z][A-Z0-9_]+)"""),
        re.compile(r"""ENV\s*\[\s*['"]([\w]+)['"]\s*\]"""),
        re.compile(r"""getenv\s*\(\s*['"]([\w]+)['"]"""),
        re.compile(r"""env\s*\(\s*['"]([\w]+)['"]"""),
    ]

    def _build_config_env_context(self, bucket: DocBucket) -> str:
        """Extract actual env var names from source files for grounded config docs."""
        env_vars: dict[str, list[str]] = {}  # var_name -> [file_paths]

        for src_file in list(bucket.owned_files) + list(bucket.artifact_refs or []):
            src_path = self.repo_root / src_file
            if not src_path.exists():
                continue
            try:
                content = self.scan.file_contents.get(src_file) or src_path.read_text(
                    encoding="utf-8", errors="replace"
                )
            except Exception:
                continue
            for pattern in self._ENV_VAR_PATTERNS:
                for match in pattern.finditer(content):
                    var_name = match.group(1)
                    if var_name and len(var_name) > 2:
                        env_vars.setdefault(var_name, []).append(src_file)

        if not env_vars:
            return ""

        lines = ["**Extracted Environment Variables & Config Keys**\n"]
        lines.append("| Variable | Found In |")
        lines.append("|----------|----------|")
        for var_name in sorted(env_vars.keys()):
            files = sorted(set(env_vars[var_name]))
            files_str = ", ".join(f"`{f}`" for f in files[:3])
            lines.append(f"| `{var_name}` | {files_str} |")

        return "\n".join(lines)

    def _build_database_signals(self, src_file: str) -> list[str]:
        artifact_scan = getattr(self.scan, "artifact_scan", None)
        db_scan = (
            getattr(artifact_scan, "database_scan", None) if artifact_scan else None
        )
        if not db_scan:
            return []

        signals: list[str] = []
        if any(
            getattr(model_file, "file_path", "") == src_file
            for model_file in db_scan.model_files
        ):
            signals.append("model_file")
        if src_file in getattr(db_scan, "migration_files", []):
            signals.append("migration_file")
        if src_file in getattr(db_scan, "schema_files", []):
            signals.append("schema_file")
        return signals

    def _summarize_file_for_card(
        self,
        src_file: str,
        role: str,
        line_count: int,
        parsed: ParsedFile | None,
        key_routes: list[str],
        integration_signals: list[str],
        config_signals: list[str],
        database_signals: list[str],
    ) -> str:
        """Build a deterministic one-sentence summary for a file card."""
        clauses = [f"{role} file", f"{line_count} lines"]
        if parsed and parsed.symbols:
            clauses.append(f"{len(parsed.symbols)} symbol(s)")
        if key_routes:
            clauses.append(f"routes: {', '.join(key_routes[:2])}")
        if integration_signals:
            clauses.append(f"integrations: {', '.join(integration_signals[:2])}")
        if config_signals:
            clauses.append(f"signals: {', '.join(config_signals[:2])}")
        if database_signals:
            clauses.append(f"database: {', '.join(database_signals[:2])}")
        return f"{src_file} is a {', '.join(clauses)}."

    def _targeted_card_snippet(
        self,
        content: str,
        parsed: ParsedFile | None,
        key_routes: list[str],
    ) -> str:
        """Include a tiny targeted snippet only when metadata is sparse."""
        if parsed and parsed.symbols:
            preview = (
                SourceFormatter(self.large_file_lines, self.giant_file_lines)
                .extract_signatures(parsed, content)
                .strip()
            )
            return preview[:350]
        if key_routes:
            lines = [
                line
                for line in content.splitlines()
                if any(route.split(" ", 1)[-1] in line for route in key_routes)
            ]
            if lines:
                return "\n".join(lines[:6])[:350]
        non_empty = [line for line in content.splitlines() if line.strip()]
        return "\n".join(non_empty[:6])[:240]
