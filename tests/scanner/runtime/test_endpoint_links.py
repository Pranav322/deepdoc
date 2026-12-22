from __future__ import annotations

from pathlib import Path

from deepdoc.parser.registry import parse_file
from deepdoc.scanner import (
    discover_runtime_surfaces,
)
from deepdoc.scanner import runtime as runtime_parser
from deepdoc.scanner.common import (
    DispatchEvidence,
    RuntimeScan,
    RuntimeScheduler,
    RuntimeTask,
)
from deepdoc.scanner.runtime import (
    _collect_dispatch_evidence,
    _link_runtime_evidence,
)

from .builders import _parsed_file


def test_unpublished_endpoints_never_link_to_runtime_surfaces() -> None:
    """DD-002: a route the scan refused to publish is not runtime evidence.

    `publication_ready=False` marks a route the endpoint pass decided is not a
    real published surface (test-only, phantom, import-string artefact). Linking
    it to a task or scheduler smuggles it back into generated runtime evidence,
    so the runtime boundary must fail closed even when a caller hands over the
    raw `api_endpoints` list instead of `RepoScan.published_api_endpoints`.
    """
    path = "orders/tasks.py"
    parsed_files = {path: _parsed_file(path)}
    file_contents = {
        path: (
            "from celery import shared_task\n"
            "from celery import current_app as app\n"
            "from celery.schedules import crontab\n\n"
            "@shared_task(queue='critical')\n"
            "def sync_orders(order_id):\n"
            "    return order_id\n\n"
            "@shared_task\n"
            "def send_invoice(order_id):\n"
            "    return order_id\n\n"
            "def trigger_invoice(order_id):\n"
            "    send_invoice.delay(order_id)\n\n"
            "app.conf.beat_schedule = {\n"
            "    'nightly-sync': {\n"
            "        'task': 'orders.tasks.sync_orders',\n"
            "        'schedule': crontab(minute='0', hour='2'),\n"
            "    }\n"
            "}\n"
        )
    }

    def _endpoint(method: str, route: str, published: bool) -> dict[str, object]:
        return {
            "method": method,
            "path": route,
            "file": path,
            "handler_file": path,
            "route_file": path,
            "publication_ready": published,
        }

    runtime = discover_runtime_surfaces(
        parsed_files,
        file_contents,
        api_endpoints=[
            _endpoint("GET", "/test-only", False),
            _endpoint("POST", "/api/orders/sync", True),
        ],
    )

    triggered = next(task for task in runtime.tasks if task.name == "send_invoice")
    assert triggered.linked_endpoints == ["POST /api/orders/sync"]
    beat = next(
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "beat"
    )
    assert beat.linked_endpoints == ["POST /api/orders/sync"]
    assert all(
        "GET /test-only" not in surface.linked_endpoints
        for surface in (*runtime.tasks, *runtime.schedulers)
    )


def test_duplicate_signal_task_names_keep_own_trigger_links() -> None:
    """Same-name handlers must not share the last task's trigger patterns."""
    for triggers in (("post_save", "post_delete"), ("post_delete", "post_save")):
        tasks = [
            RuntimeTask(
                name="handle",
                file_path=f"handlers/{trigger}.py",
                runtime_kind="django_signal",
                triggers=[trigger],
            )
            for trigger in triggers
        ]
        evidence = _collect_dispatch_evidence(
            {
                "producer.py": (
                    "from django.db.models.signals import post_save\n"
                    "post_save.send(sender=Order)\n"
                )
            },
            {"producer.py": "python"},
        )
        _link_runtime_evidence(RuntimeScan(tasks=tasks), evidence, [])
        links = {task.triggers[0]: task.producer_files for task in tasks}
        assert links == {"post_save": ["producer.py"], "post_delete": []}


def test_queue_add_preserves_punctuation_only_worker_queue_links() -> None:
    """Queue literals need an exact index even when their names have no word run."""
    files = {
        "workers/punctuation.js": (
            "const Worker = require('bullmq').Worker;\nnew Worker('---', handler);\n"
        ),
        "src/producer.js": (
            "const Queue = require('bullmq').Queue;\n"
            "const queue = new Queue('---');\n"
            "queue.add('---', {});\n"
        ),
    }
    parsed = {}
    for path, content in files.items():
        parsed_file = parse_file(Path(path), content)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, files)

    worker = next(task for task in runtime.tasks if task.name == "---")
    assert worker.producer_files == ["src/producer.js"]


