from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from deepdoc import cli


def test_ensure_node_installed_raises_when_missing(monkeypatch) -> None:
    import pytest

    # node not found → clear ClickException with nodejs.org URL.
    monkeypatch.setattr(
        cli.subprocess,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()),
    )

    with pytest.raises(cli.click.ClickException) as exc:
        cli._ensure_node_installed()

    assert "Node.js" in str(exc.value)
    assert "nodejs.org" in str(exc.value)


def test_ensure_node_installed_passes_when_present(monkeypatch) -> None:
    import subprocess as sp

    class _FakeResult:
        stdout = "v20.0.0\n"
        returncode = 0

    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: _FakeResult())
    cli._ensure_node_installed()  # should not raise


def test_find_available_loopback_port_skips_busy_port(monkeypatch) -> None:
    checked: list[int] = []

    def _fake_is_available(port: int) -> bool:
        checked.append(port)
        return port == 4101

    monkeypatch.setattr(cli, "_is_loopback_port_available", _fake_is_available)

    chosen = cli._find_available_loopback_port(4100)

    assert chosen == 4101
    assert checked[:2] == [4100, 4101]


def test_start_chatbot_backend_skips_local_spawn_for_external_url(
    monkeypatch,
    tmp_path: Path,
) -> None:
    def _fail(*args, **kwargs):
        raise AssertionError("subprocess should not be started")

    monkeypatch.setattr(cli.subprocess, "Popen", _fail)

    proc, backend_url = cli._start_chatbot_backend(
        tmp_path,
        {
            "chatbot": {
                "enabled": True,
                "backend": {"base_url": "http://internal-chat:9000"},
            }
        },
        frontend_port=3000,
    )

    assert proc is None
    assert backend_url == "http://internal-chat:9000"


def test_deploy_refuses_invalid_generated_docs(monkeypatch, tmp_path: Path) -> None:
    repo_root = tmp_path
    site_dir = repo_root / "site"
    docs_dir = repo_root / "docs"
    quality_dir = repo_root / ".deepdoc"
    site_dir.mkdir()
    docs_dir.mkdir()
    quality_dir.mkdir()

    (site_dir / "package.json").write_text(
        '{"name":"deepdoc-site"}\n', encoding="utf-8"
    )
    (docs_dir / "start-here.md").write_text(
        '---\ndeepdoc_status: "invalid"\n---\n', encoding="utf-8"
    )
    (quality_dir / "generation_quality.json").write_text(
        '{"pages_failed": 0, "pages_invalid": 1}\n', encoding="utf-8"
    )

    monkeypatch.setattr(
        cli,
        "_load_or_exit",
        lambda: {
            "output_dir": "docs",
            "site_dir": "site",
            "chatbot": {"enabled": False},
            "quality": {"strict": True},
        },
    )
    monkeypatch.setattr(cli, "_find_repo_root", lambda: repo_root)

    def _fail(*args, **kwargs):
        raise AssertionError("build should not run when docs are invalid")

    monkeypatch.setattr(cli.subprocess, "run", _fail)

    result = CliRunner().invoke(cli.main, ["deploy"])

    assert result.exit_code != 0
    assert "Refusing to deploy docs with unresolved quality issues" in result.output
    assert "invalid docs present: start-here" in result.output


def test_update_deploy_refuses_partial_chatbot_update(
    monkeypatch,
    tmp_path: Path,
) -> None:
    repo_root = tmp_path
    monkeypatch.setattr(cli, "_load_or_exit", lambda: {"output_dir": "docs"})
    monkeypatch.setattr(cli, "_find_repo_root", lambda: repo_root)

    class _FakeUpdater:
        def __init__(self, repo_root, cfg):
            pass

        def update(self, *, since, force_replan=False):
            return {
                "strategy": "incremental",
                "pages_updated": 1,
                "pages_failed": 1,
                "chatbot_failed": True,
            }

    def _fail_deploy(*args, **kwargs):
        raise AssertionError("deploy should not run after a partial update")

    monkeypatch.setattr("deepdoc.smart_update_v2.SmartUpdater", _FakeUpdater)
    monkeypatch.setattr(cli, "_deploy", _fail_deploy)

    result = CliRunner().invoke(cli.main, ["update", "--since", "HEAD", "--deploy"])

    assert result.exit_code != 0
    assert "Chatbot index refresh failed" in result.output


