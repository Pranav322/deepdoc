from __future__ import annotations

from deepdoc.parser.base import ParsedFile
from deepdoc.scanner import (
    discover_runtime_surfaces,
)
from deepdoc.scanner import runtime as runtime_parser
from deepdoc.scanner.common import (
    DispatchEvidence,
    RuntimeScan,
    RuntimeTask,
)
from deepdoc.scanner.runtime import (
    _collect_dispatch_evidence,
    _discover_nestjs_runtime,
    _link_runtime_evidence,
)

from .builders import _parsed_file


def test_workflow_linking_is_bounded_to_dispatch_candidates() -> None:
    """DD-001: low-trust and non-dispatching files must not enter the link sweep.

    Deterministic synthetic corpus shaped like the VS Code hotspot: many product
    files that merely *mention* a task name, plus many low-trust fixtures that
    do contain real dispatch syntax. Only genuine product dispatch sites may be
    linked, and only they may cost link work.
    """
    corpus_size = 400
    parsed_files = {
        "worker/tasks.py": _parsed_file("worker/tasks.py", language="python"),
        "worker/api.py": _parsed_file("worker/api.py", language="python"),
    }
    file_contents = {
        "worker/tasks.py": (
            "from celery import shared_task\n\n"
            "@shared_task(queue='critical')\n"
            "def sync_orders(order_id):\n"
            "    return order_id\n"
        ),
        # The only real product dispatch site.
        "worker/api.py": (
            "from .tasks import sync_orders\n\n"
            "def enqueue(order_id):\n"
            "    sync_orders.delay(order_id)\n"
        ),
    }

    for index in range(corpus_size):
        # Product source that mentions the task name but never dispatches it.
        mention = f"src/vs/editor/mod{index}.ts"
        parsed_files[mention] = _parsed_file(mention, language="typescript")
        file_contents[mention] = (
            f"// see worker/tasks.py sync_orders for the ordering contract\n"
            f"export const LABEL_{index} = 'sync_orders';\n" + "// padding\n" * 200
        )
        # Low-trust fixture that *does* contain dispatch syntax.
        fixture = f"src/vs/workbench/test/fixtures/prompt{index}.ts"
        parsed_files[fixture] = _parsed_file(fixture, language="typescript")
        file_contents[fixture] = (
            "export const PROMPT = `\nsync_orders.delay(1)\n`;\n" + "// padding\n" * 200
        )

    runtime = discover_runtime_surfaces(parsed_files, file_contents)

    stats = runtime.scan_stats
    assert stats["input_files"] == corpus_size * 2 + 2
    assert stats["low_trust_files_skipped"] == corpus_size
    assert stats["eligible_files"] == corpus_size + 2
    # Only the genuine dispatch site may reach the task x regex sweep.
    assert stats["link_candidate_files"] == 1
    assert stats["link_candidate_files"] < stats["eligible_files"] / 100

    sync_orders = next(task for task in runtime.tasks if task.name == "sync_orders")
    assert sync_orders.producer_files == ["worker/api.py"]


class _ProbeCountingStr(str):
    """A file body that counts substring probes made against it.

    `token in content` is exactly the per-task work the DD-001 hotspot did for
    every marker-bearing file, so counting it measures link work directly
    instead of timing it.
    """

    probes = 0

    def __contains__(self, other: str) -> bool:
        _ProbeCountingStr.probes += 1
        return str.__contains__(self, other)


def _marker_heavy_corpus(
    task_count: int, marker_files: int
) -> tuple[dict[str, ParsedFile], dict[str, str]]:
    """Many product files with unrelated `.delay(` calls, plus many real tasks."""
    body = "from celery import shared_task\n\n"
    for index in range(task_count):
        body += (
            f"@shared_task(queue='q{index}')\ndef task_{index}(x):\n    return x\n\n"
        )
    parsed_files = {"worker/tasks.py": _parsed_file("worker/tasks.py")}
    file_contents: dict[str, str] = {
        "worker/tasks.py": _ProbeCountingStr(body),
        # The one genuine product dispatch site.
        "worker/api.py": _ProbeCountingStr(
            "from .tasks import task_7\n\ndef enqueue(x):\n    task_7.delay(x)\n"
        ),
    }
    parsed_files["worker/api.py"] = _parsed_file("worker/api.py")
    for index in range(marker_files):
        path = f"src/vs/editor/animation{index}.ts"
        parsed_files[path] = _parsed_file(path, language="typescript")
        file_contents[path] = _ProbeCountingStr(
            "import { timeout } from './async';\n"
            f"export function run{index}() {{ this.anim.delay(120); }}\n"
            + "// padding\n"
            * 50
        )
    return parsed_files, file_contents


