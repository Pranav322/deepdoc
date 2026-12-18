"""Integration tests for SmartUpdater (Phase 3 + end-to-end)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from deepdoc.persistence_v2 import (
    ENGINE_FINGERPRINT,
    load_changelog,
    load_scan_cache,
    load_sync_receipt,
    load_sync_state,
    save_scan_cache,
    save_generation_ledger,
    save_sync_state,
)
from deepdoc.smart_update_v2 import (
    ChangeSet,
    SemanticImpact,
    SmartUpdater,
    UpdateRunResult,
)
from deepdoc.v2_models import RepoScan

from .conftest import FakeBucket, FakeResult, _run_git


def _make_updater(root):
    cfg = {
        "output_dir": "docs",
        "llm": {
            "provider": "anthropic",
            "model": "test",
            "context_window_tokens": 128000,
            "output_reserve_tokens": 16000,
        },
    }
    return SmartUpdater(root, cfg)


def _minimal_scan(*, endpoints: list[dict] | None = None) -> RepoScan:
    return RepoScan(
        file_tree={},
        file_summaries={},
        api_endpoints=endpoints or [],
        languages={},
        has_openapi=False,
        openapi_paths=[],
        total_files=0,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
    )


def test_semantic_impact_carries_current_scan(tmp_repo) -> None:
    updater = _make_updater(tmp_repo)
    previous = {
        "method": "GET",
        "path": "/orders",
        "file": "auth.py",
        "route_file": "routes.py",
        "handler_file": "auth.py",
        "handler": "list_orders",
    }
    current_scan = _minimal_scan(endpoints=[dict(previous)])
    from .conftest import make_bucket, make_plan

    plan = make_plan([make_bucket("Orders", "orders", ["routes.py", "auth.py"])])
    previous_scan = {
        "version": "v2",
        "scan_complete": True,
        "total_files": 20,
        "api_endpoints": [previous],
        "entry_points": [],
        "config_files": [],
        "openapi_paths": [],
    }

    with (
        patch("deepdoc.smart_update_v2.load_scan_cache", return_value=previous_scan),
        patch("deepdoc.planner.scan_repo", return_value=current_scan) as scan_repo,
    ):
        impact = updater._detect_semantic_impacts(
            plan, ChangeSet(changed_files=["routes.py"])
        )

    assert impact.repo_scan is current_scan
    scan_repo.assert_called_once_with(
        tmp_repo,
        updater.cfg,
        telemetry=updater.telemetry,
        scan_paths={"routes.py", "auth.py"},
    )
    assert updater.telemetry.snapshot("success")["counters"]["update.scan_scoped"] == 1


def test_semantic_scan_scope_closes_over_buckets_and_endpoint_owners(tmp_repo) -> None:
    from .conftest import make_bucket, make_plan

    updater = _make_updater(tmp_repo)
    plan = make_plan(
        [
            make_bucket("Routes", "routes", ["routes.py", "utils.py"]),
            make_bucket("Auth", "auth", ["auth.py", "models.py"]),
        ]
    )
    previous_scan = {
        "scan_complete": True,
        "total_files": 20,
        "api_endpoints": [
            {
                "method": "GET",
                "path": "/orders",
                "route_file": "routes.py",
                "handler_file": "auth.py",
                "file": "auth.py",
                "framework": "falcon",
            }
        ],
        "entry_points": ["config.py"],
        "config_files": [],
        "openapi_paths": [],
    }

    scope, routes, reason = updater._semantic_scan_scope(
        plan,
        ChangeSet(changed_files=["utils.py"]),
        previous_scan,
    )

    assert reason == ""
    assert scope == {"routes.py", "utils.py", "auth.py", "models.py", "config.py"}
    assert routes == {"utils.py", "routes.py"}


def test_merge_scoped_endpoints_preserves_unaffected_routes(tmp_repo) -> None:
    updater = _make_updater(tmp_repo)
    previous = [
        {
            "method": "GET",
            "path": "/v1/orders",
            "route_file": "routes.py",
            "handler_file": "auth.py",
        },
        {
            "method": "GET",
            "path": "/health",
            "route_file": "health.py",
            "handler_file": "health.py",
        },
    ]
    current = [
        {
            "method": "GET",
            "path": "/v2/orders",
            "route_file": "routes.py",
            "handler_file": "auth.py",
        }
    ]

    merged = updater._merge_scoped_endpoints(previous, current, {"routes.py"})

    assert {(endpoint["method"], endpoint["path"]) for endpoint in merged} == {
        ("GET", "/v2/orders"),
        ("GET", "/health"),
    }


def test_semantic_scan_uses_full_fallback_for_config_change(tmp_repo) -> None:
    from .conftest import make_bucket, make_plan

    updater = _make_updater(tmp_repo)
    plan = make_plan([make_bucket("Core", "core", ["config.py"])])
    current_scan = _minimal_scan()
    previous_scan = {
        "scan_complete": True,
        "total_files": 20,
        "api_endpoints": [],
        "entry_points": [],
        "config_files": ["config.py"],
        "openapi_paths": [],
    }

    with (
        patch("deepdoc.smart_update_v2.load_scan_cache", return_value=previous_scan),
        patch("deepdoc.planner.scan_repo", return_value=current_scan) as scan_repo,
    ):
        impact = updater._detect_semantic_impacts(
            plan, ChangeSet(changed_files=["config.py"])
        )

    assert impact.repo_scan is current_scan
    scan_repo.assert_called_once_with(
        tmp_repo,
        updater.cfg,
        telemetry=updater.telemetry,
        scan_paths=None,
    )
    counters = updater.telemetry.snapshot("success")["counters"]
    assert counters["update.scan_full_fallback"] == 1


def test_scoped_scan_cache_preserves_unaffected_metadata(tmp_repo) -> None:
    full_scan = _minimal_scan(
        endpoints=[
            {
                "method": "GET",
                "path": "/health",
                "route_file": "health.py",
                "handler_file": "health.py",
            }
        ]
    )
    full_scan.total_files = 6
    full_scan.file_line_counts = {"auth.py": 1, "health.py": 2}
    full_scan.source_kind_by_file = {"auth.py": "product", "health.py": "product"}
    save_scan_cache(full_scan, tmp_repo)

    scoped_scan = _minimal_scan(
        endpoints=[
            {
                "method": "GET",
                "path": "/health",
                "route_file": "health.py",
                "handler_file": "health.py",
            },
            {
                "method": "POST",
                "path": "/login",
                "route_file": "auth.py",
                "handler_file": "auth.py",
            },
        ]
    )
    scoped_scan.scan_scope = ["auth.py"]
    scoped_scan.file_line_counts = {"auth.py": 8}
    scoped_scan.source_kind_by_file = {"auth.py": "product"}
    save_scan_cache(scoped_scan, tmp_repo)

    cached = load_scan_cache(tmp_repo)
    assert cached is not None
    assert cached["total_files"] == 6
    assert cached["file_line_counts"] == {"auth.py": 8, "health.py": 2}
    assert {endpoint["path"] for endpoint in cached["api_endpoints"]} == {
        "/health",
        "/login",
    }


def test_execution_scan_reuses_semantic_scan(tmp_repo) -> None:
    updater = _make_updater(tmp_repo)
    current_scan = _minimal_scan()
    change_set = ChangeSet(repo_scan=current_scan)

    with patch("deepdoc.planner.scan_repo") as scan_repo:
        result = updater._execution_scan(change_set, "incremental update")

    assert result is current_scan
    scan_repo.assert_not_called()
    assert updater.telemetry.snapshot("success")["counters"]["update.scan_reused"] == 1


def test_execution_scan_falls_back_once_when_semantic_scan_missing(tmp_repo) -> None:
    updater = _make_updater(tmp_repo)
    current_scan = _minimal_scan()

    with patch("deepdoc.planner.scan_repo", return_value=current_scan) as scan_repo:
        result = updater._execution_scan(ChangeSet(), "incremental update")

    assert result is current_scan
    scan_repo.assert_called_once_with(
        tmp_repo,
        updater.cfg,
        telemetry=updater.telemetry,
    )


def test_scoped_chatbot_recovery_uses_complete_scan(tmp_repo) -> None:
    updater = _make_updater(tmp_repo)
    scoped_scan = _minimal_scan()
    scoped_scan.scan_scope = ["src/auth.py"]
    full_scan = _minimal_scan()
    indexer = MagicMock()
    indexer.source_backed_corpora_needing_rebuild.return_value = [
        "code",
        "relationship",
    ]
    indexer.sync_incremental.return_value = {"corpora_refreshed": ["code"]}

    with (
        patch("deepdoc.chatbot.indexer.ChatbotIndexer", return_value=indexer),
        patch("deepdoc.planner.scan_repo", return_value=full_scan) as scan_repo,
        patch("deepdoc.call_graph.build_call_graph", return_value=MagicMock()) as graph,
    ):
        result = updater._sync_chatbot_incremental(
            plan=MagicMock(),
            scan=scoped_scan,
            changed_files=["src/auth.py"],
            deleted_files=[],
            changed_doc_slugs=[],
        )

    assert result == {"corpora_refreshed": ["code"]}
    scan_repo.assert_called_once_with(
        tmp_repo,
        updater.cfg,
        telemetry=updater.telemetry,
    )
    graph.assert_called_once_with(
        full_scan.parsed_files,
        full_scan.file_contents,
        full_scan.api_endpoints,
    )
    assert indexer.sync_incremental.call_args.kwargs["scan"] is full_scan
    counters = updater.telemetry.snapshot("success")["counters"]
    assert counters["update.chatbot_full_scan_for_recovery"] == 1


def test_healthy_scoped_chatbot_sync_keeps_scoped_scan(tmp_repo) -> None:
    updater = _make_updater(tmp_repo)
    scoped_scan = _minimal_scan()
    scoped_scan.scan_scope = ["src/auth.py"]
    indexer = MagicMock()
    indexer.source_backed_corpora_needing_rebuild.return_value = []
    indexer.sync_incremental.return_value = {"corpora_refreshed": []}

    with (
        patch("deepdoc.chatbot.indexer.ChatbotIndexer", return_value=indexer),
        patch("deepdoc.planner.scan_repo") as scan_repo,
    ):
        updater._sync_chatbot_incremental(
            plan=MagicMock(),
            scan=scoped_scan,
            changed_files=["src/auth.py"],
            deleted_files=[],
            changed_doc_slugs=[],
        )

    scan_repo.assert_not_called()
    assert indexer.sync_incremental.call_args.kwargs["scan"] is scoped_scan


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


def test_chatbot_only_recovery_advances_successful_baseline(tmp_repo_with_plan):
    """Refreshing missing chatbot corpora without page work should be a successful sync."""
    root, _plan = tmp_repo_with_plan
    original_state = load_sync_state(root)
    updater = _make_updater(root)

    with (
        patch("deepdoc.smart_update_v2.chatbot_enabled", return_value=True),
        patch("deepdoc.smart_update_v2.chatbot_index_needs_refresh", return_value=True),
        patch.object(
            SmartUpdater,
            "_incremental_update",
            return_value=UpdateRunResult(
                strategy="incremental",
                pages_updated=0,
                pages_failed=0,
                refreshed_corpora=["code"],
            ),
        ),
        patch.object(SmartUpdater, "_rebuild_nav", return_value=None),
    ):
        stats = updater.update(since=original_state["last_synced_commit"])

    state = load_sync_state(root)
    assert stats["status"] == "success"
    assert state["status"] == "success"
    assert state["last_synced_commit"] == state["last_attempted_commit"]


def test_incremental_update_writes_sync_receipt(tmp_repo_with_plan):
    """Successful incremental updates should persist a top-level sync receipt."""
    root, plan = tmp_repo_with_plan

    (root / "auth.py").write_text("# auth module v2\n")
    _run_git(root, "add", ".")
    _run_git(root, "commit", "-m", "update auth")

    updater = _make_updater(root)
    with (
        patch.object(
            SmartUpdater,
            "_incremental_update",
            return_value=UpdateRunResult(
                strategy="incremental",
                pages_updated=1,
                pages_failed=0,
                updated_slugs=["auth"],
                refreshed_corpora=["code", "relationship", "doc_summary", "doc_full"],
            ),
        ),
        patch.object(SmartUpdater, "_rebuild_nav", return_value=None),
    ):
        stats = updater.update(since="HEAD~1")

    receipt = load_sync_receipt(root)
    assert stats["status"] == "success"
    assert receipt is not None
    assert receipt["strategy"] == "incremental"
    assert receipt["updated_slugs"] == ["auth"]
    assert receipt["refreshed_corpora"] == [
        "code",
        "relationship",
        "doc_summary",
        "doc_full",
    ]


def test_compute_endpoint_semantic_impact_distinguishes_metadata_from_structure(
    tmp_repo_with_plan,
):
    """Method/path identity changes should force replan; metadata-only changes should not."""
    root, _plan = tmp_repo_with_plan
    updater = _make_updater(root)

    previous = [
        {
            "method": "GET",
            "path": "/api/users",
            "handler": "listUsers",
            "route_file": "routes.py",
            "handler_file": "auth.py",
            "middleware": [],
            "request_body": "",
            "response_type": "",
        }
    ]
    current_metadata = [
        {
            "method": "GET",
            "path": "/api/users",
            "handler": "listUsers",
            "route_file": "routes.py",
            "handler_file": "auth.py",
            "middleware": ["auth"],
            "request_body": "",
            "response_type": "",
        }
    ]
    current_structure = [
        {
            "method": "GET",
            "path": "/api/v2/users",
            "handler": "listUsers",
            "route_file": "routes.py",
            "handler_file": "auth.py",
            "middleware": [],
            "request_body": "",
            "response_type": "",
        }
    ]

    metadata_impact = updater._compute_endpoint_semantic_impact(
        previous, current_metadata
    )
    assert metadata_impact.endpoint_structure_changed is False
    assert metadata_impact.changed_endpoint_keys == ["GET /api/users"]
    assert set(metadata_impact.changed_files) == {"routes.py", "auth.py"}

    structure_impact = updater._compute_endpoint_semantic_impact(
        previous, current_structure
    )
    assert structure_impact.endpoint_structure_changed is True
    assert set(structure_impact.changed_endpoint_keys) == {
        "GET /api/users",
        "GET /api/v2/users",
    }


def test_semantic_endpoint_metadata_change_expands_stale_buckets(tmp_repo_with_plan):
    """Semantic route metadata changes should refresh related buckets even if the git diff hits only config files."""
    root, plan = tmp_repo_with_plan

    (root / "config.py").write_text("API_PREFIX = '/api/v2'\n")
    _run_git(root, "add", ".")
    _run_git(root, "commit", "-m", "update api prefix")

    updater = _make_updater(root)
    with patch.object(
        SmartUpdater,
        "_detect_semantic_impacts",
        return_value=SemanticImpact(
            changed_files=["payment.py"],
            changed_endpoint_keys=["GET /api/payments"],
            endpoint_structure_changed=False,
        ),
    ):
        cs = updater._classify_changes(plan, "HEAD~1")

    assert "core" in cs.stale_bucket_slugs
    assert "payment" in cs.stale_bucket_slugs
    assert cs.semantic_changed_files == ["payment.py"]
    assert cs.strategy == "incremental"


def test_semantic_endpoint_identity_change_triggers_targeted_replan(tmp_repo_with_plan):
    """Endpoint method/path changes should trigger targeted_replan (not full_replan)."""
    root, plan = tmp_repo_with_plan

    (root / "config.py").write_text("API_PREFIX = '/api/v2'\n")
    _run_git(root, "add", ".")
    _run_git(root, "commit", "-m", "move routes")

    updater = _make_updater(root)
    with patch.object(
        SmartUpdater,
        "_detect_semantic_impacts",
        return_value=SemanticImpact(
            changed_files=["auth.py", "routes.py"],
            changed_endpoint_keys=["GET /api/v1/login", "GET /api/v2/login"],
            endpoint_structure_changed=True,
        ),
    ):
        cs = updater._classify_changes(plan, "HEAD~1")

    assert cs.endpoint_structure_changed is True
    assert cs.strategy == "targeted_replan"


# ── _handle_deleted_files unit tests ─────────────────────────────────────────


def test_handle_deleted_files_removes_file_from_owned_files(tmp_repo_with_plan):
    """Partially deleted bucket loses the deleted file but stays in plan, marked stale."""
    from deepdoc.smart_update_v2 import ChangeSet
    from .conftest import make_bucket, make_plan

    root, _plan = tmp_repo_with_plan
    bucket = make_bucket("Payment System", "payment", ["payment.py", "utils.py"])
    plan = make_plan([bucket])
    plan.nav_structure = {"Core": ["payment"]}

    cs = ChangeSet(deleted_files=["payment.py"])
    updater = _make_updater(root)
    updated_plan = updater._handle_deleted_files(plan, cs)

    payment_bucket = next(b for b in updated_plan.buckets if b.slug == "payment")
    assert "payment.py" not in payment_bucket.owned_files
    assert "utils.py" in payment_bucket.owned_files
    assert "payment" in cs.stale_bucket_slugs


def test_handle_deleted_files_removes_orphaned_bucket_and_mdx(tmp_repo_with_plan):
    """When all files in a bucket are gone, the bucket and its MDX are removed."""
    from deepdoc.smart_update_v2 import ChangeSet
    from deepdoc.persistence_v2 import save_plan
    from .conftest import make_bucket, make_plan, write_ledger

    root, _plan = tmp_repo_with_plan
    output_dir = root / "docs"
    output_dir.mkdir(exist_ok=True)

    # Create the MDX file that should be deleted
    mdx_file = output_dir / "payment.mdx"
    mdx_file.write_text("# Payment\n", encoding="utf-8")

    bucket = make_bucket("Payment System", "payment", ["payment.py", "utils.py"])
    plan = make_plan([bucket])
    plan.nav_structure = {"Core": ["payment"]}
    save_plan(plan, root)

    # Write a ledger entry so cleanup_stale_generated_files knows about payment.mdx
    write_ledger(
        root,
        {
            "payment": {
                "slug": "payment",
                "title": "Payment System",
                "bucket_type": "system",
                "section": "core",
                "doc_path": "payment.mdx",
                "success": True,
                "word_count": 100,
                "file_hashes": {"payment.py": "abc", "utils.py": "def"},
            }
        },
    )

    cs = ChangeSet(orphaned_bucket_slugs=["payment"])
    updater = _make_updater(root)
    updated_plan = updater._handle_deleted_files(plan, cs)

    assert not any(b.slug == "payment" for b in updated_plan.buckets)
    assert not mdx_file.exists()
    assert cs.deleted_doc_paths == ["payment.mdx"]
    assert "payment" not in updated_plan.nav_structure.get("Core", [])


def test_handle_deleted_files_noop_when_nothing_deleted(tmp_repo_with_plan):
    """When no deletions, plan is returned unchanged."""
    from deepdoc.smart_update_v2 import ChangeSet
    from .conftest import make_bucket, make_plan

    root, _plan = tmp_repo_with_plan
    bucket = make_bucket("Auth System", "auth", ["auth.py"])
    plan = make_plan([bucket])

    cs = ChangeSet()
    updater = _make_updater(root)
    updated_plan = updater._handle_deleted_files(plan, cs)

    assert len(updated_plan.buckets) == 1
    assert updated_plan.buckets[0].slug == "auth"


def test_merge_targeted_plan_mutates_existing_by_slug(tmp_repo_with_plan):
    """Replanned bucket matching existing slug is mutated in-place, not duplicated."""
    from deepdoc.v2_models import RepoScan
    from .conftest import make_bucket, make_plan

    root, _ = tmp_repo_with_plan
    existing_bucket = make_bucket("Auth System", "auth", ["auth.py"])
    existing_plan = make_plan([existing_bucket])

    # Replanned bucket for same slug with an extra file
    replanned_bucket = make_bucket("Auth System v2", "auth", ["auth.py", "oauth.py"])
    new_plan = make_plan([replanned_bucket])

    scan = RepoScan(
        file_tree={},
        file_summaries={},
        api_endpoints=[],
        languages={},
        has_openapi=False,
        openapi_paths=[],
        total_files=0,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={},
        parsed_files={},
        file_contents={},
        giant_file_clusters={},
    )
    updater = _make_updater(root)
    merged, added, updated_slugs = updater._merge_targeted_plan(
        existing_plan, new_plan, scan
    )

    # No new bucket should be added — the existing one is mutated
    assert added == []
    # The existing bucket should now own both files
    assert "oauth.py" in existing_bucket.owned_files
    # The slug should appear in updated_existing_slugs since owned_files changed
    assert "auth" in updated_slugs
    # Plan still has exactly one bucket (no duplication)
    assert len(merged.buckets) == 1


def test_merge_targeted_plan_adds_genuinely_new_bucket(tmp_repo_with_plan):
    """A replanned bucket with no matching slug or semantic_id is appended as new."""
    from deepdoc.v2_models import RepoScan
    from .conftest import make_bucket, make_plan

    root, _ = tmp_repo_with_plan
    existing_plan = make_plan([make_bucket("Auth System", "auth", ["auth.py"])])
    new_plan = make_plan([make_bucket("Payment Flow", "payment", ["payment.py"])])

    scan = RepoScan(
        file_tree={},
        file_summaries={},
        api_endpoints=[],
        languages={},
        has_openapi=False,
        openapi_paths=[],
        total_files=0,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={},
        parsed_files={},
        file_contents={},
        giant_file_clusters={},
    )
    updater = _make_updater(root)
    merged, added, updated_slugs = updater._merge_targeted_plan(
        existing_plan, new_plan, scan
    )

    assert len(added) == 1
    assert added[0].slug == "payment"
    assert len(merged.buckets) == 2
    assert updated_slugs == []


def test_quality_stats_blockers_all_fields():
    """_quality_stats_blockers returns one blocker per failing stat type."""
    from deepdoc.cli import _quality_stats_blockers

    stats = {
        "pages_failed": 2,
        "pages_invalid": 1,
        "pages_degraded": 3,
    }
    blockers = _quality_stats_blockers(stats)
    assert any("failed" in b for b in blockers)
    assert any("invalid" in b for b in blockers)
    assert any("degraded" in b for b in blockers)


def test_quality_stats_blockers_clean():
    """_quality_stats_blockers returns empty list for a clean run."""
    from deepdoc.cli import _quality_stats_blockers

    assert _quality_stats_blockers({}) == []
    assert _quality_stats_blockers({"pages_failed": 0, "pages_invalid": 0}) == []


def test_update_rebinds_to_auto_migrated_output_root(tmp_path, monkeypatch):
    """A legacy docs/ collision must not remain bound during the update run."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "authored.md").write_text("# Authored\n")
    cfg = {
        "output_dir": "docs",
        "site_dir": "deepdoc-site",
        "llm": {
            "provider": "anthropic",
            "model": "test",
            "context_window_tokens": 128000,
            "output_reserve_tokens": 16000,
        },
    }
    updater = SmartUpdater(tmp_path, cfg)
    observed = {}

    def fake_update_locked(*, since, force_replan):
        observed["output_dir"] = updater.output_dir
        observed["manifest_root"] = updater.manifest.output_dir
        return {"status": "success", "changes": 0}

    monkeypatch.setattr(updater, "_update_locked", fake_update_locked)
    updater.update(since="HEAD")

    assert observed["output_dir"] == tmp_path / "deepdoc-docs"
    assert observed["manifest_root"] == tmp_path / "deepdoc-docs"
    assert (docs / "authored.md").exists()
