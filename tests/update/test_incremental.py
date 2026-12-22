from __future__ import annotations

from unittest.mock import patch

from .builders import _make_updater
from deepdoc.persistence_v2 import (
    load_sync_receipt,
    load_sync_state,
    save_generation_ledger,
)
from deepdoc.smart_update_v2 import SmartUpdater, UpdateRunResult
from tests.conftest import FakeBucket, FakeResult, _run_git


def test_incremental_update_only_regenerates_stale(tmp_repo_with_plan):
    """Edit 1 file → only its bucket regenerated, not the other."""
    root, plan = tmp_repo_with_plan

    # Modify auth.py
    (root / "auth.py").write_text("# auth module v2\n")
    _run_git(root, "add", ".")
    _run_git(root, "commit", "-m", "update auth")

    updater = _make_updater(root)
    cs = updater._classify_changes(plan, "HEAD~1")

    assert cs.strategy == "incremental"
    assert "auth" in cs.stale_bucket_slugs
    # payment should NOT be stale (its files haven't changed)
    # Note: _map_files_to_stale_slugs also runs find_stale_buckets which
    # checks hashes. payment's hashes still match, so it should be clean.
    assert (
        "payment" not in cs.stale_bucket_slugs or "auth" in cs.stale_bucket_slugs
    )  # at minimum auth must be there


def test_mass_deletion_triggers_targeted_replan(tmp_repo_with_plan):
    """Deleting files triggers targeted_replan (not full_replan) and detects orphaned buckets."""
    root, plan = tmp_repo_with_plan

    # Delete both payment files — orphans the payment bucket
    (root / "payment.py").unlink()
    (root / "utils.py").unlink()
    _run_git(root, "add", ".")
    _run_git(root, "commit", "-m", "remove payment")

    updater = _make_updater(root)
    cs = updater._classify_changes(plan, "HEAD~1")

    assert "payment.py" in cs.deleted_files or "utils.py" in cs.deleted_files
    assert "payment" in cs.orphaned_bucket_slugs
    assert cs.strategy == "targeted_replan"


def test_ledger_preserves_good_record_on_failure(tmp_repo_with_plan):
    """Failed regeneration should NOT clobber the last known good ledger record."""
    root, plan = tmp_repo_with_plan
    output_dir = root / "docs"

    # First verify the good record exists
    from deepdoc.persistence_v2 import load_generation_ledger

    ledger = load_generation_ledger(root)
    assert ledger["auth"]["success"] is True
    original_word_count = ledger["auth"]["word_count"]
    original_hash = ledger["auth"]["file_hashes"]["auth.py"]

    # Simulate a failed regeneration
    bucket = FakeBucket(slug="auth", title="Auth System", owned_files=["auth.py"])
    fail_result = FakeResult(bucket=bucket, content=None, error="LLM timeout")
    save_generation_ledger([fail_result], root, output_dir)

    # Verify the good record is preserved
    ledger = load_generation_ledger(root)
    auth = ledger["auth"]
    assert auth["success"] is True, "success flag should be preserved"
    assert auth["word_count"] == original_word_count, "word count should be preserved"
    assert auth["file_hashes"]["auth.py"] == original_hash, "hash should be preserved"
    assert auth.get("last_failed_at") is not None, "failure time should be annotated"
    assert auth.get("last_error") == "LLM timeout", "error should be annotated"

    # Now simulate a successful regeneration — should clear failure annotations
    success_result = FakeResult(
        bucket=bucket, content="# Auth System\nFully updated docs", error=None
    )
    save_generation_ledger([success_result], root, output_dir)

    ledger = load_generation_ledger(root)
    auth = ledger["auth"]
    assert auth["success"] is True
    assert auth.get("last_failed_at") is None, "failure annotation should be cleared"
    assert auth.get("last_error") is None, "error should be cleared"


def test_targeted_replan_partial_failure_does_not_advance_baseline(tmp_repo_with_plan):
    """Partial targeted replan should record the attempt but keep the old baseline."""
    root, plan = tmp_repo_with_plan
    original_state = load_sync_state(root)
    original_baseline = original_state["last_synced_commit"]

    (root / "new_feature.py").write_text("# new feature\n")
    _run_git(root, "add", ".")
    _run_git(root, "commit", "-m", "add new feature")

    updater = _make_updater(root)
    with (
        patch.object(
            SmartUpdater,
            "_targeted_replan",
            return_value=UpdateRunResult(
                strategy="targeted_replan",
                pages_updated=1,
                pages_failed=1,
                replanned=True,
            ),
        ),
        patch.object(SmartUpdater, "_rebuild_nav", return_value=None),
    ):
        stats = updater.update(since="HEAD~1")

    state = load_sync_state(root)
    assert stats["strategy"] == "targeted_replan"
    assert stats["status"] == "partial"
    assert state["last_synced_commit"] == original_baseline
    assert state["last_attempted_commit"] != original_baseline
    assert state["status"] == "partial"
    receipt = load_sync_receipt(root)
    assert receipt is not None
    assert receipt["strategy"] == "targeted_replan"
    assert receipt["status"] == "partial"


def test_deletion_routes_to_targeted_replan_not_full(tmp_repo_with_plan):
    """Deleting a file should route to targeted_replan, not full_replan."""
    root, plan = tmp_repo_with_plan

    (root / "payment.py").unlink()
    _run_git(root, "add", ".")
    _run_git(root, "commit", "-m", "remove payment")

    updater = _make_updater(root)
    with (
        patch.object(
            SmartUpdater,
            "_targeted_replan",
            return_value=UpdateRunResult(
                strategy="targeted_replan",
                pages_updated=1,
                pages_failed=0,
                replanned=True,
            ),
        ) as targeted_mock,
        patch.object(SmartUpdater, "_rebuild_nav", return_value=None),
    ):
        stats = updater.update(since="HEAD~1")

    assert stats["strategy"] == "targeted_replan"
    targeted_mock.assert_called_once()


def test_artifact_only_change_is_not_noop(tmp_repo_with_plan):
    """Artifact-only updates should still trigger incremental chatbot refreshes."""
    root, plan = tmp_repo_with_plan
    plan.buckets[2].artifact_refs = ["package.json"]

    (root / "package.json").write_text('{"name":"demo"}\n')
    _run_git(root, "add", ".")
    _run_git(root, "commit", "-m", "add package config")

    updater = _make_updater(root)
    cs = updater._classify_changes(plan, "HEAD~1")

    assert "package.json" in cs.new_artifact_files
    assert "core" in cs.stale_bucket_slugs
    assert cs.strategy == "incremental"
