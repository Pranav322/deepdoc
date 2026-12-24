from __future__ import annotations

from copy import deepcopy

import pytest

from deepdoc.planner.bucket_injection import _assign_publication_tiers
from deepdoc.planner.engine import _apply_global_plan_stage, _rename_folder_pages
from deepdoc.planner.local_steps import _page_limit
from deepdoc.planner.merge import normalize_plan_disposition
from deepdoc.planner.page_budget import MAX_PAGES, fit_page_budget, page_budget
from deepdoc.planner.plan_edits import (
    fold_bucket,
    keep_single_introduction,
    unique_proposal_slugs,
)
from deepdoc.source_metadata import classify_source_kind
from deepdoc.v2_models import build_bucket_semantic_id
from tests.conftest import make_bucket, make_plan
from tests.planner.builders import _make_scan


def _scan(lines: dict[str, int]):
    return _make_scan(file_summaries=dict.fromkeys(lines, "s"), file_line_counts=lines)


def _intro():
    hints = {"is_introduction_page": True}
    return make_bucket("Overview", "overview", [], generation_hints=hints)


def _slugs(plan) -> list[str]:
    return [bucket.slug for bucket in plan.buckets]


@pytest.mark.parametrize(
    ("lines", "expected"), [(1_100, 8), (19_000, 17), (500_000, MAX_PAGES)]
)
def test_budget_follows_product_code(lines, expected) -> None:
    scan = _scan({"app/main.py": lines, "tests/test_app.py": 90_000, "README.md": 9000})
    assert page_budget(scan, {}) == expected
    assert page_budget(scan, {"max_pages": 3}) == 3


def test_plan_over_budget_loses_pages_but_no_files() -> None:
    lines = {f"app/{area}/{i}.py": 100 + i for area in "abc" for i in range(8)}
    pages = [
        make_bucket(f"{f}", f.replace("/", "-")[:-3], [f], section=f.split("/")[1])
        for f in lines
    ]
    plan = fit_page_budget(
        make_plan([_intro(), *pages]), _scan(lines), {"max_pages": 6}
    )
    assert len(plan.buckets) == 6
    assert {f for b in plan.buckets for f in b.owned_files} == set(lines)
    # Pages are joined with their neighbors, not with whatever is smallest.
    for bucket in plan.buckets[1:]:
        assert len({f.split("/")[1] for f in bucket.owned_files}) == 1


def test_api_reference_pages_do_not_use_up_the_budget() -> None:
    lines = {f"app/{i}.py": 200 for i in range(12)}
    hints = {"is_endpoint_family": True}
    pages = [
        make_bucket(f"API {i}", f"api-{i}", [f], generation_hints=dict(hints))
        for i, f in enumerate(lines)
    ]
    plan = fit_page_budget(
        make_plan([_intro(), *pages]), _scan(lines), {"max_pages": 2}
    )
    assert len(plan.buckets) == 13


def test_supporting_pages_become_one_per_area() -> None:
    files = [f"tests/test_{i}.py" for i in range(6)]
    core = make_bucket("Orders", "orders", ["app/orders.py"], section="Core")
    tests = [
        make_bucket(f"Tests {i}", f"tests-{i}", [f], section="Testing")
        for i, f in enumerate(files)
    ]
    for bucket in tests:
        bucket.publication_tier = "supporting"
    scan = _scan({"app/orders.py": 900, **dict.fromkeys(files, 400)})

    plan = fit_page_budget(make_plan([_intro(), core, *tests]), scan, {})

    assert _slugs(plan) == ["overview", "orders", "tests-0"]
    assert plan.buckets[2].title == "Testing"
    assert plan.buckets[2].owned_files == files
    assert plan.buckets[2].generation_hints["prompt_style"] == "supporting"


def test_supporting_pages_can_be_left_out() -> None:
    core = make_bucket("Orders", "orders", ["app/orders.py"])
    tests = make_bucket("Tests", "tests", ["tests/test_a.py"], section="Testing")
    tests.publication_tier = "supporting"
    scan = _scan({"app/orders.py": 900, "tests/test_a.py": 400})
    plan = make_plan([_intro(), core, tests])
    plan.nav_structure = {"Testing": ["tests"], "Core": ["orders"]}

    plan = fit_page_budget(plan, scan, {"include_supporting_pages": False})

    assert _slugs(plan) == ["overview", "orders"]
    assert plan.skipped_files == ["tests/test_a.py"]
    assert plan.nav_structure == {"Core": ["orders"]}