def test_task_link_work_is_bounded_by_extracted_dispatch_targets() -> None:
    """DD-001: unrelated dispatch markers must not cost one probe per task.

    The VS Code hotspot is a repo with hundreds of runtime tasks and hundreds of
    product files whose `.delay(` calls belong to something else entirely. Link
    work there must follow the dispatch targets a file actually names, so
    doubling the task count must not double the work.
    """
    marker_files = 257

    measurements = {}
    for task_count in (251, 502):
        _ProbeCountingStr.probes = 0
        parsed_files, file_contents = _marker_heavy_corpus(task_count, marker_files)
        runtime = discover_runtime_surfaces(parsed_files, file_contents)
        measurements[task_count] = (_ProbeCountingStr.probes, runtime)

    probes_small, runtime_small = measurements[251]
    probes_large, _ = measurements[502]

    # Doubling the task count must not scale the per-file probing with it. A
    # parser-only implementation may remove those raw string probes entirely;
    # when the baseline is zero, the larger corpus must stay zero too.
    if probes_small == 0:
        assert probes_large == 0, (probes_small, probes_large)
    else:
        assert probes_large < probes_small * 1.2, (probes_small, probes_large)

    stats = runtime_small.scan_stats
    # Unbound TypeScript `.delay` calls are not dispatch evidence at all.
    assert stats["link_candidate_files"] == 1
    # Only `worker/api.py` names a target that resolves to a task, and it
    # resolves to exactly the `task_7` records - never to all 251 tasks.
    assert stats["link_task_checks"] <= 4, stats
    linked = [task for task in runtime_small.tasks if task.producer_files]
    assert {task.name for task in linked} == {"task_7"}
    assert all(task.producer_files == ["worker/api.py"] for task in linked)