def test_update_without_deploy_fails_on_chatbot_error(
    monkeypatch,
    tmp_path: Path,
) -> None:
    repo_root = tmp_path
    monkeypatch.setattr(cli, "_load_or_exit", lambda: {"output_dir": "docs"})
    monkeypatch.setattr(cli, "_find_repo_root", lambda: repo_root)

    class _FakeUpdater:
        def __init__(self, repo_root, cfg):
            pass

        def update(self, *, since, force_replan=False):
            return {
                "strategy": "incremental",
                "pages_updated": 1,
                "pages_failed": 1,
                "chatbot_failed": True,
            }

    monkeypatch.setattr("deepdoc.smart_update_v2.SmartUpdater", _FakeUpdater)

    result = CliRunner().invoke(cli.main, ["update", "--since", "HEAD"])

    assert result.exit_code != 0
    assert "Chatbot index refresh failed" in result.output


def test_update_deploy_refuses_partial_doc_update(
    monkeypatch,
    tmp_path: Path,
) -> None:
    repo_root = tmp_path
    monkeypatch.setattr(cli, "_load_or_exit", lambda: {"output_dir": "docs"})
    monkeypatch.setattr(cli, "_find_repo_root", lambda: repo_root)

    class _FakeUpdater:
        def __init__(self, repo_root, cfg):
            pass

        def update(self, *, since, force_replan=False):
            return {
                "strategy": "incremental",
                "pages_updated": 1,
                "pages_failed": 1,
                "chatbot_failed": False,
            }

    def _fail_deploy(*args, **kwargs):
        raise AssertionError("deploy should not run after a partial update")

    monkeypatch.setattr("deepdoc.smart_update_v2.SmartUpdater", _FakeUpdater)
    monkeypatch.setattr(cli, "_deploy", _fail_deploy)

    result = CliRunner().invoke(cli.main, ["update", "--since", "HEAD", "--deploy"])

    assert result.exit_code != 0
    assert "Refusing to deploy" in result.output


def test_deprecated_generated_version_warning_is_configurable(
    tmp_path: Path,
    capsys,
    monkeypatch,
) -> None:
    repo_root = tmp_path
    docs_dir = repo_root / "docs"
    docs_dir.mkdir()
    (docs_dir / "index.md").write_text(
        '---\ndeepdoc_generated_version: "0.9.0"\n---\n# Docs\n',
        encoding="utf-8",
    )
    cli._DEPRECATED_VERSION_WARNING_REPOS.clear()
    monkeypatch.setattr(cli, "__version__", "1.0.0")

    cli._warn_if_deprecated_generated_version(
        {
            "output_dir": "docs",
            "compatibility": {
                "deprecated_version_warning": {
                    "enabled": True,
                    "minimum_version": "1.0.0",
                    "upgrade_command": "deepdoc-upgrade",
                }
            },
        },
        repo_root,
    )

    output = capsys.readouterr().out
    assert "Docs need regeneration" in output
    assert "0.9.0" in output
    assert "deepdoc generate" in output

    cli._warn_if_deprecated_generated_version(
        {
            "output_dir": "docs",
            "compatibility": {
                "deprecated_version_warning": {
                    "enabled": False,
                    "minimum_version": "1.0.0",
                    "upgrade_command": "deepdoc-upgrade",
                }
            },
        },
        repo_root,
    )

    assert capsys.readouterr().out == ""


