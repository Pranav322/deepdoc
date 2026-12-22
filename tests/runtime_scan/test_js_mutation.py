from __future__ import annotations

from pathlib import Path

from deepdoc.parser import js_ts_parser
from deepdoc.parser.registry import parse_file
from deepdoc.scanner import (
    discover_runtime_surfaces,
)

from .builders import _parsed_file


def test_js_augmented_assignments_invalidate_runtime_bindings() -> None:
    """Logical/compound writes revoke Queue and global require proof."""
    sources = {
        "workers/orders.js": (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders', handleOrders);\n"
        ),
        "producers/augmented.js": (
            "const { Queue } = require('bullmq');\n"
            "let queue = new Queue('orders');\n"
            "queue &&= getDynamicQueue();\n"
            "queue.add('not-an-orders-job', {});\n"
        ),
        "realtime/augmented.js": (
            "require &&= customLoader;\n"
            "const io = require('socket.io')(server);\n"
            "io.on('connection', handleConnection);\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)

    assert runtime.dispatch_evidence == []
    worker = next(
        task for task in runtime.tasks if task.file_path == "workers/orders.js"
    )
    assert worker.producer_files == []
    assert runtime.realtime_consumers == []


def test_js_with_scope_cannot_authenticate_queue_producer() -> None:
    """A dynamic `with` receiver cannot reuse a lexical Queue binding."""
    path = "producers/orders.js"
    source = (
        "const { Queue } = require('bullmq');\n"
        "const q = new Queue('orders');\n"
        "with ({ q: { add() {} } }) q.add('job', {});\n"
    )
    parsed = parse_file(Path(path), source)
    assert parsed is not None
    runtime = discover_runtime_surfaces({path: parsed}, {path: source})

    assert runtime.dispatch_evidence == []


def test_js_object_assign_cannot_preserve_mutated_module_role() -> None:
    """An unshadowed `Object.assign` mutation taints the module export value."""
    worker_path = "workers/orders.js"
    producer_path = "producers/orders.js"
    sources = {
        worker_path: (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders', handleOrders);\n"
        ),
        producer_path: (
            "const bull = require('bullmq');\n"
            "Object.assign(bull, { Queue: FakeQueue });\n"
            "const q = new bull.Queue('orders');\n"
            "q.add('job', {});\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file
    runtime = discover_runtime_surfaces(parsed, sources)

    assert runtime.dispatch_evidence == []
    assert (
        next(
            task for task in runtime.tasks if task.file_path == worker_path
        ).producer_files
        == []
    )


def test_js_destructuring_member_target_cannot_preserve_queue_role() -> None:
    """A member write nested in a destructuring target taints the queue value."""
    path = "producers/orders.js"
    source = (
        "const { Queue } = require('bullmq');\n"
        "const q = new Queue('orders');\n"
        "({ add: q.add } = { add() {} });\n"
        "q.add('job', {});\n"
    )
    parsed = parse_file(Path(path), source)
    assert parsed is not None
    runtime = discover_runtime_surfaces({path: parsed}, {path: source})

    assert runtime.dispatch_evidence == []


def test_js_member_writes_invalidate_runtime_receivers_and_exports() -> None:
    """Mutating a trusted API method or module export revokes its role proof."""
    sources = {
        "workers/orders.js": (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders', handleOrders);\n"
        ),
        "producers/method.js": (
            "const { Queue } = require('bullmq');\n"
            "const queue = new Queue('orders');\n"
            "queue.add = fakeAdd;\n"
            "queue.add('not-an-orders-job', {});\n"
        ),
        "producers/export.js": (
            "const bull = require('bullmq');\n"
            "bull.Queue = FakeQueue;\n"
            "const queue = new bull.Queue('orders');\n"
            "queue.add('not-an-orders-job', {});\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)

    assert runtime.dispatch_evidence == []
    worker = next(
        task for task in runtime.tasks if task.file_path == "workers/orders.js"
    )
    assert worker.producer_files == []


def test_js_alias_member_writes_revoke_original_runtime_values() -> None:
    """A member write through an alias taints every spelling of that value."""
    sources = {
        "workers/orders.js": (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders', handleOrders);\n"
        ),
        "producers/queue-alias.js": (
            "const { Queue } = require('bullmq');\n"
            "const queue = new Queue('orders');\n"
            "const alias = queue;\n"
            "alias.add = fakeAdd;\n"
            "queue.add('forged', {});\n"
        ),
        "producers/module-alias.js": (
            "const bull = require('bullmq');\n"
            "const alias = bull;\n"
            "alias.Queue = FakeQueue;\n"
            "const queue = new bull.Queue('orders');\n"
            "queue.add('forged', {});\n"
        ),
    }
    parsed = {path: _parsed_file(path, language="javascript") for path in sources}

    runtime = discover_runtime_surfaces(parsed, sources)
    worker = next(
        task for task in runtime.tasks if task.file_path == "workers/orders.js"
    )

    assert runtime.dispatch_evidence == []
    assert worker.producer_files == []


def test_js_nested_mutator_revokes_outer_runtime_bindings() -> None:
    """A nested function can mutate an outer receiver before its later use."""
    sources = {
        "workers/orders.js": (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders', handleOrders);\n"
        ),
        "producers/hoisted.js": (
            "const { Queue } = require('bullmq');\n"
            "let queue = new Queue('orders');\n"
            "replace();\n"
            "queue.add('not-an-orders-job', {});\n"
            "function replace() { queue = getDynamicQueue(); }\n"
        ),
        "realtime/hoisted.js": (
            "poison();\n"
            "const io = require('socket.io')(server);\n"
            "io.on('connection', handleConnection);\n"
            "function poison() { require = customLoader; }\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)

    assert runtime.dispatch_evidence == []
    worker = next(
        task for task in runtime.tasks if task.file_path == "workers/orders.js"
    )
    assert worker.producer_files == []
    assert runtime.realtime_consumers == []


def test_js_binding_history_uses_one_indexed_probe_per_lookup() -> None:
    """Large rebinding histories never cause a per-lookup linear scan."""
    writes = "\n".join(
        f"queue = new Queue('orders-{index}'); queue.add('job-{index}', {{}});"
        for index in range(128)
    )
    source = (
        "const { Queue } = require('bullmq');\n"
        "let queue = new Queue('orders-initial');\n"
        f"{writes}\n"
    )
    tree = js_ts_parser.Parser(js_ts_parser.JS_LANGUAGE).parse(source.encode())
    binder = js_ts_parser._Binder(frozenset({"bullmq"}))

    calls = binder.run(tree.root_node)

    assert len([call for call in calls if call.symbol == "add"]) == 128
    assert binder._binding_history_steps == binder._binding_lookup_probes
    assert binder._binding_lookup_probes <= len(calls) * 2


def test_js_dynamic_object_destructuring_invalidates_bound_receiver() -> None:
    """A destructuring assignment is a real write, not a safe Queue alias."""
    path = "jobs/object-reassignment.js"
    source = (
        "const Queue = require('bullmq').Queue;\n"
        "let queue = new Queue('orders');\n"
        "({ queue } = getDynamicQueue());\n"
        "queue.add('send-order', {});\n"
    )
    parsed = parse_file(Path(path), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: source})

    assert runtime.dispatch_evidence == []


def test_js_dynamic_array_destructuring_invalidates_bound_receiver() -> None:
    """Array destructuring writes likewise revoke a prior Queue binding."""
    path = "jobs/array-reassignment.js"
    source = (
        "const Queue = require('bullmq').Queue;\n"
        "let queue = new Queue('orders');\n"
        "[queue] = getDynamicQueues();\n"
        "queue.add('send-order', {});\n"
    )
    parsed = parse_file(Path(path), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: source})

    assert runtime.dispatch_evidence == []


def test_js_for_of_write_invalidates_bound_receiver() -> None:
    """A loop target is an assignment to the existing lexical receiver."""
    path = "jobs/for-of-reassignment.js"
    source = (
        "const Queue = require('bullmq').Queue;\n"
        "let queue = new Queue('orders');\n"
        "for (queue of values) { queue.add('send-order', {}); }\n"
    )
    parsed = parse_file(Path(path), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: source})

    assert runtime.dispatch_evidence == []


def test_js_for_of_local_declaration_shadows_without_erasing_outer_binding() -> None:
    """A loop-local `const` is not a write to the outer Queue variable."""
    path = "jobs/for-of-shadow.js"
    source = (
        "const Queue = require('bullmq').Queue;\n"
        "const queue = new Queue('outer');\n"
        "for (const queue of values) { queue.add('inner', {}); }\n"
        "queue.add('outer-job', {});\n"
    )
    parsed = parse_file(Path(path), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: source})

    assert [
        (item.relation, item.target_aliases) for item in runtime.dispatch_evidence
    ] == [("queue", ("outer",))]


def test_js_update_expression_invalidates_bound_receiver() -> None:
    """An increment/decrement writes an unknown value to the local receiver."""
    path = "jobs/update-reassignment.js"
    source = (
        "const Queue = require('bullmq').Queue;\n"
        "let queue = new Queue('orders');\n"
        "queue++;\n"
        "queue.add('send-order', {});\n"
    )
    parsed = parse_file(Path(path), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: source})

    assert runtime.dispatch_evidence == []
