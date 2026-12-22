from __future__ import annotations
from typing import Any
from deepdoc.planner import DocBucket, DocPlan, RepoScan
from deepdoc.planner.nav_shaping import _shape_plan_nav
from deepdoc.planner.topology import TopologyCluster, TopologyMap


def test_shape_plan_nav_backend_uses_reader_flow_and_dedupes_setup() -> None:
    plan = DocPlan(
        buckets=[
            DocBucket(
                bucket_type="start_here_index",
                title="Start Here",
                slug="start-here",
                section="Start Here",
                description="Orientation",
                generation_hints={"preserve_section": True},
                priority=-20,
            ),
            DocBucket(
                bucket_type="start_here_setup",
                title="Local Development Setup",
                slug="local-development-setup",
                section="Start Here",
                description="Setup",
                owned_files=["README.md"],
                generation_hints={"preserve_section": True},
                priority=-19,
            ),
            DocBucket(
                bucket_type="setup",
                title="Setup & Getting Started",
                slug="setup",
                section="Subsystems",
                description="Legacy setup bucket",
                owned_files=["settings.py"],
                priority=1,
            ),
            DocBucket(
                bucket_type="domain_glossary",
                title="Domain Glossary",
                slug="domain-glossary",
                section="Start Here",
                description="Terms",
                generation_hints={"preserve_section": True},
                priority=-18,
            ),
            DocBucket(
                bucket_type="feature",
                title="Orders Workflow",
                slug="orders-workflow",
                section="Architecture",
                description="Orders flow",
                owned_files=["orders.py"],
                priority=10,
            ),
            DocBucket(
                bucket_type="endpoint-family",
                title="Orders API",
                slug="orders-api",
                section="API Reference",
                description="Orders endpoints",
                generation_hints={
                    "is_endpoint_family": True,
                    "prompt_style": "endpoint",
                },
                priority=20,
            ),
            DocBucket(
                bucket_type="endpoint-ref",
                title="GET /orders/{id}",
                slug="get-orders-id",
                section="API Reference",
                description="Endpoint ref",
                generation_hints={
                    "is_endpoint_ref": True,
                    "prompt_style": "endpoint_ref",
                },
                depends_on=["orders-api"],
                priority=25,
            ),
        ],
        nav_structure={},
        skipped_files=[],
        classification={"repo_profile": {"primary_type": "backend_service"}},
    )

    shaped = _shape_plan_nav(
        plan, {"repo_profile": {"primary_type": "backend_service"}}
    )

    slugs = {bucket.slug for bucket in shaped.buckets}
    assert "setup" not in slugs

    sections = list(shaped.nav_structure.keys())
    # Phase 5: sections ordered by topology cluster depth (Architecture has shallower
    # depth than API Reference, so it sorts before the endpoint family).
    assert sections[:3] == [
        "Start Here",
        "Architecture",
        "API Reference > Orders API",
    ]
    assert shaped.nav_structure["Start Here"] == [
        "start-here",
        "local-development-setup",
        "domain-glossary",
    ]
    assert shaped.nav_structure["API Reference > Orders API"] == [
        "orders-api",
        "get-orders-id",
    ]