def test_serve_reapplies_config_before_starting_next(
    tmp_path: Path, monkeypatch
) -> None:
    """`deepdoc serve` must re-apply .deepdoc.yaml before launching the dev server.

    Guards the ordering too: the resync rewrites package.json, so it has to run
    before _ensure_node_modules decides whether to reinstall.
    """
    import json
    from types import SimpleNamespace

    calls: list[str] = []

    site = tmp_path / "deepdoc-site"
    site.mkdir()
    (site / "package.json").write_text('{"name":"x"}')

    monkeypatch.setattr(cli, "_load_or_exit", lambda: {"site_dir": "deepdoc-site"})
    monkeypatch.setattr(cli, "_find_repo_root", lambda: tmp_path)
    monkeypatch.setattr(
        cli,
        "resolve_output_paths",
        lambda root, cfg: SimpleNamespace(
            site_dir=site, output_dir=tmp_path / "deepdoc-docs"
        ),
    )

    def _resync(*_a, **_kw):
        calls.append("resync")

    monkeypatch.setattr(cli, "_resync_site_from_config", _resync)
    monkeypatch.setattr(cli, "_ensure_node_installed", lambda: calls.append("node"))
    monkeypatch.setattr(cli, "_ensure_node_modules", lambda _d: calls.append("npm"))
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: calls.append("next-dev"))
    # serve opens the preview in a real browser from a daemon thread that
    # sleeps first. Patching webbrowser.open is not enough: monkeypatch is
    # undone at teardown, so the thread would fire afterwards against the real
    # function and pop a tab on the developer's machine. Stop the thread from
    # starting at all.
    import threading

    monkeypatch.setattr(
        threading,
        "Thread",
        lambda *a, **k: type(
            "NoThread", (), {"start": lambda self: calls.append("browser-thread")}
        )(),
    )

    CliRunner().invoke(cli.main, ["serve", "--port", "3999"])

    assert "resync" in calls, "serve did not re-apply .deepdoc.yaml"
    assert calls.index("resync") < calls.index("npm"), "resync must precede npm install"
    assert calls.index("resync") < calls.index("next-dev"), (
        "resync must precede next dev"
    )


def test_deploy_allow_invalid_publishes_with_warnings(
    monkeypatch, tmp_path: Path
) -> None:
    repo_root = tmp_path
    (repo_root / "site").mkdir()
    (repo_root / "docs").mkdir()
    (repo_root / ".deepdoc").mkdir()
    (repo_root / "site" / "package.json").write_text('{"name":"s"}\n', encoding="utf-8")
    (repo_root / "docs" / "start-here.md").write_text(
        '---\ndeepdoc_status: "invalid"\n---\n', encoding="utf-8"
    )
    (repo_root / ".deepdoc" / "generation_quality.json").write_text(
        '{"pages_failed": 0, "pages_invalid": 1}\n', encoding="utf-8"
    )
    monkeypatch.setattr(
        cli,
        "_load_or_exit",
        lambda: {
            "output_dir": "docs",
            "site_dir": "site",
            "chatbot": {"enabled": False},
        },
    )
    monkeypatch.setattr(cli, "_find_repo_root", lambda: repo_root)

    class _Stop(Exception):
        pass

    def _reached_build(*args, **kwargs):
        raise _Stop

    monkeypatch.setattr(cli, "_ensure_node_installed", _reached_build)

    result = CliRunner().invoke(cli.main, ["deploy", "--allow-invalid"])

    # Past the quality gate: it got as far as the node check instead of refusing.
    assert "Refusing to deploy" not in result.output
    assert "Publishing anyway" in result.output
    assert "invalid docs present: start-here" in result.output


def _invalid_repo(tmp_path: Path, monkeypatch, cfg_extra: dict):
    repo_root = tmp_path
    for d in ("site", "docs", ".deepdoc"):
        (repo_root / d).mkdir()
    (repo_root / "site" / "package.json").write_text('{"name":"s"}\n', encoding="utf-8")
    (repo_root / "docs" / "start-here.md").write_text(
        '---\ndeepdoc_status: "invalid"\n---\n', encoding="utf-8"
    )
    (repo_root / ".deepdoc" / "generation_quality.json").write_text(
        '{"pages_failed": 0, "pages_invalid": 1}\n', encoding="utf-8"
    )
    cfg = {
        "output_dir": "docs",
        "site_dir": "site",
        "chatbot": {"enabled": False},
        **cfg_extra,
    }
    monkeypatch.setattr(cli, "_load_or_exit", lambda: cfg)
    monkeypatch.setattr(cli, "_find_repo_root", lambda: repo_root)

    def _reached_build(*args, **kwargs):
        raise RuntimeError("reached build")

    monkeypatch.setattr(cli, "_ensure_node_installed", _reached_build)


