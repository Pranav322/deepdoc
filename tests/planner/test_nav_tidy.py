"""The sidebar gets few sections, each with several pages and one name."""

from __future__ import annotations

import random

from deepdoc.plan_contract import validate_plan_contract
from deepdoc.planner.nav_shaping import (
    _iter_nav_slugs,
    _shape_plan_nav,
    _slug_to_title,
)
from deepdoc.planner.nav_tidy import section_key, tidy_sections
from tests.conftest import make_bucket, make_plan


def _page(title, section, parent=None, **hints):
    slug = title.lower().replace(" ", "-")
    page = make_bucket(
        title, slug, [f"{slug}.py"], section=section, generation_hints=hints
    )
    page.parent_slug = parent
    return page


def _shop():
    return [
        _page("Order Overview", "Orders and Checkout"),
        _page("Order Cancellation", "Orders and Checkout", "order-overview"),
        _page("Order Receipts", "Orders and Checkout"),
        _page("Shipping Overview", "Shipping and Returns"),
        _page("Carrier Rules", "Shipping and Returns", "shipping-overview"),
        _page("Parcel Tracking", "Shipping & Returns > Shipping Operations"),
        _page("Customer Support", "Support > Contact"),
        _page("Feedback Forms", "Support > Feedback"),
        _page("Service Startup", "Platform and Operations"),
        _page("Background Jobs", "Platform and Operations"),
        _page("API Layer", "API Layer", is_endpoint_family=True),
        _page("Database", "Supporting Infrastructure", is_database_overview=True),
        _page("Order Export", "Exports"),
    ]


def test_sections_are_joined_and_have_several_pages() -> None:
    pages = _shop()
    tidy_sections(pages)
    sections: dict[str, list[str]] = {}
    for page in pages:
        sections.setdefault(page.section, []).append(page.title)
    assert sections == {
        "Orders and Checkout": [
            "Order Overview",
            "Order Cancellation",
            "Order Receipts",
            "Order Export",
        ],
        "Shipping and Returns": [
            "Shipping Overview",
            "Carrier Rules",
            "Parcel Tracking",
        ],
        "Support": ["Customer Support", "Feedback Forms"],
        "Platform and Operations": [
            "Service Startup",
            "Background Jobs",
            "API Layer",
            "Database",
        ],
    }


def test_the_same_result_on_the_next_update() -> None:
    pages = _shop()
    tidy_sections(pages)
    before = [page.section for page in pages]
    tidy_sections(pages)
    assert [page.section for page in pages] == before


def test_pages_that_fit_nowhere_share_a_section() -> None:
    pages = [p for p in _shop() if p.section != "Platform and Operations"]
    tidy_sections(pages)
    assert [p.title for p in pages if p.section == "Platform"] == [
        "API Layer",
        "Database",
    ]


def test_a_product_topic_is_not_hidden_in_the_platform_section() -> None:
    pages = [*_shop(), _page("Gift Cards", "Gift Cards"), _page("Redis", "Caching")]
    tidy_sections(pages)
    assert pages[-2].section == "Gift Cards"
    assert pages[-1].section == "Platform and Operations"

    features = {"Data Export": "Reports", "Job Board": "Careers", "Security": "Account"}
    pages = [*_shop(), *(_page(title, name) for title, name in features.items())]
    tidy_sections(pages)
    assert [page.section for page in pages[-3:]] == list(features.values())


def test_tests_and_tools_share_a_section() -> None:
    pages = _shop()
    for title, section in (("Testing", "Testing"), ("Scripts", "Internal Tools")):
        pages.append(_page(title, section))
        pages[-1].publication_tier = "supporting"
    tidy_sections(pages)
    assert {p.section for p in pages[-2:]} == {"Development"}


def test_small_sites_stay_as_they_are() -> None:
    pages = _shop()[:3] + [_page("API Layer", "API Layer")]
    tidy_sections(pages)
    assert pages[-1].section == "API Layer"


def test_section_names_are_compared_by_words() -> None:
    assert section_key("Shipping & Returns") == section_key(
        "shipping and returns overview"
    )
    assert section_key("Orders") != section_key("Order Exports")
    assert section_key("Data Storage") == section_key("Database")


def test_small_sections_have_no_folders_and_setup_comes_first() -> None:
    glossary = _page("Domain Glossary", "Start Here")
    glossary.slug, glossary.section = "api/domain-glossary", "API Experience"
    setup = _page("Local Setup", "Start Here")
    setup.bucket_type = "setup"
    plan = _shape_plan_nav(make_plan([glossary, *_shop(), setup]), {})
    assert plan.nav_structure["Start Here"] == [
        "local-setup",
        "api/domain-glossary",
    ]
    assert all(isinstance(e, str) for v in plan.nav_structure.values() for e in v)


def test_sections_follow_the_reading_order_of_the_outline() -> None:
    plan = make_plan([_page("Local Setup", "Start Here"), *_shop()])
    plan.classification = {
        "section_order": ["Support", "Shipping & Returns", "Orders and Checkout"]
    }
    assert list(_shape_plan_nav(plan, {}).nav_structure) == [
        "Start Here",
        "Support",
        "Shipping and Returns",
        "Orders and Checkout",
        "Platform and Operations",
    ]


def test_an_api_page_with_references_is_listed_once() -> None:
    pages = [_page(f"Order Step {n}", "Orders") for n in range(9)]
    family = _page("Orders API", "API Reference", is_endpoint_family=True)
    endpoint = _page("Get Order", "API Reference", "orders-api", is_endpoint_ref=True)
    for section in ("API Reference", "Orders"):
        family.section = section
        intro = _page("Home", "", is_introduction_page=True)
        plan = _shape_plan_nav(make_plan([intro, *pages, family, endpoint]), {})
        validate_plan_contract(plan)
        assert plan.nav_structure["API Reference > Orders API"] == [
            "orders-api",
            "get-order",
        ]


def _random_plan(rng: random.Random):
    topics = ["Orders", "Orders > Refunds", "Shipping & Returns", "Platform", "Cache"]
    topics += ["Shipping and Returns", "API Layer", "Database", "Data Storage", ""]
    topics += ["Reports", "Runtime & Frameworks > Jobs", "Other", "Security"]
    pages = [_page("Home", "", is_introduction_page=True)]
    for number in range(rng.randint(1, 30)):
        page = _page(f"{rng.choice(topics) or 'Page'} {number}", rng.choice(topics))
        page.slug = f"page-{number}"
        if number and rng.random() < 0.4:
            page.parent_slug = f"page-{rng.randrange(number)}"
        kind = rng.random()
        if kind < 0.15:
            page.publication_tier = "supporting"
        elif kind < 0.3:
            page.generation_hints["is_endpoint_family"] = True
        elif kind < 0.4:
            page.generation_hints["is_endpoint_ref"] = True
        pages.append(page)
    return make_plan(pages)


def test_any_outline_lists_each_page_once_and_stays_the_same() -> None:
    for seed in range(400):
        plan = _shape_plan_nav(_random_plan(random.Random(seed)), {})
        validate_plan_contract(plan)
        listed = [slug for _, slug in _iter_nav_slugs(plan.nav_structure)]
        assert sorted(listed) == sorted(
            b.slug for b in plan.buckets if b.slug != "home"
        )
        before = {bucket.slug: bucket.section for bucket in plan.buckets}
        again = _shape_plan_nav(plan, {})
        assert {b.slug: b.section for b in again.buckets} == before, seed


def test_whats_changed_has_its_apostrophe() -> None:
    assert _slug_to_title("whats-changed") == "What's Changed"