def test_page_without_enough_code_joins_another_one() -> None:
    lines = {"app/orders.py": 900, "app/py.typed": 0, "LICENSE": 21}
    plan = make_plan(
        [
            _intro(),
            make_bucket("Orders", "orders", ["app/orders.py"]),
            make_bucket("License", "license", ["LICENSE"]),
            make_bucket("Typing Marker", "typing", ["app/py.typed"]),
        ]
    )
    assert _slugs(fit_page_budget(plan, _scan(lines), {})) == ["overview", "orders"]


def test_setup_and_glossary_do_not_displace_product_pages() -> None:
    lines = {f"app/{i}.py": 100 for i in range(7)}
    pages = [
        make_bucket(f"Part {i}", f"part-{i}", [f], section="Core")
        for i, f in enumerate(lines)
    ]
    extras = [
        make_bucket("Setup", "getting-started", ["app/0.py"], "setup"),
        make_bucket("Domain Glossary", "domain-glossary", ["app/1.py"]),
    ]
    scan = _scan(lines)
    assert page_budget(scan, {}) == 8
    plan = fit_page_budget(make_plan([_intro(), *pages, *extras]), scan, {})
    assert len(plan.buckets) == 10


def test_notes_page_that_repeats_the_readme_is_dropped() -> None:
    notes = make_bucket("Development Notes", "notes", [], "research-context")
    notes.artifact_refs = ["README.md"]
    design = make_bucket("Design History", "design", [], "research-context")
    design.artifact_refs = ["docs/design.md"]
    design.publication_tier = "supporting"
    orders = make_bucket("Orders", "orders", ["app/orders.py"])
    scan = _scan({"app/orders.py": 900})
    plan = fit_page_budget(make_plan([_intro(), orders, notes, design]), scan, {})
    assert _slugs(plan) == ["overview", "orders", "design"]


def test_glossary_pages_are_joined() -> None:
    lines = {f"app/{i}.py": 300 for i in range(3)}
    pages = [
        make_bucket("Terms", "status-glossary", ["app/0.py"]),
        make_bucket("Domain Glossary", "domain-glossary", ["app/1.py"]),
        make_bucket("Orders", "orders", list(lines)),
    ]
    plan = fit_page_budget(make_plan([_intro(), *pages]), _scan(lines), {})
    assert _slugs(plan) == ["overview", "domain-glossary", "orders"]


def test_small_services_share_a_page() -> None:
    lines = {"svc/big/a.py": 5000, "svc/mail/a.py": 80, "svc/ping/a.py": 70}
    units = {name: {f"svc/{name}/a.py"} for name in ("big", "mail", "ping")}
    pages = [
        make_bucket(name.title(), f"{name}/{name}", sorted(files))
        for name, files in units.items()
    ]
    plan = fit_page_budget(make_plan([_intro(), *pages]), _scan(lines), {}, units=units)
    assert _slugs(plan) == ["overview", "big/big", "supporting-services"]
    assert plan.buckets[2].owned_files == ["svc/mail/a.py", "svc/ping/a.py"]


def test_folding_a_page_keeps_references_valid() -> None:
    parent = make_bucket("Orders", "orders", ["a.py"])
    child = make_bucket("Refunds", "refunds", ["b.py"])
    other = make_bucket("Mail", "mail", ["c.py"])
    child.parent_slug = "orders"
    other.depends_on = ["orders", "refunds"]
    plan = make_plan([parent, child, other])
    entry = {"parent_slug": "orders", "display_title": "Orders", "children": ["mail"]}
    plan.nav_structure = {"Core": [entry, "refunds"]}

    fold_bucket(plan, parent, child)

    assert child.parent_slug is None
    assert child.owned_files == ["b.py", "a.py"]
    assert other.depends_on == ["refunds"]
    assert plan.nav_structure == {"Core": ["mail", "refunds"]}