def test_direct_dispatch_evidence_rejects_ambiguous_duplicate_task_bucket() -> None:
    """One direct spelling never expands across every same-name task record."""
    tasks = [
        RuntimeTask(
            name="sync",
            file_path=f"workers/sync_{index}.py",
            runtime_kind="celery",
        )
        for index in range(251)
    ]
    evidence = [
        DispatchEvidence(
            file_path=f"producers/producer_{index}.py",
            language="python",
            relation="direct",
            target_aliases=("sync",),
        )
        for index in range(257)
    ]
    runtime = RuntimeScan(tasks=tasks)

    _link_runtime_evidence(runtime, evidence, [])

    assert runtime.scan_stats["link_task_checks"] == 0
    assert runtime.scan_stats["link_ambiguous_task_targets"] == len(evidence)
    assert runtime.scan_stats["link_index_probes"] == len(evidence)
    assert all(task.producer_files == [] for task in tasks)


def test_queue_evidence_rejects_ambiguous_duplicate_queue_bucket_in_constant_lookups() -> (
    None
):
    """A duplicate queue name cannot restore producer-evidence × worker work."""
    tasks = [
        RuntimeTask(
            name=f"worker_{index}",
            queue="orders",
            file_path=f"workers/{index}.js",
            runtime_kind="js_worker",
        )
        for index in range(251)
    ]
    evidence = [
        DispatchEvidence(
            file_path=f"producers/{index}.js",
            language="javascript",
            relation="queue",
            target_aliases=("orders",),
        )
        for index in range(257)
    ]
    runtime = RuntimeScan(tasks=tasks)

    _link_runtime_evidence(runtime, evidence, [])

    assert runtime.scan_stats["link_task_checks"] == 0
    assert runtime.scan_stats["link_ambiguous_task_targets"] == len(evidence)
    assert runtime.scan_stats["link_index_probes"] == len(evidence)
    assert all(task.producer_files == [] for task in tasks)


def test_scheduler_endpoint_links_require_matching_dispatch_evidence() -> None:
    """Endpoint-owning files do not sweep every scheduler without a target hit."""
    schedulers = [
        RuntimeScheduler(
            name=f"scheduler-{index}",
            file_path=f"schedules/{index}.py",
            scheduler_type="beat",
            invoked_targets=[f"task_{index}"],
        )
        for index in range(251)
    ]
    evidence = [
        DispatchEvidence(
            file_path=f"handlers/handler_{index}.py",
            language="python",
            relation="direct",
            target_aliases=("unrelated",),
        )
        for index in range(257)
    ]
    endpoints = [
        {
            "method": "POST",
            "path": f"/jobs/{index}",
            "file": f"handlers/handler_{index}.py",
        }
        for index in range(257)
    ]
    runtime = RuntimeScan(schedulers=schedulers)

    _link_runtime_evidence(runtime, evidence, endpoints)

    assert runtime.scan_stats["link_scheduler_checks"] == 0
    assert all(scheduler.linked_endpoints == [] for scheduler in schedulers)


def test_qualified_dispatch_does_not_link_schedulers_by_terminal_name() -> None:
    """A qualified dispatch may not fan out through unrelated `sync` suffixes."""
    schedulers = [
        RuntimeScheduler(
            name=f"scheduler-{index}",
            file_path=f"schedules/{index}.py",
            scheduler_type="beat",
            invoked_targets=[f"other_{index}.tasks.sync"],
        )
        for index in range(251)
    ]
    runtime = RuntimeScan(schedulers=schedulers)
    evidence = [
        DispatchEvidence(
            file_path="handlers/orders.py",
            language="python",
            relation="direct",
            target_aliases=("orders.tasks.sync", "sync"),
        )
    ]

    _link_runtime_evidence(
        runtime,
        evidence,
        [{"method": "POST", "path": "/orders", "file": "handlers/orders.py"}],
    )

    assert runtime.scan_stats["link_scheduler_checks"] == 0
    assert all(scheduler.linked_endpoints == [] for scheduler in schedulers)


