from __future__ import annotations


from .builders import _make_scan
from deepdoc.planner import DocBucket, DocPlan
from deepdoc.planner.endpoint_refs import _auto_generate_endpoint_refs


def test_auto_generate_endpoint_refs_respects_profile_and_suppresses_noise() -> None:
    non_api_plan = DocPlan(
        buckets=[],
        nav_structure={},
        skipped_files=[],
        classification={"repo_profile": {"primary_type": "research_training"}},
    )
    scan = _make_scan(
        api_endpoints=[
            {
                "method": "GET",
                "path": "/health",
                "handler": "health",
                "file": "serve.py",
            },
            {
                "method": "GET",
                "path": "/logo.svg",
                "handler": "logo",
                "file": "serve.py",
            },
            {
                "method": "POST",
                "path": "/predict",
                "handler": "predict",
                "file": "serve.py",
            },
        ]
    )

    gated = _auto_generate_endpoint_refs(non_api_plan, scan)
    assert not [b for b in gated.buckets if b.generation_hints.get("is_endpoint_ref")]

    api_family = DocBucket(
        bucket_type="endpoint-family",
        title="Orders API",
        slug="orders-api",
        section="API Reference",
        description="Orders endpoints",
        generation_hints={"is_endpoint_family": True, "prompt_style": "endpoint"},
    )
    backend_plan = DocPlan(
        buckets=[api_family],
        nav_structure={"API Reference": ["orders-api"]},
        skipped_files=[],
        classification={"repo_profile": {"primary_type": "backend_api"}},
    )
    backend_scan = _make_scan(
        api_endpoints=[
            {
                "method": "GET",
                "path": "/health",
                "handler": "health",
                "file": "routes.py",
            },
            {
                "method": "GET",
                "path": "/orders/{id}",
                "handler": "get_order",
                "file": "routes.py",
                "route_file": "routes.py",
                "handler_file": "orders.py",
            },
        ]
    )

    expanded = _auto_generate_endpoint_refs(backend_plan, backend_scan)
    slugs = {b.slug for b in expanded.buckets}
    assert "orders-api" in slugs
    assert "routes.py" in api_family.owned_files
    assert "orders.py" in api_family.owned_files
    assert not [
        b for b in expanded.buckets if b.generation_hints.get("is_endpoint_ref")
    ]
    assert "get-health" not in slugs

    skipped_plan = DocPlan(
        buckets=[api_family],
        nav_structure={"API Reference": ["orders-api"]},
        skipped_files=[],
        classification={"repo_profile": {"primary_type": "backend_api"}},
    )
    skipped = _auto_generate_endpoint_refs(
        skipped_plan,
        backend_scan,
        include_endpoint_pages=False,
    )
    assert not [b for b in skipped.buckets if b.generation_hints.get("is_endpoint_ref")]


def test_auto_generate_endpoint_refs_matches_semantic_api_families() -> None:
    auth_family = DocBucket(
        bucket_type="endpoint-family",
        title="User Authentication & Profile",
        slug="user-auth-profile",
        section="API Reference",
        description="Login, registration, OTP, password, and profile endpoints",
        generation_hints={"prompt_style": "endpoint"},
    )
    plan = DocPlan(
        buckets=[auth_family],
        nav_structure={"API Reference": ["user-auth-profile"]},
        skipped_files=[],
        classification={"repo_profile": {"primary_type": "backend_service"}},
    )
    scan = _make_scan(
        api_endpoints=[
            {
                "method": "POST",
                "path": "/api/v2/login",
                "handler": "login",
                "file": "routes.py",
                "handler_file": "auth/views.py",
            },
            {
                "method": "POST",
                "path": "/api/v2/register",
                "handler": "register",
                "file": "routes.py",
                "handler_file": "auth/views.py",
            },
            {
                "method": "POST",
                "path": "/api/v2/sendotp",
                "handler": "send_otp",
                "file": "routes.py",
                "handler_file": "otp/views.py",
            },
        ]
    )

    expanded = _auto_generate_endpoint_refs(plan, scan)

    assert [bucket.slug for bucket in expanded.buckets] == ["user-auth-profile"]
    assert {"routes.py", "auth/views.py", "otp/views.py"} <= set(
        auth_family.owned_files
    )
    assert auth_family.generation_hints["is_endpoint_family"] is True
    assert auth_family.generation_hints["include_endpoint_detail"] is True
    assert not [
        b for b in expanded.buckets if b.generation_hints.get("is_endpoint_ref")
    ]


def test_auto_generate_endpoint_refs_splits_unmatched_fallback_groups() -> None:
    plan = DocPlan(
        buckets=[],
        nav_structure={},
        skipped_files=[],
        classification={"repo_profile": {"primary_type": "backend_service"}},
    )
    scan = _make_scan(
        api_endpoints=[
            {
                "method": "GET",
                "path": "/alpha/red",
                "handler": "alpha_red",
                "file": "alpha.py",
            },
            {
                "method": "GET",
                "path": "/alpha/blue",
                "handler": "alpha_blue",
                "file": "alpha.py",
            },
            {
                "method": "GET",
                "path": "/alpha/green",
                "handler": "alpha_green",
                "file": "alpha.py",
            },
            {
                "method": "GET",
                "path": "/beta/red",
                "handler": "beta_red",
                "file": "beta.py",
            },
            {
                "method": "GET",
                "path": "/beta/blue",
                "handler": "beta_blue",
                "file": "beta.py",
            },
            {
                "method": "GET",
                "path": "/beta/green",
                "handler": "beta_green",
                "file": "beta.py",
            },
            {
                "method": "GET",
                "path": "/gamma/red",
                "handler": "gamma_red",
                "file": "gamma.py",
            },
            {
                "method": "GET",
                "path": "/delta/red",
                "handler": "delta_red",
                "file": "delta.py",
            },
        ]
    )

    expanded = _auto_generate_endpoint_refs(plan, scan)
    slugs = {bucket.slug for bucket in expanded.buckets}

    assert {
        "alpha-api-endpoints",
        "beta-api-endpoints",
        "additional-api-endpoints",
    } <= slugs
    assert not [
        b for b in expanded.buckets if b.generation_hints.get("is_endpoint_ref")
    ]
    assert len(expanded.buckets) == 3