def test_every_task_link_grammar_binds_its_producer_file() -> None:
    """The indexed lookup must keep every dispatch shape and its file order."""
    languages = {
        "orders/tasks.py": "python",
        "orders/signals.py": "python",
        "app/Jobs/SyncOrders.php": "php",
        "app/Events/OrderShipped.php": "php",
        "app/Listeners/OrderListener.php": "php",
        "workers/orders.js": "javascript",
        "orders/api.py": "python",
        "orders/batch.py": "python",
        "orders/emit.py": "python",
        "app/Http/OrderController.php": "php",
        "src/producer.js": "javascript",
    }
    parsed_files = {
        path: _parsed_file(path, language=language)
        for path, language in languages.items()
    }
    file_contents = {
        "orders/tasks.py": (
            "from celery import shared_task\n\n"
            "@shared_task(queue='critical')\n"
            "def sync_orders(order_id):\n"
            "    return order_id\n"
        ),
        "orders/signals.py": (
            "from django.dispatch import receiver\n"
            "from django.db.models.signals import post_save\n\n"
            "@receiver(post_save)\n"
            "def audit_order(sender, **kwargs):\n"
            "    return None\n"
        ),
        "app/Jobs/SyncOrders.php": (
            "<?php\n"
            "use Illuminate\\Contracts\\Queue\\ShouldQueue;\n"
            "class SyncOrders implements ShouldQueue\n{\n}\n"
        ),
        "app/Events/OrderShipped.php": "<?php\nclass OrderShipped\n{\n}\n",
        "app/Listeners/OrderListener.php": (
            "<?php\n"
            "use Illuminate\\Contracts\\Queue\\ShouldQueue;\n"
            "class OrderListener implements ShouldQueue\n{\n"
            "    public function handle(OrderShipped $event) {}\n"
            "}\n"
        ),
        "workers/orders.js": (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders-sync', async job => syncOrders(job));\n"
        ),
        # Producers, one per dispatch shape.
        "orders/api.py": (
            "from .tasks import sync_orders\n\n"
            "def enqueue(order_id):\n"
            "    sync_orders.delay(order_id)\n"
        ),
        "orders/batch.py": (
            "from .tasks import sync_orders\n\n"
            "def enqueue_batch(order_id):\n"
            "    sync_orders.apply_async(args=[order_id])\n"
        ),
        "orders/emit.py": (
            "from django.db.models.signals import post_save\n\n"
            "def emit(order):\n"
            "    post_save.send(sender=type(order), instance=order)\n"
        ),
        "app/Http/OrderController.php": (
            "<?php\n"
            "class OrderController\n{\n"
            "    public function store($order)\n    {\n"
            "        SyncOrders::dispatch($order);\n"
            "        dispatch(SyncOrders::class);\n"
            "        dispatch(new SyncOrders($order));\n"
            "        event(new OrderShipped($order));\n"
            "    }\n}\n"
        ),
        "src/producer.js": (
            "const Queue = require('bullmq').Queue;\n"
            "const queue = new Queue('orders-sync');\n"
            "queue.add('orders-sync', {});\n"
        ),
    }

    runtime = discover_runtime_surfaces(parsed_files, file_contents)
    producers = {
        (task.name, task.file_path): task.producer_files for task in runtime.tasks
    }

    assert producers[("sync_orders", "orders/tasks.py")] == [
        "orders/api.py",
        "orders/batch.py",
    ]
    assert producers[("audit_order", "orders/signals.py")] == ["orders/emit.py"]
    assert producers[("SyncOrders", "app/Jobs/SyncOrders.php")] == [
        "app/Http/OrderController.php"
    ]
    assert producers[("OrderShipped", "app/Events/OrderShipped.php")] == [
        "app/Http/OrderController.php"
    ]
    assert producers[("orders-sync", "workers/orders.js")] == ["src/producer.js"]


def test_dispatch_index_does_not_collide_shared_word_runs() -> None:
    """Distinct names sharing `sync` must not create one giant candidate bucket."""
    tasks = [
        RuntimeTask(
            name=f"queue-{index}-sync",
            file_path=f"workers/{index}.py",
            runtime_kind="celery",
        )
        for index in range(251)
    ]
    evidence = [
        DispatchEvidence(
            file_path=f"src/marker_{index}.py",
            language="python",
            relation="direct",
            target_aliases=("sync",),
        )
        for index in range(257)
    ]
    runtime = RuntimeScan(tasks=tasks)

    _link_runtime_evidence(runtime, evidence, [])

    # `sync.delay` names no `queue-N-sync` task. It must not verify all 251
    # merely because their terminal word run is the same.
    assert runtime.scan_stats["link_task_checks"] == 0


def test_unindexable_cron_trigger_does_not_restore_task_candidate_multiplier() -> None:
    """A non-word cron trigger must not unindex its otherwise linkable task."""
    task_count = 251
    marker_files = 257
    service = "src/jobs/cron.service.ts"
    body = "import { Cron } from '@nestjs/schedule';\n\nexport class CronService {\n"
    for index in range(task_count):
        body += f"  @Cron('* * * * *')\n  task_{index}() {{ return {index}; }}\n\n"
    body += "}\n"

    tasks = _discover_nestjs_runtime({service: body})
    assert len(tasks) == task_count
    assert (tasks[7].name, tasks[7].triggers) == ("task_7", ["* * * * *"])

    file_contents = {service: body}
    languages = {service: "typescript"}
    for index in range(marker_files):
        path = f"src/vs/editor/animation{index}.ts"
        file_contents[path] = (
            f"export function run{index}() {{ this.unrelated.delay(payload); }}\n"
        )
        languages[path] = "typescript"
    producer_path = "src/jobs/producer.py"
    file_contents[producer_path] = (
        "from .tasks import task_7\n\ntask_7.delay(payload)\n"
    )
    languages[producer_path] = "python"

    evidence = _collect_dispatch_evidence(
        file_contents,
        languages,
        {"src/jobs/tasks.py": {"task_7"}},
    )
    runtime = RuntimeScan(tasks=tasks)
    _link_runtime_evidence(runtime, evidence, [])

    assert [item.file_path for item in evidence] == [producer_path]
    assert runtime.scan_stats["link_task_checks"] == 1
    assert {
        task.name: task.producer_files for task in runtime.tasks if task.producer_files
    } == {"task_7": [producer_path]}