def test_extra_introductions_are_folded_into_the_first() -> None:
    second = _intro()
    second.slug, second.owned_files = "welcome", ["README.md"]
    plan = keep_single_introduction(make_plan([_intro(), second]))
    assert _slugs(plan) == ["overview"]
    assert plan.buckets[0].owned_files == ["README.md"]


def test_repeated_slugs_get_a_suffix_before_files_are_assigned() -> None:
    pages = [{"slug": "auth", "title": t, "section": "S"} for t in ("A", "B", "C")]
    proposal = unique_proposal_slugs({"buckets": [*pages, {"slug": "auth-2"}]})
    assert [b["slug"] for b in proposal["buckets"]] == [
        "auth",
        "auth-3",
        "auth-4",
        "auth-2",
    ]


def test_sections_are_not_named_after_folders() -> None:
    pages = [
        make_bucket("Orders", "orders", ["src/a.py"], section="Src"),
        make_bucket("Checks", "checks", ["scripts/a.py"], section="scripts > Checks"),
    ]
    _rename_folder_pages(make_plan(pages), _scan({}))
    assert [b.section for b in pages] == ["Codebase", "Internal Tools > Checks"]


def test_planner_is_always_given_a_limit() -> None:
    assert "at most 8 buckets" in _page_limit(8)


def test_product_code_the_model_left_out_gets_a_page() -> None:
    lines = {
        "app/orders.py": 900,
        "app/cli.py": 700,
        "app/update_v2.py": 1600,
        "app/tiny.py": 20,
        "app/store/cache.py": 300,
        "app/store/files.py": 500,
        "tests/test_all.py": 4000,
    }
    intro = _intro()
    intro.owned_files = ["app/update_v2.py"]
    plan = make_plan(
        [
            intro,
            make_bucket("Orders", "orders", ["app/orders.py"], section="Shop"),
            make_bucket("Files", "files", ["app/store/files.py"], section="Shop"),
        ]
    )
    plan.skipped_files = ["app/update_v2.py", "app/tiny.py"]

    plan = fit_page_budget(plan, _scan(lines), {})

    pages = {b.title: b for b in plan.buckets}
    assert pages["Command Line"].owned_files == ["app/cli.py"]
    assert pages["Command Line"].generation_hints["prompt_style"] == "command_line"
    assert pages["Update"].owned_files == ["app/update_v2.py"]
    assert pages["Update"].section == "Shop"
    # Small gaps are filled by the page about the same folder.
    assert pages["Files"].owned_files == ["app/store/files.py", "app/store/cache.py"]
    assert plan.skipped_files == ["app/tiny.py"]


@pytest.mark.parametrize(
    ("title", "tier"),
    [
        ("Bucket Specialization", "core"),
        ("Social Metadata", "core"),
        ("CI Pipelines", "supporting"),
        ("Test Helpers", "supporting"),
    ],
)
def test_supporting_titles_match_whole_words(title, tier) -> None:
    bucket = make_bucket(title, "page", ["app/orders.py"])
    _assign_publication_tiers(make_plan([bucket]), _scan({"app/orders.py": 900}), {})
    assert bucket.publication_tier == tier


def test_added_pages_are_named_and_placed_by_folder() -> None:
    parsers = {f"app/parser/{name}.py": 400 for name in ("go", "js", "php")}
    lines = {"app/parser/core.py": 900, "app/orders.py": 900, "app/mail.py": 900}
    plan = make_plan(
        [
            _intro(),
            make_bucket("Orders", "orders", ["app/orders.py"], section="Shop > Orders"),
            make_bucket("Mail", "mail", ["app/mail.py"], section="Shop > Mail"),
            make_bucket("Parsing", "parsing", ["app/parser/core.py"], section="Input"),
        ]
    )
    plan = fit_page_budget(plan, _scan(lines | parsers), {})
    page = next(b for b in plan.buckets if b.title == "Parser")
    assert page.section == "Input"
    assert sorted(page.owned_files) == sorted(parsers)


