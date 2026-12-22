from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from .builders import _make_scan
from deepdoc.planner import DocBucket, DocPlan, scan_repo
from deepdoc.planner.bucket_injection import (
    _inject_research_context_buckets,
    _inject_start_here_and_debug_buckets,
)
from deepdoc.planner.nav_shaping import _shape_plan_nav


def test_start_here_setup_slug_and_section_are_preserved() -> None:
    plan = DocPlan(
        buckets=[],
        nav_structure={"Start Here": []},
        skipped_files=[],
        classification={"repo_profile": {"primary_type": "backend_api"}},
    )
    scan = _make_scan(
        file_summaries={
            "README.md": "overview",
            "settings.py": "config",
            "docker-compose.yml": "docker",
        }
    )
    scan.config_files = ["settings.py"]

    injected = _inject_start_here_and_debug_buckets(plan, scan, {})
    shaped = _shape_plan_nav(
        injected,
        {"repo_profile": {"primary_type": "backend_api"}},
    )

    start_here_slugs = shaped.nav_structure["Start Here"]
    assert "local-development-setup" in start_here_slugs
    assert "setup" not in start_here_slugs
    assert start_here_slugs[:3] == [
        "start-here",
        "local-development-setup",
        "domain-glossary",
    ]
    start_here_bucket = next(
        bucket for bucket in shaped.buckets if bucket.slug == "local-development-setup"
    )
    assert start_here_bucket.section == "Start Here"
    assert start_here_bucket.generation_hints["preserve_section"] is True


def test_start_here_injection_filters_fixture_artifacts_and_debug_signals() -> None:
    plan = DocPlan(
        buckets=[],
        nav_structure={"Start Here": []},
        skipped_files=[],
        classification={"repo_profile": {"primary_type": "backend_api"}},
    )
    scan = _make_scan(
        file_summaries={
            "README.md": "overview",
            "deepdoc/cli.py": "cli",
            "settings.py": "config",
            "tests/fixtures/demo/package.json": "fixture package",
            "tests/fixtures/demo/server.js": "fixture runtime",
        }
    )
    scan.config_files = ["settings.py", "tests/fixtures/demo/package.json"]
    scan.entry_points = ["deepdoc/cli.py"]

    artifact_scan = SimpleNamespace(
        config_artifacts=["settings.py", "tests/fixtures/demo/package.json"],
        setup_artifacts=["README.md", "tests/fixtures/demo/package.json"],
        database_scan=None,
    )
    scan.artifact_scan = artifact_scan
    scan.debug_signals = [
        SimpleNamespace(
            signal_type="health_endpoint",
            name="fixture_health",
            description="fixture only",
            patterns=["/health"],
            files=["tests/fixtures/demo/server.js"],
            file_path="tests/fixtures/demo/server.js",
        ),
        SimpleNamespace(
            signal_type="logger",
            name="real_logging",
            description="real log signal",
            patterns=["warning"],
            files=["deepdoc/cli.py"],
            file_path="deepdoc/cli.py",
        ),
    ]

    injected = _inject_start_here_and_debug_buckets(plan, scan, {})

    start_here = next(
        bucket for bucket in injected.buckets if bucket.slug == "start-here"
    )
    setup = next(
        bucket
        for bucket in injected.buckets
        if bucket.slug == "local-development-setup"
    )
    debug = next(
        bucket
        for bucket in injected.buckets
        if bucket.slug == "debugging-observability"
    )

    assert "tests/fixtures/demo/package.json" not in start_here.artifact_refs
    assert "tests/fixtures/demo/package.json" not in setup.artifact_refs
    assert "tests/fixtures/demo/package.json" not in setup.owned_files
    assert "tests/fixtures/demo/server.js" not in debug.owned_files
    assert all(
        signal["name"] != "fixture_health"
        for signal in debug.generation_hints["debug_signals"]
    )


def test_scan_repo_collects_research_context(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "README.md").write_text(
        "# NanoChat\n\n## Design History\n\nWhy the architecture changed.\n",
        encoding="utf-8",
    )
    (repo_root / "experiments.md").write_text(
        "# Experiments\n\n## Ablations\n\nLoss and optimizer findings.\n",
        encoding="utf-8",
    )
    (repo_root / "train.py").write_text("def train():\n    pass\n", encoding="utf-8")

    scan = scan_repo(repo_root, {"exclude": [], "include": []})

    assert "README.md" in scan.doc_contexts
    kinds = {item["kind"] for item in scan.research_contexts}
    assert "design_history" in kinds
    assert "experiment_log" in kinds


def test_inject_research_context_buckets_and_shape_nav() -> None:
    plan = DocPlan(
        buckets=[
            DocBucket(
                bucket_type="system",
                title="System Overview & Architecture",
                slug="system-overview",
                section="Overview",
                description="Overview",
                generation_hints={"is_introduction_page": True},
            ),
            DocBucket(
                bucket_type="utility-random",
                title="Randomness Utilities",
                slug="randomness-utilities",
                section="Utilities",
                description="Random helpers",
                owned_files=["random.py"],
            ),
        ],
        nav_structure={
            "Overview": ["system-overview"],
            "Utilities": ["randomness-utilities"],
        },
        skipped_files=[],
        classification={"repo_profile": {"primary_type": "research_training"}},
    )
    scan = _make_scan()
    scan.research_contexts = [
        {
            "kind": "glossary",
            "title": "Glossary",
            "file_path": "docs/glossary.md",
            "summary": "Project terms.",
            "headings": ["Glossary"],
        }
    ]

    with_context = _inject_research_context_buckets(
        plan,
        scan,
        {"repo_profile": {"primary_type": "research_training"}},
    )
    shaped = _shape_plan_nav(
        with_context, {"repo_profile": {"primary_type": "research_training"}}
    )

    sections = set(shaped.nav_structure.keys())
    assert "Research Context" in sections
    assert "Operations" in sections
