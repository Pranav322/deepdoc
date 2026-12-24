"""What `update` says when the git history cannot answer what changed."""

from __future__ import annotations

from pathlib import Path
import subprocess

import click
import pytest

from tests.conftest import _run_git
from tests.update.builders import _make_updater


def test_rewritten_history_is_explained(tmp_repo_with_plan) -> None:
    root, _ = tmp_repo_with_plan
    with pytest.raises(click.ClickException, match="history was probably rewritten"):
        _make_updater(root)._get_git_changes("0" * 40)


def test_shallow_clone_is_explained(tmp_repo_with_plan, tmp_path) -> None:
    root, _ = tmp_repo_with_plan
    first = _run_git(root, "rev-parse", "HEAD").strip()
    (root / "auth.py").write_text("changed = True\n")
    _run_git(root, "commit", "-am", "change")
    clone = tmp_path / "clone"
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", root.as_uri(), str(clone)], check=True
    )
    with pytest.raises(click.ClickException, match="fetch-depth: 0"):
        _make_updater(clone)._get_git_changes(first)


def test_folder_without_git_is_explained(tmp_path: Path) -> None:
    with pytest.raises(click.ClickException, match="not a git repository"):
        _make_updater(tmp_path)._get_git_changes("HEAD")


def test_uncommitted_source_changes_are_mentioned(tmp_repo_with_plan, capsys) -> None:
    root, _ = tmp_repo_with_plan
    updater = _make_updater(root)
    updater._get_git_changes("HEAD")
    assert "uncommitted" not in capsys.readouterr().out
    (root / "auth.py").write_text("changed = True\n")
    updater._get_git_changes("HEAD")
    assert "1 source file(s) have uncommitted changes" in " ".join(
        capsys.readouterr().out.split()
    )
