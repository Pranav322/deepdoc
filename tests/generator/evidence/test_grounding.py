from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from deepdoc.config import DEFAULT_CONFIG
from deepdoc.generator import (
    AssembledEvidence,
    EvidenceAssembler,
    PageValidator,
)
from deepdoc.parser.base import ParsedFile, Symbol
from deepdoc.planner import RepoScan
from deepdoc.planner.flow_candidates import EntryPoint, FlowCandidate
from deepdoc.scanner import RuntimeScan, RuntimeTask
from tests.conftest import make_bucket, make_plan

from .builders import _make_scan


def test_page_validator_flags_unmatched_routes_and_out_of_evidence_refs(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "src").mkdir(parents=True)
    for rel_path in ["src/routes.py", "src/other.py"]:
        path = repo_root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("pass\n", encoding="utf-8")

    scan = RepoScan(
        file_tree={"src": ["routes.py", "other.py"]},
        file_summaries={"src/routes.py": "summary", "src/other.py": "summary"},
        api_endpoints=[
            {
                "method": "POST",
                "path": "/api/v1/login",
                "file": "src/routes.py",
                "publication_ready": True,
            }
        ],
        languages={"python": 2},
        has_openapi=False,
        openapi_paths=[],
        total_files=2,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={"src/routes.py": 1, "src/other.py": 1},
        parsed_files={},
        file_contents={},
    )
    validator = PageValidator(repo_root, scan)
    bucket = make_bucket(
        "Operations & Deployment",
        "operations",
        ["src/routes.py"],
        bucket_type="feature",
        section="API Reference",
        generation_hints={"prompt_style": "feature", "include_endpoint_detail": True},
    )
    evidence = AssembledEvidence(
        bucket=bucket,
        source_context="",
        endpoints_detail="",
        integration_context="",
        cluster_context="",
        artifact_context="",
        graph_context="",
        cross_ref_context="",
        evidence_file_paths={"src/routes.py"},
        total_evidence_chars=0,
        flow_context="",
    )
    content = """
# Operations & Deployment

The service exposes `POST /api/v1/login` through `src/routes.py`.
For health checks, call `/api/v2/health` from `src/other.py`.

This page documents deployment behavior for the internal service and explains how runtime
operations interact with request handling, environment validation, rollout checks, alerting,
and post-deploy verification so the generated page is long enough for validator coverage.
""".strip()

    result = validator.validate(content, bucket, evidence)

    assert "/api/v2/health" in result.unmatched_routes
    assert "src/other.py" in result.out_of_evidence_refs
    assert "/api/v1/login" not in result.unmatched_routes


