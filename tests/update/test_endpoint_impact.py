from __future__ import annotations

from unittest.mock import patch

from .builders import _make_updater
from deepdoc.smart_update_v2 import SemanticImpact, SmartUpdater
from tests.conftest import _run_git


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
