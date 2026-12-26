"""The model proposes a better outline; unsafe proposals are ignored."""

from __future__ import annotations

import json

import pytest

from deepdoc.planner.heuristics import _validate_coverage
from deepdoc.planner.nav_shaping import _shape_plan_nav
from deepdoc.planner.outline_review import review_outline
from deepdoc.planner.page_budget import cover_product_code
from deepdoc.planner.page_groups import path_slugs, reader_section
from tests.conftest import make_bucket, make_plan, make_planner_llm
from tests.planner.builders import _make_scan


def _llm(answer):
    llm = make_planner_llm()
    llm.prompts = []

    def complete(system, prompt):
        llm.prompts.append(prompt)
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer)

    llm.complete = complete
    return llm


def _plan():
    pages = [
        make_bucket(f"Topic {n}", f"topic-{n}", [f"src/t{n}.py"], section="Src")
        for n in range(1, 9)
    ]
    pages[0].title, pages[0].slug = "CouponValidation", "couponvalidation"
    pages[0].generation_hints = {"named_after_files": True}
    pages[7].generation_hints = {"is_endpoint_family": True}
    intro = make_bucket(
        "Home", "home", [], generation_hints={"is_introduction_page": True}
    )
    return make_plan([intro, *pages])


def test_titles_sections_and_repeated_topics() -> None:
    answer = {
        "titles": {"1": "Coupon Rules"},
        "sections": {"Orders and Payments": [1, 2, 3, 8]},
        "merge": [{"page": 3, "into": 2}, {"page": 2, "into": 4}],
    }
    plan = review_outline(_plan(), _make_scan(), _llm(answer))
    by_slug = {b.slug: b for b in plan.buckets}
    assert by_slug["coupon-rules"].title == "Coupon Rules"
    assert "named_after_files" not in by_slug["coupon-rules"].generation_hints
    assert by_slug["coupon-rules"].section == "Orders and Payments"
    assert "topic-2" not in by_slug and "topic-3" not in by_slug
    assert by_slug["topic-4"].owned_files == ["src/t4.py", "src/t2.py", "src/t3.py"]
    assert by_slug["topic-8"].section == "Orders and Payments"


@pytest.mark.parametrize(
    "answer",
    [
        {"merge": [{"page": 8, "into": 2}]},  # API reference stays
        {"merge": [{"page": 2, "into": 8}]},  # and gets no guide
        {"merge": [{"page": 2, "into": 2}, {"page": 99, "into": 1}, "x"]},
        {"merge": "all", "titles": [], "sections": ["x"]},
        {"titles": {"2": "Topic 3"}},  # already taken
        {"titles": {"2": "Vague Name"}},  # the current title is fine
        {"sections": {"src/orders": [2], "controllers": [3], "Start Here": [4]}},
        RuntimeError("down"),
    ],
)
def test_unsafe_or_unusable_answers_change_nothing(answer, monkeypatch) -> None:
    monkeypatch.setattr("time.sleep", lambda _: None)
    plan = review_outline(_plan(), _make_scan(), _llm(answer))
    before = _plan()
    assert [(b.slug, b.title, b.section) for b in plan.buckets] == [
        (b.slug, b.title, b.section) for b in before.buckets
    ]


def test_at_most_a_third_of_the_pages_is_merged() -> None:
    merges = [{"page": n, "into": 7} for n in range(1, 7)]
    plan = review_outline(_plan(), _make_scan(), _llm({"merge": merges}))
    assert len(plan.buckets) == 9 - 8 // 3


def test_pages_of_different_services_stay_apart() -> None:
    plan = _plan()
    plan.buckets[2].slug, plan.buckets[3].slug = "shop/a", "blog/b"
    answer = {"merge": [{"page": 2, "into": 3}]}
    units = {"shop": set(), "blog": set()}
    review_outline(plan, _make_scan(), _llm(answer), units)
    assert len(plan.buckets) == 9


