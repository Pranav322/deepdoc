from __future__ import annotations


from .builders import _make_scan
from deepdoc.planner import DocPlan
from deepdoc.planner.specializations import (
    _ensure_database_runtime_and_interface_buckets,
)


def test_specialized_bucket_injection_splits_large_database_docs_and_adds_runtime_pages() -> (
    None
):
    scan = _make_scan(
        file_summaries={
            "orders/models.py": "summary",
            "orders/schema.py": "summary",
            "catalog/models.py": "summary",
            "tasks.py": "summary",
            "scheduler.py": "summary",
        }
    )
    scan.artifact_scan = type(
        "ArtifactScan",
        (),
        {
            "database_scan": type(
                "DatabaseScan",
                (),
                {
                    "model_files": [
                        type(
                            "ModelFileInfo",
                            (),
                            {
                                "file_path": "orders/models.py",
                                "model_names": ["Order", "OrderItem"],
                                "orm_framework": "django",
                                "is_migration": False,
                            },
                        )(),
                        type(
                            "ModelFileInfo",
                            (),
                            {
                                "file_path": "orders/schema.py",
                                "model_names": ["Refund", "Exchange"],
                                "orm_framework": "django",
                                "is_migration": False,
                            },
                        )(),
                        type(
                            "ModelFileInfo",
                            (),
                            {
                                "file_path": "catalog/models.py",
                                "model_names": ["Product"],
                                "orm_framework": "django",
                                "is_migration": False,
                            },
                        )(),
                    ],
                    "schema_files": [],
                    "migration_files": [
                        "orders/migrations/0001_initial.py",
                        "orders/migrations/0002_update.py",
                        "catalog/migrations/0001_initial.py",
                    ],
                    "orm_framework": "django",
                    "orm_frameworks": ["django", "knex"],
                    "total_models": 13,
                    "groups": [
                        type(
                            "DatabaseGroup",
                            (),
                            {
                                "key": "orders",
                                "label": "Orders",
                                "file_paths": ["orders/models.py", "orders/schema.py"],
                                "model_names": [
                                    "Order",
                                    "OrderItem",
                                    "Refund",
                                    "Exchange",
                                ],
                                "orm_frameworks": ["django"],
                                "external_refs": ["catalog"],
                            },
                        )(),
                        type(
                            "DatabaseGroup",
                            (),
                            {
                                "key": "catalog",
                                "label": "Catalog",
                                "file_paths": ["catalog/models.py"],
                                "model_names": ["Product"],
                                "orm_frameworks": ["django"],
                                "external_refs": ["orders"],
                            },
                        )(),
                    ],
                    "knex_artifacts": [
                        type(
                            "KnexArtifact",
                            (),
                            {
                                "file_path": "orders/query.js",
                                "artifact_type": "query",
                                "table_name": "orders",
                            },
                        )(),
                        type(
                            "KnexArtifact",
                            (),
                            {
                                "file_path": "orders/query2.js",
                                "artifact_type": "query",
                                "table_name": "order_items",
                            },
                        )(),
                        type(
                            "KnexArtifact",
                            (),
                            {
                                "file_path": "orders/query3.js",
                                "artifact_type": "query",
                                "table_name": "refunds",
                            },
                        )(),
                        type(
                            "KnexArtifact",
                            (),
                            {
                                "file_path": "orders/query4.js",
                                "artifact_type": "query",
                                "table_name": "exchanges",
                            },
                        )(),
                    ],
                    "graphql_interfaces": [],
                },
            )(),
        },
    )()
    scan.runtime_scan = type(
        "RuntimeScan",
        (),
        {
            "tasks": [
                type(
                    "RuntimeTask",
                    (),
                    {
                        "name": "sync_orders",
                        "file_path": "tasks.py",
                        "runtime_kind": "celery",
                    },
                )(),
            ],
            "schedulers": [
                type(
                    "RuntimeScheduler",
                    (),
                    {
                        "name": "order-cron",
                        "file_path": "scheduler.py",
                        "scheduler_type": "node_cron",
                    },
                )(),
            ],
            "realtime_consumers": [],
        },
    )()

    plan = DocPlan(
        buckets=[],
        nav_structure={},
        skipped_files=[],
        classification={"repo_profile": {"primary_type": "backend_service"}},
    )

    expanded = _ensure_database_runtime_and_interface_buckets(
        plan,
        scan,
        {
            "database_doc_mode": "overview_plus_groups",
            "database_group_model_cap": 12,
            "database_group_file_cap": 8,
            "runtime_doc_mode": "dedicated_pages",
        },
    )

    slugs = {bucket.slug for bucket in expanded.buckets}
    assert "database-schema" in slugs
    assert "database-orders" in slugs
    assert "database-catalog" in slugs
    assert "background-jobs" in slugs
    assert "background-jobs-celery" in slugs
    assert "background-jobs-schedulers" in slugs

    order_bucket = next(
        bucket for bucket in expanded.buckets if bucket.slug == "database-orders"
    )
    assert order_bucket.parent_slug == "database-schema"
    assert order_bucket.generation_hints["database_group_key"] == "orders"
    assert order_bucket.section == "Data Model"


def test_specialized_bucket_injection_adds_django_and_laravel_runtime_groups() -> None:
    scan = _make_scan(file_summaries={"signals.py": "summary", "Kernel.php": "summary"})
    scan.runtime_scan = type(
        "RuntimeScan",
        (),
        {
            "tasks": [
                type(
                    "RuntimeTask",
                    (),
                    {
                        "name": "publish_order_update",
                        "file_path": "signals.py",
                        "runtime_kind": "django_signal",
                    },
                )(),
                type(
                    "RuntimeTask",
                    (),
                    {
                        "name": "SyncOrders",
                        "file_path": "app/Jobs/SyncOrders.php",
                        "runtime_kind": "laravel_job",
                    },
                )(),
            ],
            "schedulers": [
                type(
                    "RuntimeScheduler",
                    (),
                    {
                        "name": "laravel-command-1",
                        "file_path": "app/Console/Kernel.php",
                        "scheduler_type": "laravel_schedule",
                    },
                )(),
            ],
            "realtime_consumers": [],
        },
    )()
    plan = DocPlan(buckets=[], nav_structure={}, skipped_files=[])

    expanded = _ensure_database_runtime_and_interface_buckets(
        plan,
        scan,
        {"runtime_doc_mode": "dedicated_pages"},
    )

    slugs = {bucket.slug for bucket in expanded.buckets}
    assert "background-jobs-django" in slugs
    assert "background-jobs-laravel" in slugs


def test_specialized_bucket_injection_adds_generic_worker_runtime_group() -> None:
    scan = _make_scan(file_summaries={"cmd/worker/main.go": "summary"})
    scan.runtime_scan = type(
        "RuntimeScan",
        (),
        {
            "tasks": [
                type(
                    "RuntimeTask",
                    (),
                    {
                        "name": "syncLoop",
                        "file_path": "cmd/worker/main.go",
                        "runtime_kind": "go_worker",
                    },
                )(),
            ],
            "schedulers": [],
            "realtime_consumers": [],
        },
    )()
    plan = DocPlan(buckets=[], nav_structure={}, skipped_files=[])

    expanded = _ensure_database_runtime_and_interface_buckets(
        plan,
        scan,
        {"runtime_doc_mode": "dedicated_pages"},
    )

    slugs = {bucket.slug for bucket in expanded.buckets}
    assert "background-jobs-workers" in slugs