def test_signal_dispatch_evidence_broadcasts_only_matching_handlers() -> None:
    """Signal delivery is explicit fan-out, not duplicate-name task ambiguity."""
    post_save = RuntimeTask(
        name="handle",
        file_path="handlers/save.py",
        runtime_kind="django_signal",
        triggers=["post_save"],
    )
    post_delete = RuntimeTask(
        name="handle",
        file_path="handlers/delete.py",
        runtime_kind="django_signal",
        triggers=["post_delete"],
    )
    runtime = RuntimeScan(tasks=[post_save, post_delete])
    evidence = [
        DispatchEvidence(
            file_path="orders/api.py",
            language="python",
            relation="signal",
            target_aliases=("post_save",),
        )
    ]

    _link_runtime_evidence(runtime, evidence, [])

    assert post_save.producer_files == ["orders/api.py"]
    assert post_delete.producer_files == []
    assert runtime.scan_stats["link_signal_broadcast_edges"] == 1


def test_signal_dispatch_rejects_overbound_handler_fanout() -> None:
    """A signal broadcast above the retained fanout cap fails closed as a whole."""
    handlers = [
        RuntimeTask(
            name=f"handler_{index}",
            file_path=f"handlers/{index}.py",
            runtime_kind="django_signal",
            triggers=["post_save"],
        )
        for index in range(33)
    ]
    runtime = RuntimeScan(tasks=handlers)
    evidence = [
        DispatchEvidence(
            file_path="orders/api.py",
            language="python",
            relation="signal",
            target_aliases=("post_save",),
        )
    ]

    _link_runtime_evidence(runtime, evidence, [])

    assert all(task.producer_files == [] for task in handlers)
    assert runtime.scan_stats["link_signal_broadcast_edges"] == 0
    assert runtime.scan_stats["link_signal_fanout_rejections"] == 1
    assert runtime.scan_stats["link_index_probes"] == 1


def test_scheduler_owner_evidence_links_only_owning_scheduler() -> None:
    """Scheduler declarations are direct evidence, not a global endpoint sweep."""
    schedulers = [
        RuntimeScheduler(
            name=f"scheduler-{index}",
            file_path=f"schedules/{index}.py",
            scheduler_type="beat",
            invoked_targets=[f"task_{index}"],
        )
        for index in range(251)
    ]
    runtime = RuntimeScan(schedulers=schedulers)
    evidence = [
        DispatchEvidence(
            file_path="schedules/7.py",
            language="python",
            relation="scheduler_owner",
            target_aliases=("scheduler-7",),
        )
    ]

    _link_runtime_evidence(
        runtime,
        evidence,
        [{"method": "POST", "path": "/jobs/7", "file": "schedules/7.py"}],
    )

    assert schedulers[7].linked_endpoints == ["POST /jobs/7"]
    assert all(
        scheduler.linked_endpoints == []
        for index, scheduler in enumerate(schedulers)
        if index != 7
    )
    assert runtime.scan_stats["link_scheduler_checks"] == 1


