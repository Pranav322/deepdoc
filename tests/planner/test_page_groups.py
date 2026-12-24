from __future__ import annotations

import pytest

from deepdoc.planner.engine import (
    _allocate_page_budgets,
    _apply_global_plan_stage,
    _rename_folder_pages,
)
from deepdoc.planner.heuristics import _fallback_plan, _llm_step
from deepdoc.planner.page_groups import (
    TOOLING_TITLE,
    group_files_into_pages,
    is_folder_title,
)
from deepdoc.planner.partitioning import PlanningUnit
from tests.conftest import make_bucket, make_plan
from tests.planner.builders import _make_scan


def _monorepo_lines() -> dict[str, int]:
    """One large package beside three small folders, as in issue #52."""
    lines = {
        f"product/{area}/file{index}.py": 500
        for area in ("planner", "scanner", "chatbot", "site")
        for index in range(10)
    }
    lines |= {"product/cli.py": 900, "setup.py": 40}
    lines |= {
        "scripts/run.py": 68,
        "benchmarks/bench.py": 300,
        ".github/scripts/check.py": 90,
    }
    return lines


def test_large_package_gets_most_pages_and_small_folders_share_one() -> None:
    lines = _monorepo_lines()

    groups = group_files_into_pages(list(lines), lines)

    product = [g for g in groups if any(f.startswith("product/") for f in g.files)]
    tooling = [g for g in groups if g.title == TOOLING_TITLE]
    assert len(product) == 5
    assert len(groups) == 6
    assert set(tooling[0].files) == {
        "setup.py",
        "scripts/run.py",
        "benchmarks/bench.py",
        ".github/scripts/check.py",
    }


def test_grouping_keeps_every_file_exactly_once() -> None:
    lines = _monorepo_lines()
    grouped = [f for g in group_files_into_pages(list(lines), lines) for f in g.files]
    assert sorted(grouped) == sorted(lines)


def test_prose_and_lock_files_do_not_earn_a_page() -> None:
    lines = _monorepo_lines() | {"CHANGELOG.md": 5000, "package-lock.json": 9000}
    groups = group_files_into_pages(list(lines), lines)
    assert "CHANGELOG.md" in next(g for g in groups if g.title == TOOLING_TITLE).files


def test_deep_directories_name_their_parent() -> None:
    lines = {"shop/parser/routes/a.py": 900, "shop/parser/b.py": 900}
    titles = {g.title for g in group_files_into_pages(list(lines), lines)}
    assert "Parser Routes" in titles


def test_subsystems_with_the_same_name_stay_separate() -> None:
    lines = {"app/foo/a.py": 2000, "lib/foo/b.py": 2000}
    groups = group_files_into_pages(list(lines), lines)
    assert {g.title: g.files for g in groups} == {
        "Foo": ("app/foo/a.py",),
        "Lib Foo": ("lib/foo/b.py",),
    }


def test_page_cap_combines_the_smallest_pages() -> None:
    lines = _monorepo_lines()
    groups = group_files_into_pages(list(lines), lines, 3)
    assert len(groups) == 3
    assert sorted(f for g in groups for f in g.files) == sorted(lines)


def test_fallback_plan_respects_max_pages() -> None:
    lines = {f"product/{name}/a.py": 1000 for name in "abcd"}
    scan = _make_scan(file_summaries=dict.fromkeys(lines, "s"), file_line_counts=lines)
    assert len(_fallback_plan(scan, {"max_pages": 3}).buckets) == 3
    assert len(_fallback_plan(scan, {"max_pages": 0}).buckets) == 5


def test_fallback_plan_with_one_page_keeps_every_file() -> None:
    lines = {f"product/{name}/a.py": 1000 for name in "abcd"}
    lines |= {"product/models/order.py": 1000}
    scan = _make_scan(file_summaries=dict.fromkeys(lines, "s"), file_line_counts=lines)
    scan.config_files = ["pyproject.toml"]

    plan = _fallback_plan(scan, {"max_pages": 1})

    assert [b.slug for b in plan.buckets] == ["architecture"]
    assert set(lines) <= set(plan.buckets[0].owned_files)
    assert "pyproject.toml" in plan.buckets[0].artifact_refs
    assert plan.nav_structure == {"Overview": ["architecture"]}


def test_non_ascii_directories_get_a_title_and_a_slug() -> None:
    lines = {"src/支付/a.py": 2000, "src/orders/a.py": 2000}
    scan = _make_scan(file_summaries=dict.fromkeys(lines, "s"), file_line_counts=lines)
    pages = {b.title: b.slug for b in _fallback_plan(scan, {}).buckets}
    assert pages["支付"].startswith("module-")
    assert pages["Orders"] == "orders"


