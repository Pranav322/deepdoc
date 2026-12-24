"""Characterize CLI command surfaces, persistence workflows, and safety invariants."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from deepdoc import cli
from deepdoc import persistence_v2 as pv2
from deepdoc.smart_update_v2 import SmartUpdater
from deepdoc.v2_models import DocBucket, DocPlan


def _sample_bucket(
    slug: str = "orders",
    *,
    title: str = "Orders",
    bucket_type: str = "feature",
    section: str = "Core",
    owned_files: list[str] | None = None,
    is_intro: bool = False,
) -> DocBucket:
    return DocBucket(
        bucket_type=bucket_type,
        title=title,
        slug=slug,
        section=section,
        description=f"{title} documentation",
        owned_files=owned_files if owned_files is not None else ["app/orders.py"],
        generation_hints={"is_introduction_page": True} if is_intro else {},
    )


def _sample_plan() -> DocPlan:
    intro = _sample_bucket(
        "overview",
        title="Overview",
        bucket_type="overview",
        section="Overview",
        owned_files=["README.md"],
        is_intro=True,
    )
    orders = _sample_bucket("orders", owned_files=["app/orders.py"])
    return DocPlan(
        buckets=[intro, orders],
        nav_structure={"Overview": ["overview"], "Core": ["orders"]},
        skipped_files=["dist/bundle.js"],
        orphaned_files=[],
        classification={"primary_type": "backend_api"},
        integration_candidates=[],
    )


def _fake_result(
    bucket: DocBucket,
    *,
    content: str | None = "# Doc\n\nGenerated content.\n",
    error: str | None = None,
    is_valid: bool = True,
) -> SimpleNamespace:
    return SimpleNamespace(
        bucket=bucket,
        content=content,
        error=error,
        elapsed_seconds=0.12,
        retries=0,
        validation=SimpleNamespace(
            is_valid=is_valid,
            warnings=[] if is_valid else ["thin content"],
            missing_sections=[],
        ),
    )


def test_cli_help_flags_and_command_registration() -> None:
    runner = CliRunner()
    expected_commands = {
        "benchmark",
        "clean",
        "config",
        "deploy",
        "generate",
        "init",
        "performance",
        "serve",
        "status",
        "update",
    }
    assert set(cli.main.commands) == expected_commands

    root_help = runner.invoke(cli.main, ["--help"])
    assert root_help.exit_code == 0
    for name in expected_commands:
        assert name in root_help.output

    expected_options = {
        "generate": {
            "--force",
            "--clean",
            "--yes",
            "--include",
            "--exclude",
            "--api/--skip-api",
            "--deploy",
            "--strict-quality",
            "--batch-size",
            "--max-parallel-workers",
            "--rate-limit-pause",
            "--docs",
            "--site",
        },
        "update": {"--since", "--deploy", "--replan", "--strict-quality"},
        "clean": {"--yes"},
        "deploy": {"--allow-invalid"},
        "status": set(),
    }
    for cmd_name, flags in expected_options.items():
        res = runner.invoke(cli.main, [cmd_name, "--help"])
        assert res.exit_code == 0, f"{cmd_name} --help failed: {res.output}"
        cmd = cli.main.commands[cmd_name]
        registered_opts = {
            "/".join(p.opts + p.secondary_opts) for p in cmd.params if p.name != "help"
        }
        for flag in flags:
            assert flag in registered_opts, (
                f"Missing {flag} in {cmd_name}: {registered_opts}"
            )


def test_cli_generate_deploy_with_output_overrides_exits_nonzero(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "_find_repo_root", lambda: tmp_path)
    monkeypatch.setattr(
        cli,
        "_load_or_exit",
        lambda: {
            "output_dir": "deepdoc-docs",
            "llm": {"provider": "openai", "model": "gpt-4o"},
        },
    )
    res = CliRunner().invoke(
        cli.main, ["generate", "--docs", "custom-docs", "--deploy"]
    )
    assert res.exit_code != 0
    assert "--deploy cannot be combined" in res.output


def test_cli_deprecated_version_warning_emits_once(monkeypatch, tmp_path: Path) -> None:
    docs = tmp_path / "deepdoc-docs"
    docs.mkdir()
    (docs / "index.md").write_text(
        '---\ntitle: Old\ndeepdoc_generated_version: "0.1.0"\n---\n# Old\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(cli, "__version__", "2.0.0")
    printed: list[object] = []
    monkeypatch.setattr(cli.console, "print", lambda msg: printed.append(msg))
    cli._DEPRECATED_VERSION_WARNING_REPOS.discard(tmp_path.resolve())

    cfg = {"output_dir": "deepdoc-docs"}
    cli._warn_if_deprecated_generated_version(cfg, tmp_path)
    cli._warn_if_deprecated_generated_version(cfg, tmp_path)

    assert len(printed) == 1


def test_persistence_missing_corrupt_and_legacy_state(tmp_path: Path) -> None:
    # Missing state returns None / empty defaults.
    assert pv2.load_sync_state(tmp_path) is None
    assert pv2.load_changelog(tmp_path) == []
    assert pv2.load_sync_receipt(tmp_path) is None
    assert pv2.load_plan(tmp_path) is None
    assert pv2.load_file_map(tmp_path) == {}
    assert pv2.load_scan_cache(tmp_path) is None
    assert pv2.load_generation_ledger(tmp_path) == {}
    assert pv2.ledger_summary(tmp_path) == {"total": 0}

    # Corrupt JSON files degrade gracefully.
    state_dir = tmp_path / ".deepdoc"
    state_dir.mkdir(exist_ok=True)
    for name in (
        "state.json",
        "changelog.json",
        "sync_receipt.json",
        "plan.json",
        "file_map.json",
        "scan_cache.json",
        "ledger.json",
    ):
        (state_dir / name).write_text("{broken json", encoding="utf-8")

    assert pv2.load_sync_state(tmp_path) is None
    assert pv2.load_changelog(tmp_path) == []
    assert pv2.load_sync_receipt(tmp_path) is None
    assert pv2.load_plan(tmp_path) is None
    assert pv2.load_file_map(tmp_path) == {}
    assert pv2.load_scan_cache(tmp_path) is None
    assert pv2.load_generation_ledger(tmp_path) == {}

    # Legacy v1 plan and file map fallbacks still load cleanly.
    (state_dir / "plan.json").unlink()
    (state_dir / "file_map.json").unlink()
    (tmp_path / ".deepdoc_plan.json").write_text(
        json.dumps(
            {
                "version": "v1_legacy",
                "pages": [
                    {
                        "title": "Overview",
                        "slug": "overview",
                        "page_type": "overview",
                        "description": "Intro",
                        "source_files": ["README.md"],
                        "section": "Overview",
                    }
                ],
                "nav_structure": {"Overview": ["overview"]},
                "skipped_files": [],
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / ".deepdoc_file_map.json").write_text(
        json.dumps({"README.md": ["overview"]}),
        encoding="utf-8",
    )

    legacy_plan = pv2.load_plan(tmp_path)
    assert isinstance(legacy_plan, pv2.LegacyDocPlan)
    assert [p.slug for p in legacy_plan.pages] == ["overview"]
    assert pv2.load_file_map(tmp_path) == {"README.md": ["overview"]}

    # Old v2 bucket plans without generation_hints get legacy defaults inferred.
    (state_dir / "plan.json").write_text(
        json.dumps(
            {
                "version": "v2_buckets",
                "buckets": [
                    {
                        "bucket_type": "database",
                        "title": "Schema",
                        "slug": "database-schema",
                        "section": "Data Model",
                        "owned_files": ["models.py"],
                    }
                ],
                "nav_structure": {"Data Model": ["database-schema"]},
            }
        ),
        encoding="utf-8",
    )
    v2_plan = pv2.load_plan(tmp_path)
    assert isinstance(v2_plan, DocPlan)
    assert v2_plan.buckets[0].generation_hints["include_database_context"] is True


def test_atomic_write_interrupted_preserves_target_and_cleans_temp(
    monkeypatch, tmp_path: Path
) -> None:
    target = tmp_path / ".deepdoc" / "state.json"
    pv2.atomic_write_json(target, {"last_synced_commit": "abc123"})
    original = target.read_text(encoding="utf-8")

    def _fail_replace(src, dst):
        raise OSError("simulated interruption")

    monkeypatch.setattr(os, "replace", _fail_replace)
    with pytest.raises(OSError, match="simulated interruption"):
        pv2.atomic_write_json(target, {"last_synced_commit": "new999"})

    assert target.read_text(encoding="utf-8") == original
    assert list(target.parent.glob("*.tmp")) == []


def test_output_ownership_protects_user_authored_files(
    monkeypatch, tmp_path: Path
) -> None:
    output_dir = tmp_path / "deepdoc-docs"
    nested = output_dir / "guides"
    nested.mkdir(parents=True)
    owned_doc = nested / "orders.md"
    owned_doc.write_text("# Orders\n", encoding="utf-8")
    user_doc = output_dir / "custom-notes.md"
    user_doc.write_text("# Hand-written notes\n", encoding="utf-8")
    outside_doc = tmp_path / "keep-outside.md"
    outside_doc.write_text("# Outside\n", encoding="utf-8")

    previous_ledger = {
        "orders": {
            "slug": "orders",
            "doc_path": "guides/orders.md",
            "success": True,
        },
        "escape": {
            "slug": "escape",
            "doc_path": "../keep-outside.md",
            "success": True,
        },
    }

    deleted = pv2.cleanup_stale_generated_files(
        tmp_path,
        output_dir,
        keep_slugs=set(),
        previous_ledger=previous_ledger,
        handwritten=set(),
    )
    assert deleted == ["guides/orders.md"]
    assert not owned_doc.exists()
    assert not nested.exists()  # empty parent directory pruned
    assert user_doc.exists()
    assert outside_doc.exists()

    # deepdoc clean --yes preserves user-authored file while removing state.
    pv2.atomic_write_json(
        tmp_path / ".deepdoc" / "state.json", {"last_synced_commit": "abc"}
    )
    (tmp_path / ".deepdoc.yaml").write_text(
        "output_dir: deepdoc-docs\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    res = CliRunner().invoke(cli.main, ["clean", "--yes"])
    assert res.exit_code == 0, res.output
    assert user_doc.exists()
    assert not (tmp_path / ".deepdoc").exists()
    assert not (tmp_path / ".deepdoc.yaml").exists()


def test_pipeline_and_smart_update_changelog_ordering_and_state_snapshot(
    monkeypatch, tmp_path: Path
) -> None:
    from deepdoc.changelog_writer import record_and_write

    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "orders.py").write_text(
        "def create_order():\n    return 1\n", encoding="utf-8"
    )
    output_dir = tmp_path / "deepdoc-docs"
    output_dir.mkdir()
    plan = _sample_plan()
    results = [_fake_result(b) for b in plan.buckets]

    pv2.save_all(plan, None, results, tmp_path, output_dir)
    for b in plan.buckets:
        target = output_dir / ("index.md" if b.slug == "overview" else f"{b.slug}.md")
        target.write_text("# Doc\n\nGenerated content.\n", encoding="utf-8")

    # Verify changelog_writer writes both changelog.json and whats-changed.md.
    record_and_write(
        tmp_path,
        output_dir,
        commit="commit111",
        commit_message="Initial generation",
        commit_date="2026-12-19",
        strategy="full_generate",
        pages_updated=[b.slug for b in plan.buckets],
        files_changed=["README.md", "app/orders.py"],
        is_initial=True,
    )
    assert (output_dir / "whats-changed.md").exists()

    pv2.save_sync_state(tmp_path, commit_sha="commit111", status="success")
    loaded_plan = pv2.load_plan(tmp_path)
    loaded_ledger = pv2.load_generation_ledger(tmp_path)
    loaded_state = pv2.load_sync_state(tmp_path)
    loaded_changelog = pv2.load_changelog(tmp_path)
    assert loaded_plan is not None
    assert loaded_plan.nav_structure == {
        "Overview": ["overview"],
        "Core": ["orders"],
        "Start Here": ["whats-changed"],
    }
    assert set(loaded_ledger) == {"overview", "orders"}
    assert loaded_state is not None
    assert loaded_state["last_synced_commit"] == "commit111"
    assert len(loaded_changelog) == 1

    # Verify static ordering invariant in PipelineV2.run: changelog before _build_site.
    pipeline_src = (Path(cli.__file__).resolve().parent / "pipeline_v2.py").read_text(
        encoding="utf-8"
    )
    assert pipeline_src.index("_record_changelog(") < pipeline_src.index(
        "self._build_site("
    )

    # Verify SmartUpdater.update invokes _append_changelog before _rebuild_nav.
    updater_src = (
        Path(cli.__file__).resolve().parent / "smart_update_v2.py"
    ).read_text(encoding="utf-8")
    assert updater_src.index("self._append_changelog(") < updater_src.index(
        "self._rebuild_nav("
    )

    # Verify SmartUpdater disposition for an incremental update run.
    (tmp_path / "app" / "orders.py").write_text(
        "def create_order():\n    return 2\n", encoding="utf-8"
    )
    base_cfg = {
        "output_dir": "deepdoc-docs",
        "site_dir": "deepdoc-site",
        "llm": {
            "provider": "openai",
            "model": "gpt-4o",
            "api_key_env": "OPENAI_API_KEY",
        },
    }
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    updater = SmartUpdater(tmp_path, base_cfg)
    assert updater.output_dir == output_dir
    assert updater.repo_root == tmp_path
    assert callable(updater._append_changelog)
    assert callable(updater._rebuild_nav)
