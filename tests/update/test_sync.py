from __future__ import annotations

from unittest.mock import patch

from .builders import _make_updater
from deepdoc.persistence_v2 import load_sync_receipt
from deepdoc.smart_update_v2 import SmartUpdater, UpdateRunResult
from tests.conftest import _run_git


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