def test_page_validator_ignores_markup_noise_in_route_claim_detection(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    scan = RepoScan(
        file_tree={"src": ["routes.py"]},
        file_summaries={"src/routes.py": "summary"},
        api_endpoints=[
            {
                "method": "GET",
                "path": "/api/v1/health",
                "file": "src/routes.py",
                "publication_ready": True,
            }
        ],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=1,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={"src/routes.py": 1},
        parsed_files={},
        file_contents={},
    )
    validator = PageValidator(repo_root, scan)
    bucket = make_bucket(
        "API Health",
        "api-health",
        ["src/routes.py"],
        bucket_type="endpoint",
        section="API Reference",
        generation_hints={"include_endpoint_detail": True, "is_endpoint_ref": True},
    )
    evidence = AssembledEvidence(
        bucket=bucket,
        source_context="",
        endpoints_detail="",
        integration_context="",
        cluster_context="",
        artifact_context="",
        graph_context="",
        cross_ref_context="",
        evidence_file_paths={"src/routes.py"},
        total_evidence_chars=0,
        flow_context="",
    )
    content = """
# API Health

Use `<Callout>` blocks for docs emphasis and `<Card>` components for layout.
The route to call is `GET /api/v1/health`.
""".strip()

    result = validator.validate(content, bucket, evidence)

    assert "/Callout>" not in result.unmatched_routes
    assert "/Card>" not in result.unmatched_routes
    assert "/api/v1/health" not in result.unmatched_routes


def test_page_validator_normalizes_scheme_less_urls_in_route_claim_detection(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    scan = RepoScan(
        file_tree={"src": ["routes.py"]},
        file_summaries={"src/routes.py": "summary"},
        api_endpoints=[
            {
                "method": "POST",
                "path": "/api/v1/sync",
                "file": "src/routes.py",
                "publication_ready": True,
            }
        ],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=1,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={"src/routes.py": 1},
        parsed_files={},
        file_contents={},
    )
    validator = PageValidator(repo_root, scan)
    bucket = make_bucket(
        "Sync API",
        "sync-api",
        ["src/routes.py"],
        bucket_type="endpoint",
        section="API Reference",
        generation_hints={"include_endpoint_detail": True, "is_endpoint_family": True},
    )
    evidence = AssembledEvidence(
        bucket=bucket,
        source_context="",
        endpoints_detail="",
        integration_context="",
        cluster_context="",
        artifact_context="",
        graph_context="",
        cross_ref_context="",
        evidence_file_paths={"src/routes.py"},
        total_evidence_chars=0,
        flow_context="",
    )
    content = """
# Sync API

Primary endpoint: `POST //api.example.com/api/v1/sync`.
""".strip()

    result = validator.validate(content, bucket, evidence)

    assert "/api/v1/sync" not in result.unmatched_routes


def test_page_validator_limits_integration_grounding_to_relevant_identity(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    scan = RepoScan(
        file_tree={},
        file_summaries={"integrations/vinculum.py": "summary"},
        api_endpoints=[],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=1,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={"integrations/vinculum.py": 1},
        parsed_files={},
        file_contents={},
        integration_identities=[
            SimpleNamespace(
                name="vinculum",
                display_name="Vinculum",
                files=["integrations/vinculum.py"],
            ),
            SimpleNamespace(
                name="freshdesk",
                display_name="Freshdesk",
                files=["integrations/freshdesk.py"],
            ),
        ],
    )
    validator = PageValidator(repo_root, scan)
    bucket = make_bucket(
        "Vinculum Integration",
        "integration-vinculum",
        ["integrations/vinculum.py"],
        bucket_type="integration",
        generation_hints={
            "include_integration_detail": True,
            "prompt_style": "integration",
        },
    )
    evidence = AssembledEvidence(
        bucket=bucket,
        source_context="",
        endpoints_detail="",
        integration_context="**Integration: Vinculum**\n",
        cluster_context="",
        artifact_context="",
        graph_context="",
        cross_ref_context="",
        evidence_file_paths={"integrations/vinculum.py"},
        total_evidence_chars=0,
        flow_context="",
    )
    content = """
# Vinculum Integration

This page documents how Vinculum requests are validated, transformed, and retried.
""".strip()

    result = validator.validate(content, bucket, evidence)

    assert "Freshdesk" not in result.missing_integrations
    assert "Vinculum" not in result.missing_integrations


def test_page_validator_flags_missing_flow_sections_when_flow_context_present(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()
    (repo_root / "src" / "routes.py").write_text(
        "def checkout():\n    return True\n", encoding="utf-8"
    )

    scan = _make_scan(repo_root)
    scan.parsed_files["src/routes.py"] = ParsedFile(
        path=Path("src/routes.py"),
        language="python",
        symbols=[
            Symbol(
                name="checkout",
                kind="function",
                signature="def checkout():",
                start_line=1,
                end_line=2,
            )
        ],
        imports=[],
    )
    scan.file_summaries["src/routes.py"] = "summary"
    scan.file_contents["src/routes.py"] = "def checkout():\n    return True\n"

    flow = FlowCandidate(
        flow_id="checkout-flow",
        title="Checkout Flow",
        entry_kind="endpoint_family",
        entry_points=[
            EntryPoint(
                kind="endpoint",
                label="POST /checkout",
                handler_file="src/routes.py",
                handler_symbol="checkout",
            )
        ],
        involved_files=["src/routes.py"],
        involved_symbols=["src/routes.py::checkout"],
        score=10.0,
    )
    scan.flow_candidates = [flow]

    bucket = make_bucket(
        "Checkout Flow",
        "checkout-flow",
        ["src/routes.py"],
        generation_hints={"flow_id": "checkout-flow", "prompt_style": "feature"},
    )
    plan = make_plan([bucket])
    cfg = dict(DEFAULT_CONFIG)
    evidence = EvidenceAssembler(repo_root, scan, plan, cfg).assemble(bucket)

    content = (
        "# Checkout Flow\n\n"
        "This flow page intentionally omits the required execution detail sections. "
        "It describes the entrypoint and overall intent but avoids explicit headings so the "
        "validator can detect the missing flow grounding. This paragraph is long enough to "
        "avoid the short-page validation path. " * 4
    )

    result = PageValidator(repo_root, scan).validate(content, bucket, evidence)

    assert "call_flow" in result.missing_flow_edges
    assert "side_effects" in result.missing_flow_entrypoints
    assert result.is_valid is True  # flow grounding check is warning-only


def test_page_validator_flags_missing_runtime_and_config_grounding(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "jobs").mkdir(parents=True)
    (repo_root / "settings.py").write_text(
        "PAYMENTS_HOST='https://pay.example'\n", encoding="utf-8"
    )
    (repo_root / "jobs" / "tasks.py").write_text(
        "def sync_orders():\n    pass\n", encoding="utf-8"
    )

    scan = RepoScan(
        file_tree={"jobs": ["tasks.py"], ".": ["settings.py"]},
        file_summaries={"jobs/tasks.py": "summary", "settings.py": "summary"},
        api_endpoints=[],
        languages={"python": 2},
        has_openapi=False,
        openapi_paths=[],
        total_files=2,
        frameworks_detected=[],
        entry_points=[],
        config_files=["settings.py"],
        file_line_counts={"jobs/tasks.py": 2, "settings.py": 1},
        parsed_files={},
        file_contents={},
        config_impacts=[
            {
                "key": "PAYMENTS_HOST",
                "file_path": "settings.py",
                "related_files": ["jobs/tasks.py"],
            }
        ],
        runtime_scan=RuntimeScan(
            tasks=[
                RuntimeTask(
                    name="sync_orders",
                    file_path="jobs/tasks.py",
                    runtime_kind="celery",
                )
            ]
        ),
    )
    validator = PageValidator(repo_root, scan)
    bucket = make_bucket(
        "Setup & Configuration",
        "setup",
        ["jobs/tasks.py"],
        artifact_refs=["settings.py"],
        bucket_type="runtime-group",
        section="Getting Started",
        generation_hints={
            "prompt_style": "runtime",
            "include_runtime_context": True,
            "runtime_group_kind": "celery",
        },
    )
    evidence = AssembledEvidence(
        bucket=bucket,
        source_context="",
        endpoints_detail="",
        integration_context="",
        cluster_context="",
        artifact_context="",
        graph_context="",
        cross_ref_context="",
        runtime_context="### Tasks\n- `sync_orders` (`jobs/tasks.py`)\n",
        config_env_context="| Variable | Found In |\n|---|---|\n| `PAYMENTS_HOST` | `settings.py` |",
        evidence_file_paths={"jobs/tasks.py", "settings.py"},
        total_evidence_chars=0,
        flow_context="",
    )
    content = """
# Setup & Configuration

This page explains boot flow, service ownership, operational boundaries, deployment checks,
runtime expectations, and rollout safety for the order sync subsystem. It intentionally omits
the concrete runtime worker name and environment key so the validator can detect the gap while
the page remains long enough to avoid the short-page failure path.
""".strip()

    result = validator.validate(content, bucket, evidence)

    assert "sync_orders" in result.missing_runtime_entities
    assert "PAYMENTS_HOST" in result.missing_config_keys
    assert result.is_valid is False


def test_page_validator_flags_missing_integration_grounding_for_integration_page(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    scan = RepoScan(
        file_tree={},
        file_summaries={"integrations/vinculum.py": "summary"},
        api_endpoints=[],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=1,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={"integrations/vinculum.py": 1},
        parsed_files={},
        file_contents={},
        integration_identities=[
            SimpleNamespace(
                name="vinculum",
                display_name="Vinculum",
                files=["integrations/vinculum.py"],
            )
        ],
    )
    validator = PageValidator(repo_root, scan)
    bucket = make_bucket(
        "Vinculum Integration",
        "integration-vinculum",
        ["integrations/vinculum.py"],
        bucket_type="integration",
        generation_hints={
            "include_integration_detail": True,
            "prompt_style": "integration",
        },
    )
    evidence = AssembledEvidence(
        bucket=bucket,
        source_context="",
        endpoints_detail="",
        integration_context="**Integration: Vinculum**\n",
        cluster_context="",
        artifact_context="",
        graph_context="",
        cross_ref_context="",
        evidence_file_paths={"integrations/vinculum.py"},
        total_evidence_chars=0,
        flow_context="",
    )
    content = """
# Warehouse Integration

This page covers the integration surface, request flow, operational safeguards, retry patterns,
configuration boundaries, and the handoff between internal order processing and third-party sync.
It intentionally avoids naming the specific partner so validation can detect the missing grounding.
""".strip()

    result = validator.validate(content, bucket, evidence)

    assert "Vinculum" in result.missing_integrations
    assert result.is_valid is False
