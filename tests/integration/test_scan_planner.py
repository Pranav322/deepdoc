"""Characterize the public scan and planning pipeline with local fixtures."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from shutil import copytree, ignore_patterns
from unittest.mock import Mock

import pytest
from click.testing import CliRunner

from deepdoc.cli import main
from deepdoc.generator.consistency import CONSISTENCY_SYSTEM
from deepdoc.llm import LLMClient
from deepdoc.output_safety import record_written_pages
from deepdoc.persistence_v2 import load_changelog, load_plan, load_sync_receipt
from deepdoc.plan_contract import validate_plan_contract
from deepdoc.planner import plan_docs, scan_repo
from deepdoc.planner.common import (
    ASSIGN_SYSTEM,
    CLASSIFY_SYSTEM,
    DECOMPOSE_SYSTEM,
    PROPOSE_SYSTEM,
)
from deepdoc.prompts import SYSTEM_V2
from tests.conftest import make_planner_llm

_FIXTURES = Path(__file__).parents[1] / "fixtures"


def _write_services(root: Path) -> None:
    services = root / "services"
    ignore = ignore_patterns(".deepdoc", "__pycache__")
    copytree(_FIXTURES / "frameworks/express_app", services / "accounts", ignore=ignore)
    shipping = services / "shipping"
    copytree(_FIXTURES / "scanner_accuracy/app", shipping, ignore=ignore)
    (shipping / "pyproject.toml").write_text('[project]\nname = "shipping"\n')
    (shipping / "main.py").write_text(
        "from .tasks import dispatch\n\ndef ship():\n    dispatch.delay()\n"
    )
    (shipping / "tasks.py").write_text(
        "from celery import shared_task\nfrom .http_direct import send\n"
        "@shared_task\ndef dispatch():\n    return send()\n"
    )
    (shipping / "design.md").write_text("# Design\nDispatch shipments.\n")
    (shipping / "bundle.min.js").write_text("ignored")
    (shipping / "binary.py").write_bytes(b"\0")


def _reply(system: str, prompt: str) -> str:
    if "Normalize integration signals" in system:
        return json.dumps(
            {"integrations": [{"name": "shipping", "candidate_indices": [0, 1]}]}
        )
    if system == DECOMPOSE_SYSTEM:
        return json.dumps({"sub_topics": []})
    if system == CLASSIFY_SYSTEM:
        return json.dumps({"repo_profile": {"primary_type": "backend_api"}})
    if system == PROPOSE_SYSTEM:
        task = "services/shipping/tasks.py"
        return json.dumps(
            {
                "buckets": [
                    {
                        "cluster_id": "services-shipping-tasks-py"
                        if task in prompt
                        else "",
                        "candidate_files": [task] if task in prompt else [],
                        "slug": "workflow",
                        "title": "Service workflow",
                        "bucket_type": "feature",
                        "section": "Operations",
                    }
                ]
            }
        )
    if system == ASSIGN_SYSTEM:
        inventory = prompt.split("## Unresolved Source Files", 1)[1].split("\n\n", 1)[0]
        files = [line[2:] for line in inventory.splitlines() if line.startswith("- ")]
        return json.dumps({"buckets": [{"slug": "workflow", "owned_files": files}]})
    pytest.fail(f"Unexpected model request {system[:80]}")


def _plan(root: Path, workers: int, multi: bool):
    cfg = {"scan": {"max_workers": workers}}
    if not multi:
        cfg["services"] = ["services"]
    scan = scan_repo(root, cfg)
    requests = []
    llm = make_planner_llm()

    def complete(system, prompt):
        requests.append((system, prompt))
        return _reply(system, prompt)

    llm.complete = complete
    plan = plan_docs(scan, cfg, llm, repo_root=root)
    validate_plan_contract(plan)
    return scan, plan, requests


@pytest.mark.parametrize("multi", [False, True], ids=["single", "services"])
def test_scan_through_plan_is_stable_across_workers_and_cache(tmp_path, multi):
    _write_services(tmp_path)
    scan, plan, calls = _plan(tmp_path, 1, multi)
    parallel, parallel_plan, parallel_calls = _plan(tmp_path, 4, multi)

    # Include every dataclass field except clock readings and graph identity.
    def deterministic(result):
        return replace(result, scan_timings={}, planner_timings={}, call_graph=None)

    assert deterministic(scan) == deterministic(parallel)
    assert scan.call_graph.serialize() == parallel.call_graph.serialize()
    assert scan._repo_model == parallel._repo_model
    assert calls == parallel_calls
    assert plan == parallel_plan
    _assert_scan_evidence(scan)
    _assert_planner_calls(calls, multi)
    _assert_workflows_and_nav(plan, scan, multi)


def _assert_scan_evidence(scan):
    assert len(scan.parsed_files) == 8  # minimum to enter the worker pool
    assert scan.skipped_source_reasons == {
        "services/shipping/binary.py": "binary",
        "services/shipping/bundle.min.js": "minified",
    }
    assert scan.doc_contexts == {
        "services/shipping/design.md": "Headings: Design | Summary: Dispatch shipments."
    }
    assert [(e["method"], e["path"]) for e in scan.published_api_endpoints] == [
        ("GET", "/api/v1/admin/stats"),
        ("GET", "/api/v1/users"),
        ("POST", "/api/v1/users"),
    ]
    assert [b.endpoint_family for b in scan.endpoint_bundles] == ["admin", "users"]
    assert [m.model_names for m in scan.artifact_scan.database_scan.model_files] == [
        ["Shipment"]
    ]
    assert [i.files for i in scan.integration_identities] == [
        ["services/shipping/http_aliased.py", "services/shipping/http_direct.py"]
    ]
    assert [(t.name, t.producer_files) for t in scan.runtime_scan.tasks] == [
        ("dispatch", ["services/shipping/main.py"])
    ]


def _assert_planner_calls(calls, multi):
    assert "Normalize integration signals" in calls[0][0]
    steps = [CLASSIFY_SYSTEM, PROPOSE_SYSTEM, ASSIGN_SYSTEM]
    assert [system for system, _ in calls[1:]] == steps * (2 if multi else 1) + [
        DECOMPOSE_SYSTEM
    ]
    for system, prompt in calls[1:]:
        if system == PROPOSE_SYSTEM:
            assert ("Do NOT create repository-wide" in prompt) == multi
        if system == ASSIGN_SYSTEM:
            assert "\n- services/shipping/tasks.py" not in prompt  # topology owns this
        if multi:
            assert not (
                "services/accounts/" in prompt and "services/shipping/" in prompt
            )


def _assert_workflows_and_nav(plan, scan, multi):
    units = plan.classification.get("planning_units", [])
    assert [u["slug"] for u in units] == (["accounts", "shipping"] if multi else [])
    workflows = [b for b in plan.buckets if b.bucket_type == "feature"]
    assert [(b.slug, b.semantic_id) for b in workflows] == (
        [
            ("accounts/workflow", "feature:operations:a77be93ca1a6"),
            ("shipping/workflow", "feature:operations:766f61520b4c"),
        ]
        if multi
        else [("workflow", "feature:operations:4fd4abed4a3d")]
    )
    for bucket in workflows:
        service = bucket.slug.split("/")[0] if multi else "services"
        assert sorted(bucket.owned_files) == sorted(
            p for p in scan.file_summaries if scan.file_services[p] == service
        )
    prefix = "accounts/" if multi else ""
    assert list(plan.nav_structure.items()) == [
        ("Start Here", ["start-here", "local-development-setup", "domain-glossary"]),
        ("Operations", [b.slug for b in workflows]),
        (
            "Design & Notes",
            [("shipping/" if multi else "") + "design-history-architecture-notes"],
        ),
        (
            "API Reference",
            [prefix + "admin-api-endpoints", prefix + "auth-api-endpoints"],
        ),
    ]


def test_scoped_inventory_before_source_filtering(tmp_path):
    _write_services(tmp_path)
    paths = {
        "./services/accounts/server.js",
        "services/shipping/main.py",
        "services/shipping/design.md",
        "services/shipping/binary.py",
    }
    scan = scan_repo(tmp_path, {"include": ["*.py"]}, scan_paths=paths)
    assert scan.scan_scope == sorted(path.removeprefix("./") for path in paths)
    assert list(scan.file_contents) == [
        "services/shipping/design.md",
        "services/shipping/main.py",
    ]
    assert scan.file_tree == {
        "services/shipping": ["binary.py", "design.md", "main.py"]
    }
    assert scan.file_services["services/accounts/server.js"] == "accounts"
    assert scan.skipped_source_files == {"binary": 1}
    assert scan.unsupported_extensions == {".md": 1}
    assert scan.api_endpoints == []


@pytest.mark.parametrize(
    "needs_assignment", [False, True], ids=["topology", "fallback"]
)
def test_assignment_uses_local_ownership_without_a_model_answer(
    tmp_path, needs_assignment
):
    task = "services/shipping/tasks.py"
    source = tmp_path / task
    source.parent.mkdir(parents=True)
    # A call edge gives the scanner a topology cluster. Without it the
    # candidate must go through ASSIGN, then survive malformed answers.
    source.write_text(
        "def dispatch():\n    pass\n"
        if needs_assignment
        else "import os\n\ndef dispatch():\n    return os.getcwd()\n"
    )
    scan = scan_repo(tmp_path, {})
    llm = make_planner_llm()
    calls = []

    def complete(system, prompt):
        calls.append(system)
        if system == ASSIGN_SYSTEM:
            return "invalid JSON"
        return _reply(system, prompt)

    llm.complete = complete
    plan = plan_docs(scan, {}, llm, repo_root=tmp_path)
    validate_plan_contract(plan)
    assert calls == [CLASSIFY_SYSTEM, PROPOSE_SYSTEM] + (
        [ASSIGN_SYSTEM] * 3 if needs_assignment else []
    )
    assert [b.owned_files for b in plan.buckets if b.slug == "workflow"] == [[task]]


def test_generate_then_incremental_update(tmp_path, monkeypatch):
    source = tmp_path / "orders.py"
    source.write_text("def price():\n    return 10\n")
    repo = Mock()
    repo.remotes.origin.url = ""
    head = repo.head.commit
    head.hexsha = "a" * 40
    head.message = "Add orders"
    head.committed_datetime = datetime(2026, 1, 1)
    repo.commit.return_value = head
    monkeypatch.setattr("git.Repo", Mock(return_value=repo))

    page_prompts = []

    def complete(self, system, user):
        if system == SYSTEM_V2:
            page_prompts.append(user)
            return "# Orders\n\n## Overview\n\n" + (
                "The price function in `orders.py` returns the order price. " * 25
                + "See [the old page](old.md)."
            )
        if system == CONSISTENCY_SYSTEM:
            return "[]"
        return _reply(system, user)

    monkeypatch.setattr(LLMClient, "complete", complete)
    cfg = {
        "llm": {
            "provider": "test",
            "model": "test",
            "context_window_tokens": 128000,
            "max_output_tokens": 16000,
        },
        "max_parallel_workers": 1,
    }
    (tmp_path / ".deepdoc.yaml").write_text(json.dumps(cfg))
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    generated = runner.invoke(main, ["generate"])
    assert generated.exit_code == 0, generated.output
    receipt = load_sync_receipt(tmp_path)
    assert receipt["strategy"] == "full_generate"
    assert receipt["pages_updated"] > 0 and receipt["pages_failed"] == 0
    plan = load_plan(tmp_path)
    validate_plan_contract(plan)
    assert receipt["pages_updated"] == len(plan.buckets)
    assert (tmp_path / "deepdoc-docs/index.md").is_file()
    assert any("return 10" in p for p in page_prompts)
    page_prompts.clear()
    ownership = tmp_path / ".deepdoc/output_ownership.json"
    generated_ownership = json.loads(ownership.read_text())
    baseline = head.hexsha
    source.write_text("def price():\n    return 12\n")
    head.hexsha = "b" * 40
    head.message = "Adjust order price"
    repo.git.diff.return_value = "M\torders.py"
    result = runner.invoke(main, ["update"])
    assert result.exit_code == 0, result.output
    updated = load_sync_receipt(tmp_path)
    assert updated["baseline_commit"] == baseline
    assert updated["target_commit"] == head.hexsha
    assert updated["strategy"] == "incremental"
    assert updated["pages_updated"] > 0 and updated["pages_failed"] == 0
    assert any("return 12" in p for p in page_prompts)
    assert "workflow" in updated["updated_slugs"]
    assert load_plan(tmp_path) == plan
    assert [entry["strategy"] for entry in load_changelog(tmp_path)] == [
        "incremental",
        "full_generate",
    ]
    # An update rewrites pages. It must record them, or the next run takes them for
    # hand-edited files and refuses to start.
    source.write_text("def price():\n    return 14\n")
    head.hexsha = "c" * 40
    again = runner.invoke(main, ["update"])
    assert again.exit_code == 0, again.output
    # DeepDoc 0.7.3 left the records of the last full run behind after an update.
    # Upgrading must unblock such a project without giving up on hand edits.
    ownership.write_text(json.dumps({**generated_ownership, "schema_version": 1}))
    source.write_text("def price():\n    return 16\n")
    head.hexsha = "d" * 40
    page = tmp_path / "deepdoc-docs/workflow.md"
    written = page.read_text()
    page.write_text(written + "\nA note added by hand.\n")
    edited = runner.invoke(main, ["update"])
    assert edited.exit_code != 0 and "workflow.md" in edited.output
    page.write_text(written)
    upgraded = runner.invoke(main, ["update"])
    assert upgraded.exit_code == 0, upgraded.output
    assert json.loads(ownership.read_text())["schema_version"] == 2
    # A page dropped by a full run must not stay linked from the pages that remain.
    docs = tmp_path / "deepdoc-docs"
    (docs / "old.md").write_text('---\ndeepdoc_generated_version: "0"\n---\n# Old\n')
    ledger_path = tmp_path / ".deepdoc/ledger.json"
    ledger = json.loads(ledger_path.read_text())
    ledger["old"] = {"slug": "old", "doc_path": "old.md", "success": True}
    ledger_path.write_text(json.dumps(ledger))
    record_written_pages(tmp_path, docs, {docs / "old.md"})
    forced = runner.invoke(main, ["generate", "--force"])
    assert forced.exit_code == 0, forced.output
    assert not (docs / "old.md").exists()
    assert "/old)" not in "".join(p.read_text() for p in docs.glob("*.md"))
