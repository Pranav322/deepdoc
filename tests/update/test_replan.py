from __future__ import annotations

from unittest.mock import patch

from .builders import _make_updater
from deepdoc.persistence_v2 import (
    ENGINE_FINGERPRINT,
    load_changelog,
    load_sync_state,
    save_sync_state,
)
from deepdoc.smart_update_v2 import SmartUpdater, UpdateRunResult


def test_engine_fingerprint_records_multi_unit_planning_contract():
    """The fingerprint must invalidate plans created before namespaced units."""
    assert "planning_units" in ENGINE_FINGERPRINT
    assert "namespaced" in ENGINE_FINGERPRINT


def test_engine_fingerprint_records_semantic_boundary_refinement():
    """Slice B changes per-unit membership and routes (unclaimed files can
    now move into a named service) — the fingerprint must invalidate plans
    generated before semantic boundary refinement existed."""
    assert "semantic_boundaries" in ENGINE_FINGERPRINT


def test_engine_fingerprint_records_runtime_evidence_contract():
    """Runtime-evidence semantic changes invalidate persisted scan state."""
    assert "runtime_evidence" in ENGINE_FINGERPRINT


def test_engine_fingerprint_mismatch_forces_full_replan(tmp_repo_with_plan):
    """Outdated sync state should trigger a one-time full replan."""
    root, plan = tmp_repo_with_plan
    state = load_sync_state(root)
    old_fingerprint = (
        "planning_units_namespaced_routes_semantic_boundaries_"
        "runtime_evidence_src_layout_imports_polyglot_routes_v14"
    )
    save_sync_state(
        root,
        commit_sha=state["last_synced_commit"],
        status="success",
        generator_version="v2_buckets",
        engine_fingerprint=old_fingerprint,
        advance_baseline=True,
    )

    updater = _make_updater(root)
    with (
        patch.object(
            SmartUpdater,
            "_full_replan_and_generate",
            return_value=UpdateRunResult(
                strategy="full_replan",
                pages_updated=1,
                pages_failed=0,
                replanned=True,
            ),
        ) as replan_mock,
        patch.object(SmartUpdater, "_rebuild_nav", return_value=None),
    ):
        stats = updater.update(since=state["last_synced_commit"])

    assert ENGINE_FINGERPRINT != old_fingerprint
    assert stats["strategy"] == "full_replan"
    assert replan_mock.called


def test_full_replan_does_not_append_second_changelog_entry(tmp_repo_with_plan):
    """Pipeline full replan writes its own changelog; SmartUpdater should not duplicate it."""
    root, _plan = tmp_repo_with_plan
    state = load_sync_state(root)
    before = len(load_changelog(root))
    save_sync_state(
        root,
        commit_sha=state["last_synced_commit"],
        status="success",
        generator_version="v2_buckets",
        engine_fingerprint="outdated-engine",
        advance_baseline=True,
    )

    updater = _make_updater(root)
    with (
        patch.object(
            SmartUpdater,
            "_full_replan_and_generate",
            return_value=UpdateRunResult(
                strategy="full_replan",
                pages_updated=1,
                pages_failed=0,
                replanned=True,
            ),
        ),
        patch.object(SmartUpdater, "_rebuild_nav", return_value=None),
    ):
        updater.update(since=state["last_synced_commit"])

    assert len(load_changelog(root)) == before


def test_an_update_never_reviews_the_published_outline(tmp_repo_with_plan):
    from unittest.mock import patch

    from deepdoc.smart_update_v2 import ChangeSet, SmartUpdater

    root, plan = tmp_repo_with_plan
    updater = SmartUpdater.__new__(SmartUpdater)
    updater.repo_root, updater.cfg, updater.llm = root, {}, None
    with (
        patch.object(updater, "_execution_scan"),
        patch.object(updater, "_handle_deleted_files", return_value=plan),
        patch.object(updater, "_incremental_update"),
        patch("deepdoc.planner.plan_docs", side_effect=RuntimeError) as planner,
    ):
        updater._targeted_replan(plan, ChangeSet(new_files=["new.py"]))
    assert planner.call_args.kwargs["review"] is False
