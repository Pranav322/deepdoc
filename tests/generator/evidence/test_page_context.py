from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from deepdoc.config import DEFAULT_CONFIG
from deepdoc.generator import (
    EvidenceAssembler,
    PageValidator,
)
from deepdoc.parser.base import ParsedFile, Symbol
from deepdoc.planner.flow_candidates import EntryPoint, FlowCandidate
from deepdoc.prompts import OVERVIEW_V2, get_prompt_for_bucket
from tests.conftest import make_bucket, make_plan

from .builders import _make_scan


def test_flow_context_is_injected_and_validated(tmp_path: Path) -> None:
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
    assert "## Call Flow" in evidence.flow_context

    validator = PageValidator(repo_root, scan)
    content = (
        "# Checkout Flow\n\n"
        "## Call Flow\n"
        "This flow starts at the checkout handler in `src/routes.py` and moves through the core"
        " service path. The entrypoint is POST /checkout and the primary call chain follows the"
        " handler to downstream logic. This section describes the call sequence and the key"
        " transition points in the flow.\n\n"
        "## Side Effects\n"
        "The checkout path can trigger side effects such as async dispatches or audit tasks."
        " Document these when present, and link back to the originating function.\n\n"
        "## Configuration & Environment\n"
        "API_PREFIX (settings.py) controls the routing prefix and affects the checkout path."
        " This configuration influences request routing and should be documented alongside"
        " the handler in `src/routes.py` for clarity. This paragraph intentionally provides"
        " enough detail to satisfy validation word count for the flow page."
    )
    result = validator.validate(content, bucket, evidence)
    assert result.is_valid


def test_intro_bucket_uses_overview_prompt_even_if_prompt_style_is_system() -> None:
    bucket = make_bucket(
        "System Architecture & Component Overview",
        "architecture",
        ["main.py"],
        generation_hints={"is_introduction_page": True, "prompt_style": "system"},
    )

    assert get_prompt_for_bucket(bucket) == OVERVIEW_V2


def test_intro_evidence_includes_repo_map_context(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "src" / "services").mkdir(parents=True)
    (repo_root / "src" / "app.py").write_text(
        "def create_app():\n    return 'ok'\n", encoding="utf-8"
    )
    (repo_root / "settings.py").write_text("API_PREFIX='/api/v1'\n", encoding="utf-8")

    intro = make_bucket(
        "System Architecture & Component Overview",
        "architecture",
        ["src/app.py"],
        generation_hints={"is_introduction_page": True, "prompt_style": "system"},
    )
    auth = make_bucket(
        "Authentication",
        "authentication",
        ["src/services/auth.py"],
        section="Runtime & Frameworks",
    )
    plan = make_plan([intro, auth])
    plan.nav_structure = {
        "Overview": ["architecture"],
        "Runtime & Frameworks": ["authentication"],
    }

    scan = _make_scan(repo_root)
    scan.frameworks_detected = ["falcon"]
    scan.entry_points = ["src/app.py"]
    scan.config_files = ["settings.py"]

    evidence = EvidenceAssembler(repo_root, scan, plan, dict(DEFAULT_CONFIG)).assemble(
        intro
    )

    assert "Planned Documentation Map" in evidence.plan_summary_context
    assert "Authentication" in evidence.plan_summary_context
    assert "Primary entry points" in evidence.plan_summary_context