def test_section_sort_key_orders_by_topology_depth() -> None:
    clusters = [
        TopologyCluster(
            cluster_id="c1",
            entry_files=["api/handlers.py"],
            entry_symbols=["handle_request"],
            all_files=["api/handlers.py"],
            min_depth=0,
            max_depth=0,
            side_effects=[],
            external_calls=[],
            shared_dep_files=[],
            avg_indegree=1.0,
            is_foundational=False,
        ),
        TopologyCluster(
            cluster_id="c2",
            entry_files=["domain/orders.py"],
            entry_symbols=["place_order"],
            all_files=["domain/orders.py"],
            min_depth=2,
            max_depth=3,
            side_effects=[],
            external_calls=[],
            shared_dep_files=[],
            avg_indegree=0.5,
            is_foundational=False,
        ),
        TopologyCluster(
            cluster_id="c3",
            entry_files=["db/models.py"],
            entry_symbols=[],
            all_files=["db/models.py"],
            min_depth=5,
            max_depth=6,
            side_effects=[],
            external_calls=[],
            shared_dep_files=[],
            avg_indegree=0.1,
            is_foundational=True,
        ),
    ]
    tmap = TopologyMap(
        clusters=clusters,
        file_indegree={},
        file_call_depth={},
        file_cluster_id={},
        foundational_files=[],
    )
    scan = RepoScan(
        file_tree={},
        file_summaries={},
        api_endpoints=[],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=3,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        topology_map=tmap,
    )
    classification: dict[str, Any] = {
        "repo_profile": {"primary_type": "backend_service"},
        "cluster_names": {
            "c1": {"name": "API Handlers", "section": "Entry Points"},
            "c2": {"name": "Order Domain", "section": "Domain Logic"},
            "c3": {"name": "Database Models", "section": "Foundation"},
        },
    }
    plan = DocPlan(
        buckets=[
            DocBucket(
                bucket_type="start_here_index",
                title="Start Here",
                slug="start-here",
                section="Start Here",
                description="Orientation",
                generation_hints={"preserve_section": True},
                priority=-20,
            ),
            DocBucket(
                bucket_type="feature",
                title="API Handlers",
                slug="api-handlers",
                section="Entry Points",
                description="Entry points",
                owned_files=["api/handlers.py"],
                priority=10,
            ),
            DocBucket(
                bucket_type="feature",
                title="Order Domain",
                slug="order-domain",
                section="Domain Logic",
                description="Domain logic",
                owned_files=["domain/orders.py"],
                priority=20,
            ),
            DocBucket(
                bucket_type="feature",
                title="Database Models",
                slug="database-models",
                section="Foundation",
                description="DB models",
                owned_files=["db/models.py"],
                priority=30,
            ),
            DocBucket(
                bucket_type="testing",
                title="Testing",
                slug="testing",
                section="Testing",
                description="Tests",
                priority=90,
            ),
        ],
        nav_structure={},
        skipped_files=[],
        classification={"repo_profile": {"primary_type": "backend_service"}},
    )
    shaped = _shape_plan_nav(plan, classification, scan)

    sections = list(shaped.nav_structure.keys())
    assert sections == [
        "Start Here",
        "Entry Points",
        "Domain Logic",
        "Foundation",
        "Testing",
    ], f"Expected topology-depth order, got {sections}"


def test_shape_plan_nav_recategorizes_path_slug_backend_sections() -> None:
    plan = DocPlan(
        buckets=[
            DocBucket(
                bucket_type="feature",
                title="Product Sync Service",
                slug="product-sync-service",
                section="new-src-api-services-sync-index-ts",
                description="Product synchronization workflow",
                owned_files=["src/api/services/sync/index.ts"],
                priority=10,
            ),
            DocBucket(
                bucket_type="feature",
                title="Inventory Service",
                slug="inventory-service",
                section="new-src-api-services-inventory-index-ts",
                description="Inventory updates and stock lookups",
                owned_files=["src/api/services/inventory/index.ts"],
                priority=11,
            ),
            DocBucket(
                bucket_type="integration",
                title="Vinculum Warehouse Management Integration",
                slug="vinculum-warehouse-management-integration",
                section="new-src-api-services-vinculum-index-ts",
                description="Warehouse management integration",
                owned_files=["src/api/services/vinculum/index.ts"],
                priority=12,
            ),
            DocBucket(
                bucket_type="utility",
                title="Logging & Observability",
                slug="logging-observability",
                section="new-src-utils-logger-ts",
                description="Logger setup and observability helpers",
                owned_files=["src/utils/logger.ts"],
                priority=13,
            ),
            DocBucket(
                bucket_type="feature",
                title="Authentication & Authorization",
                slug="authentication-authorization",
                section="new-src-api-middlewares-authmiddleware-ts",
                description="Request auth middleware and permissions",
                owned_files=["src/api/middlewares/authMiddleware.ts"],
                priority=14,
            ),
        ],
        nav_structure={},
        skipped_files=[],
        classification={"repo_profile": {"primary_type": "backend_service"}},
    )

    shaped = _shape_plan_nav(
        plan, {"repo_profile": {"primary_type": "backend_service"}}
    )

    # Path-slug sections are recategorized to "Architecture" (generic fallback).
    # Phase 5: LLM section names are trusted; with no LLM-assigned meaningful sections,
    # all buckets land in "Architecture" rather than per-type keyword-derived sections.
    assert not any(section.startswith("new-src-") for section in shaped.nav_structure)
    assert "Architecture" in shaped.nav_structure
    arch_slugs = shaped.nav_structure["Architecture"]
    assert "product-sync-service" in arch_slugs
    assert "inventory-service" in arch_slugs
    assert "vinculum-warehouse-management-integration" in arch_slugs
    assert "logging-observability" in arch_slugs
    assert "authentication-authorization" in arch_slugs
