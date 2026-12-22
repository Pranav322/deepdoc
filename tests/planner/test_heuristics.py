from __future__ import annotations


from .builders import _make_scan, _parsed_file
from deepdoc.parser.base import Symbol
from deepdoc.planner import DocBucket, DocPlan
from deepdoc.planner.common import _normalize_tokens
from deepdoc.planner.heuristics import _build_heuristic_assignment, _validate_coverage


def test_build_heuristic_assignment_preserves_proposed_buckets_after_parse_failure() -> (
    None
):
    scan = _make_scan(
        file_summaries={
            "controllers/UserController.py": "login register profile otp handlers",
            "controllers/OrderController.py": "order checkout cancellation handlers",
            "tests/test_orders.py": "order tests",
        },
        parsed_files={
            "controllers/UserController.py": _parsed_file(
                "controllers/UserController.py",
                imports=[],
                symbols=[
                    Symbol(name="login", kind="function", signature="def login()"),
                    Symbol(
                        name="register", kind="function", signature="def register()"
                    ),
                ],
            ),
            "controllers/OrderController.py": _parsed_file(
                "controllers/OrderController.py",
                imports=[],
                symbols=[
                    Symbol(
                        name="checkout", kind="function", signature="def checkout()"
                    ),
                    Symbol(
                        name="cancel_order",
                        kind="function",
                        signature="def cancel_order()",
                    ),
                ],
            ),
        },
    )
    proposal = {
        "buckets": [
            {
                "slug": "user-auth-profile",
                "title": "User Authentication & Profile",
                "description": "Login, registration, OTP, and profile workflows",
                "candidate_files": [],
            },
            {
                "slug": "orders-management",
                "title": "Order Management & Checkout",
                "description": "Order checkout and cancellation workflows",
                "candidate_files": [],
            },
        ]
    }

    assignment = _build_heuristic_assignment(proposal, scan)
    by_slug = {bucket["slug"]: bucket for bucket in assignment["buckets"]}

    assert (
        "controllers/UserController.py" in by_slug["user-auth-profile"]["owned_files"]
    )
    assert (
        "controllers/OrderController.py" in by_slug["orders-management"]["owned_files"]
    )
    assert assignment["skipped_files"] == ["tests/test_orders.py"]


def test_build_heuristic_assignment_skips_zero_overlap_files() -> None:
    scan = _make_scan(
        file_summaries={
            "shipping/tracker.py": "shipment tracking eta updates",
        }
    )
    proposal = {
        "buckets": [
            {
                "slug": "user-auth-profile",
                "title": "User Authentication & Profile",
                "description": "Login, registration, OTP, and profile workflows",
                "candidate_files": [],
            },
            {
                "slug": "orders-management",
                "title": "Order Management & Checkout",
                "description": "Order checkout and cancellation workflows",
                "candidate_files": [],
            },
        ]
    }

    assignment = _build_heuristic_assignment(proposal, scan)

    assert assignment["skipped_files"] == ["shipping/tracker.py"]
    assert all(
        "shipping/tracker.py" not in bucket["owned_files"]
        for bucket in assignment["buckets"]
    )


def test_validate_coverage_prefers_semantic_attachment_over_module_bucket() -> None:
    bucket = DocBucket(
        bucket_type="system",
        title="Database Layer",
        slug="database-layer",
        section="Architecture",
        description="Database internals",
        owned_files=["service.py"],
    )
    plan = DocPlan(
        buckets=[bucket],
        nav_structure={"Architecture": ["database-layer"]},
        skipped_files=[],
    )
    scan = _make_scan(
        file_summaries={"service.py": "service", "db_helpers.py": "helpers"},
        parsed_files={
            "service.py": _parsed_file(
                "service.py",
                imports=["sqlalchemy", "common.db", "infra.cache"],
                symbols=[
                    Symbol(name="Service", kind="class", signature="class Service:")
                ],
            ),
            "db_helpers.py": _parsed_file(
                "db_helpers.py",
                imports=["common.db", "infra.cache", "typing"],
                symbols=[
                    Symbol(
                        name="build_engine",
                        kind="function",
                        signature="def build_engine():",
                    )
                ],
            ),
        },
    )

    result = _validate_coverage(plan, scan)

    assert "db_helpers.py" in result.buckets[0].owned_files
    assert not any(
        b.bucket_type == "module" and b.slug == "root-module" for b in result.buckets
    )


def test_normalize_tokens_preserves_expected_token_shapes() -> None:
    tokens = _normalize_tokens(
        "src/train_loop-v2.py",
        "TransformerBlock HTTPClient API + helpers",
        "__init__ x io",
    )

    assert "train_loop-v2" in tokens
    assert "transformerblock" in tokens
    assert "httpclient" in tokens
    assert "helpers" in tokens
    assert "io" not in tokens
