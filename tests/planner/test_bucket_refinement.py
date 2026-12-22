from __future__ import annotations

from pathlib import Path

from .builders import _make_scan, _parsed_file
from deepdoc.parser.base import ParsedFile, Symbol
from deepdoc.planner import DocBucket, DocPlan
from deepdoc.planner.bucket_refinement import (
    _attach_orphans_semantically,
    _decompose_buckets,
    _refine_bucket_ownership,
    _refine_proposal,
)
from tests.conftest import make_planner_llm


def test_decompose_buckets_preserves_parent_overview_and_dedupes_slugs(
    monkeypatch,
) -> None:
    bucket = DocBucket(
        bucket_type="training",
        title="Training Core",
        slug="training-core",
        section="Training",
        description="Broad training docs",
        owned_files=["train.py", "optim.py", "schedule.py"],
        artifact_refs=["pyproject.toml"],
        generation_hints={"prompt_style": "training"},
    )
    plan = DocPlan(
        buckets=[bucket],
        nav_structure={"Training": ["training-core"]},
        skipped_files=[],
        classification={"repo_profile": {"primary_type": "research_training"}},
    )
    scan = _make_scan(
        file_summaries={
            "train.py": "symbols=[function:train]",
            "optim.py": "symbols=[class:Muon]",
            "schedule.py": "symbols=[function:build_schedule]",
        },
        file_line_counts={"train.py": 120, "optim.py": 80, "schedule.py": 60},
        parsed_files={
            "train.py": _parsed_file(
                "train.py",
                imports=["torch", "optim"],
                symbols=[
                    Symbol(name="train", kind="function", signature="def train():")
                ],
            ),
            "optim.py": _parsed_file(
                "optim.py",
                imports=["torch"],
                symbols=[Symbol(name="Muon", kind="class", signature="class Muon:")],
            ),
            "schedule.py": _parsed_file(
                "schedule.py",
                imports=["math"],
                symbols=[
                    Symbol(
                        name="build_schedule",
                        kind="function",
                        signature="def build_schedule():",
                    )
                ],
            ),
        },
    )

    def _fake_llm_step(llm, system, prompt, step_name):
        assert "## Repo Profile:" in prompt
        return {
            "sub_topics": [
                {
                    "title": "Training Loop",
                    "slug": "training-loop",
                    "description": "Forward and backward pass flow",
                    "owned_files": ["train.py"],
                    "owned_symbols": ["train"],
                    "required_sections": ["overview", "implementation_details"],
                    "required_diagrams": ["training_flow"],
                    "prompt_style": "training",
                },
                {
                    "title": "Optimizer and Schedules",
                    "slug": "training-loop",
                    "description": "Optimizer and schedule internals",
                    "owned_files": ["optim.py", "schedule.py"],
                    "owned_symbols": ["Muon", "build_schedule"],
                    "required_sections": ["overview", "implementation_details"],
                    "required_diagrams": ["training_flow"],
                    "prompt_style": "training",
                },
            ],
            "nav_section": "Training > Base Training",
            "keep_parent_overview": True,
        }

    monkeypatch.setattr("deepdoc.planner.heuristics._llm_step", _fake_llm_step)

    result = _decompose_buckets(
        plan,
        scan,
        {"decompose_threshold": 2},
        llm=make_planner_llm(),
        repo_profile={"primary_type": "research_training"},
    )

    assert "Training > Base Training" in result.nav_structure
    assert result.nav_structure["Training > Base Training"][0] == "training-core"
    assert any(b.title == "Training Core Overview" for b in result.buckets)
    assert len({b.slug for b in result.buckets}) == 3
    assert any(
        b.parent_slug == "training-core"
        for b in result.buckets
        if b.slug != "training-core"
    )


def test_orphan_attachment_skips_curated_start_here_buckets() -> None:
    scan = _make_scan(
        file_summaries={
            "README.md": "overview",
            "core-workflows/utilities.py": "helper",
        }
    )
    plan = DocPlan(
        buckets=[
            DocBucket(
                bucket_type="start_here_index",
                title="Start Here",
                slug="start-here",
                section="Start Here",
                description="Orientation",
                owned_files=["README.md"],
                generation_hints={"always_generate": True, "preserve_section": True},
            ),
            DocBucket(
                bucket_type="feature",
                title="Utilities",
                slug="utilities",
                section="Core Workflows",
                description="Utility flows",
                owned_files=[],
            ),
        ],
        nav_structure={},
        skipped_files=[],
        classification={"repo_profile": {"primary_type": "backend_api"}},
    )

    _attach_orphans_semantically(plan, scan, {})

    start_here = next(bucket for bucket in plan.buckets if bucket.slug == "start-here")
    assert "core-workflows/utilities.py" not in start_here.owned_files


