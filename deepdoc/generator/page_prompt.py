"""Fit a single page prompt and request one model completion."""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from typing import Any

from rich.console import Console

from ..llm import LLMClient, fit_prompt_sections
from ..prompts import SYSTEM_V2, get_prompt_for_bucket, length_instruction
from .evidence import AssembledEvidence

console = Console()


class PageGenerator:
    """Generates a single doc page from assembled evidence in one LLM pass."""

    def __init__(self, llm: LLMClient, cfg: dict[str, Any], repo_root: Path):
        self.llm = llm
        self.cfg = cfg
        self.repo_root = repo_root

    def generate(
        self,
        evidence: AssembledEvidence,
        sitemap_context: str,
        dependency_links: str,
        openapi_context: str = "",
        quality_feedback: str = "",
        failure_prefix: str = "",
        previous_page: str = "",
        source_changes: str = "",
        source_lines: int = 0,
    ) -> str:
        """Generate the complete page from evidence. Returns markdown string."""
        bucket = evidence.bucket

        # Select prompt template via generation_hints.prompt_style
        prompt_template = get_prompt_for_bucket(
            bucket, has_endpoints=bool(evidence.endpoints_detail)
        )

        # Keep source proof mandatory; supplemental categories are fitted later.
        full_source = evidence.source_context
        optional_specs = [
            (
                "routes",
                "\n\n## Registered API Routes\n"
                "These are the routes the files of this page serve. When you name a route, "
                "copy its method and path from here. A class or function name is not a "
                "path. Name only the routes that matter to this page.\n\n",
                evidence.routes_context,
            ),
            (
                "compressed_cards",
                "\n\n## Compressed File Coverage\n"
                "These files were not dropped. They are represented by derived evidence "
                "cards and still count as authoritative coverage inputs.\n\n",
                evidence.compressed_cards_context,
            ),
            ("cluster", "\n\n## Giant File Clusters\n", evidence.cluster_context),
            (
                "integration",
                "\n\n## Integration Context\n",
                evidence.integration_context,
            ),
            ("database", "\n\n## Database Schema\n", evidence.database_context),
            ("runtime", "\n\n## Runtime & Background Jobs\n", evidence.runtime_context),
            ("artifact", "\n\n## Artifacts\n", evidence.artifact_context),
            ("graph", "\n\n## Dependency Graph\n", evidence.graph_context),
            ("cross_reference", "\n\n", evidence.cross_ref_context),
            ("plan_summary", "\n\n## Repository Map\n", evidence.plan_summary_context),
            ("repo_docs", "\n\n", evidence.repo_docs_context),
            ("helpers", "\n\n", evidence.helper_context),
            (
                "config_environment",
                "\n\n## Config & Environment Evidence\n",
                evidence.config_env_context,
            ),
        ]
        optional_contexts = [
            (name, header + body) for name, header, body in optional_specs if body
        ]
        page_contract = (bucket.generation_hints or {}).get("page_contract", {})
        if page_contract:
            contract_lines = [
                f"Intent: {page_contract.get('intent', bucket.description or bucket.title)}"
            ]
            must_cover = page_contract.get("must_cover_concepts", [])
            if must_cover:
                contract_lines.append(f"Must cover: {', '.join(must_cover)}")
            sibling_links = page_contract.get("required_sibling_links", [])
            if sibling_links:
                contract_lines.append(
                    f"Neighboring pages, link one only where it helps: {', '.join(sibling_links)}"
                )
            forbidden = page_contract.get("forbidden_filler", [])
            if forbidden:
                contract_lines.append(f"Forbidden filler: {', '.join(forbidden)}")
            full_source += "\n\n## Page Contract\n" + "\n".join(
                f"- {line}" for line in contract_lines
            )

        # Format required sections/diagrams/coverage
        required_sections = (
            ", ".join(name.replace("_", " ") for name in bucket.required_sections)
            if bucket.required_sections
            else "default"
        )
        required_diagrams = (
            ", ".join(bucket.required_diagrams)
            if bucket.required_diagrams
            else "architecture_flow"
        )
        coverage_targets = (
            ", ".join(bucket.coverage_targets) if bucket.coverage_targets else ""
        )

        # Inject a compact must-cite list for checkable files (full source included,
        # not compressed) so the LLM cites them by path on the first pass and avoids
        # the file-coverage validation check triggering retries.
        compressed = evidence.compressed_file_paths or set()
        hints = bucket.generation_hints or {}
        is_intro = hints.get("is_introduction_page") or bucket.section == "Start Here"
        if not is_intro and bucket.owned_files:
            checkable = [f for f in bucket.owned_files if f not in compressed]
            if checkable:
                cite_lines = "\n".join(f"  - `{f}`" for f in checkable[:8])
                full_source += (
                    "\n\n## Main Files of This Page\n"
                    "Cite the ones that matter to a reader once, with the exact path in "
                    f"backticks:\n{cite_lines}"
                )

        # Resource group for endpoint pages
        resource_group = bucket.slug.replace("-api", "").replace("-", " ").title()

        def _render(sections: dict[str, str]) -> str:
            source_context = sections["source_context"]
            for name, _ in optional_contexts:
                source_context += sections.get(name, "")
            user_prompt = prompt_template.format(
                title=bucket.title,
                project_name=self.cfg.get("project_name", self.repo_root.name),
                description=self.cfg.get("description", ""),
                page_description=bucket.description,
                languages=", ".join(
                    k for k in (self.cfg.get("languages") or ["python", "javascript"])
                ),
                frameworks=", ".join(self.cfg.get("frameworks") or []),
                source_context=source_context,
                flow_context=sections["flow_context"],
                endpoints_detail=sections["endpoints_detail"],
                openapi_context=sections["openapi_context"],
                resource_group=resource_group,
                required_sections=required_sections,
                required_diagrams=required_diagrams,
                coverage_targets=coverage_targets,
                sitemap_context=sections["sitemap_context"],
                dependency_links=sections["dependency_links"],
            )
            user_prompt += length_instruction(
                bucket,
                source_lines,
                has_endpoints=bool(evidence.endpoints_detail),
                routes=len(evidence.routes),
            )
            if sections.get("previous_page"):
                user_prompt += (
                    "\n\n## Published Version of This Page\n"
                    "The source changed since this version was written. Return the whole "
                    "page again, and change only what the source above makes wrong, "
                    "incomplete or out of date. Keep every other sentence, heading and "
                    "example exactly as it is, in the same order. This version is not a "
                    "source of facts.\n\n"
                    f"<published_page>\n{sections['previous_page']}\n</published_page>\n"
                )
                if sections.get("source_changes"):
                    user_prompt += (
                        "\n\n## What Changed in the Source\n"
                        "Go through this diff. For each change that a user or caller can "
                        "notice, such as a new option, accepted input, message, error or "
                        "exit code, make sure the page says so: correct the sentence about "
                        "it, or add one where it belongs. The length target does not limit "
                        "these additions. Ignore refactoring, tests and formatting. Describe "
                        "the current behavior, not the change.\n\n"
                        f"<diff>\n{sections['source_changes']}\n</diff>\n"
                    )
            if sections["failure_prefix"]:
                user_prompt = sections["failure_prefix"] + "\n\n" + user_prompt
            if sections["quality_feedback"]:
                user_prompt += (
                    "\n\n## Quality Feedback From Previous Draft\n"
                    "Revise the page to address these issues while staying grounded in the same evidence:\n"
                    f"{sections['quality_feedback']}\n"
                )
            return user_prompt

        fitted = fit_prompt_sections(
            self.llm.capabilities,
            system=SYSTEM_V2,
            render_prompt=_render,
            required_sections={
                "source_context": full_source,
                "flow_context": evidence.flow_context or "",
                "endpoints_detail": evidence.endpoints_detail or "",
                "openapi_context": openapi_context or "",
                "sitemap_context": sitemap_context or "",
                "dependency_links": dependency_links or "",
                "failure_prefix": failure_prefix or "",
                "quality_feedback": quality_feedback or "",
            },
            optional_sections=[
                ("previous_page", [previous_page] if previous_page else []),
                ("source_changes", [source_changes] if source_changes else []),
                *(
                    (name, [value] if value else [])
                    for name, value in optional_contexts
                ),
            ],
            output_reserve_tokens=self.llm.output_reserve_tokens,
            step_name=f"page generation for {bucket.slug}",
        )
        user_prompt = fitted.prompt
        evidence.prompt_input_tokens = fitted.input_tokens
        evidence.prompt_tokens_estimated = fitted.tokens_estimated
        evidence.prompt_omitted_contexts = sorted(fitted.omitted_records)

        if "previous_page" in fitted.omitted_records:
            # Keeping the outdated page forever would be worse than rewriting it.
            console.print(
                f"  [yellow]⚠ {bucket.title}: the published page does not fit next to "
                "its source, so the page is written again from scratch[/yellow]"
            )

        telemetry = getattr(self.llm, "telemetry", None)
        if telemetry is not None:
            telemetry.counter("generation.prompt_input_tokens", fitted.input_tokens)
            for name, count in fitted.omitted_records.items():
                telemetry.counter(f"generation.prompt_omitted_{name}", count)
        stage = (
            "full_rewrite"
            if failure_prefix
            else ("quality_retry" if quality_feedback else "draft")
        )
        operation = (
            telemetry.operation(
                f"generation.{bucket.slug}",
                stage=stage,
                bucket_type=bucket.bucket_type,
            )
            if telemetry is not None
            else nullcontext()
        )
        with operation:
            return self.llm.complete(SYSTEM_V2, user_prompt)