@pytest.mark.skip()
def test_endpoint_evidence_surfaces_middleware_runtime_and_config_context(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "src" / "services").mkdir(parents=True)
    (repo_root / "src" / "routes.py").write_text(
        "def login(req, res):\n    return {'ok': True}\n",
        encoding="utf-8",
    )
    (repo_root / "src" / "services" / "auth_service.py").write_text(
        "def authenticate(user):\n    return {'user': user}\n",
        encoding="utf-8",
    )
    (repo_root / "settings.py").write_text("API_PREFIX='/api/v1'\n", encoding="utf-8")

    scan = _make_scan(repo_root)
    scan.api_endpoints[0]["middleware"] = ["auth_required", "audit_login"]
    scan.api_endpoints[0]["request_body"] = "LoginRequest"
    scan.api_endpoints[0]["response_type"] = "LoginResponse"

    bucket = make_bucket(
        "POST /api/v1/login",
        "post-api-v1-login",
        ["src/routes.py", "src/services/auth_service.py"],
        artifact_refs=["settings.py"],
        generation_hints={
            "is_endpoint_ref": True,
            "include_endpoint_detail": True,
            "include_runtime_context": True,
        },
    )
    bucket.owned_symbols = ["login"]
    plan = make_plan([bucket])

    evidence = EvidenceAssembler(repo_root, scan, plan, dict(DEFAULT_CONFIG)).assemble(
        bucket
    )

    assert "Middleware/auth" in evidence.endpoints_detail
    assert "auth_required" in evidence.endpoints_detail
    assert "send_login_audit" in evidence.runtime_context
    assert "POST /api/v1/login" in evidence.runtime_context
    assert "API_PREFIX" in evidence.config_env_context


def test_intro_evidence_includes_repo_docs_context(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "src").mkdir(parents=True)
    (repo_root / "src" / "app.py").write_text(
        "def create_app():\n    return 'ok'\n", encoding="utf-8"
    )

    intro = make_bucket(
        "System Architecture & Component Overview",
        "architecture",
        ["src/app.py"],
        generation_hints={"is_introduction_page": True, "prompt_style": "system"},
    )
    plan = make_plan([intro])
    scan = _make_scan(repo_root)
    scan.research_contexts = [
        {
            "title": "Architecture Notes",
            "file_path": "docs/ARCHITECTURE.md",
            "summary": "Explains request flow and background jobs.",
        }
    ]
    scan.doc_contexts = {
        "README.md": "Covers local setup and major integrations.",
    }

    evidence = EvidenceAssembler(repo_root, scan, plan, dict(DEFAULT_CONFIG)).assemble(
        intro
    )

    assert "Internal Docs Context" in evidence.repo_docs_context
    assert "docs/ARCHITECTURE.md" in evidence.repo_docs_context
    assert "README.md" in evidence.repo_docs_context
    assert "docs/ARCHITECTURE.md" in evidence.evidence_file_paths
    assert "README.md" in evidence.evidence_file_paths


@pytest.mark.skip()
def test_start_here_evidence_uses_integration_identities(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "integrations").mkdir(parents=True)
    (repo_root / "src").mkdir(parents=True)
    (repo_root / "src" / "app.py").write_text(
        "def create_app():\n    return 'ok'\n", encoding="utf-8"
    )
    (repo_root / "integrations" / "vinculum.py").write_text(
        "class VinculumClient:\n    pass\n",
        encoding="utf-8",
    )

    scan = _make_scan(repo_root)
    scan.file_summaries["integrations/vinculum.py"] = "integration client"
    scan.file_contents["integrations/vinculum.py"] = "class VinculumClient:\n    pass\n"
    scan.file_line_counts["integrations/vinculum.py"] = 2
    scan.parsed_files["integrations/vinculum.py"] = ParsedFile(
        path=Path("integrations/vinculum.py"),
        language="python",
        symbols=[
            Symbol(
                name="VinculumClient",
                kind="class",
                signature="class VinculumClient:",
                start_line=1,
                end_line=2,
            )
        ],
        imports=[],
    )
    scan.integration_identities = [
        SimpleNamespace(display_name="Vinculum", files=["integrations/vinculum.py"])
    ]

    bucket = make_bucket(
        "Start Here",
        "start-here",
        ["src/app.py"],
        bucket_type="start_here_index",
        generation_hints={"prompt_style": "start_here_index"},
    )
    plan = make_plan([bucket])

    evidence = EvidenceAssembler(repo_root, scan, plan, dict(DEFAULT_CONFIG)).assemble(
        bucket
    )

    assert (
        "integrations/vinculum.py" in evidence.source_context
        or "integrations/vinculum.py" in evidence.compressed_cards_context
    )