def test_deploy_publishes_flagged_pages_by_default(monkeypatch, tmp_path: Path) -> None:
    """A new user running `deepdoc deploy` with no flags and no config is not blocked."""
    _invalid_repo(tmp_path, monkeypatch, {})
    result = CliRunner().invoke(cli.main, ["deploy"])
    assert "Refusing to deploy" not in result.output
    assert "Publishing anyway" in result.output


def test_deploy_quality_strict_config_blocks(monkeypatch, tmp_path: Path) -> None:
    _invalid_repo(tmp_path, monkeypatch, {"quality": {"strict": True}})
    result = CliRunner().invoke(cli.main, ["deploy"])
    assert result.exit_code != 0
    assert "Refusing to deploy" in result.output


def test_deploy_allow_invalid_overrides_strict_config(
    monkeypatch, tmp_path: Path
) -> None:
    _invalid_repo(tmp_path, monkeypatch, {"quality": {"strict": True}})
    result = CliRunner().invoke(cli.main, ["deploy", "--allow-invalid"])
    assert "Refusing to deploy" not in result.output


def test_deploy_allow_invalid_still_blocks_failed_pages(
    monkeypatch, tmp_path: Path
) -> None:
    repo_root = tmp_path
    (repo_root / "site").mkdir()
    (repo_root / ".deepdoc").mkdir()
    (repo_root / "site" / "package.json").write_text('{"name":"s"}\n', encoding="utf-8")
    (repo_root / ".deepdoc" / "generation_quality.json").write_text(
        '{"pages_failed": 2, "pages_invalid": 0}\n', encoding="utf-8"
    )
    monkeypatch.setattr(
        cli,
        "_load_or_exit",
        lambda: {
            "output_dir": "docs",
            "site_dir": "site",
            "chatbot": {"enabled": False},
        },
    )
    monkeypatch.setattr(cli, "_find_repo_root", lambda: repo_root)

    result = CliRunner().invoke(cli.main, ["deploy", "--allow-invalid"])

    assert result.exit_code != 0
    assert "2 failed page(s)" in result.output


@pytest.mark.parametrize("site_name", ["deepdoc-site", "custom-site"])
def test_deploy_panel_omits_redundant_run_instruction(
    monkeypatch, tmp_path: Path, site_name: str
) -> None:
    repo_root = tmp_path
    site_dir = repo_root / site_name
    docs_dir = repo_root / "docs"
    site_dir.mkdir()
    docs_dir.mkdir()
    (site_dir / "package.json").write_text(
        f'{{"name":"{site_name}"}}\n', encoding="utf-8"
    )

    monkeypatch.setattr(
        cli,
        "_load_or_exit",
        lambda: {
            "output_dir": "docs",
            "site_dir": site_name,
            "chatbot": {"enabled": False},
        },
    )
    monkeypatch.setattr(cli, "_find_repo_root", lambda: repo_root)
    monkeypatch.setattr(cli, "_resync_site_from_config", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_deployment_quality_blockers", lambda *a, **k: [])
    monkeypatch.setattr(cli, "_deployment_quality_soft_issues", lambda *a, **k: [])
    monkeypatch.setattr(cli, "_ensure_node_installed", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_ensure_node_modules", lambda *a, **k: None)

    build_calls: list[tuple[list[str], str | None]] = []

    class _FakeResult:
        returncode = 0

    def _fake_run(cmd, cwd=None, **kwargs):
        build_calls.append((list(cmd), cwd))
        return _FakeResult()

    monkeypatch.setattr(cli.subprocess, "run", _fake_run)

    result = CliRunner().invoke(cli.main, ["deploy"])

    assert result.exit_code == 0
    assert "Run: deepdoc deploy" not in result.output
    assert "Building the static site now" in result.output
    assert f"{site_name}/out/" in result.output
    assert build_calls == [(["npx", "next", "build"], str(site_dir))]