def test_runtime_links_retain_bounded_unique_producers_and_endpoints() -> None:
    """Planner-facing runtime relationship lists have fixed, deterministic caps."""
    task = RuntimeTask(
        name="sync",
        file_path="workers/sync.py",
        runtime_kind="celery",
    )
    runtime = RuntimeScan(tasks=[task])
    evidence = [
        DispatchEvidence(
            file_path=f"api/{index}.py",
            language="python",
            relation="direct",
            target_aliases=("sync",),
        )
        for index in range(65)
    ]
    endpoints = [
        {
            "method": "POST",
            "path": f"/sync/{index}",
            "file": f"api/{index}.py",
        }
        for index in range(65)
    ]

    _link_runtime_evidence(runtime, evidence, endpoints)

    assert len(task.producer_files) == 64
    assert len(task.linked_endpoints) == 64
    assert len(set(task.producer_files)) == 64
    assert len(set(task.linked_endpoints)) == 64
    assert runtime.scan_stats["link_producer_cap_rejections"] == 1
    assert runtime.scan_stats["link_endpoint_cap_rejections"] == 1


def test_endpoint_attachment_bounds_work_for_endpoint_heavy_files(monkeypatch) -> None:
    """Endpoint caps bound attachment work, not merely the stored output list."""
    sorted_input_sizes: list[int] = []
    original_sorted = sorted

    def counted_sorted(values, *args, **kwargs):
        items = list(values)
        sorted_input_sizes.append(len(items))
        return original_sorted(items, *args, **kwargs)

    monkeypatch.setattr(runtime_parser, "sorted", counted_sorted, raising=False)
    endpoint_count = 256
    file_path = "api/orders.py"
    task = RuntimeTask(
        name="sync",
        file_path="workers/sync.py",
        runtime_kind="celery",
    )
    runtime = RuntimeScan(tasks=[task])
    evidence = [
        DispatchEvidence(
            file_path=file_path,
            language="python",
            relation="direct",
            target_aliases=("sync",),
        )
        for _ in range(endpoint_count)
    ]
    endpoints = [
        {"method": "POST", "path": f"/orders/{index}", "file": file_path}
        for index in range(endpoint_count)
    ]

    _link_runtime_evidence(runtime, evidence, endpoints)

    assert len(task.linked_endpoints) == 64
    assert max(sorted_input_sizes) <= 64
    assert runtime.scan_stats["link_endpoint_cap_rejections"] == endpoint_count - 64


def test_repeated_endpoint_evidence_counts_downstream_cap_once_per_source_batch() -> (
    None
):
    """Repeated evidence cannot multiply one destination/source cap rejection."""
    task = RuntimeTask(
        name="sync",
        file_path="workers/sync.py",
        runtime_kind="celery",
    )
    runtime = RuntimeScan(tasks=[task])
    first_file = "api/first.py"
    repeated_file = "api/repeated.py"
    evidence = [
        DispatchEvidence(
            file_path=first_file,
            language="python",
            relation="direct",
            target_aliases=("sync",),
        )
    ] + [
        DispatchEvidence(
            file_path=repeated_file,
            language="python",
            relation="direct",
            target_aliases=("sync",),
        )
        for _ in range(256)
    ]
    endpoints = [
        {"method": "POST", "path": f"/first/{index}", "file": first_file}
        for index in range(64)
    ] + [
        {"method": "POST", "path": f"/repeated/{index}", "file": repeated_file}
        for index in range(256)
    ]

    _link_runtime_evidence(runtime, evidence, endpoints)

    assert len(task.linked_endpoints) == 64
    assert runtime.scan_stats["link_endpoint_cap_rejections"] == 256
