from __future__ import annotations

from types import SimpleNamespace

from deepdoc.generator.evidence_sources import product_paths
from deepdoc.planner.bucket_refinement import (
    _apply_decompose_result,
    _refine_bucket_ownership,
)
from tests.conftest import make_bucket, make_plan
from tests.planner.builders import _make_scan


def _edge(caller: str, callee: str) -> dict[str, str]:
    return {"caller_file": caller, "callee_file": callee, "call_kind": "local"}


def test_introduction_covers_central_product_files_not_fixtures() -> None:
    files = ["README.md", "shop/cli.py", "shop/a.py", "shop/b.py", "tests/test_all.py"]
    scan = _make_scan(file_summaries=dict.fromkeys(files, "s"))
    edges = [_edge("shop/cli.py", f) for f in ("shop/a.py", "shop/b.py")]
    edges += [_edge("tests/test_all.py", f) for f in files[1:4]]
    scan.call_graph = SimpleNamespace(serialize=lambda: {"edges": edges})
    intro = make_bucket(
        "Overview",
        "overview",
        ["README.md", "tests/fixtures/app/main.py"],
        generation_hints={"is_introduction_page": True},
    )

    _refine_bucket_ownership(make_plan([intro]), scan, {})

    assert sorted(intro.owned_files) == ["README.md", "shop/cli.py"]


def test_product_paths_drop_tests_fixtures_and_examples() -> None:
    scan = _make_scan()
    paths = ["app/main.py", "tests/fixtures/x/main.py", "examples/server.js"]
    assert product_paths(scan, paths) == ["app/main.py"]


def test_decomposed_overview_does_not_repeat_the_word() -> None:
    bucket = make_bucket("Platform Overview", "platform", ["a.py"])
    sub = {"title": "Part", "slug": "part", "description": "", "owned_files": ["a.py"]}
    result = {"keep_parent_overview": True, "sub_topics": [sub]}
    buckets = _apply_decompose_result(bucket, result, set(), {})[0]
    assert buckets[0].title == "Platform Overview"