def test_duplicate_scheduler_declarations_keep_their_own_source_endpoint() -> None:
    """Distinct same-name beat declarations receive their own owner evidence."""
    path = "orders/schedules.py"
    content = (
        "from celery import current_app as app\n"
        "from celery.schedules import crontab\n"
        "app.conf.beat_schedule = {\n"
        "    'early-sync': {\n"
        "        'task': 'orders.tasks.sync',\n"
        "        'schedule': crontab(hour='1'),\n"
        "    },\n"
        "    'late-sync': {\n"
        "        'task': 'orders.tasks.sync',\n"
        "        'schedule': crontab(hour='2'),\n"
        "    },\n"
        "}\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None

    runtime = discover_runtime_surfaces(
        {path: parsed},
        {path: content},
        api_endpoints=[
            {
                "method": "POST",
                "path": "/orders/reconcile",
                "file": path,
            }
        ],
    )
    schedulers = [item for item in runtime.schedulers if item.scheduler_type == "beat"]

    assert len(schedulers) == 2
    assert all(
        item.linked_endpoints == ["POST /orders/reconcile"] for item in schedulers
    )


def test_generated_scheduler_owner_keys_do_not_collide_with_legacy_names() -> None:
    """Generated declaration identities occupy a namespace separate from names."""
    path = "orders/schedules.py"
    colliding_name = "owner:beat|sync|cron-2|sync|1"
    first = RuntimeScheduler(
        name=colliding_name,
        file_path=path,
        scheduler_type="beat",
        cron="cron-1",
        invoked_targets=["sync"],
    )
    second = RuntimeScheduler(
        name="sync",
        file_path=path,
        scheduler_type="beat",
        cron="cron-2",
        invoked_targets=["sync"],
    )
    runtime = RuntimeScan(schedulers=[first, second])
    evidence = runtime_parser._scheduler_owner_evidence(runtime.schedulers)

    _link_runtime_evidence(
        runtime,
        evidence,
        [{"method": "POST", "path": "/orders/reconcile", "file": path}],
    )

    assert first.linked_endpoints == ["POST /orders/reconcile"]
    assert second.linked_endpoints == ["POST /orders/reconcile"]


def test_runtime_scan_links_only_structural_dispatch_evidence() -> None:
    """Producer links come from real source grammar, never raw cross-language text."""
    files = {
        "workers/tasks.py": (
            "from celery import shared_task\n\n"
            "@shared_task\n"
            "def sync(order_id):\n"
            "    return order_id\n"
        ),
        "handlers/orders.py": (
            "from workers.tasks import sync\n\nsync . delay(order_id)\n"
        ),
        "src/notes.ts": "const prompt = `sync.delay(order_id)`;\n",
        "src/generic.js": "const queue = getQueue();\nqueue.add('sync', {});\n",
        "src/comments.js": (
            "// const Queue = require('bullmq').Queue;\n"
            "// const queue = new Queue('sync');\n"
            "// queue.add('sync', {});\n"
        ),
    }
    parsed = {}
    for path, source in files.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, files)
    worker = next(
        task
        for task in runtime.tasks
        if task.file_path == "workers/tasks.py" and task.name == "sync"
    )

    assert worker.producer_files == ["handlers/orders.py"]
    assert [item.file_path for item in runtime.dispatch_evidence] == [
        "handlers/orders.py"
    ]
    assert runtime.scan_stats["link_candidate_files"] == 1


def test_dotted_scheduler_target_links_short_dispatch_evidence() -> None:
    """A dotted scheduler target resolves a unique terminal task dispatch."""
    scheduler = RuntimeScheduler(
        name="nightly-sync",
        file_path="schedules/beat.py",
        scheduler_type="beat",
        invoked_targets=["orders.tasks.sync"],
    )
    runtime = RuntimeScan(schedulers=[scheduler])
    evidence = [
        DispatchEvidence(
            file_path="handlers/orders.py",
            language="python",
            relation="direct",
            target_aliases=("sync",),
        )
    ]

    _link_runtime_evidence(
        runtime,
        evidence,
        [{"method": "POST", "path": "/orders/sync", "file": "handlers/orders.py"}],
    )

    assert scheduler.linked_endpoints == ["POST /orders/sync"]
    assert runtime.scan_stats["link_scheduler_checks"] == 1


def test_queue_evidence_requires_an_explicit_worker_queue() -> None:
    """A queue literal cannot link an unrelated task merely by display name."""
    task = RuntimeTask(
        name="orders",
        file_path="workers/tasks.py",
        runtime_kind="celery",
    )
    runtime = RuntimeScan(tasks=[task])
    evidence = [
        DispatchEvidence(
            file_path="producers/orders.js",
            language="javascript",
            relation="queue",
            target_aliases=("orders",),
        )
    ]

    _link_runtime_evidence(runtime, evidence, [])

    assert task.producer_files == []
    assert runtime.scan_stats["link_task_checks"] == 0


def test_queue_evidence_never_uses_terminal_queue_aliases() -> None:
    """Queue identities are literals, not namespace-like task target aliases."""
    task = RuntimeTask(
        name="display",
        file_path="workers/qualified.js",
        runtime_kind="js_worker",
        queue=r"tenant\critical",
    )
    runtime = RuntimeScan(tasks=[task])
    evidence = [
        DispatchEvidence(
            file_path="producers/plain.js",
            language="javascript",
            relation="queue",
            target_aliases=("critical",),
        )
    ]

    _link_runtime_evidence(runtime, evidence, [])

    assert task.producer_files == []
    assert runtime.scan_stats["link_task_checks"] == 0
