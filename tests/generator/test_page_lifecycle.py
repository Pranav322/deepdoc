"""Offline characterization of page generation on 17415df."""

from dataclasses import asdict
import json
from pathlib import Path
import time
from unittest.mock import Mock

import pytest
import yaml

from deepdoc.generator import BucketGenerationEngine, summarize_generation_results
from deepdoc.plan_contract import bucket_output_path
from deepdoc.planner import RepoScan
from tests.conftest import make_bucket, make_plan, make_planner_llm

_GOOD = (
    "# Orders\n\n## Usage\n\n" + "The order service stores the submitted order. " * 20
)
_BAD = "# Orders\n\n## Usage\n\nTODO\n\nSee `missing/service.py` and `fake/other.py`."


def _run(root, case):
    scan = RepoScan(
        file_tree={},
        file_summaries={},
        api_endpoints=[],
        languages={},
        has_openapi=False,
        openapi_paths=[],
        total_files=0,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
    )
    bucket = make_bucket("Orders", "orders", [])
    bucket.required_sections = ["Usage"]
    llm = make_planner_llm()
    llm.complete = Mock(
        side_effect={
            "valid": [_GOOD],
            "repair": [_BAD, _GOOD],
            "invalid": [_BAD] * 3,
            "transient": [RuntimeError("429 rate limit"), _GOOD],
            "fatal": [ValueError("bad credentials")],
            "interrupt": [KeyboardInterrupt()],
        }[case]
    )
    engine = BucketGenerationEngine(
        root, {}, llm, scan, make_plan([bucket]), root / "docs"
    )
    if case in {"invalid", "repair"}:
        initial = engine.validator.validate(_BAD, bucket)
        assert initial.hallucinated_paths == ["missing/service.py", "fake/other.py"]
        assert (
            initial.warnings[-1] == "Very short page (<100 words) — may be incomplete"
        )
        assert not initial.is_valid
    result = engine._generate_one(bucket, ("Sitemap", "Dependencies"))
    written = (engine.output_dir / bucket_output_path(bucket)).read_text()
    assert result.content == written
    _, header, body = written.split("---", 2)
    return {
        "body": body,
        "status": yaml.safe_load(header)["deepdoc_status"],
        "error": result.error,
        "degraded": result.degraded,
        "validation": asdict(result.validation) if result.validation else None,
        "summary": summarize_generation_results([result]).status,
        "calls": llm.complete.call_count,
    }


@pytest.mark.parametrize("case", ["valid", "repair", "invalid", "transient", "fatal"])
def test_page_lifecycle(tmp_path, monkeypatch, case):
    monkeypatch.setattr(time, "sleep", lambda _: None)
    expected = json.loads(
        (Path(__file__).parents[1] / "fixtures/page_lifecycle.json").read_text()
    )
    assert _run(tmp_path, case) == expected[case]


def test_interrupt_does_not_write_stub(tmp_path):
    with pytest.raises(KeyboardInterrupt):
        _run(tmp_path, "interrupt")
    assert not list(tmp_path.rglob("*.md"))