def test_small_repository_gets_one_page() -> None:
    groups = group_files_into_pages(["a.py", "lib/b.py"], {"a.py": 10, "lib/b.py": 20})
    assert [g.files for g in groups] == [("a.py", "lib/b.py")]


def test_fallback_plan_has_no_folder_named_pages() -> None:
    lines = _monorepo_lines()
    scan = _make_scan(file_summaries=dict.fromkeys(lines, "s"), file_line_counts=lines)

    plan = _fallback_plan(scan, {})

    assert not [b.title for b in plan.buckets if is_folder_title(b.title)]
    assert not [b.slug for b in plan.buckets if b.slug.startswith(".")]
    assert len({b.slug for b in plan.buckets}) == len(plan.buckets)


def test_fallback_introduction_ignores_fixture_entry_points() -> None:
    lines = _monorepo_lines()
    scan = _make_scan(file_summaries=dict.fromkeys(lines, "s"), file_line_counts=lines)
    scan.entry_points = ["tests/fixtures/go_app/main.go", "product/cli.py"]
    assert _fallback_plan(scan, {}).buckets[0].owned_files == ["product/cli.py"]


def test_folder_titles_are_renamed_without_changing_slugs() -> None:
    plan = make_plan(
        [
            make_bucket(".Github", "ci", [".github/scripts/a.py"]),
            make_bucket("Scripts", "scripts", ["scripts/a.py", "scripts/b.py"]),
            make_bucket("Src", "src", ["src/billing/a.py", "src/billing/b.py"]),
            make_bucket("Order Lifecycle", "orders", ["src/orders/a.py"]),
        ]
    )

    _rename_folder_pages(plan, _make_scan())

    titles = [b.title for b in plan.buckets]
    assert not any(is_folder_title(title) for title in titles)
    assert titles[2:] == ["Billing Overview", "Order Lifecycle"]
    assert [b.slug for b in plan.buckets] == ["ci", "scripts", "src", "orders"]


def test_renamed_page_also_renames_its_sidebar_group() -> None:
    files = ["src/billing/a.py", "src/billing/b.py"]
    scan = _make_scan(
        file_summaries=dict.fromkeys(files, "s"),
        file_line_counts=dict.fromkeys(files, 400),
    )
    parent = make_bucket("Src", "src", files[:1], section="Payments")
    child = make_bucket("Refunds", "refunds", files[1:], section="Payments")
    child.parent_slug = "src"

    plan = _apply_global_plan_stage(make_plan([parent, child]), scan, {}, {}, None)

    groups = [e for v in plan.nav_structure.values() for e in v if isinstance(e, dict)]
    assert [g["display_title"] for g in groups] == ["Billing Overview"]
    assert groups[0]["parent_slug"] == "src"


def test_page_budget_follows_source_lines_not_file_count() -> None:
    units = [
        PlanningUnit(slug="big", label="big", files=("big.py",)),
        PlanningUnit(slug="tiny", label="tiny", files=("a.py", "b.py", "c.py")),
    ]
    lines = {"big.py": 20_000, "a.py": 20, "b.py": 20, "c.py": 20}
    assert _allocate_page_budgets(units, 12, lines) == [11, 1]


class _JsonModeLLM:
    """Repeats the same malformed answer unless JSON mode is requested."""

    def __init__(self) -> None:
        self.json_calls = 0

    def complete(self, system: str, prompt: str) -> str:
        return '{"buckets": [{"slug": "a" "title": }]}'

    def complete_json(self, system: str, prompt: str) -> str:
        self.json_calls += 1
        return '{"buckets": []}'


def test_malformed_plan_is_retried_in_json_mode() -> None:
    llm = _JsonModeLLM()
    assert _llm_step(llm, "system", "prompt", "propose") == {"buckets": []}
    assert llm.json_calls == 1


class _ScriptedLLM:
    def __init__(self, *responses) -> None:
        self.responses = list(responses)

    def complete(self, system: str, prompt: str) -> str:
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.mark.parametrize(
    "first", ["not json", "", "[]", RuntimeError("503 service unavailable")]
)
def test_planner_step_retries_a_failed_response(monkeypatch, first) -> None:
    monkeypatch.setattr("deepdoc.planner.heuristics._PLANNER_RETRY_SECONDS", 0)
    llm = _ScriptedLLM(first, '{"buckets": []}')
    assert _llm_step(llm, "system", "prompt", "propose") == {"buckets": []}


def test_planner_step_does_not_retry_a_permanent_error() -> None:
    class AuthenticationError(Exception):
        pass

    llm = _ScriptedLLM(AuthenticationError("bad key"), '{"buckets": []}')
    assert _llm_step(llm, "system", "prompt", "propose") is None
    assert len(llm.responses) == 1