@pytest.mark.parametrize("title", ["Index", "Whats Changed"])
def test_a_title_never_takes_the_address_of_a_system_page(title) -> None:
    plan = review_outline(_plan(), _make_scan(), _llm({"titles": {"1": title}}))
    assert {b.title: b.slug for b in plan.buckets}[title] == "couponvalidation"


def test_long_titles_are_shortened() -> None:
    plan = _plan()
    plan.buckets[2].title = "Refund Request Orchestration and Follow-Up Workflows"
    plan.buckets[3].title = "Refund Handling for All Returned Orders"
    longer = "Refund Handling and Money Flow for All Returned Orders"
    answer = {"titles": {"2": "Refund Requests", "3": longer}}
    review_outline(plan, _make_scan(), _llm(answer))
    assert plan.buckets[2].title == "Refund Requests"
    assert plan.buckets[2].slug == "topic-2"
    assert plan.buckets[3].title == "Refund Handling for All Returned Orders"


def test_debugging_pages_get_clear_names_but_stay_separate() -> None:
    plan = _plan()
    page = make_bucket("Logging, Errors, and API Error Types", "logging", ["src/l.py"])
    page.bucket_type = "debugging"
    plan.buckets.append(page)
    answer = {"titles": {"9": "Error Logging"}, "merge": [{"page": 9, "into": 2}]}
    review_outline(plan, _make_scan(), _llm(answer))
    assert page in plan.buckets and page.title == "Error Logging"


def test_assistant_settings_get_no_page() -> None:
    files = [".claude/skills/style/SKILL.md", ".github/workflows/ci.yml", "app/a.py"]
    scan = _make_scan(file_summaries=dict.fromkeys(files, "s"))
    plan = make_plan([make_bucket("App", "app", ["app/a.py"])])
    plan = _validate_coverage(plan, scan)
    owned = {f for b in plan.buckets for f in b.owned_files}
    assert owned == {".github/workflows/ci.yml", "app/a.py"}
    assert plan.skipped_files == [".claude/skills/style/SKILL.md"]


def test_small_outlines_need_no_review() -> None:
    llm = _llm({})
    review_outline(make_plan(_plan().buckets[2:5]), _make_scan(), llm)
    assert llm.prompts == []


def test_sections_are_never_file_paths() -> None:
    slugs = path_slugs(["docs/ARCHITECTURE.md", "middleware/__init__.py", "order/a.py"])
    assert reader_section("docs-architecture-md > System", slugs) == "System"
    assert reader_section("middleware-init-py", slugs) == ""
    assert reader_section("middleware-init-py-2 > Guards", slugs) == "Guards"
    assert reader_section("Order > Refunds", slugs) == "Order > Refunds"
    assert reader_section("order", slugs) == "Order"
    assert reader_section("docs", slugs) == ""


def test_group_does_not_repeat_its_section() -> None:
    parent = make_bucket("Payments Overview", "payments", ["a.py"], section="Payments")
    child = make_bucket("Refunds", "refunds", ["b.py"], section="Payments")
    child.parent_slug = "payments"
    plan = _shape_plan_nav(make_plan([parent, child]), {})
    assert plan.nav_structure == {"Payments": ["payments", "refunds"]}


def test_certificates_and_templates_get_no_page() -> None:
    lines = {
        "certs/global-bundle.pem": 3000,
        "templates/invoice/index-shop.html": 900,
        "app/orders.py": 900,
    }
    scan = _make_scan(file_summaries=dict.fromkeys(lines, "s"), file_line_counts=lines)
    plan = make_plan([])
    cover_product_code(plan, scan)
    assert [b.owned_files for b in plan.buckets] == [["app/orders.py"]]
    assert plan.buckets[0].generation_hints["named_after_files"]


def test_styles_get_pages_when_they_are_the_product() -> None:
    lines = {"scss/grid.scss": 900, "scss/buttons.scss": 700, "build.js": 200}
    scan = _make_scan(file_summaries=dict.fromkeys(lines, "s"), file_line_counts=lines)
    plan = make_plan([])
    cover_product_code(plan, scan)
    assert {f for b in plan.buckets for f in b.owned_files} == set(lines)
