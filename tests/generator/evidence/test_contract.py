"""Evidence ordering and coverage frozen against 17415df."""

from dataclasses import fields
import json
from pathlib import Path

import pytest

from deepdoc.generator import EvidenceAssembler
from deepdoc.parser import parse_file
from deepdoc.planner import RepoScan
from deepdoc.scanner import RuntimeScan, RuntimeTask
from tests.conftest import make_bucket, make_plan


def _assemble(root, budget):
    contents = {
        "jobs.py": (
            "import os\n"
            "def deliver():\n    return 'owned body'\n"
            "def unused():\n    return 'private body'\n"
            "def unrelated():\n    pass\n"
        ),
        "helper.py": "def helper():\n    return 1\n",
        "generated.py": "def forbidden(): pass\n",
    }
    for name, source in contents.items():
        (root / name).write_text(source)
    scan = RepoScan(
        file_tree={},
        file_summaries=dict.fromkeys(contents, "Worker"),
        api_endpoints=[
            dict(
                method="POST",
                path="/send",
                handler="deliver",
                file="jobs.py",
                handler_file="jobs.py",
                route_file="jobs.py",
                line=2,
            )
        ],
        languages={"python": 3},
        has_openapi=False,
        openapi_paths=[],
        total_files=3,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_contents=contents,
        parsed_files={
            name: parse_file(root / name, content=src) for name, src in contents.items()
        },
        doc_role_by_file={"generated.py": "generated_ref"},
        runtime_scan=RuntimeScan(
            tasks=[
                RuntimeTask(name="deliver", file_path="jobs.py", runtime_kind="celery")
            ]
        ),
    )
    bucket = make_bucket(
        "Delivery",
        "delivery",
        list(contents),
        "feature",
        generation_hints={
            "include_runtime_context": True,
            "include_endpoint_detail": True,
            "runtime_group_kind": "celery",
        },
    )
    bucket.owned_symbols = ["deliver"]
    assembler = EvidenceAssembler(
        root, scan, make_plan([bucket]), {"source_context_budget": budget}
    )
    assembler.evidence_budget_chars = budget
    evidence = assembler.assemble(bucket)
    return {
        f.name: sorted(value)
        if isinstance(value := getattr(evidence, f.name), set)
        else value
        for f in fields(evidence)
        if f.name != "bucket"
    }


@pytest.mark.parametrize("budget", [90, 360, 8000])
def test_ordered_evidence_pack(tmp_path, budget):
    expected = json.loads(
        (Path(__file__).parents[2] / "fixtures/evidence_packs.json").read_text()
    )
    actual = _assemble(tmp_path, budget)
    assert [route.label for route in actual.pop("routes")] == ["POST /send"]
    # The endpoint list already has the routes, so they are not repeated.
    assert actual.pop("routes_context") == ""
    assert actual == expected[str(budget)]
    assert actual["evidence_chars_used"] <= budget
    assert "forbidden" not in actual["source_context"]
    if budget == 8000:
        assert "owned body" in actual["source_context"]
        assert "private body" not in actual["source_context"]
        assert "/send" in actual["endpoints_detail"]
        assert "deliver" in actual["runtime_context"]