@pytest.mark.parametrize(
    ("path", "title"),
    [
        ("vscode-extension/src/runner.ts", "Vscode Extension Runner"),
        ("vscode-extension/src/extension.ts", "Vscode Extension"),
        ("app/update_v2.py", "Update"),
    ],
)
def test_added_page_names_say_which_package(path, title) -> None:
    lines = {"app/orders.py": 900, path: 900}
    orders = make_bucket("Orders", "orders", ["app/orders.py"])
    plan = fit_page_budget(make_plan([_intro(), orders]), _scan(lines), {})
    assert plan.buckets[-1].title == title


def test_source_folder_named_site_is_product_code() -> None:
    assert classify_source_kind("app/site/builder.py") == "product"
    assert classify_source_kind("site/out/index.html") == "generated"


def test_product_page_is_not_folded_into_a_glossary(capsys) -> None:
    pages = [
        make_bucket("Orders", "orders", ["app/orders.py"]),
        make_bucket("Domain Glossary", "domain-glossary", ["app/orders.py"]),
        make_bucket("Setup", "getting-started", ["Makefile"], "setup"),
    ]
    scan = _scan({"app/orders.py": 200, "Makefile": 20})
    plan = fit_page_budget(make_plan([_intro(), *pages]), scan, {"max_pages": 2})
    assert "orders" in _slugs(plan)
    assert "max_pages=2 is too low" in " ".join(capsys.readouterr().out.split())


def test_folder_named_commands_is_not_a_command_line() -> None:
    lines = {"app/orders.py": 900, "commands/create_order.py": 700}
    orders = make_bucket("Orders", "orders", ["app/orders.py"])
    plan = fit_page_budget(make_plan([_intro(), orders]), _scan(lines), {})
    assert plan.buckets[-1].generation_hints["prompt_style"] == "feature"


def test_folding_keeps_dependencies_and_updates_identity() -> None:
    first = make_bucket("A", "a", ["a.py"])
    second = make_bucket("B", "b", ["b.py"])
    first.depends_on = ["c", "b"]
    plan = make_plan([first, second, make_bucket("C", "c", ["c.py"])])
    second.semantic_id = build_bucket_semantic_id(second)
    before = second.semantic_id
    fold_bucket(plan, first, second)
    assert second.depends_on == ["c"]
    assert second.semantic_id == build_bucket_semantic_id(second) != before


def test_unassigned_tests_stay_out_when_supporting_pages_are_off() -> None:
    lines = {"app/orders.py": 900, "tests/test_orders.py": 400}
    for keep in (False, True):
        orders = make_bucket("Orders", "orders", ["app/orders.py"])
        plan = _apply_global_plan_stage(
            make_plan([_intro(), orders]),
            _scan(lines),
            {"include_supporting_pages": keep},
            {},
            None,
        )
        owned = {f for b in plan.buckets for f in b.owned_files}
        assert ("tests/test_orders.py" in owned) is keep


def test_setup_and_debugging_are_never_folded_into_the_glossary() -> None:
    pages = [
        make_bucket("Orders", "orders", ["app/orders.py"]),
        make_bucket("Domain Glossary", "domain-glossary", ["app/orders.py"]),
        make_bucket("Getting Started", "getting-started", ["Makefile"], "setup"),
        make_bucket("Debugging", "debugging", ["Makefile"], "debug_runbook"),
    ]
    for cfg in ({}, {"max_pages": 2}):
        scan = _scan({"app/orders.py": 900, "Makefile": 5})
        plan = fit_page_budget(make_plan([_intro(), *map(deepcopy, pages)]), scan, cfg)
        assert _slugs(plan) == ["overview", *(p.slug for p in pages)]


def test_small_services_page_is_about_the_product() -> None:
    lines = {
        "svc/big/a.py": 5000,
        "svc/mail/a.py": 80,
        "svc/mail/test_a.py": 90,
        "svc/ping/a.py": 70,
    }
    units = {name: {f for f in lines if f"/{name}/" in f} for name in ("big", "mail")}
    units["ping"] = {"svc/ping/a.py"}
    tests = make_bucket(
        "Mail Tests", "mail/tests", ["svc/mail/test_a.py"], section="Testing"
    )
    tests.publication_tier = "supporting"
    pages = [make_bucket(n.title(), f"{n}/{n}", [f"svc/{n}/a.py"]) for n in units]
    plan = fit_page_budget(
        make_plan([_intro(), tests, *pages]), _scan(lines), {}, units=units
    )
    shared = next(b for b in plan.buckets if b.slug == "supporting-services")
    assert shared.owned_files == ["svc/mail/a.py", "svc/ping/a.py"]
    assert shared.publication_tier == "core"
    assert shared.generation_hints["prompt_style"] == "feature"


