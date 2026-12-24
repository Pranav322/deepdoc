"""Incremental updates for bucket plans.

ChangeSet chooses no-op, incremental regeneration or a targeted replan.
Only an explicit request or an engine fingerprint mismatch forces a full replan.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .chatbot.chunker import is_artifact_file_path
from .chatbot.indexer import chatbot_index_needs_refresh
from .chatbot.settings import chatbot_enabled
from .generator.site_links import repair_site_links
from .generator import summarize_generation_results
from .llm import LLMClient
from .manifest import Manifest
from .output_safety import (
    assert_safe_for_generation,
    generated_output_files,
    inspect_output_root,
    record_output_ownership,
    resolve_output_paths,
)
from .parser import supported_extensions
from .changelog_writer import record_and_write as _record_changelog
from .plan_contract import bucket_output_path
from .planner.page_budget import extra_kind, is_reference
from .planner.plan_edits import (
    avoid_handwritten_pages,
    is_introduction,
    remove_from_nav,
)
from .persistence_v2 import (
    ENGINE_FINGERPRINT,
    cleanup_stale_generated_files,
    deepdoc_state_lock,
    find_stale_buckets,
    finished_pages,
    ledger_summary,
    load_generation_ledger,
    load_plan,
    load_scan_cache,
    load_sync_receipt,
    load_sync_state,
    pending_pages,
    prune_generation_ledger,
    save_all,
    save_sync_receipt,
    save_sync_state,
)
from .telemetry import RunTelemetry
from .v2_models import DocPlan, RepoScan, endpoint_owned_files, tracked_bucket_files

console = Console()

_NOT_A_REPOSITORY = (
    "`deepdoc update` compares commits, and this folder is not a git repository with "
    "commits. Run `deepdoc generate --force` to refresh the docs."
)


# ─────────────────────────────────────────────────────────────────────────────
# Change classification
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class ChangeSet:
    """Classification of what changed in the repo since last generation."""

    changed_files: list[str] = field(default_factory=list)  # modified existing files
    new_files: list[str] = field(default_factory=list)  # added files not in any bucket
    deleted_files: list[str] = field(default_factory=list)  # files that were deleted
    changed_artifact_files: list[str] = field(default_factory=list)
    new_artifact_files: list[str] = field(default_factory=list)
    deleted_artifact_files: list[str] = field(default_factory=list)
    deleted_doc_paths: list[str] = field(default_factory=list)
    new_integration_signals: list[str] = field(
        default_factory=list
    )  # new integration hints
    stale_bucket_slugs: list[str] = field(default_factory=list)
    orphaned_bucket_slugs: list[str] = field(
        default_factory=list
    )  # buckets with ALL files gone
    semantic_changed_files: list[str] = field(default_factory=list)
    semantic_changed_endpoint_keys: list[str] = field(default_factory=list)
    endpoint_structure_changed: bool = False
    total_plan_files: int = 0  # total files tracked in the plan (for threshold calc)
    repo_scan: RepoScan | None = field(default=None, repr=False, compare=False)

    @property
    def strategy(self) -> str:
        """Determine the update strategy based on what changed."""
        if (
            not self.changed_files
            and not self.new_files
            and not self.deleted_files
            and not self.changed_artifact_files
            and not self.new_artifact_files
            and not self.deleted_artifact_files
            and not self.stale_bucket_slugs
            and not self.orphaned_bucket_slugs
        ):
            return "noop"
        if (
            self.new_files
            or self.new_integration_signals
            or self.deleted_files
            or self.orphaned_bucket_slugs
            or self.endpoint_structure_changed
        ):
            return "targeted_replan"
        return "incremental"

    @property
    def total_changes(self) -> int:
        return (
            len(self.changed_files)
            + len(self.new_files)
            + len(self.deleted_files)
            + len(self.changed_artifact_files)
            + len(self.new_artifact_files)
            + len(self.deleted_artifact_files)
        )


@dataclass
class UpdateRunResult:
    """Outcome of executing one smart-update strategy."""

    strategy: str
    pages_updated: int = 0
    pages_failed: int = 0
    pages_skipped: int = 0
    replanned: bool = False
    updated_slugs: list[str] = field(default_factory=list)
    failed_slugs: list[str] = field(default_factory=list)
    repaired_slugs: list[str] = field(default_factory=list)
    deleted_doc_paths: list[str] = field(default_factory=list)
    refreshed_corpora: list[str] = field(default_factory=list)
    chatbot_failed: bool = False

    @property
    def status(self) -> str:
        if self.strategy == "noop" or self.pages_failed == 0:
            return "success"
        return "partial" if self.pages_updated > 0 else "failed"


@dataclass
class UpdateSyncPlan:
    """Resolved top-level sync plan for one update run."""

    baseline_commit: str
    target_commit: str
    change_set: ChangeSet
    strategy: str
    engine_mismatch: bool = False
    chatbot_recovery_needed: bool = False
    force_replan: bool = False


@dataclass
class SemanticImpact:
    """Semantic route-level impacts detected from scan-cache deltas."""

    changed_files: list[str] = field(default_factory=list)
    changed_endpoint_keys: list[str] = field(default_factory=list)
    endpoint_structure_changed: bool = False
    repo_scan: RepoScan | None = field(default=None, repr=False, compare=False)


class SmartUpdater:
    """Orchestrates smart update/replan decisions for the v2 bucket pipeline."""

    def __init__(self, repo_root: Path, cfg: dict[str, Any]) -> None:
        self.repo_root = repo_root
        self.cfg = cfg
        self.output_dir = resolve_output_paths(repo_root, cfg).output_dir
        self.telemetry = RunTelemetry(repo_root, "update")
        self.llm = LLMClient(cfg, telemetry=self.telemetry)
        self.manifest = Manifest(self.output_dir)
        self._since = ""

    def update(
        self, since: str = "HEAD~1", force_replan: bool = False
    ) -> dict[str, Any]:
        paths = assert_safe_for_generation(self.repo_root, self.cfg)
        self.output_dir = paths.output_dir
        self.manifest = Manifest(self.output_dir)
        try:
            with deepdoc_state_lock(self.repo_root):
                stats = self._update_locked(
                    since=since,
                    force_replan=force_replan,
                )
            self.telemetry.finish(
                stats.get("status", "success"),
                strategy=stats.get("strategy", "unknown"),
                changes=stats.get("changes", 0),
                pages_updated=stats.get("pages_updated", 0),
                pages_failed=stats.get("pages_failed", 0),
                pages_skipped=stats.get("pages_skipped", 0),
            )
            return stats
        except BaseException as exc:
            self.telemetry.finish("failed", error_type=type(exc).__name__)
            raise

    def _update_locked(
        self, since: str = "HEAD~1", force_replan: bool = False
    ) -> dict[str, Any]:
        """Run smart update. Returns stats dict."""
        plan = load_plan(self.repo_root)
        if plan is None or not hasattr(plan, "buckets"):
            console.print(
                "[yellow]No v2 bucket plan found. Run [bold]deepdoc generate[/bold] first.[/yellow]"
            )
            return {"status": "no_plan"}

        sync_plan = self._prepare_update(plan, since=since, force_replan=force_replan)
        stats = self._describe_sync_plan(sync_plan)
        if sync_plan.strategy == "noop":
            return self._finish_noop(plan, sync_plan, stats)
        run_result = self._execute_strategy(plan, sync_plan)
        self._record_update_stats(stats, run_result)
        self._publish_update(plan, sync_plan, run_result)
        self._print_update_summary(stats)
        return stats

    def _prepare_update(
        self, plan: DocPlan, *, since: str, force_replan: bool
    ) -> UpdateSyncPlan:
        self._since = since
        prev_summary = ledger_summary(self.repo_root)
        sync_state = load_sync_state(self.repo_root) or {}
        console.print(
            Panel(
                f"[bold]Smart Update[/bold]\n\n"
                f"Existing plan: {len(plan.buckets)} buckets "
                f"({prev_summary.get('total', 0)} generated, "
                f"{prev_summary.get('total_words', 0):,} words)\n"
                f"Bucket types: {prev_summary.get('by_bucket_type', {})}",
                border_style="blue",
            )
        )

        with self.telemetry.span("update.build_sync_plan"):
            sync_plan = self._build_sync_plan(
                plan,
                since=since,
                sync_state=sync_state,
                force_replan=force_replan,
            )
        return sync_plan

    def _describe_sync_plan(self, sync_plan: UpdateSyncPlan) -> dict[str, Any]:
        stats: dict[str, Any] = {}
        change_set = sync_plan.change_set
        self._print_change_set(change_set)
        stats["changes"] = change_set.total_changes
        stats["strategy"] = sync_plan.strategy
        stats["baseline_commit"] = sync_plan.baseline_commit
        stats["target_commit"] = sync_plan.target_commit

        if sync_plan.engine_mismatch:
            console.print(
                "[yellow]Engine fingerprint changed since the last sync; forcing a full replan.[/yellow]"
            )
        elif sync_plan.force_replan:
            console.print("[yellow]Full replan forced for this update run.[/yellow]")
        elif change_set.strategy == "noop" and sync_plan.chatbot_recovery_needed:
            console.print(
                "[yellow]Chatbot index is incomplete; refreshing missing corpora only.[/yellow]"
            )
        console.print(
            f"[dim]Sync baseline: {sync_plan.baseline_commit[:10]}... -> {sync_plan.target_commit[:10]}...[/dim]"
        )

        return stats

    def _finish_noop(
        self, plan: DocPlan, sync_plan: UpdateSyncPlan, stats: dict[str, Any]
    ) -> dict[str, Any]:
        run_result = UpdateRunResult(strategy=sync_plan.strategy)
        console.print("[green]✓ All documentation is up-to-date.[/green]")
        stats["strategy"] = "noop"
        stats["pages_updated"] = 0
        stats["pages_failed"] = 0
        stats["pages_skipped"] = 0
        stats["replanned"] = False
        stats["status"] = "success"
        self._save_update_sync_state(
            target_commit=sync_plan.target_commit,
            strategy="noop",
            pages_updated=0,
            pages_failed=0,
            plan=plan,
        )
        self._save_update_sync_receipt(sync_plan, run_result)
        return stats

    def _execute_strategy(
        self, plan: DocPlan, sync_plan: UpdateSyncPlan
    ) -> UpdateRunResult:
        change_set = sync_plan.change_set
        if sync_plan.strategy == "full_replan":
            # Only reachable via engine_mismatch or explicit force_replan override
            # in _build_sync_plan — never auto-triggered by ChangeSet.strategy.
            console.print(
                Panel(
                    "[bold yellow]Strategy: Full Replan[/bold yellow]\n"
                    "Reason: engine fingerprint changed or replan explicitly forced",
                    border_style="yellow",
                )
            )
            with self.telemetry.span("update.full_replan"):
                return self._full_replan_and_generate()

        elif sync_plan.strategy == "targeted_replan":
            self._print_targeted_replan_reasons(change_set)
            with self.telemetry.span("update.targeted_replan"):
                return self._targeted_replan(plan, change_set)

        console.print(
            Panel(
                f"[bold green]Strategy: Incremental Update[/bold green]\n"
                f"{len(change_set.stale_bucket_slugs)} stale bucket(s) to regenerate",
                border_style="green",
            )
        )
        with self.telemetry.span("update.incremental"):
            return self._incremental_update(plan, change_set)

    @staticmethod
    def _print_targeted_replan_reasons(change_set: ChangeSet) -> None:
        reasons: list[str] = []
        if change_set.new_files:
            reasons.append(f"{len(change_set.new_files)} new file(s)")
        if change_set.new_integration_signals:
            reasons.append(
                f"{len(change_set.new_integration_signals)} new integration signal(s): "
                f"{', '.join(change_set.new_integration_signals[:5])}"
            )
        if change_set.deleted_files:
            reasons.append(f"{len(change_set.deleted_files)} deleted file(s)")
        if change_set.orphaned_bucket_slugs:
            reasons.append(
                f"{len(change_set.orphaned_bucket_slugs)} orphaned bucket(s)"
            )
        if change_set.endpoint_structure_changed:
            reasons.append("endpoint structure changed")
        console.print(
            Panel(
                "[bold cyan]Strategy: Targeted Replan[/bold cyan]\n"
                f"Reason: {'; '.join(reasons) or 'structural change detected'}",
                border_style="cyan",
            )
        )

    @staticmethod
    def _record_update_stats(
        stats: dict[str, Any], run_result: UpdateRunResult
    ) -> None:
        stats["strategy"] = run_result.strategy
        stats["pages_updated"] = run_result.pages_updated
        stats["pages_failed"] = run_result.pages_failed
        stats["pages_skipped"] = run_result.pages_skipped
        stats["replanned"] = run_result.replanned
        stats["status"] = run_result.status
        stats["updated_slugs"] = list(run_result.updated_slugs)
        stats["failed_slugs"] = list(run_result.failed_slugs)
        stats["chatbot_corpora"] = list(run_result.refreshed_corpora)
        stats["chatbot_failed"] = run_result.chatbot_failed

    def _publish_update(
        self, plan: DocPlan, sync_plan: UpdateSyncPlan, run_result: UpdateRunResult
    ) -> None:
        # Use the executed strategy if the planned strategy changed during the run.
        executed_strategy = run_result.strategy
        # Add whats-changed before rebuilding navigation so it appears on the first update.
        if executed_strategy not in {"noop", "full_replan"}:
            self._append_changelog(sync_plan, run_result)

        if executed_strategy != "noop":
            updated_plan = load_plan(self.repo_root) or plan
            self._rebuild_nav(updated_plan, run_result.repaired_slugs)

        # When full_replan fires (engine_mismatch / force_replan), pipeline_v2
        # already saves state internally — skip double-save only for that case.
        if executed_strategy != "full_replan":
            self._save_update_sync_state(
                target_commit=sync_plan.target_commit,
                strategy=executed_strategy,
                pages_updated=run_result.pages_updated,
                pages_failed=run_result.pages_failed,
                plan=plan,
            )
        self._save_update_sync_receipt(sync_plan, run_result)

    @staticmethod
    def _print_update_summary(stats: dict[str, Any]) -> None:
        console.print(
            Panel.fit(
                f"[bold green]Smart Update Complete[/bold green]\n\n"
                f"  Strategy:      [cyan]{stats['strategy']}[/cyan]\n"
                f"  Pages updated: [cyan]{stats.get('pages_updated', 0)}[/cyan]\n"
                f"  Pages failed:  [cyan]{stats.get('pages_failed', 0)}[/cyan]\n"
                f"  Replanned:     [cyan]{'yes' if stats.get('replanned') else 'no'}[/cyan]",
                border_style="green",
            )
        )

    def _build_sync_plan(
        self,
        plan: DocPlan,
        *,
        since: str,
        sync_state: dict[str, Any],
        force_replan: bool,
    ) -> UpdateSyncPlan:
        """Build one shared update plan for docs and chatbot refresh."""
        target_commit = self._resolve_head_commit()
        change_set = self._classify_changes(plan, since)
        if (
            sync_state.get("status") in {"partial", "failed"}
            and sync_state.get("last_attempted_commit") == target_commit
            and since == sync_state.get("last_synced_commit")
        ):
            self._keep_finished_pages(plan, change_set, target_commit)
        strategy = change_set.strategy
        chatbot_recovery_needed = (
            chatbot_enabled(self.cfg)
            and strategy == "noop"
            and chatbot_index_needs_refresh(self.repo_root, self.cfg)
        )
        engine_mismatch = sync_state.get("engine_fingerprint") != ENGINE_FINGERPRINT

        if engine_mismatch or force_replan:
            strategy = "full_replan"
        elif strategy == "noop" and chatbot_recovery_needed:
            strategy = "incremental"

        return UpdateSyncPlan(
            baseline_commit=since,
            target_commit=target_commit,
            change_set=change_set,
            strategy=strategy,
            engine_mismatch=engine_mismatch,
            chatbot_recovery_needed=chatbot_recovery_needed,
            force_replan=force_replan,
        )

    def _keep_finished_pages(
        self, plan: DocPlan, change_set: ChangeSet, target_commit: str
    ) -> None:
        """Leave out what the failed update of this same commit already wrote.

        The baseline stays behind until every page is written, so the diff still
        contains all changes, and every page would be paid for a second time.
        """
        finished = finished_pages(plan, self.repo_root, self.output_dir)
        repeated = finished & set(change_set.stale_bucket_slugs)
        change_set.stale_bucket_slugs = [
            slug for slug in change_set.stale_bucket_slugs if slug not in finished
        ]
        receipt = load_sync_receipt(self.repo_root) or {}
        if receipt.get("replanned") and receipt.get("target_commit") == target_commit:
            # The failed attempt planned these. When planning itself failed, it fell
            # back to an incremental update, and they still need a page.
            change_set.new_integration_signals = []
        if repeated:
            console.print(
                f"[dim]Keeping {len(repeated)} page(s) that the last update already "
                "wrote for this commit.[/dim]"
            )

    # ── Strategy implementations ─────────────────────────────────────────

    def _execution_scan(self, change_set: ChangeSet, purpose: str) -> RepoScan:
        """Reuse the current run's semantic scan or perform one fallback scan."""
        if change_set.repo_scan is not None:
            console.print("[dim]Reusing semantic-classification scan...[/dim]")
            self.telemetry.counter("update.scan_reused")
            return change_set.repo_scan

        from .planner import scan_repo as bucket_scan_repo

        console.print(f"[dim]Scanning repo for {purpose}...[/dim]")
        return bucket_scan_repo(
            self.repo_root,
            self.cfg,
            telemetry=self.telemetry,
        )

    def _full_replan_and_generate(self) -> UpdateRunResult:
        """Run the full pipeline from scratch."""
        from .pipeline_v2 import PipelineV2

        pipeline = PipelineV2(
            self.repo_root,
            self.cfg,
            telemetry=self.telemetry,
        )
        result = pipeline.run(force=True, reconcile=True)
        chatbot_stats = result.get("chatbot", {}) if isinstance(result, dict) else {}
        return UpdateRunResult(
            strategy="full_replan",
            pages_updated=result.get("pages_generated", 0),
            pages_failed=result.get("pages_failed", 0),
            failed_slugs=list(result.get("failed_slugs") or []),
            pages_skipped=result.get("pages_skipped", 0),
            replanned=True,
            refreshed_corpora=list(chatbot_stats.get("corpora_refreshed", [])),
            chatbot_failed=bool(result.get("chatbot_error")),
        )

    def _sync_chatbot_incremental(
        self,
        *,
        plan: DocPlan,
        scan: RepoScan,
        changed_files: list[str],
        deleted_files: list[str],
        changed_doc_slugs: list[str],
    ) -> dict[str, Any]:
        """Sync chatbot state without allowing a scoped scan to truncate recovery."""
        from .chatbot.indexer import ChatbotIndexer

        indexer = ChatbotIndexer(
            self.repo_root,
            self.cfg,
            telemetry=self.telemetry,
        )
        recovery_corpora = (
            indexer.source_backed_corpora_needing_rebuild() if scan.scan_scope else []
        )
        chatbot_scan = scan
        if recovery_corpora:
            from .planner import scan_repo as bucket_scan_repo

            console.print(
                "[dim]Chatbot recovery requires a complete source scan: "
                f"{', '.join(recovery_corpora)}[/dim]"
            )
            self.telemetry.counter("update.chatbot_full_scan_for_recovery")
            chatbot_scan = bucket_scan_repo(
                self.repo_root,
                self.cfg,
                telemetry=self.telemetry,
            )
            if "relationship" in recovery_corpora:
                from .call_graph import build_call_graph

                chatbot_scan.call_graph = build_call_graph(
                    chatbot_scan.parsed_files,
                    chatbot_scan.file_contents,
                    chatbot_scan.api_endpoints,
                )

        return indexer.sync_incremental(
            plan=plan,
            scan=chatbot_scan,
            output_dir=self.output_dir,
            changed_files=changed_files,
            deleted_files=deleted_files,
            changed_doc_slugs=changed_doc_slugs,
            has_openapi=chatbot_scan.has_openapi,
        )

    def _handle_deleted_files(self, plan: DocPlan, change_set: ChangeSet) -> DocPlan:
        """Remove deleted files from bucket owned_files; clean up fully empty buckets."""
        if not change_set.deleted_files and not change_set.orphaned_bucket_slugs:
            return plan

        deleted_set = set(change_set.deleted_files)
        orphaned_set = set(change_set.orphaned_bucket_slugs)
        updated_buckets = []
        removed_slugs: list[str] = []

        for bucket in plan.buckets:
            if bucket.slug in orphaned_set:
                removed_slugs.append(bucket.slug)
                continue
            if any(f in deleted_set for f in bucket.owned_files):
                bucket.owned_files = [
                    f for f in bucket.owned_files if f not in deleted_set
                ]
                if bucket.slug not in change_set.stale_bucket_slugs:
                    change_set.stale_bucket_slugs.append(bucket.slug)
            updated_buckets.append(bucket)

        if removed_slugs:
            keep_slugs = {b.slug for b in updated_buckets}
            deleted_paths = cleanup_stale_generated_files(
                self.repo_root,
                self.output_dir,
                keep_slugs,
                handwritten=self._foreign_pages(),
            )
            change_set.deleted_doc_paths = deleted_paths
            prune_generation_ledger(self.repo_root, keep_slugs)
            if deleted_paths:
                console.print(
                    f"  [dim]Removed {len(deleted_paths)} doc(s) for deleted bucket(s): "
                    f"{', '.join(removed_slugs)}[/dim]"
                )

            clean_nav = {}
            for section, entries in plan.nav_structure.items():
                clean_entries = []
                for entry in entries:
                    if isinstance(entry, dict):
                        if entry["parent_slug"] in removed_slugs:
                            continue
                        children = [
                            c for c in entry["children"] if c not in removed_slugs
                        ]
                        if children:
                            entry["children"] = children
                            clean_entries.append(entry)
                        else:
                            clean_entries.append(entry["parent_slug"])
                    elif entry not in removed_slugs:
                        clean_entries.append(entry)
                if clean_entries:
                    clean_nav[section] = clean_entries
            plan.nav_structure = clean_nav

        plan.buckets = updated_buckets
        return plan

    def _targeted_replan(self, plan: DocPlan, change_set: ChangeSet) -> UpdateRunResult:
        """Replan only to discover new buckets for new integrations/files,
        then merge with existing plan and regenerate stale buckets.
        """
        from .generator import BucketGenerationEngine
        from .planner import (
            plan_docs as bucket_plan_docs,
        )

        # Step 0: clean up deleted files and orphaned buckets before any LLM work
        plan = self._handle_deleted_files(plan, change_set)
        # Remove orphaned slugs from stale set — they've been deleted, not stale
        orphaned_set = set(change_set.orphaned_bucket_slugs)
        if orphaned_set:
            change_set.stale_bucket_slugs = [
                s for s in change_set.stale_bucket_slugs if s not in orphaned_set
            ]

        # Invalidate call graph cache if source files changed
        _invalidate_call_graph_cache(
            self.repo_root,
            change_set.changed_files
            + change_set.new_files
            + change_set.semantic_changed_files,
        )

        scan = self._execution_scan(change_set, "targeted replan")

        console.print("[dim]Running planner on new files only...[/dim]")
        # Build a mini-config scoped to new + changed files
        mini_cfg = dict(self.cfg)
        mini_cfg["include"] = change_set.new_files + change_set.changed_files

        try:
            new_plan = bucket_plan_docs(
                scan, mini_cfg, self.llm, repo_root=self.repo_root, review=False
            )
        except Exception as e:
            console.print(
                f"[yellow]⚠ Targeted replan failed ({e}) — falling back to incremental[/yellow]"
            )
            return self._incremental_update(plan, change_set)

        dropped = {b.slug for b in new_plan.buckets if is_introduction(b)} - {
            b.slug for b in plan.buckets
        }
        merged_plan, added, updated_existing_slugs = self._merge_targeted_plan(
            plan, new_plan, scan
        )
        remove_from_nav(merged_plan, dropped)
        added_buckets = set(map(id, added))
        # Collision handling below can change slugs, so keep hold of the pages.
        stale_ids = {
            id(b)
            for b in merged_plan.buckets
            if b.slug in {*change_set.stale_bucket_slugs, *updated_existing_slugs}
        } | added_buckets
        avoid_handwritten_pages(
            merged_plan,
            self.output_dir,
            self._foreign_pages(),
        )
        added = [b for b in merged_plan.buckets if id(b) in added_buckets]

        if change_set.new_files and not added and not updated_existing_slugs:
            console.print(
                "[yellow]⚠ New files did not map to new buckets — they will be picked up on the next explicit replan[/yellow]"
            )

        if added:
            console.print(f"  [green]+{len(added)} new bucket(s) discovered:[/green]")
            for b in added:
                console.print(f"    [cyan]{b.title}[/cyan] ({b.bucket_type})")

        # Mark all stale + new buckets for regeneration
        stale_buckets = [b for b in merged_plan.buckets if id(b) in stale_ids]

        mini_plan = DocPlan(
            buckets=stale_buckets,
            nav_structure=merged_plan.nav_structure,
            skipped_files=merged_plan.skipped_files,
        )

        engine = BucketGenerationEngine(
            repo_root=self.repo_root,
            cfg=self.cfg,
            llm=self.llm,
            scan=scan,
            plan=merged_plan,
            output_dir=self.output_dir,
        )
        engine.plan = mini_plan
        engine.revise_published = True
        engine.revise_since = self._since
        gen_results = engine.generate_all(force=True)
        save_all(merged_plan, scan, gen_results, self.repo_root, self.output_dir)
        # Removed or renamed pages leave dead links on pages that did not change.
        # Repair before the chatbot sync, which indexes the page text.
        repaired_slugs = repair_site_links(self.repo_root, self.output_dir, merged_plan)
        chatbot_ok = True
        updated_slugs = sorted(
            {
                result.bucket.slug
                for result in gen_results
                if result.content is not None and not result.error
            }
        )
        failed_slugs = sorted(
            {result.bucket.slug for result in gen_results if result.error}
        )
        refreshed_corpora: list[str] = []
        if chatbot_enabled(self.cfg):
            try:
                chatbot_stats = self._sync_chatbot_incremental(
                    plan=merged_plan,
                    scan=scan,
                    changed_files=(
                        change_set.changed_files
                        + change_set.new_files
                        + change_set.semantic_changed_files
                        + change_set.changed_artifact_files
                        + change_set.new_artifact_files
                    ),
                    deleted_files=change_set.deleted_files
                    + change_set.deleted_artifact_files
                    + change_set.deleted_doc_paths,
                    changed_doc_slugs=sorted({*updated_slugs, *repaired_slugs}),
                )
                refreshed_corpora = list(chatbot_stats.get("corpora_refreshed", []))
            except Exception as e:
                chatbot_ok = False
                console.print(f"[yellow]⚠ Chatbot sync failed: {e}[/yellow]")

        summary = summarize_generation_results(gen_results)
        return UpdateRunResult(
            strategy="targeted_replan",
            pages_updated=summary.succeeded,
            pages_failed=summary.failed + (0 if chatbot_ok else 1),
            pages_skipped=summary.skipped,
            replanned=True,
            updated_slugs=updated_slugs,
            repaired_slugs=repaired_slugs,
            failed_slugs=failed_slugs,
            refreshed_corpora=refreshed_corpora,
            chatbot_failed=not chatbot_ok,
            deleted_doc_paths=list(change_set.deleted_doc_paths),
        )

    def _foreign_pages(self) -> set[Path]:
        return inspect_output_root(
            self.repo_root, self.output_dir, kind="output"
        ).foreign_files

    def _incremental_update(
        self, plan: DocPlan, change_set: ChangeSet
    ) -> UpdateRunResult:
        """Regenerate only the stale buckets identified in the change set."""
        from .generator import BucketGenerationEngine

        stale_slugs = set(change_set.stale_bucket_slugs)
        chatbot_stats: dict[str, Any] | None = None

        # Invalidate call graph cache if source files changed
        _invalidate_call_graph_cache(
            self.repo_root,
            change_set.changed_files
            + change_set.new_files
            + change_set.semantic_changed_files,
        )

        scan = self._execution_scan(change_set, "incremental update")
        gen_results = []
        if stale_slugs:
            stale_buckets = [b for b in plan.buckets if b.slug in stale_slugs]
            # A page that was planned but never written may have been taken since.
            avoid_handwritten_pages(plan, self.output_dir, self._foreign_pages())
            mini_plan = DocPlan(
                buckets=stale_buckets,
                nav_structure=plan.nav_structure,
                skipped_files=plan.skipped_files,
            )

            engine = BucketGenerationEngine(
                repo_root=self.repo_root,
                cfg=self.cfg,
                llm=self.llm,
                scan=scan,
                plan=plan,
                output_dir=self.output_dir,
            )
            engine.plan = mini_plan
            engine.revise_published = True
            engine.revise_since = self._since

            gen_results = engine.generate_all(force=True)
        else:
            console.print(
                "[green]✓ No stale buckets. Refreshing chatbot indexes only.[/green]"
            )

        save_all(plan, scan, gen_results, self.repo_root, self.output_dir)
        # Removed or renamed pages leave dead links on pages that did not change.
        # Repair before the chatbot sync, which indexes the page text.
        repaired_slugs = repair_site_links(self.repo_root, self.output_dir, plan)
        chatbot_ok = True
        updated_slugs = sorted(
            {
                result.bucket.slug
                for result in gen_results
                if result.content is not None and not result.error
            }
        )
        failed_slugs = sorted(
            {result.bucket.slug for result in gen_results if result.error}
        )
        if chatbot_enabled(self.cfg):
            try:
                chatbot_stats = self._sync_chatbot_incremental(
                    plan=plan,
                    scan=scan,
                    changed_files=(
                        change_set.changed_files
                        + change_set.new_files
                        + change_set.semantic_changed_files
                        + change_set.changed_artifact_files
                        + change_set.new_artifact_files
                    ),
                    deleted_files=change_set.deleted_files
                    + change_set.deleted_artifact_files
                    + change_set.deleted_doc_paths,
                    changed_doc_slugs=sorted({*updated_slugs, *repaired_slugs}),
                )
            except Exception as e:
                chatbot_ok = False
                console.print(f"[yellow]⚠ Chatbot sync failed: {e}[/yellow]")

        summary = summarize_generation_results(gen_results)
        return UpdateRunResult(
            strategy="incremental",
            pages_updated=summary.succeeded,
            pages_failed=summary.failed + (0 if chatbot_ok else 1),
            pages_skipped=summary.skipped,
            updated_slugs=updated_slugs,
            repaired_slugs=repaired_slugs,
            failed_slugs=failed_slugs,
            refreshed_corpora=list((chatbot_stats or {}).get("corpora_refreshed", [])),
            chatbot_failed=not chatbot_ok,
            deleted_doc_paths=list(change_set.deleted_doc_paths),
        )

    # ── Change classification ────────────────────────────────────────────

    def _classify_changes(self, plan: DocPlan, since: str) -> ChangeSet:
        """Classify the current repo state against the saved plan.

        Sources of change info:
        1. Git diff (if available) for file add/delete/modify
        2. Ledger hash comparison for content changes
        3. Integration signal scan for new integrations
        """
        cs = ChangeSet()

        # Known files from the saved plan
        plan_files: set[str] = set()
        source_plan_files: set[str] = set()
        for b in plan.buckets:
            tracked = set(tracked_bucket_files(b))
            plan_files.update(tracked)
            source_plan_files.update(b.owned_files)
        cs.total_plan_files = len(plan_files)

        # Get changed files
        git_changes = self._get_git_changes(since)
        modified_git = {r for r, t in git_changes if t == "M"}
        added_git = {r for r, t in git_changes if t == "A"}
        deleted_git = {r for r, t in git_changes if t == "D"}

        # Modified: files in the plan that changed
        cs.changed_files = sorted(modified_git & source_plan_files)
        cs.deleted_files = sorted(deleted_git & source_plan_files)
        cs.changed_artifact_files = sorted(
            f for f in modified_git if is_artifact_file_path(f) and f in plan_files
        )
        cs.new_artifact_files = sorted(f for f in added_git if is_artifact_file_path(f))
        cs.deleted_artifact_files = sorted(
            f for f in deleted_git if is_artifact_file_path(f)
        )

        # New: added files not covered by any bucket
        cs.new_files = sorted(
            f for f in added_git if f not in plan_files and self._is_source_file(f)
        )

        # If git diff is unavailable or empty, fall back to stale output detection.
        if not git_changes:
            cs.stale_bucket_slugs = self._find_recovery_stale_buckets(plan)
        else:
            cs.stale_bucket_slugs = self._map_files_to_stale_slugs(
                plan,
                set(
                    cs.changed_files
                    + cs.deleted_files
                    + cs.changed_artifact_files
                    + cs.deleted_artifact_files
                ),
            )
            semantic_impact = self._detect_semantic_impacts(plan, cs)
            cs.semantic_changed_files = semantic_impact.changed_files
            cs.semantic_changed_endpoint_keys = semantic_impact.changed_endpoint_keys
            cs.endpoint_structure_changed = semantic_impact.endpoint_structure_changed
            cs.repo_scan = semantic_impact.repo_scan
            if cs.semantic_changed_files:
                cs.stale_bucket_slugs = sorted(
                    set(cs.stale_bucket_slugs)
                    | set(
                        self._map_files_to_stale_slugs(
                            plan, set(cs.semantic_changed_files)
                        )
                    )
                )

        # Check for new integration signals in changed/new files
        cs.new_integration_signals = self._scan_for_new_integrations(
            plan, cs.new_files + cs.changed_files
        )

        # Detect orphaned buckets: buckets where ALL owned files are gone.
        # These need a replan — their docs describe code that no longer exists.
        for b in plan.buckets:
            if not b.owned_files:
                continue
            all_gone = all(not (self.repo_root / f).exists() for f in b.owned_files)
            if all_gone:
                cs.orphaned_bucket_slugs.append(b.slug)

        return cs

    def _get_git_changes(self, since: str) -> list[tuple[str, str]]:
        """Get list of (relative_path, change_type) from git diff.

        Handles M (modified), A (added), D (deleted), and R (renamed).
        Renames are decomposed into D (old path) + A (new path).

        Smart update is commit-based: only the saved baseline commit and the
        current HEAD participate in the diff.
        """
        try:
            import git

            repo = git.Repo(self.repo_root)
        except Exception as exc:
            raise click.ClickException(_NOT_A_REPOSITORY) from exc
        self._warn_about_uncommitted_changes(repo)

        # ── Committed changes: since..HEAD ────────────────────────────
        try:
            diff = repo.git.diff("--name-status", since, "HEAD")
        except Exception as exc:
            shallow = (self.repo_root / ".git" / "shallow").exists()
            raise click.ClickException(
                f"The last documented commit ({since[:12]}) is not in this clone.\n"
                + (
                    "This is a shallow clone. Fetch the full history first: "
                    "`git fetch --unshallow`, or `fetch-depth: 0` in actions/checkout."
                    if shallow
                    else "The history was probably rewritten. Run `deepdoc update "
                    "--since <commit>` with a commit that still exists, or "
                    "`deepdoc generate --force`."
                )
            ) from exc

        status_by_path: dict[str, str] = {}

        def merge_change(path: str, status: str, *, overwrite: bool) -> None:
            if not path:
                return
            if overwrite or path not in status_by_path:
                status_by_path[path] = status

        for line in diff.strip().splitlines():
            if not line.strip():
                continue
            parts = line.strip().split("\t")
            if len(parts) < 2:
                continue
            status_code = parts[0][0]  # First char: M/A/D/R/C
            if status_code == "R" and len(parts) >= 3:
                # Rename: source is gone — delete old, add new
                merge_change(parts[1], "D", overwrite=True)
                merge_change(parts[2], "A", overwrite=True)
            elif status_code == "C" and len(parts) >= 3:
                # Copy: source still exists — only add the new path
                merge_change(parts[2], "A", overwrite=True)
            else:
                merge_change(parts[-1], status_code, overwrite=True)

        filtered = [
            (path, status)
            for path, status in status_by_path.items()
            if not self._is_deepdoc_managed_path(path)
        ]
        return sorted(filtered)

    def _warn_about_uncommitted_changes(self, repo: Any) -> None:
        try:
            status = repo.git.status("--porcelain", "--untracked-files=no")
        except Exception:
            return
        if not isinstance(status, str):
            return
        changed = [line[3:] for line in status.splitlines() if len(line) > 3]
        sources = [
            path
            for path in changed
            if self._is_source_file(path) and not self._is_deepdoc_managed_path(path)
        ]
        if sources:
            console.print(
                f"[yellow]⚠ {len(sources)} source file(s) have uncommitted changes. "
                "Update compares commits, so those changes are not documented until "
                "you commit them.[/yellow]"
            )

    def _map_files_to_stale_slugs(
        self, plan: DocPlan, changed_files: set[str]
    ) -> list[str]:
        """Find bucket slugs that own any of the changed files."""
        stale: set[str] = set()
        for b in plan.buckets:
            if set(tracked_bucket_files(b)) & changed_files:
                stale.add(b.slug)
        # Also include buckets whose ledger is missing/failed
        stale.update(
            find_stale_buckets(plan, self.repo_root, output_dir=self.output_dir)
        )
        return sorted(stale)

    def _detect_semantic_impacts(
        self, plan: DocPlan, change_set: ChangeSet
    ) -> SemanticImpact:
        """Detect endpoint semantic changes from the saved scan cache to the current repo."""
        changed_paths = sorted(
            set(
                change_set.changed_files
                + change_set.new_files
                + change_set.deleted_files
                + change_set.changed_artifact_files
                + change_set.new_artifact_files
                + change_set.deleted_artifact_files
            )
        )
        if not changed_paths:
            return SemanticImpact()

        previous_scan = load_scan_cache(self.repo_root) or {}
        cached_endpoints = previous_scan.get("api_endpoints")
        previous_endpoints = (
            cached_endpoints if isinstance(cached_endpoints, list) else []
        )
        scan_scope, replacement_routes, fallback_reason = self._semantic_scan_scope(
            plan,
            change_set,
            previous_scan,
        )

        try:
            from .planner import scan_repo as bucket_scan_repo

            if fallback_reason:
                console.print(
                    f"[dim]Semantic scan using full-repository fallback: {fallback_reason}[/dim]"
                )
                self.telemetry.counter("update.scan_full_fallback")
            else:
                console.print(
                    f"[dim]Semantic scan scoped to {len(scan_scope)} dependency file(s)...[/dim]"
                )
                self.telemetry.counter("update.scan_scoped")
            current_scan = bucket_scan_repo(
                self.repo_root,
                self.cfg,
                telemetry=self.telemetry,
                scan_paths=None if fallback_reason else scan_scope,
            )
        except Exception:
            if fallback_reason:
                return SemanticImpact()
            console.print(
                "[dim]Scoped semantic scan failed; retrying once with the full repository...[/dim]"
            )
            self.telemetry.counter("update.scan_full_fallback")
            current_scan = bucket_scan_repo(
                self.repo_root,
                self.cfg,
                telemetry=self.telemetry,
            )
            fallback_reason = "scoped scan failed"

        if not fallback_reason:
            current_scan.api_endpoints = self._merge_scoped_endpoints(
                previous_endpoints,
                current_scan.api_endpoints,
                replacement_routes,
            )

        impact = self._compute_endpoint_semantic_impact(
            previous_endpoints,
            current_scan.api_endpoints,
        )
        impact.repo_scan = current_scan
        return impact

    def _semantic_scan_scope(
        self,
        plan: DocPlan,
        change_set: ChangeSet,
        previous_scan: dict[str, Any],
    ) -> tuple[set[str], set[str], str]:
        """Return a safe source closure or a reason to use the full repository."""
        previous_endpoints = previous_scan.get("api_endpoints")
        if not isinstance(previous_endpoints, list):
            return set(), set(), "scan cache is missing endpoint metadata"
        if previous_scan.get("scan_complete") is False:
            return set(), set(), "scan cache is not a complete repository snapshot"
        if (
            change_set.new_files
            or change_set.deleted_files
            or change_set.changed_artifact_files
            or change_set.new_artifact_files
            or change_set.deleted_artifact_files
        ):
            return set(), set(), "structural or artifact files changed"

        changed = set(change_set.changed_files)
        config_paths = set(previous_scan.get("config_files") or [])
        openapi_paths = set(previous_scan.get("openapi_paths") or [])
        if changed & (config_paths | openapi_paths):
            return set(), set(), "configuration or OpenAPI inputs changed"

        tracked_files = {
            file_path
            for bucket in plan.buckets
            for file_path in tracked_bucket_files(bucket)
        }
        if not changed or not changed <= tracked_files:
            return set(), set(), "changed files are outside the saved plan"

        scope = set(changed)
        replacement_routes = set(changed)
        changed_scope = True
        while changed_scope:
            before = len(scope)
            for bucket in plan.buckets:
                bucket_files = set(tracked_bucket_files(bucket))
                if scope & bucket_files:
                    scope.update(bucket_files)
            for endpoint in previous_endpoints:
                owned_files = set(endpoint_owned_files(endpoint))
                if not scope & owned_files:
                    continue
                route_file = str(endpoint.get("route_file") or "")
                if not route_file:
                    return set(), set(), "cached endpoint route ownership is incomplete"
                if str(endpoint.get("framework") or "").lower() == "django":
                    return set(), set(), "Django URL resolution requires a full scan"
                scope.update(owned_files)
                replacement_routes.add(route_file)
            changed_scope = len(scope) != before

        scope.update(previous_scan.get("entry_points") or [])
        scope.update(config_paths)
        scope = {path for path in scope if path and (self.repo_root / path).is_file()}
        total_files = int(previous_scan.get("total_files") or 0)
        if total_files and len(scope) * 2 >= total_files:
            return set(), set(), "dependency scope covers at least half the repository"
        return scope, replacement_routes, ""

    def _merge_scoped_endpoints(
        self,
        previous_endpoints: list[dict[str, Any]],
        current_endpoints: list[dict[str, Any]],
        replacement_routes: set[str],
    ) -> list[dict[str, Any]]:
        """Replace authoritative route slices while retaining unaffected endpoints."""

        def route_file(endpoint: dict[str, Any]) -> str:
            return str(endpoint.get("route_file") or endpoint.get("file") or "")

        merged = [
            endpoint
            for endpoint in previous_endpoints
            if route_file(endpoint) not in replacement_routes
        ]
        merged.extend(
            endpoint
            for endpoint in current_endpoints
            if route_file(endpoint) in replacement_routes
        )
        return sorted(
            merged,
            key=lambda endpoint: (
                self._endpoint_identity_key(endpoint),
                route_file(endpoint),
                str(endpoint.get("handler_file") or endpoint.get("file") or ""),
            ),
        )

    def _compute_endpoint_semantic_impact(
        self,
        previous_endpoints: list[dict[str, Any]],
        current_endpoints: list[dict[str, Any]],
    ) -> SemanticImpact:
        """Compare endpoint records and identify structural vs metadata-only changes."""
        previous_by_key = self._group_endpoints_by_identity(previous_endpoints)
        current_by_key = self._group_endpoints_by_identity(current_endpoints)

        previous_keys = set(previous_by_key)
        current_keys = set(current_by_key)
        changed_keys: set[str] = set()
        changed_files: set[str] = set()

        if previous_keys != current_keys:
            for endpoint_key in sorted(previous_keys ^ current_keys):
                changed_keys.add(endpoint_key)
                for endpoint in previous_by_key.get(endpoint_key, []):
                    changed_files.update(endpoint_owned_files(endpoint))
                for endpoint in current_by_key.get(endpoint_key, []):
                    changed_files.update(endpoint_owned_files(endpoint))

        for endpoint_key in sorted(previous_keys & current_keys):
            previous_fingerprint = sorted(
                self._endpoint_metadata_fingerprint(endpoint)
                for endpoint in previous_by_key.get(endpoint_key, [])
            )
            current_fingerprint = sorted(
                self._endpoint_metadata_fingerprint(endpoint)
                for endpoint in current_by_key.get(endpoint_key, [])
            )
            if previous_fingerprint == current_fingerprint:
                continue
            changed_keys.add(endpoint_key)
            for endpoint in previous_by_key.get(endpoint_key, []):
                changed_files.update(endpoint_owned_files(endpoint))
            for endpoint in current_by_key.get(endpoint_key, []):
                changed_files.update(endpoint_owned_files(endpoint))

        return SemanticImpact(
            changed_files=sorted(changed_files),
            changed_endpoint_keys=sorted(changed_keys),
            endpoint_structure_changed=previous_keys != current_keys,
        )

    def _group_endpoints_by_identity(
        self,
        endpoints: list[dict[str, Any]],
    ) -> dict[str, list[dict[str, Any]]]:
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for endpoint in endpoints:
            grouped[self._endpoint_identity_key(endpoint)].append(endpoint)
        return grouped

    def _endpoint_identity_key(self, endpoint: dict[str, Any]) -> str:
        method = str(endpoint.get("method", "GET") or "GET").upper()
        path = str(endpoint.get("path", "") or "")
        return f"{method} {path}"

    def _endpoint_metadata_fingerprint(self, endpoint: dict[str, Any]) -> str:
        middleware = endpoint.get("middleware") or []
        middleware_list = middleware if isinstance(middleware, list) else [middleware]
        ordered_middleware = tuple(str(item) for item in middleware_list if item)
        return repr(
            (
                str(endpoint.get("framework", "") or ""),
                str(endpoint.get("handler", "") or ""),
                str(endpoint.get("route_file", "") or endpoint.get("file", "") or ""),
                str(
                    endpoint.get("handler_file", "")
                    or endpoint.get("file", "")
                    or endpoint.get("route_file", "")
                    or ""
                ),
                ordered_middleware,
                str(endpoint.get("request_body", "") or ""),
                str(endpoint.get("response_type", "") or ""),
            )
        )

    def _find_recovery_stale_buckets(self, plan: DocPlan) -> list[str]:
        """Return buckets that need recovery even without new committed changes."""
        return pending_pages(plan, self.repo_root, self.output_dir)

    def _scan_for_new_integrations(
        self, plan: DocPlan, files_to_check: list[str]
    ) -> list[str]:
        """Check changed/new files for integration signals not in the current plan."""
        if not files_to_check:
            return []

        known_integrations = {
            b.title.lower()
            for b in plan.buckets
            if (b.generation_hints or {}).get("include_integration_detail")
        }

        # Lightweight static scan — HTTP client patterns + SDK imports
        import re

        HTTP_PATTERNS = [
            r"requests\.(get|post|put|patch|delete)\s*\(",
            r"httpx\.(get|post|put)\s*\(",
            r"axios\.(get|post|put)\s*\(",
            r"fetch\s*\(",
            r"urllib\.request",
        ]
        SDK_PATTERNS = [
            r"import\s+(\w+)Client",
            r"from\s+(\w+)\s+import.*[Cc]lient",
            r"new\s+(\w+)Client\s*\(",
            r"(\w+)SDK\s*\(",
        ]

        new_signals: set[str] = set()
        for rel_path in files_to_check[:30]:
            src_path = self.repo_root / rel_path
            if not src_path.exists():
                continue
            try:
                content = src_path.read_text(encoding="utf-8", errors="replace")
                for pattern in HTTP_PATTERNS:
                    if re.search(pattern, content):
                        new_signals.add("http_calls")
                        break
                for pattern in SDK_PATTERNS:
                    m = re.search(pattern, content)
                    if m:
                        name = m.group(1).lower()
                        if name not in known_integrations and len(name) > 3:
                            new_signals.add(name)
            except Exception:
                continue

        return sorted(new_signals - {"http_calls"})

    def _is_source_file(self, path: str) -> bool:
        ext = Path(path).suffix.lower()
        return ext in supported_extensions()

    def _is_deepdoc_managed_path(self, path: str) -> bool:
        rel = path.strip().lstrip("./")
        if not rel:
            return False

        managed_dirs = [
            self.cfg.get("output_dir", "deepdoc-docs").strip("/"),
            self.cfg.get("site_dir", "deepdoc-site").strip("/"),
            ".deepdoc",
            "chatbot_backend",
        ]
        managed_files = {
            ".deepdoc_manifest.json",
            ".deepdoc_plan.json",
            ".deepdoc_file_map.json",
        }

        rel_path = Path(rel)
        rel_posix = rel_path.as_posix()
        if rel_posix in managed_files:
            return True

        for managed_dir in managed_dirs:
            if not managed_dir:
                continue
            if rel_posix == managed_dir or rel_posix.startswith(f"{managed_dir}/"):
                return True

        return False

    # ── Sync state ─────────────────────────────────────────────────────

    def _save_update_sync_state(
        self,
        target_commit: str,
        strategy: str,
        pages_updated: int,
        pages_failed: int,
        plan: DocPlan,
    ) -> None:
        """Persist commit-baseline after an update run.

        Advancement semantics:
        - noop: refresh synced_at. Advance last_synced_commit only if HEAD
          changed (docs confirmed in sync because nothing is stale).
        - Full success (pages_failed == 0, pages_updated > 0): advance baseline.
        - Partial success (some pages failed): do NOT advance baseline; write
          last_attempted_commit only. This prevents skipping still-stale changes.
        - Total failure (pages_updated == 0 and not noop): do NOT advance.
        """
        plan_version = "v2_buckets" if hasattr(plan, "buckets") else "v1_legacy"

        if strategy == "noop":
            save_sync_state(
                self.repo_root,
                commit_sha=target_commit,
                status="success",
                generator_version=plan_version,
                advance_baseline=True,
            )
            return

        if pages_failed == 0:
            # Full success — advance baseline
            save_sync_state(
                self.repo_root,
                commit_sha=target_commit,
                status="success",
                generator_version=plan_version,
                advance_baseline=True,
            )
        else:
            # Partial or total failure — record attempt but don't advance
            status = "partial" if pages_updated > 0 else "failed"
            save_sync_state(
                self.repo_root,
                commit_sha=target_commit,
                status=status,
                generator_version=plan_version,
                advance_baseline=False,
            )

    def _save_update_sync_receipt(
        self,
        sync_plan: UpdateSyncPlan,
        run_result: UpdateRunResult,
    ) -> None:
        """Persist a top-level receipt describing the latest update run."""
        save_sync_receipt(
            self.repo_root,
            {
                "baseline_commit": sync_plan.baseline_commit,
                "target_commit": sync_plan.target_commit,
                "strategy": sync_plan.strategy,
                "engine_mismatch": sync_plan.engine_mismatch,
                "chatbot_recovery_needed": sync_plan.chatbot_recovery_needed,
                "change_count": sync_plan.change_set.total_changes,
                "changed_files": list(sync_plan.change_set.changed_files),
                "semantic_changed_files": list(
                    sync_plan.change_set.semantic_changed_files
                ),
                "new_files": list(sync_plan.change_set.new_files),
                "deleted_files": list(sync_plan.change_set.deleted_files),
                "changed_artifact_files": list(
                    sync_plan.change_set.changed_artifact_files
                ),
                "new_artifact_files": list(sync_plan.change_set.new_artifact_files),
                "deleted_artifact_files": list(
                    sync_plan.change_set.deleted_artifact_files
                ),
                "stale_bucket_slugs": list(sync_plan.change_set.stale_bucket_slugs),
                "semantic_changed_endpoint_keys": list(
                    sync_plan.change_set.semantic_changed_endpoint_keys
                ),
                "endpoint_structure_changed": sync_plan.change_set.endpoint_structure_changed,
                "updated_slugs": list(run_result.updated_slugs),
                "failed_slugs": list(run_result.failed_slugs),
                "deleted_doc_paths": list(run_result.deleted_doc_paths),
                "refreshed_corpora": list(run_result.refreshed_corpora),
                "chatbot_failed": run_result.chatbot_failed,
                "status": run_result.status,
                "pages_updated": run_result.pages_updated,
                "pages_failed": run_result.pages_failed,
                "pages_skipped": run_result.pages_skipped,
                "replanned": run_result.replanned,
            },
        )

    def _append_changelog(
        self,
        sync_plan: UpdateSyncPlan,
        run_result: UpdateRunResult,
    ) -> None:
        """Append a changelog entry and regenerate whats-changed.md."""
        try:
            import git as _git

            repo = _git.Repo(self.repo_root)
            commit_obj = repo.commit(sync_plan.target_commit)
            commit_message = commit_obj.message.strip().splitlines()[0]
            commit_date = commit_obj.committed_datetime.strftime("%Y-%m-%d")
        except Exception:
            commit_message = "update"
            commit_date = ""

        _record_changelog(
            self.repo_root,
            self.output_dir,
            commit=sync_plan.target_commit,
            commit_message=commit_message,
            commit_date=commit_date,
            strategy=run_result.strategy,
            pages_updated=list(run_result.updated_slugs),
            files_changed=list(
                sync_plan.change_set.changed_files
                + sync_plan.change_set.new_files
                + sync_plan.change_set.deleted_files
                + sync_plan.change_set.changed_artifact_files
                + sync_plan.change_set.new_artifact_files
                + sync_plan.change_set.deleted_artifact_files
            ),
        )

    def _resolve_head_commit(self) -> str:
        """Return the current HEAD commit SHA."""
        import git as _git

        try:
            return _git.Repo(self.repo_root).head.commit.hexsha
        except (
            _git.InvalidGitRepositoryError,
            _git.NoSuchPathError,
            ValueError,
        ) as exc:
            raise click.ClickException(_NOT_A_REPOSITORY) from exc

    # ── Helpers ──────────────────────────────────────────────────────────

    def _merge_nav(
        self, existing: dict[str, list[str]], new: dict[str, list[str]]
    ) -> dict[str, list[str]]:
        """Merge two nav_structure dicts, appending new slugs without duplicates."""
        merged = {k: list(v) for k, v in existing.items()}
        for section, slugs in new.items():
            if section not in merged:
                merged[section] = []
            for slug in slugs:
                if slug not in merged[section]:
                    merged[section].append(slug)
        return merged

    @staticmethod
    def _page_about_same_files(plan: DocPlan, candidate: Any) -> Any | None:
        """The published page that already explains most files of a planned one.

        Published pages keep the name they got from the outline review, so the planner
        can propose the same page again under another one.
        """
        files = set(candidate.owned_files)
        shared = [
            (len(files & set(page.owned_files)), page)
            for page in plan.buckets
            if not is_introduction(page)
            and is_reference(page) == is_reference(candidate)
            and extra_kind(page) == extra_kind(candidate)
        ]
        count, page = max(shared, key=lambda item: item[0], default=(0, None))
        return page if count * 2 > len(files) else None

    def _merge_targeted_plan(
        self, existing_plan: DocPlan, new_plan: DocPlan, scan: Any
    ) -> tuple[DocPlan, list[Any], list[str]]:
        """Merge a replanned mini-plan by stable semantic identity."""
        from .planner.nav_shaping import _shape_plan_nav

        existing_by_slug = {b.slug: b for b in existing_plan.buckets}
        existing_by_semantic = {
            getattr(b, "semantic_id", ""): b
            for b in existing_plan.buckets
            if getattr(b, "semantic_id", "")
        }
        added = []
        updated_existing_slugs: list[str] = []

        has_introduction = any(is_introduction(b) for b in existing_plan.buckets)
        for candidate in new_plan.buckets:
            if has_introduction and is_introduction(candidate):
                continue  # The site already has a home page.
            target = existing_by_slug.get(candidate.slug)
            if target is None:
                target = existing_by_semantic.get(getattr(candidate, "semantic_id", ""))
            renamed = target is None
            if renamed:
                target = self._page_about_same_files(existing_plan, candidate)
            if target is None:
                added.append(candidate)
                continue

            before_files = set(target.owned_files)
            target.title = target.title or candidate.title
            if not renamed:
                target.description = candidate.description or target.description
            target.section = target.section or candidate.section
            target.bucket_type = candidate.bucket_type or target.bucket_type
            target.owned_files = sorted(
                set(target.owned_files) | set(candidate.owned_files)
            )
            target.owned_symbols = sorted(
                set(target.owned_symbols) | set(candidate.owned_symbols)
            )
            target.artifact_refs = sorted(
                set(target.artifact_refs) | set(candidate.artifact_refs)
            )
            target.required_sections = list(
                dict.fromkeys([*target.required_sections, *candidate.required_sections])
            )
            target.required_diagrams = list(
                dict.fromkeys([*target.required_diagrams, *candidate.required_diagrams])
            )
            target.coverage_targets = list(
                dict.fromkeys([*target.coverage_targets, *candidate.coverage_targets])
            )
            target.generation_hints = {
                **(target.generation_hints or {}),
                **(candidate.generation_hints or {}),
            }
            target.confidence = min(
                float(getattr(target, "confidence", 1.0) or 1.0),
                float(getattr(candidate, "confidence", 1.0) or 1.0),
            )
            target.evidence_anchors = list(
                dict.fromkeys(
                    [
                        *getattr(target, "evidence_anchors", []),
                        *getattr(candidate, "evidence_anchors", []),
                    ]
                )
            )
            if set(target.owned_files) != before_files:
                updated_existing_slugs.append(target.slug)

        merged_plan = DocPlan(
            buckets=[*existing_plan.buckets, *added],
            nav_structure=self._merge_nav(
                existing_plan.nav_structure, new_plan.nav_structure
            ),
            skipped_files=sorted(
                set(existing_plan.skipped_files + new_plan.skipped_files)
            ),
            orphaned_files=list(existing_plan.orphaned_files),
            integration_candidates=list(existing_plan.integration_candidates),
            classification=dict(
                existing_plan.classification or new_plan.classification
            ),
        )
        try:
            merged_plan = _shape_plan_nav(
                merged_plan,
                merged_plan.classification or {},
                scan,
            )
        except Exception:
            pass
        return merged_plan, added, list(set(updated_existing_slugs))

    def _rebuild_nav(
        self, plan: DocPlan, repaired_slugs: list[str] | None = None
    ) -> None:
        """Rebuild the Next.js + Fumadocs site scaffold from the current plan."""
        try:
            from .pipeline_v2 import stage_openapi_assets
            from .site.builder import build_next_from_plan

            has_openapi = stage_openapi_assets(
                self.repo_root,
                site_dir=self.repo_root
                / str(self.cfg.get("site_dir") or "deepdoc-site"),
            )
            site_files = build_next_from_plan(
                self.repo_root, self.output_dir, self.cfg, plan, has_openapi
            )
            console.print("[green]✓[/green] Site nav rebuilt")
        except Exception as e:
            site_files = set()
            console.print(f"[yellow]⚠ Nav rebuild failed: {e}[/yellow]")
        # The next run treats a page whose recorded hash is out of date as edited by
        # hand and refuses to start, so record what this update wrote.
        repaired = {
            self.output_dir / bucket_output_path(bucket)
            for bucket in plan.buckets
            if bucket.slug in set(repaired_slugs or [])
        }
        record_output_ownership(
            self.repo_root,
            resolve_output_paths(self.repo_root, self.cfg),
            output_files=generated_output_files(self.repo_root, self.output_dir)
            | repaired,
            site_files=site_files or set(),
        )

    def _print_change_set(self, cs: ChangeSet) -> None:
        """Pretty-print the change classification."""
        t = Table(show_header=True, header_style="bold", box=None)
        t.add_column("Change type", style="cyan")
        t.add_column("Count", justify="right")
        t.add_column("Details")
        t.add_row(
            "Modified files",
            str(len(cs.changed_files)),
            ", ".join(cs.changed_files[:4])
            + ("..." if len(cs.changed_files) > 4 else ""),
        )
        t.add_row(
            "New files",
            str(len(cs.new_files)),
            ", ".join(cs.new_files[:4]) + ("..." if len(cs.new_files) > 4 else ""),
        )
        t.add_row(
            "Deleted files",
            str(len(cs.deleted_files)),
            ", ".join(cs.deleted_files[:4])
            + ("..." if len(cs.deleted_files) > 4 else ""),
        )
        t.add_row(
            "Artifact files",
            str(
                len(cs.changed_artifact_files)
                + len(cs.new_artifact_files)
                + len(cs.deleted_artifact_files)
            ),
            ", ".join(
                (
                    cs.changed_artifact_files
                    + cs.new_artifact_files
                    + cs.deleted_artifact_files
                )[:4]
            )
            + (
                "..."
                if (
                    len(cs.changed_artifact_files)
                    + len(cs.new_artifact_files)
                    + len(cs.deleted_artifact_files)
                )
                > 4
                else ""
            ),
        )
        t.add_row(
            "Stale buckets",
            str(len(cs.stale_bucket_slugs)),
            ", ".join(cs.stale_bucket_slugs[:4])
            + ("..." if len(cs.stale_bucket_slugs) > 4 else ""),
        )
        if cs.semantic_changed_endpoint_keys:
            t.add_row(
                "Semantic endpoints",
                str(len(cs.semantic_changed_endpoint_keys)),
                ", ".join(cs.semantic_changed_endpoint_keys[:4])
                + ("..." if len(cs.semantic_changed_endpoint_keys) > 4 else ""),
            )
        if cs.orphaned_bucket_slugs:
            t.add_row(
                "[red]Orphaned buckets[/red]",
                str(len(cs.orphaned_bucket_slugs)),
                ", ".join(cs.orphaned_bucket_slugs[:4])
                + ("..." if len(cs.orphaned_bucket_slugs) > 4 else ""),
            )
        if cs.new_integration_signals:
            t.add_row(
                "New integrations",
                str(len(cs.new_integration_signals)),
                ", ".join(cs.new_integration_signals),
            )
        t.add_row("[bold]Strategy[/bold]", "", f"[bold]{cs.strategy}[/bold]")
        console.print(t)


# ─────────────────────────────────────────────────────────────────────────────
# Call graph refresh bookkeeping
# ─────────────────────────────────────────────────────────────────────────────


def _invalidate_call_graph_cache(repo_root: Path, changed_files: list[str]) -> None:
    """Keep smart-update messaging honest until call-graph caching exists."""
    return None
