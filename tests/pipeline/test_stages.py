"""Observe the locked workflows through their public entry points."""

from types import SimpleNamespace
from unittest.mock import Mock

import click
import pytest

from deepdoc import pipeline_v2 as generation
from deepdoc import smart_update_v2 as updates
from deepdoc.generator import CrossBucketConsistencyPass
from deepdoc.persistence import io
from deepdoc.persistence_v2 import load_sync_state, save_plan
from tests.conftest import FakeResult, make_bucket, make_plan


@pytest.fixture
def workflows(tmp_repo, monkeypatch):
    for module in (generation, updates):
        monkeypatch.setattr(
            module, "LLMClient", Mock(return_value=SimpleNamespace(usage={}))
        )
    cfg = {"output_dir": "docs", "_deepdoc_explicit_output_paths": True}
    return generation.PipelineV2(tmp_repo, cfg), updates.SmartUpdater(tmp_repo, cfg)


def _observe(monkeypatch, owner, names, events):
    for name in names:
        monkeypatch.setattr(
            owner,
            name,
            Mock(side_effect=lambda *args, _name=name, **kw: events.append(_name)),
        )


@pytest.mark.parametrize(
    "reuse,chatbot_failure", [(False, False), (True, False), (False, True)]
)
def test_generation_order_and_warning(
    workflows, tmp_repo, monkeypatch, capsys, reuse, chatbot_failure
):
    pipeline, _ = workflows
    events = []
    plan = make_plan([make_bucket("Auth", "auth", ["auth.py"])])
    if reuse:
        save_plan(plan, tmp_repo)
    scan = SimpleNamespace(
        total_files=1, file_summaries={"auth.py": ""}, has_openapi=False
    )
    monkeypatch.setattr(generation, "bucket_scan_repo", Mock(return_value=scan))
    monkeypatch.setattr(generation, "bucket_plan_docs", Mock(return_value=plan))
    for name in [
        "_print_scan",
        "_guard_supported_source_files",
        "_print_coverage",
        "_print_summary",
    ]:
        monkeypatch.setattr(pipeline, name, Mock())

    def generate(force, retry):
        assert (tmp_repo / ".deepdoc").resolve() in io._LOCKED_REPOS
        events.append("generate")
        return [FakeResult(bucket=plan.buckets[0], content="# Auth")]

    engine = Mock()
    engine.generate_all.side_effect = generate
    monkeypatch.setattr(generation, "BucketGenerationEngine", Mock(return_value=engine))
    monkeypatch.setattr(
        pipeline,
        "_apply_glossary_links",
        Mock(side_effect=ValueError("broken glossary")),
    )
    _observe(monkeypatch, CrossBucketConsistencyPass, ["run"], events)
    _observe(
        monkeypatch,
        generation,
        ["save_all", "_record_changelog", "save_sync_receipt"],
        events,
    )
    _observe(monkeypatch, pipeline, ["_save_quality_report", "_build_site"], events)
    original = generation.save_sync_state

    def persist(*args, **kwargs):
        events.append("state")
        original(*args, **kwargs)

    monkeypatch.setattr(generation, "save_sync_state", persist)
    if chatbot_failure:
        monkeypatch.setattr(generation, "chatbot_enabled", lambda cfg: True)
        monkeypatch.setattr(
            "deepdoc.chatbot.indexer.ChatbotIndexer.sync_full",
            Mock(side_effect=RuntimeError("index offline")),
        )
    stats = pipeline.run()
    # A new plan is saved, with the commit it covers, before any page is written.
    assert events == ([] if reuse else ["state"]) + [
        "generate",
        "run",
        "save_all",
        "_save_quality_report",
        "_record_changelog",
        "_build_site",
        "state",
        "save_sync_receipt",
    ]
    assert pipeline._build_site.call_args.args[0].nav_structure["Start Here"] == [
        "whats-changed"
    ]
    assert generation.bucket_plan_docs.call_count == int(not reuse)
    assert ("plan" in stats["timings"]) is not reuse
    expected = "partial" if chatbot_failure else "success"
    assert stats["status"] == load_sync_state(tmp_repo)["status"] == expected
    receipt = generation.save_sync_receipt.call_args.args[1]
    assert receipt["chatbot_failed"] is chatbot_failure
    assert receipt["status"] == expected
    if chatbot_failure:
        assert stats["chatbot_error"] == "index offline"
        assert not load_sync_state(tmp_repo).get("last_synced_commit")
    assert "Glossary auto-link skipped: broken glossary" in capsys.readouterr().out
    assert (tmp_repo / ".deepdoc").resolve() not in io._LOCKED_REPOS


