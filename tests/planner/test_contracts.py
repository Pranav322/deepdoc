from __future__ import annotations

from pathlib import Path

from .builders import _make_scan, _parsed_file
from deepdoc.benchmark_v2 import score_plan
from deepdoc.generator import PageValidator
from deepdoc.parser.base import Symbol
from deepdoc.persistence_v2 import load_plan, save_plan
from deepdoc.planner import DocBucket, DocPlan
from deepdoc.planner.bucket_refinement import _apply_page_contracts
from deepdoc.planner.common import CLASSIFY_PROMPT, PROPOSE_PROMPT
from deepdoc.prompts import PROMPT_STYLE_TEMPLATES


def test_save_and_load_plan_preserve_parent_slug_and_classification(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    plan = DocPlan(
        buckets=[
            DocBucket(
                bucket_type="system",
                title="Attention",
                slug="attention",
                section="Model Architecture",
                description="Attention docs",
                owned_files=["model.py"],
                parent_slug="transformer",
            )
        ],
        nav_structure={"Model Architecture": ["attention"]},
        skipped_files=[],
        classification={
            "repo_profile": {
                "primary_type": "research_training",
                "secondary_traits": ["has_cli"],
                "confidence": "high",
                "evidence": "training loop and optimizer files",
            }
        },
    )

    save_plan(plan, repo_root)
    loaded = load_plan(repo_root)

    assert isinstance(loaded, DocPlan)
    assert loaded.classification["repo_profile"]["primary_type"] == "research_training"
    assert loaded.buckets[0].parent_slug == "transformer"


def test_prompt_templates_and_prompts_include_new_granularity_support() -> None:
    assert "training" in PROMPT_STYLE_TEMPLATES
    assert "architecture_component" in PROMPT_STYLE_TEMPLATES
    assert "data_pipeline" in PROMPT_STYLE_TEMPLATES
    assert "research_context" in PROMPT_STYLE_TEMPLATES
    assert "repo_profile" in CLASSIFY_PROMPT
    assert "{repo_profile}" in PROPOSE_PROMPT


def test_page_contracts_drive_validator_checks() -> None:
    bucket = DocBucket(
        bucket_type="training-script",
        title="Training Loop",
        slug="training-loop",
        section="Training",
        description="Training flow",
        owned_files=["train.py"],
    )
    plan = DocPlan(
        buckets=[bucket],
        nav_structure={"Training": ["training-loop"]},
        skipped_files=[],
    )
    scan = _make_scan(
        file_summaries={"train.py": "summary"},
        parsed_files={
            "train.py": _parsed_file(
                "train.py",
                imports=["torch"],
                symbols=[
                    Symbol(
                        name="train_loop",
                        kind="function",
                        signature="def train_loop():",
                    )
                ],
            )
        },
    )
    _apply_page_contracts(
        plan, scan, {"repo_profile": {"primary_type": "research_training"}}
    )
    validator = PageValidator(Path("."), scan)
    content = "# Training Loop\n\n## Overview\nMentions train.py but not the expected details."
    result = validator.validate(content, bucket)

    assert (
        "training loop" in ", ".join(result.missing_contract_concepts).lower()
        or result.missing_contract_concepts
    )


def test_benchmark_score_plan_flags_noise_and_orphans() -> None:
    overview = DocBucket(
        bucket_type="architecture",
        title="System Overview & Architecture",
        slug="system-overview",
        section="Overview",
        description="Overview",
        owned_files=["a.py", "b.py", "c.py", "d.py", "e.py", "f.py"],
        generation_hints={"is_introduction_page": True},
    )
    utility = DocBucket(
        bucket_type="utility-random",
        title="Randomness Utilities",
        slug="randomness-utilities",
        section="Operations",
        description="Helpers",
    )
    plan = DocPlan(
        buckets=[overview, utility],
        nav_structure={
            "Overview": ["system-overview"],
            "Operations": ["randomness-utilities"],
        },
        skipped_files=[],
        orphaned_files=["x.py", "y.py"],
        classification={"repo_profile": {"primary_type": "research_training"}},
    )

    score, details, notes = score_plan(
        plan,
        {
            "expected_primary_type": "research_training",
            "required_sections": ["Overview", "Training"],
            "required_titles": [["Model", "Architecture"]],
            "forbidden_titles": ["Utilities"],
            "max_orphaned": 0,
            "max_overview_files": 4,
        },
    )

    assert score < 100
    assert details["noise_suppression"] < 1.0
    assert any("orphaned" in note or "forbidden" in note for note in notes)
