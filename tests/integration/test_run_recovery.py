"""Generate, update and clean after failures, builds and hand-written pages."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import shutil
import subprocess
from unittest.mock import Mock

from click.testing import CliRunner
import pytest

from deepdoc.cli import main
from deepdoc.cli_workflows import deployment_quality_issues
from deepdoc.generator.consistency import CONSISTENCY_SYSTEM
from deepdoc.llm import LLMClient
from deepdoc.config import load_config
from deepdoc.persistence_v2 import finished_pages, load_plan, load_sync_state
from deepdoc.smart_update_v2 import ChangeSet, SmartUpdater
from deepdoc.planner.common import ASSIGN_SYSTEM, CLASSIFY_SYSTEM, PROPOSE_SYSTEM
from deepdoc.planner.plan_edits import is_introduction

INTRO = {
    "slug": "overview",
    "title": "Overview",
    "bucket_type": "system",
    "section": "Overview",
    "description": "What the shop does",
    "candidate_files": [],
    "generation_hints": {"is_introduction_page": True},
}
ORDERS = {
    "slug": "workflow",
    "title": "Workflow",
    "bucket_type": "feature",
    "section": "Core",
    "description": "Pricing",
    "candidate_files": ["orders.py"],
}


class Project:
    def __init__(self, root: Path, monkeypatch) -> None:
        self.root = root
        self.docs = root / "deepdoc-docs"
        self.site = root / "deepdoc-site"
        self.buckets = [INTRO, ORDERS]
        self.failing: set[str] = set()
        self.calls: list[str] = []
        self.price = 0
        repo = Mock()
        repo.remotes.origin.url = ""
        self.head = repo.head.commit
        self.head.committed_datetime = datetime(2026, 1, 1)
        self.head.message = "Change the price"
        repo.commit.return_value = self.head
        repo.git.diff.return_value = "M\torders.py"
        monkeypatch.setattr("git.Repo", Mock(return_value=repo))
        monkeypatch.setattr(
            LLMClient, "complete", lambda _, system, user: self.reply(system, user)
        )
        monkeypatch.chdir(root)
        config = {
            "llm": {
                "provider": "test",
                "model": "test",
                "context_window_tokens": 128000,
                "max_output_tokens": 16000,
            },
            "max_parallel_workers": 1,
        }
        (root / ".deepdoc.yaml").write_text(json.dumps(config))

    def reply(self, system: str, user: str) -> str:
        if system == CLASSIFY_SYSTEM:
            self.calls.append("plan")
            return json.dumps({"repo_profile": {}, "cluster_names": {}})
        if system == PROPOSE_SYSTEM:
            return json.dumps({"buckets": self.buckets, "nav_structure": {}})
        if system == ASSIGN_SYSTEM:
            assigned = [{"slug": "workflow", "owned_files": ["orders.py"]}]
            return json.dumps({"buckets": assigned, "skipped_files": []})
        if system == CONSISTENCY_SYSTEM:
            return "[]"
        self.calls.append("page")
        if any(title in user for title in self.failing):
            raise RuntimeError("invalid request")
        return "# Page\n\n## Overview\n\n" + "`orders.py` returns the price. " * 40

    def run(self, *args: str):
        """Commit a source change, then run a command."""
        self.price += 1
        self.calls.clear()
        self.head.hexsha = f"{self.price:x}" * 40
        (self.root / "orders.py").write_text(f"def price():\n    return {self.price}\n")
        return CliRunner().invoke(main, list(args))

    def ok(self, *args: str) -> str:
        result = self.run(*args)
        assert result.exit_code == 0, result.output
        return result.output

    def build_site(self) -> None:
        """Leave the files that npm and `next build` create."""
        for name in ("package-lock.json", "next-env.d.ts", "node_modules/a/index.js"):
            path = self.site / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}")


@pytest.fixture
def project(tmp_path, monkeypatch) -> Project:
    return Project(tmp_path, monkeypatch)


def test_update_and_clean_work_after_the_site_was_built(project) -> None:
    project.ok("generate")
    project.build_site()
    project.ok("update")
    project.ok("update")
    project.ok("generate", "--clean", "--yes")
    assert (project.docs / "workflow.md").is_file()
    assert (project.site / "package-lock.json").is_file()
    project.ok("update")


def test_handwritten_pages_survive_every_command(project) -> None:
    project.ok("generate")
    runbook = project.docs / "runbook.md"
    runbook.write_text("# Runbook\n\nThe price is set by orders.\n")
    for command in (["update"], ["generate", "--force"], ["generate", "--clean", "-y"]):
        project.ok(*[c if c != "-y" else "--yes" for c in command])
        assert runbook.read_text() == "# Runbook\n\nThe price is set by orders.\n"


def test_planned_page_moves_aside_for_a_handwritten_one(project) -> None:
    project.ok("generate")
    page = project.docs / "refunds.md"
    page.write_text("# Our refund policy\n")
    project.buckets = [INTRO, {**ORDERS, "slug": "refunds", "title": "Refunds"}]
    project.ok("generate", "--force")
    assert page.read_text() == "# Our refund policy\n"
    assert (project.docs / "refunds-2.md").is_file()


def test_edited_page_stops_a_clean_before_anything_is_deleted(project) -> None:
    project.ok("generate")
    page = project.docs / "workflow.md"
    page.write_text(page.read_text() + "\nA note added by hand.\n")
    before = sorted(project.docs.iterdir())
    for command in (["generate", "--clean", "--yes"], ["update"], ["update"]):
        result = project.run(*command)
        assert result.exit_code == 1
        assert (
            "edited or added by hand" in result.output
            and "workflow.md" in result.output
        )
    assert sorted(project.docs.iterdir()) == before
    assert load_plan(project.root) is not None


def test_generate_works_after_the_state_folder_was_deleted(project) -> None:
    project.ok("generate")
    shutil.rmtree(project.root / ".deepdoc")
    project.ok("generate", "--force")
    project.ok("update")


def test_two_introductions_become_one(project) -> None:
    project.buckets = [INTRO, {**INTRO, "slug": "welcome", "title": "Welcome"}, ORDERS]
    project.ok("generate")
    plan = load_plan(project.root)
    assert [b.slug for b in plan.buckets if is_introduction(b)] == ["overview"]
    assert "welcome" not in {b.slug for b in plan.buckets}


def test_failed_update_keeps_the_published_page_and_exits_with_an_error(
    project,
) -> None:
    project.ok("generate")
    page = project.docs / "workflow.md"
    published = page.read_text()
    project.failing = {"Workflow"}
    result = project.run("update")
    assert result.exit_code == 1
    assert "workflow" in result.output
    assert page.read_text() == published
    project.failing = set()
    project.ok("update")
    assert page.read_text() != published


def test_generate_continues_after_a_failed_page(project) -> None:
    project.failing = {"**Title**: Workflow", "Workflow"}
    failed = project.run("generate")
    assert failed.exit_code == 1
    assert "Documentation generated!" not in failed.output
    planned_commit = project.head.hexsha
    project.failing = set()

    output = project.ok("generate")

    assert "Continuing the last run" in output
    assert "plan" not in project.calls
    # Later commits stay visible to `update`.
    assert load_sync_state(project.root)["last_synced_commit"] == planned_commit
    project.ok("update")


def test_generate_retries_a_failed_chatbot_index(project, monkeypatch) -> None:
    config = json.loads((project.root / ".deepdoc.yaml").read_text())
    config["chatbot"] = {"enabled": True}
    (project.root / ".deepdoc.yaml").write_text(json.dumps(config))
    sync = Mock(side_effect=[RuntimeError("index offline"), {}])
    monkeypatch.setattr("deepdoc.chatbot.indexer.ChatbotIndexer.sync_full", sync)
    project.run("generate")
    assert "last_synced_commit" not in load_sync_state(project.root)
    project.ok("generate")
    assert "plan" not in project.calls
    assert load_sync_state(project.root)["last_synced_commit"]


def test_generate_continues_after_an_interruption(project, monkeypatch) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(
            "deepdoc.pipeline_v2.BucketGenerationEngine.generate_all",
            Mock(side_effect=KeyboardInterrupt),
        )
        assert project.run("generate").exit_code != 0
    assert load_plan(project.root) is not None
    project.ok("generate")
    assert "plan" not in project.calls
    assert (project.docs / "workflow.md").is_file()


def test_interrupted_refresh_is_not_taken_for_hand_edits(project, monkeypatch) -> None:
    project.ok("generate")
    with monkeypatch.context() as patch:
        patch.setattr(
            "deepdoc.generator.consistency.CrossBucketConsistencyPass.run",
            Mock(side_effect=KeyboardInterrupt),
        )
        assert project.run("generate", "--force").exit_code != 0
    assert "Continuing the last run" in project.ok("generate")
    project.ok("update")


def test_custom_file_on_a_builder_path_stops_the_run(project) -> None:
    project.ok("generate")
    sitemap = project.site / "app/sitemap.ts"
    sitemap.write_text("export default () => []\n")
    result = project.run("generate", "--force")
    assert result.exit_code == 1 and "app/sitemap.ts" in result.output
    assert sitemap.read_text() == "export default () => []\n"


def test_update_recovery_does_not_overwrite_a_handwritten_page(project) -> None:
    project.ok("generate")
    ledger_path = project.root / ".deepdoc/ledger.json"
    ledger = json.loads(ledger_path.read_text())
    del ledger["workflow"]
    ledger_path.write_text(json.dumps(ledger))
    ownership_path = project.root / ".deepdoc/output_ownership.json"
    ownership = json.loads(ownership_path.read_text())
    ownership["output_files"].remove("deepdoc-docs/workflow.md")
    del ownership["output_hashes"]["deepdoc-docs/workflow.md"]
    ownership_path.write_text(json.dumps(ownership))
    (project.docs / "workflow.md").write_text("# My own workflow\n")

    project.ok("update")

    assert (project.docs / "workflow.md").read_text() == "# My own workflow\n"
    assert (project.docs / "workflow-2.md").is_file()


def _commit_docs(project) -> None:
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "docs"]):
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", *identity, *command], cwd=project.root, check=True)


def test_clean_works_with_committed_docs_and_an_own_page(project) -> None:
    project.ok("generate")
    (project.docs / "my-notes.md").write_text("# Notes\n")
    _commit_docs(project)
    project.ok("generate", "--clean", "--yes")
    assert (project.docs / "index.md").is_file()
    assert (project.docs / "my-notes.md").read_text() == "# Notes\n"
    project.ok("generate", "--force")


def test_deleting_an_edited_home_page_gets_it_back(project) -> None:
    project.ok("generate")
    page = project.docs / "index.md"
    page.write_text(page.read_text() + "\nMy edit.\n")
    _commit_docs(project)
    assert "index.md" in project.run("update").output
    page.unlink()
    project.ok("update")
    assert "My edit." not in page.read_text()


def test_deleted_committed_page_keeps_its_address(project) -> None:
    project.ok("generate")
    _commit_docs(project)
    (project.docs / "workflow.md").unlink()
    project.ok("update")
    assert (project.docs / "workflow.md").is_file()
    assert not (project.docs / "workflow-2.md").exists()


def test_handwritten_home_page_stops_before_anything_is_deleted(project) -> None:
    project.ok("generate")
    index = project.docs / "index.md"
    ownership_path = project.root / ".deepdoc/output_ownership.json"
    ownership = json.loads(ownership_path.read_text())
    ownership["output_files"].remove("deepdoc-docs/index.md")
    del ownership["output_hashes"]["deepdoc-docs/index.md"]
    ownership_path.write_text(json.dumps(ownership))
    index.write_text("# My own home page\n")
    ledger_path = project.root / ".deepdoc/ledger.json"
    ledger = json.loads(ledger_path.read_text())
    del ledger["overview"]
    ledger_path.write_text(json.dumps(ledger))

    result = project.run("generate", "--clean", "--yes")

    assert result.exit_code == 1 and "index.md" in result.output
    assert project.calls == []
    assert (project.docs / "workflow.md").is_file()
    assert index.read_text() == "# My own home page\n"


def test_update_shows_the_model_what_changed(project) -> None:
    project.ok("generate")
    _commit_docs(project)
    baseline = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=project.root, text=True
    ).strip()
    state_path = project.root / ".deepdoc/state.json"
    state = json.loads(state_path.read_text())
    state_path.write_text(json.dumps({**state, "last_synced_commit": baseline}))
    source = project.root / "orders.py"
    source.write_text("def price():\n    raise SystemExit(7)\n")
    _commit_docs(project)
    prompts: list[str] = []
    reply = project.reply
    project.reply = lambda system, user: prompts.append(user) or reply(system, user)
    project.ok("update")
    assert any("<diff>" in p and "+    raise SystemExit(7)" in p for p in prompts)


def test_deploy_advice_matches_the_command_that_works(project) -> None:
    project.failing = {"Workflow"}
    project.run("generate")
    assert "Run `deepdoc generate` to finish" in project.run("deploy").output
    project.failing = set()
    project.ok("generate")
    (project.docs / "workflow.md").unlink()
    hard, soft = deployment_quality_issues(project.root, project.docs)
    assert hard == []
    assert soft == ["workflow was deleted; `deepdoc update` restores it"]
    (project.docs / "index.md").unlink()
    assert "Run `deepdoc update`" in project.run("deploy").output


@pytest.mark.parametrize("schema", [1, 2])
@pytest.mark.parametrize("command", [["update"], ["generate", "--clean", "--yes"]])
def test_renaming_an_edited_page_keeps_the_edit(project, command, schema) -> None:
    """The advice in the error message must be safe to follow, also after upgrading."""
    project.ok("generate")
    ownership_path = project.root / ".deepdoc/output_ownership.json"
    ownership = json.loads(ownership_path.read_text())
    ownership_path.write_text(json.dumps({**ownership, "schema_version": schema}))
    page = project.docs / "workflow.md"
    page.write_text(page.read_text() + "\nMy own words.\n")
    assert "rename the file" in " ".join(project.run(*command).output.split())
    mine = page.rename(project.docs / "my-workflow.md")
    text = mine.read_text()

    project.ok(*command)
    project.ok("update")
    project.ok("generate", "--clean", "--yes")

    assert mine.read_text() == text
    assert "My own words." not in page.read_text()


def test_targeted_update_writes_a_page_that_had_to_move(project, monkeypatch) -> None:
    project.ok("generate")
    ledger_path = project.root / ".deepdoc/ledger.json"
    ledger = json.loads(ledger_path.read_text())
    del ledger["workflow"]
    ledger_path.write_text(json.dumps(ledger))
    ownership_path = project.root / ".deepdoc/output_ownership.json"
    ownership = json.loads(ownership_path.read_text())
    del ownership["output_hashes"]["deepdoc-docs/workflow.md"]
    ownership["output_files"].remove("deepdoc-docs/workflow.md")
    ownership_path.write_text(json.dumps(ownership))
    (project.docs / "workflow.md").write_text("# Mine\n")
    (project.root / "refunds.py").write_text("def refund():\n    return 1\n")
    import git

    git.Repo.return_value.git.diff.return_value = "A\trefunds.py"

    assert "targeted" in project.ok("update")

    assert (project.docs / "workflow.md").read_text() == "# Mine\n"
    assert (project.docs / "workflow-2.md").is_file()


def test_refusal_suggests_directories_that_are_free(project) -> None:
    project.docs.mkdir()
    (project.docs / "notes.md").write_text("# Mine\n")
    output = project.run("generate").output
    assert "output_dir deepdoc-docs-2" in output
    assert "site_dir deepdoc-site" in output


def test_own_page_on_a_former_generated_address_is_not_deleted(project) -> None:
    project.ok("generate")
    page = project.docs / "workflow.md"
    page.unlink()
    # `serve` rebuilds the site and drops the record of the deleted page.
    ownership_path = project.root / ".deepdoc/output_ownership.json"
    ownership = json.loads(ownership_path.read_text())
    ownership["output_files"].remove("deepdoc-docs/workflow.md")
    del ownership["output_hashes"]["deepdoc-docs/workflow.md"]
    ownership_path.write_text(json.dumps(ownership))
    page.write_text("# Our workflow\n")

    project.ok("generate", "--force")

    assert page.read_text() == "# Our workflow\n"
    assert (project.docs / "workflow-2.md").is_file()


@pytest.mark.parametrize(
    "step",
    [
        "deepdoc.pipeline_v2.PipelineV2._stage_api_reference",
        "deepdoc.pipeline_v2.PipelineV2._persist_generation",
        "deepdoc.pipeline_v2.PipelineV2._scaffold_site",
        "deepdoc.pipeline_v2.repair_site_links",
    ],
)
def test_stopping_after_any_step_never_blocks_the_next_run(
    project, monkeypatch, step
) -> None:
    """The steps after generation change pages: glossary, "See also" and links."""
    project.ok("generate")
    reply = project.reply

    def with_link(system: str, user: str) -> str:
        if system == CONSISTENCY_SYSTEM:
            link = {"from_slug": "workflow", "to_slug": "overview", "reason": "why"}
            return json.dumps([link])
        return reply(system, user) + "\n\nSee [gone](gone.md)."

    project.reply = with_link
    with monkeypatch.context() as patch:
        patch.setattr(step, Mock(side_effect=KeyboardInterrupt))
        assert project.run("generate", "--force").exit_code != 0
    project.ok("generate")
    project.ok("update")


def test_stopping_an_update_never_blocks_the_next_one(project, monkeypatch) -> None:
    project.ok("generate")
    reply = project.reply
    project.reply = lambda s, u: reply(s, u) + "\n\nSee [gone](gone.md)."
    for step in ("_record_update_stats", "_rebuild_nav"):
        with monkeypatch.context() as patch:
            patch.setattr(
                f"deepdoc.smart_update_v2.SmartUpdater.{step}",
                Mock(side_effect=KeyboardInterrupt),
            )
            assert project.run("update").exit_code != 0
        project.ok("update")


def test_generate_fails_when_the_chatbot_index_fails(project, monkeypatch) -> None:
    config = json.loads((project.root / ".deepdoc.yaml").read_text())
    config["chatbot"] = {"enabled": True}
    (project.root / ".deepdoc.yaml").write_text(json.dumps(config))
    monkeypatch.setattr(
        "deepdoc.chatbot.indexer.ChatbotIndexer.sync_full",
        Mock(side_effect=RuntimeError("index offline")),
    )
    result = project.run("generate")
    assert result.exit_code == 1
    assert "index offline" in result.output


def test_update_after_a_failed_page_does_not_pay_for_the_others(project) -> None:
    project.ok("generate")
    project.failing = {"Page: Workflow"}
    failed = project.run("update")
    assert failed.exit_code == 1 and "1 page(s) failed: workflow" in failed.output
    first = project.calls.count("page")
    project.failing = set()
    source = (project.root / "orders.py").read_text()

    # The same commit again: nothing in the source changed.
    project.calls.clear()
    result = CliRunner().invoke(main, ["update"])

    assert result.exit_code == 0, result.output
    assert (project.root / "orders.py").read_text() == source
    assert "Keeping" in result.output
    assert project.calls.count("page") == 1 < first
    state = load_sync_state(project.root)
    assert state["last_synced_commit"] == project.head.hexsha
    # A new commit is documented on every page again.
    project.ok("update")
    assert project.calls.count("page") >= 2


@pytest.mark.parametrize("replanned", [True, False])
def test_retry_plans_integrations_only_if_the_first_attempt_did_not(
    project, replanned
) -> None:
    project.ok("generate")
    updater = SmartUpdater(project.root, load_config(project.root / ".deepdoc.yaml"))
    receipt_path = project.root / ".deepdoc/sync_receipt.json"
    receipt_path.write_text(
        json.dumps({"replanned": replanned, "target_commit": "abc"})
    )
    changes = ChangeSet(new_integration_signals=["stripe"])
    updater._keep_finished_pages(load_plan(project.root), changes, "abc")
    assert changes.new_integration_signals == ([] if replanned else ["stripe"])


def test_retry_writes_invalid_pages_again(project) -> None:
    project.ok("generate")
    plan = load_plan(project.root)
    ledger_path = project.root / ".deepdoc/ledger.json"
    ledger = json.loads(ledger_path.read_text())
    assert "workflow" in finished_pages(plan, project.root, project.docs)
    ledger["workflow"]["validation"] = {"is_valid": False}
    ledger_path.write_text(json.dumps(ledger))
    assert "workflow" not in finished_pages(plan, project.root, project.docs)