def test_refine_proposal_merges_low_value_utilities_and_http_noise() -> None:
    proposal = {
        "buckets": [
            {
                "bucket_type": "utility-random",
                "title": "Randomness Utilities",
                "slug": "randomness-utilities",
                "section": "Utilities",
                "candidate_files": ["random.py"],
                "coverage_targets": [],
                "required_sections": ["overview"],
                "required_diagrams": [],
                "generation_hints": {"prompt_style": "general"},
            },
            {
                "bucket_type": "utility-string",
                "title": "String Utilities",
                "slug": "string-utilities",
                "section": "Utilities",
                "candidate_files": ["string.py"],
                "coverage_targets": [],
                "required_sections": ["overview"],
                "required_diagrams": [],
                "generation_hints": {"prompt_style": "general"},
            },
            {
                "bucket_type": "http-client-integration",
                "title": "HTTP Client Integrations",
                "slug": "http-client-integrations",
                "section": "Integrations",
                "candidate_files": ["fetch_data.py"],
                "coverage_targets": [],
                "required_sections": ["overview"],
                "required_diagrams": [],
                "generation_hints": {"prompt_style": "integration"},
            },
            {
                "bucket_type": "data-pipeline",
                "title": "Data Pipeline",
                "slug": "data-pipeline",
                "section": "Data Pipeline",
                "candidate_files": ["dataset.py"],
                "coverage_targets": ["data loading"],
                "required_sections": ["overview"],
                "required_diagrams": [],
                "generation_hints": {"prompt_style": "data_pipeline"},
            },
        ],
        "nav_structure": {
            "Utilities": ["randomness-utilities", "string-utilities"],
            "Integrations": ["http-client-integrations"],
            "Data Pipeline": ["data-pipeline"],
        },
    }

    refined = _refine_proposal(
        proposal,
        _make_scan(),
        {"repo_profile": {"primary_type": "research_training"}},
    )

    titles = {bucket["title"] for bucket in refined["buckets"]}
    assert "Common Utilities & Configuration" in titles
    assert "HTTP Client Integrations" not in titles


def test_refine_bucket_ownership_trims_overview_bucket() -> None:
    overview = DocBucket(
        bucket_type="architecture",
        title="System Overview & Architecture",
        slug="system-overview",
        section="Overview",
        description="Overview",
        owned_files=[f"src/file_{idx}.py" for idx in range(12)],
        generation_hints={"is_introduction_page": True},
    )
    training = DocBucket(
        bucket_type="training-script",
        title="Training",
        slug="training",
        section="Training",
        description="Training",
        owned_files=["src/train.py"],
    )
    plan = DocPlan(
        buckets=[overview, training],
        nav_structure={"Overview": ["system-overview"], "Training": ["training"]},
        skipped_files=[],
    )
    parsed_files = {
        f"src/file_{idx}.py": _parsed_file(
            f"src/file_{idx}.py",
            imports=["shared"],
            symbols=[
                Symbol(name=f"helper_{idx}", kind="function", signature="def helper():")
            ],
        )
        for idx in range(12)
    }
    parsed_files["src/train.py"] = _parsed_file(
        "src/train.py",
        imports=["torch", "dataset"],
        symbols=[
            Symbol(name="train_loop", kind="function", signature="def train_loop():")
        ],
    )
    scan = _make_scan(
        file_summaries={path: "summary" for path in parsed_files},
        parsed_files=parsed_files,
    )

    refined = _refine_bucket_ownership(
        plan,
        scan,
        {"repo_profile": {"primary_type": "research_training"}},
    )

    overview_bucket = next(
        bucket for bucket in refined.buckets if bucket.slug == "system-overview"
    )
    assert len(overview_bucket.owned_files) <= 8


def test_decompose_respects_max_files_per_bucket_config(monkeypatch) -> None:
    """Second-pass decompose should be triggered when a sub-bucket exceeds max_files_per_bucket."""
    oversized_files = [f"svc/file{i}.py" for i in range(26)]
    small_files = [f"util/file{i}.py" for i in range(3)]
    all_files = oversized_files + small_files

    bucket = DocBucket(
        bucket_type="feature",
        title="Service Core",
        slug="service-core",
        section="Features",
        description="All service files",
        owned_files=all_files,
    )
    plan = DocPlan(
        buckets=[bucket],
        nav_structure={"Features": ["service-core"]},
        skipped_files=[],
    )
    scan = _make_scan(
        file_summaries={f: "s" for f in all_files},
        file_line_counts={f: 50 for f in all_files},
        parsed_files={
            f: ParsedFile(path=Path(f), language="python", imports=[], symbols=[])
            for f in all_files
        },
    )

    call_count = {"n": 0}

    def _fake_llm_step(llm, system, prompt, step_name):
        call_count["n"] += 1
        n = call_count["n"]
        if n == 1:
            # First pass: one oversized sub-topic + one normal
            return {
                "sub_topics": [
                    {
                        "title": "Service Ops",
                        "slug": "service-ops",
                        "description": "Main ops",
                        "owned_files": oversized_files,
                        "owned_symbols": [],
                        "required_sections": ["overview"],
                        "required_diagrams": [],
                    },
                    {
                        "title": "Service Utils",
                        "slug": "service-utils",
                        "description": "Utils",
                        "owned_files": small_files,
                        "owned_symbols": [],
                        "required_sections": ["overview"],
                        "required_diagrams": [],
                    },
                ],
                "nav_section": "Features",
                "keep_parent_overview": False,
            }
        # Second pass splits oversized into two halves
        half = len(oversized_files) // 2
        return {
            "sub_topics": [
                {
                    "title": "Service Ops A",
                    "slug": "service-ops-a",
                    "description": "Part A",
                    "owned_files": oversized_files[:half],
                    "owned_symbols": [],
                    "required_sections": ["overview"],
                    "required_diagrams": [],
                },
                {
                    "title": "Service Ops B",
                    "slug": "service-ops-b",
                    "description": "Part B",
                    "owned_files": oversized_files[half:],
                    "owned_symbols": [],
                    "required_sections": ["overview"],
                    "required_diagrams": [],
                },
            ],
            "nav_section": "Features",
            "keep_parent_overview": False,
        }

    monkeypatch.setattr("deepdoc.planner.heuristics._llm_step", _fake_llm_step)

    result = _decompose_buckets(
        plan,
        scan,
        {"decompose_threshold": 7, "max_files_per_bucket": 25},
        llm=make_planner_llm(),
        repo_profile={},
    )

    # Second pass must have fired (LLM called twice)
    assert call_count["n"] == 2

    # No bucket should exceed 25 files
    oversized_final = [b for b in result.buckets if len(b.owned_files) > 25]
    assert oversized_final == []