@pytest.mark.parametrize(
    "strategy", ["incremental", "noop", "targeted_replan", "full_replan"]
)
def test_update_order_and_result_shape(workflows, tmp_repo, monkeypatch, strategy):
    _, updater = workflows
    save_plan(make_plan([]), tmp_repo)
    events = []
    sync = updates.UpdateSyncPlan(
        "old",
        "new",
        updates.ChangeSet(),
        strategy,
        force_replan=strategy == "full_replan",
    )
    monkeypatch.setattr(updater, "_build_sync_plan", Mock(return_value=sync))
    _observe(
        monkeypatch,
        updater,
        [
            "_append_changelog",
            "_rebuild_nav",
            "_save_update_sync_state",
            "_save_update_sync_receipt",
        ],
        events,
    )

    def execute(*args):
        assert (tmp_repo / ".deepdoc").resolve() in io._LOCKED_REPOS
        events.append(strategy)
        return updates.UpdateRunResult(
            strategy, pages_updated=1, updated_slugs=["auth"]
        )

    for method in [
        "_incremental_update",
        "_targeted_replan",
        "_full_replan_and_generate",
    ]:
        monkeypatch.setattr(updater, method, execute)
    stats = updater.update()
    assert stats["status"] == "success"
    assert stats["strategy"] == strategy
    assert stats["target_commit"] == "new"
    assert (tmp_repo / ".deepdoc").resolve() not in io._LOCKED_REPOS
    if strategy == "noop":
        assert "updated_slugs" not in stats
        assert events == ["_save_update_sync_state", "_save_update_sync_receipt"]
    elif strategy == "full_replan":
        assert events == [strategy, "_rebuild_nav", "_save_update_sync_receipt"]
    else:
        assert stats["updated_slugs"] == ["auth"]
        assert events == [
            strategy,
            "_append_changelog",
            "_rebuild_nav",
            "_save_update_sync_state",
            "_save_update_sync_receipt",
        ]


@pytest.mark.parametrize("command", ["generate", "update"])
def test_failure_releases_lock_and_preserves_authored_output(
    workflows, tmp_repo, monkeypatch, command
):
    pipeline, updater = workflows
    save_plan(make_plan([]), tmp_repo)
    run = pipeline.run if command == "generate" else updater.update

    def fail(*args, **kwargs):
        assert (tmp_repo / ".deepdoc").resolve() in io._LOCKED_REPOS
        raise RuntimeError("stage failed")

    monkeypatch.setattr(generation, "bucket_scan_repo", fail)
    monkeypatch.setattr(updater, "_build_sync_plan", fail)
    with pytest.raises(RuntimeError, match="stage failed"):
        run()
    assert (tmp_repo / ".deepdoc").resolve() not in io._LOCKED_REPOS
    authored = tmp_repo / "docs" / "notes.md"
    authored.parent.mkdir(exist_ok=True)
    authored.write_text("keep me")
    with pytest.raises(click.ClickException):
        run()
    assert authored.read_text() == "keep me"
    assert load_sync_state(tmp_repo) is None
    assert (tmp_repo / ".deepdoc").resolve() not in io._LOCKED_REPOS
