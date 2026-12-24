"""Classify, propose and assign within a single enriched planning unit.

The engine owns retries and global shaping. Pass dependencies into local steps.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from rich.panel import Panel

from ..llm import LLMClient, ModelCapabilityError, PromptFitResult
from ..v2_models import RepoScan
from .common import (
    ASSIGN_PROMPT,
    ASSIGN_SYSTEM,
    CLASSIFY_PROMPT,
    CLASSIFY_SYSTEM,
    PROPOSE_PROMPT,
    PROPOSE_SYSTEM,
    console,
)
from .heuristics import (
    _build_heuristic_assignment,
    _merge_partial_assignment,
    _normalize_repo_profile,
    _partition_topology_assignment,
    _refine_proposal,
)
from .partitioning import PlanningUnit, UnitNeedsSplit
from .unit_boundaries import format_boundary_stubs
from .plan_edits import unique_proposal_slugs
from .utils import (
    _build_named_clusters_str,
    _fix_slug_cluster_sections,
    _format_endpoints,
    _format_research_context,
    _format_summaries_compressed,
    _format_topology_clusters,
    _print_classification_summary,
    _print_proposal_summary,
)


class LocalPlanningSteps:
    """One attempt on one unit. Splitting and global shaping belong to the engine."""

    def __init__(
        self,
        scan: RepoScan,
        unit: PlanningUnit,
        llm: LLMClient,
        *,
        fit_prompt: Callable[..., PromptFitResult],
        llm_step: Callable[[LLMClient, str, str, str], dict | None],
    ) -> None:
        self.scan = scan
        self.unit = unit
        self.llm = llm
        self._fit = fit_prompt
        self._llm_step = llm_step
        published = scan.published_api_endpoints
        self.endpoint_count = len(published)
        self.endpoints = _format_endpoints(published)

    def _fit_prompt(
        self,
        step: str,
        *,
        system: str,
        render_prompt: Callable[[dict[str, str]], str],
        required_sections: dict[str, str],
        optional_sections: list[tuple[str, list[str]]],
    ) -> str:
        """Fit whole records and signal an overflow before any model request."""
        try:
            fit = self._fit(
                self.llm.capabilities,
                system=system,
                render_prompt=render_prompt,
                required_sections=required_sections,
                optional_sections=optional_sections,
                output_reserve_tokens=self.llm.output_reserve_tokens,
                step_name=f"planner {step}",
            )
        except ModelCapabilityError as exc:
            raise UnitNeedsSplit(self.unit, step, str(exc)) from exc
        telemetry = getattr(self.llm, "telemetry", None)
        if telemetry is not None:
            for name, count in fit.omitted_records.items():
                telemetry.counter(f"planner.{step}.omitted_{name}", count)
        return fit.prompt

    def classify(self, giant_file_threshold: int) -> dict[str, Any] | None:
        scan = self.scan
        file_summaries_str = _format_summaries_compressed(scan.file_summaries)
        lang_str = ", ".join(
            f"{lang} ({count})"
            for lang, count in sorted(scan.languages.items(), key=lambda x: -x[1])
        )
        fw_str = ", ".join(scan.frameworks_detected) or "none detected"

        console.print(
            Panel(
                "[bold]Planner Step 1/3: Naming topology clusters[/bold]",
                border_style="cyan",
            )
        )

        topology_clusters_str = _format_topology_clusters(scan)
        cross_unit_context_str = format_boundary_stubs(self.unit.boundary_stubs)

        def _render_classify(sections: dict[str, str]) -> str:
            return CLASSIFY_PROMPT.format(
                languages=lang_str,
                frameworks=fw_str,
                total_files=scan.total_files,
                endpoint_count=self.endpoint_count,
                entry_points=sections.get("entry_points") or "none",
                config_files=sections.get("config_files") or "none",
                topology_clusters=sections["topology_clusters"],
                file_summaries=sections.get("file_summaries") or "(none)",
                endpoints=sections.get("endpoints") or "(none)",
                cross_unit_context=sections.get("cross_unit_context") or "(none)",
                giant_file_threshold=giant_file_threshold,
            )

        prompt = self._fit_prompt(
            "classify",
            system=CLASSIFY_SYSTEM,
            render_prompt=_render_classify,
            required_sections={"topology_clusters": topology_clusters_str},
            optional_sections=[
                # Fit bounded cross-unit aggregates before the unbounded inventories.
                ("cross_unit_context", cross_unit_context_str.splitlines()),
                ("entry_points", [f"- {path}" for path in scan.entry_points]),
                ("config_files", [f"- {path}" for path in scan.config_files]),
                ("file_summaries", file_summaries_str.splitlines()),
                ("endpoints", self.endpoints.splitlines()),
            ],
        )

        step_start = time.perf_counter()
        classification = self._llm_step(self.llm, CLASSIFY_SYSTEM, prompt, "classify")
        scan.planner_timings["classify"] = time.perf_counter() - step_start
        if not classification:
            console.print(
                "[yellow]⚠ Classification failed — falling back to auto-plan[/yellow]"
            )
            return None

        classification = _normalize_repo_profile(classification, scan)
        classification = _fix_slug_cluster_sections(classification)
        _print_classification_summary(classification)
        return classification

    def propose(
        self,
        classification: dict[str, Any],
        giant_files: str,
        *,
        max_pages: int,
        apply_global_stage: bool,
    ) -> dict[str, Any] | None:
        scan = self.scan
        console.print(
            Panel(
                "[bold]Planner Step 2/3: Proposing documentation buckets[/bold]",
                border_style="cyan",
            )
        )

        repo_profile = classification.get("repo_profile", {})
        repo_profile_str = (
            json.dumps(repo_profile, indent=2) if repo_profile else "unknown"
        )
        research_context_str = _format_research_context(scan)

        named_clusters_str = _build_named_clusters_str(classification, scan)

        cross_cutting = json.dumps(classification.get("cross_cutting", []), indent=2)
        database_info = _database_info(scan)
        debug_signals_str = _debug_signals(scan)
        artifacts_str = _artifacts(scan)
        max_pages_instruction = _page_limit(max_pages)
        integration_records = _integration_records(scan, classification)

        def _render_propose(sections: dict[str, str]) -> str:
            return PROPOSE_PROMPT.format(
                named_clusters=sections["named_clusters"],
                endpoint_count=self.endpoint_count,
                endpoints=sections.get("endpoints") or "(none)",
                integration_signals=sections.get("integration_signals") or "(none)",
                cross_cutting=cross_cutting,
                giant_files=giant_files,
                database_info=database_info,
                debug_signals=debug_signals_str,
                artifacts=artifacts_str,
                research_context=sections.get("research_context") or "(none)",
                repo_profile=repo_profile_str,
                max_pages_instruction=max_pages_instruction,
                global_bucket_instructions=(
                    "- Must include: 1 introduction/overview bucket "
                    "(is_introduction_page: true)\n"
                    "- If setup/deploy/CI artifacts listed above: include a setup/getting-started bucket\n"
                    "- If debug signals listed above (≥2 types): include a Debugging & Observability bucket\n"
                    "- Include a Domain Glossary bucket (omit only for trivial domains with <5 terms)\n"
                    "- If database models detected: include a database bucket with "
                    "include_database_context: true, prompt_style: 'database', "
                    "required_sections: ['er_diagram', 'table_definitions', "
                    "'relationships', 'migrations']"
                    if apply_global_stage
                    else "- Do NOT create repository-wide introduction, Start Here, "
                    "global glossary, setup, debug, database, runtime, or interface "
                    "buckets; the global stage creates those once from the full repository scan."
                ),
            )

        prompt = self._fit_prompt(
            "propose",
            system=PROPOSE_SYSTEM,
            render_prompt=_render_propose,
            required_sections={"named_clusters": named_clusters_str},
            optional_sections=[
                ("endpoints", self.endpoints.splitlines()),
                ("integration_signals", integration_records),
                ("research_context", research_context_str.splitlines()),
            ],
        )

        step_start = time.perf_counter()
        proposal = self._llm_step(self.llm, PROPOSE_SYSTEM, prompt, "propose")
        scan.planner_timings["propose"] = time.perf_counter() - step_start
        if not proposal:
            console.print(
                "[yellow]⚠ Bucket proposal failed — falling back to auto-plan[/yellow]"
            )
            return None

        proposal = unique_proposal_slugs(
            _refine_proposal(unique_proposal_slugs(proposal), scan, classification)
        )
        _print_proposal_summary(proposal)
        return proposal

    def assign(
        self, proposal: dict[str, Any], giant_files: str
    ) -> dict[str, Any] | None:
        """Keep topology ownership and ask the model only about unresolved files."""
        scan = self.scan
        console.print(
            Panel(
                "[bold]Planner Step 3/3: Assigning files to buckets[/bold]",
                border_style="cyan",
            )
        )

        deterministic_assignment, unresolved_files = _partition_topology_assignment(
            proposal, scan
        )
        proposed_buckets_str = _assignment_inventory(proposal)
        all_files_str = "\n".join(f"- {f}" for f in unresolved_files)
        setup_artifacts_str = "\n".join(f"- {f}" for f in scan.config_files) or "(none)"

        telemetry = getattr(self.llm, "telemetry", None)
        deterministic_count = sum(
            len(bucket.get("owned_files", []))
            for bucket in deterministic_assignment.get("buckets", [])
        )
        if telemetry is not None:
            telemetry.counter("planner.assign.files_total", len(scan.file_summaries))
            telemetry.counter("planner.assign.files_deterministic", deterministic_count)
            telemetry.counter("planner.assign.files_ambiguous", len(unresolved_files))

        step_start = time.perf_counter()
        if unresolved_files:

            def _render_assign(sections: dict[str, str]) -> str:
                return ASSIGN_PROMPT.format(
                    proposed_buckets=sections["proposed_buckets"],
                    all_files=sections["all_files"],
                    endpoints=sections.get("endpoints") or "(none)",
                    giant_files=giant_files,
                    setup_artifacts=setup_artifacts_str,
                )

            prompt = self._fit_prompt(
                "assign",
                system=ASSIGN_SYSTEM,
                render_prompt=_render_assign,
                required_sections={
                    "proposed_buckets": proposed_buckets_str,
                    "all_files": all_files_str,
                },
                optional_sections=[("endpoints", self.endpoints.splitlines())],
            )
            llm_assignment = self._llm_step(self.llm, ASSIGN_SYSTEM, prompt, "assign")
            assignment = (
                _merge_partial_assignment(
                    proposal,
                    deterministic_assignment,
                    llm_assignment,
                    unresolved_files,
                )
                if llm_assignment
                else None
            )
        else:
            assignment = _merge_partial_assignment(
                proposal,
                deterministic_assignment,
                None,
                [],
            )
            if telemetry is not None:
                telemetry.counter("planner.assign.llm_skipped")
        scan.planner_timings["assign"] = time.perf_counter() - step_start
        if not assignment:
            console.print(
                "[yellow]⚠ Assignment failed — using deterministic file assignment fallback[/yellow]"
            )
            assignment = _build_heuristic_assignment(proposal, scan)
            if not assignment.get("buckets"):
                console.print(
                    "[yellow]⚠ Deterministic assignment had no buckets — falling back to auto-plan[/yellow]"
                )
                return None
        return assignment


def _assignment_inventory(proposal: dict[str, Any]) -> str:
    """Keep the complete bucket inventory in the compact ASSIGN wire format."""
    buckets = [
        {
            "slug": bucket.get("slug", ""),
            "title": bucket.get("title", ""),
            "bucket_type": bucket.get("bucket_type", ""),
            "section": bucket.get("section", ""),
            "cluster_id": bucket.get("cluster_id", ""),
            "candidate_files": bucket.get("candidate_files", []),
            "generation_hints": bucket.get("generation_hints", {}),
        }
        for bucket in proposal.get("buckets", [])
    ]
    return json.dumps(buckets, separators=(",", ":"))


def format_giant_files(scan: RepoScan, classification: dict[str, Any]) -> str:
    """Use the same decomposition summary for proposal and assignment."""
    giant_files_list = classification.get("giant_files", [])
    giant_parts = []
    for f in giant_files_list:
        lc = scan.file_line_counts.get(f, "?")
        cluster_info = ""
        if f in scan.giant_file_clusters:
            analysis = scan.giant_file_clusters[f]
            cluster_names_list = [c.cluster_name for c in analysis.clusters]
            cluster_info = f" → clusters: {', '.join(cluster_names_list)}"
        giant_parts.append(f"- {f} ({lc} lines){cluster_info}")
    return "\n".join(giant_parts) or "(none)"


def _integration_records(scan: RepoScan, classification: dict[str, Any]) -> list[str]:
    return (
        [
            f"- {identity.display_name} ({identity.name}) | files: "
            f"{', '.join(identity.files)} | evidence: {', '.join(identity.evidence)}"
            for identity in scan.integration_identities
        ]
        if scan.integration_identities
        else [json.dumps(classification.get("integration_signals", []), indent=2)]
    )


def _database_info(scan: RepoScan) -> str:
    database_info = "(none detected)"
    if (
        scan.artifact_scan
        and hasattr(scan.artifact_scan, "database_scan")
        and scan.artifact_scan.database_scan
    ):
        db_scan = scan.artifact_scan.database_scan
        db_parts = [
            f"ORM: {db_scan.orm_framework or 'unknown'}",
            f"Total models: {db_scan.total_models}",
        ]
        for mf in db_scan.model_files[:20]:
            if not mf.is_migration:
                models_str = ", ".join(mf.model_names[:10]) if mf.model_names else "?"
                db_parts.append(f"  - {mf.file_path}: [{models_str}]")
        if db_scan.migration_files:
            db_parts.append(f"  Migrations: {len(db_scan.migration_files)} files")
        if db_scan.schema_files:
            db_parts.append(f"  Schema files: {', '.join(db_scan.schema_files)}")
        database_info = "\n".join(db_parts)
    return database_info


def _debug_signals(scan: RepoScan) -> str:
    debug_signals_str = "(none)"
    if scan.debug_signals:
        counts: dict[str, int] = {}
        for sig in scan.debug_signals:
            counts[sig.signal_type] = counts.get(sig.signal_type, 0) + 1
        debug_signals_str = "\n".join(
            f"- {kind}: {n} signal(s)" for kind, n in counts.items()
        )
    return debug_signals_str


def _artifacts(scan: RepoScan) -> str:
    artifacts_str = "(none)"
    if scan.artifact_scan:
        a = scan.artifact_scan
        parts = []
        if getattr(a, "setup_artifacts", []):
            sample = ", ".join(a.setup_artifacts[:3])
            parts.append(f"- {len(a.setup_artifacts)} setup files ({sample})")
        if getattr(a, "deploy_artifacts", []):
            parts.append(f"- {len(a.deploy_artifacts)} deploy files")
        if getattr(a, "ci_artifacts", []):
            parts.append(f"- {len(a.ci_artifacts)} CI files")
        if getattr(a, "test_artifacts", []):
            parts.append(f"- {len(a.test_artifacts)} test files")
        if parts:
            artifacts_str = "\n".join(parts)
    return artifacts_str


def _page_limit(max_pages: int) -> str:
    if max_pages and max_pages > 0:
        return f"- Maximum total buckets: {max_pages}"
    else:
        return (
            "- No hard limit. Generate a dedicated page for each meaningfully distinct "
            "subsystem, feature domain, or integration. If a subsystem has a complex "
            "internal architecture (e.g., multiple layers, a unique algorithm, or its own "
            "config surface), give it its own page rather than merging it. "
            "Typical range: 25-45 pages for a medium-large repo. "
            "Never merge unrelated topics just to reduce page count."
        )