def test_page_for_a_file_keeps_it_when_examples_own_it_too() -> None:
    examples = make_bucket("Examples", "examples", ["app/big.py"], section="Examples")
    examples.publication_tier = "supporting"
    intro = _intro()
    intro.owned_files = ["app/big.py"]
    plan = fit_page_budget(make_plan([intro, examples]), _scan({"app/big.py": 900}), {})
    plan = normalize_plan_disposition(plan)
    page = next(b for b in plan.buckets if b.title == "Big")
    assert page.owned_files == ["app/big.py"]


def test_left_out_pages_leave_no_trace_on_the_home_page() -> None:
    tests = make_bucket("Tests", "tests", ["tests/test_a.py"], section="Testing")
    tests.publication_tier = "supporting"
    tests.description = "Every pytest case"
    orders = make_bucket("Orders", "orders", ["app/orders.py"])
    orders.depends_on = ["tests"]
    scan = _scan({"app/orders.py": 900, "tests/test_a.py": 400})
    plan = fit_page_budget(
        make_plan([_intro(), orders, tests]), scan, {"include_supporting_pages": False}
    )
    assert "pytest" not in plan.buckets[0].description
    assert orders.depends_on == []


def test_added_pages_have_different_titles() -> None:
    lines = {"app/orders.py": 900, "app/aws/client.py": 700, "app/gcp/client.py": 700}
    orders = make_bucket("Orders", "orders", ["app/orders.py"])
    plan = fit_page_budget(make_plan([_intro(), orders]), _scan(lines), {})
    titles = [b.title for b in plan.buckets]
    assert len(set(titles)) == len(titles)
    assert "Client" in titles and "Gcp Client" in titles


def test_core_page_with_many_tests_stays_about_the_product() -> None:
    tests = {f"tests/test_{n}.py": 300 for n in range(9)}
    lines = {"src/core.py": 3000, "examples/demo.py": 40, **tests}
    page = make_bucket("Command Runtime", "runtime", list(lines), section="Runtime")
    plan = _assign_publication_tiers(make_plan([_intro(), page]), _scan(lines), {})
    pages = {bucket.section: bucket for bucket in plan.buckets}
    runtime, testing, examples = (
        pages[name] for name in ("Runtime", "Testing", "Examples")
    )
    assert runtime.publication_tier == "core"
    assert runtime.owned_files == ["src/core.py"]
    assert testing.owned_files == list(tests)
    assert examples.publication_tier == "supporting"


def test_page_about_tests_stays_a_testing_page() -> None:
    lines = {f"tests/test_{n}.py": 300 for n in range(9)} | {"src/helper.py": 200}
    page = make_bucket("Quality Gates", "quality", list(lines))
    plan = _assign_publication_tiers(make_plan([page]), _scan(lines), {})
    assert [b.publication_tier for b in plan.buckets] == ["supporting"]


def test_glossary_never_becomes_the_testing_page() -> None:
    tests = {f"tests/test_{n}.py": 300 for n in range(6)}
    lines = {"src/core.py": 3000, **tests}
    glossary = make_bucket("Domain Glossary", "domain-glossary", list(tests)[:3])
    page = make_bucket("Command Runtime", "runtime", ["src/core.py", *list(tests)[3:]])
    plan = _assign_publication_tiers(make_plan([glossary, page]), _scan(lines), {})
    fit_page_budget(plan, _scan(lines), {})
    titles = {bucket.slug: bucket.title for bucket in plan.buckets}
    assert titles["domain-glossary"] == "Domain Glossary"
    assert plan.buckets[0].owned_files == list(tests)[:3]
    assert "Testing" in titles.values()
