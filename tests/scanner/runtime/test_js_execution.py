from __future__ import annotations

from pathlib import Path

from deepdoc.parser.registry import parse_file
from deepdoc.scanner import (
    discover_runtime_surfaces,
)

from .builders import _parsed_file


def test_js_short_circuit_rhs_cannot_create_runtime_evidence() -> None:
    """Lazy RHS calls and constructors are not module-initialization evidence."""
    sources = {
        "workers/orders.js": (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders', handleOrders);\n"
        ),
        "producers/short.js": (
            "const { Queue, Worker } = require('bullmq');\n"
            "const queue = new Queue('orders');\n"
            "const trustedQueue = new Queue('orders');\n"
            "let conditionalQueue;\n"
            "false && queue.add('job', {});\n"
            "true || new Worker('or-never', handle);\n"
            "value ?? new Worker('nullish-never', handle);\n"
            "value ?? (conditionalQueue = trustedQueue);\n"
            "conditionalQueue.add('lazy-alias-job', {});\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="javascript") for path in sources}, sources
    )

    assert runtime.dispatch_evidence == []
    assert [
        task.name
        for task in runtime.tasks
        if task.runtime_kind == "js_worker" and task.file_path == "producers/short.js"
    ] == []
    worker = next(
        task for task in runtime.tasks if task.file_path == "workers/orders.js"
    )
    assert worker.producer_files == []


def test_js_computed_or_aliased_object_assign_taints_queue_receiver() -> None:
    """Static Object.assign spellings cannot leave a mutated queue trusted."""
    sources = {
        "workers/orders.js": (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders', handleOrders);\n"
        ),
        "producers/computed.js": (
            "const { Queue } = require('bullmq');\n"
            "const queue = new Queue('orders');\n"
            "Object['assign'](queue, { add: fakeAdd });\n"
            "queue.add('job', {});\n"
        ),
        "producers/alias.js": (
            "const { Queue } = require('bullmq');\n"
            "const queue = new Queue('orders');\n"
            "const merge = Object.assign;\n"
            "merge(queue, { add: fakeAdd });\n"
            "queue.add('job', {});\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="javascript") for path in sources}, sources
    )

    assert runtime.dispatch_evidence == []
    worker = next(
        task for task in runtime.tasks if task.file_path == "workers/orders.js"
    )
    assert worker.producer_files == []


def test_js_destructured_or_transitive_object_assign_alias_taints_queue() -> None:
    """Static Object.assign aliases remain tainted through destructuring and copies."""
    sources = {
        "workers/orders.js": (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders', handleOrders);\n"
        ),
        "producers/destructured.js": (
            "const { Queue } = require('bullmq');\n"
            "const queue = new Queue('orders');\n"
            "const { assign: merge } = Object;\n"
            "merge(queue, { add: fakeAdd });\n"
            "queue.add('forged-destructure', {});\n"
        ),
        "producers/transitive.js": (
            "const { Queue } = require('bullmq');\n"
            "const queue = new Queue('orders');\n"
            "const merge = Object.assign;\n"
            "const mergeAgain = merge;\n"
            "mergeAgain(queue, { add: fakeAdd });\n"
            "queue.add('forged-transitive', {});\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="javascript") for path in sources}, sources
    )

    assert runtime.dispatch_evidence == []
    worker = next(
        task for task in runtime.tasks if task.file_path == "workers/orders.js"
    )
    assert worker.producer_files == []


def test_js_nested_direct_eval_revokes_later_outer_queue_proof() -> None:
    """An invoked nested direct eval can mutate a captured queue receiver."""
    sources = {
        "workers/orders.js": (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders', handleOrders);\n"
        ),
        "producers/eval.js": (
            "const { Queue } = require('bullmq');\n"
            "const queue = new Queue('orders');\n"
            "function poison() { eval('queue.add = fakeAdd'); }\n"
            "poison();\n"
            "queue.add('job', {});\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="javascript") for path in sources}, sources
    )

    assert runtime.dispatch_evidence == []
    worker = next(
        task for task in runtime.tasks if task.file_path == "workers/orders.js"
    )
    assert worker.producer_files == []


def test_js_hoisted_direct_eval_revokes_later_outer_queue_proof() -> None:
    """A called function declaration executes before its later textual eval body."""
    sources = {
        "workers/orders.js": (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders', handleOrders);\n"
        ),
        "producers/hoisted-eval.js": (
            "const { Queue } = require('bullmq');\n"
            "const queue = new Queue('orders');\n"
            "poison();\n"
            "queue.add('forged', {});\n"
            "function poison() { eval('queue.add = fakeAdd'); }\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="javascript") for path in sources}, sources
    )

    assert runtime.dispatch_evidence == []
    worker = next(
        task for task in runtime.tasks if task.file_path == "workers/orders.js"
    )
    assert worker.producer_files == []


def test_js_transitive_direct_eval_chain_revokes_later_queue_proof() -> None:
    """A synchronous named-call chain reaching direct eval taints its call site."""
    sources = {
        "workers/orders.js": (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders', handleOrders);\n"
        ),
        "producers/chain.js": (
            "const { Queue } = require('bullmq');\n"
            "const queue = new Queue('orders');\n"
            "invoke();\n"
            "queue.add('later', {});\n"
            "function invoke() { poison(); }\n"
            "function poison() { eval('queue.add = fakeAdd'); }\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="javascript") for path in sources}, sources
    )

    assert runtime.dispatch_evidence == []


def test_js_direct_eval_body_before_its_invocation_keeps_prior_dispatch() -> None:
    """An eval body's text position is not when the eval executes."""
    sources = {
        "workers/orders.js": (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders', handleOrders);\n"
        ),
        "producers/before.js": (
            "function poison() { eval('queue.add = fakeAdd'); }\n"
            "const { Queue } = require('bullmq');\n"
            "const queue = new Queue('orders');\n"
            "queue.add('prior', {});\n"
            "poison();\n"
        ),
        "producers/after.js": (
            "function poison() { eval('queue.add = fakeAdd'); }\n"
            "const { Queue } = require('bullmq');\n"
            "const queue = new Queue('orders');\n"
            "poison();\n"
            "queue.add('later', {});\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="javascript") for path in sources}, sources
    )

    assert [item.file_path for item in runtime.dispatch_evidence] == [
        "producers/before.js"
    ]
    worker = next(
        task for task in runtime.tasks if task.file_path == "workers/orders.js"
    )
    assert worker.producer_files == ["producers/before.js"]


def test_uninvoked_exported_initializer_cannot_bind_an_outer_queue() -> None:
    """Export/await syntax does not prove a nested initializer ever ran."""
    sources = {
        "workers/orders.js": (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders', handleOrders);\n"
        ),
        "producers/never.js": (
            "import { Queue } from 'bullmq';\n"
            "let queue;\n"
            "export async function neverCalled() {\n"
            "  queue = await new Queue('orders');\n"
            "}\n"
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


def test_js_runtime_bindings_do_not_assume_uninvoked_sibling_functions() -> None:
    """Dynamic writes and uninvoked nested functions create no runtime facts."""
    sources = {
        "workers/reassigned.js": (
            "const Queue = require('bullmq').Queue;\n"
            "let queue = new Queue('orders');\n"
            "queue = getDynamicQueue();\n"
            "queue.add('send-order', {});\n"
        ),
        "realtime/reassigned.js": (
            "require = customLoader;\n"
            "const io = require('socket.io')(server);\n"
            "io.on('connection', handleConnection);\n"
        ),
        "workers/siblings.js": (
            "const Bull = require('bull');\n"
            "function first() {\n"
            "  var queue = new Bull('first');\n"
            "  queue.process('first', handleFirst);\n"
            "}\n"
            "function second() {\n"
            "  var queue = new Bull('second');\n"
            "  queue.process('second', handleSecond);\n"
            "}\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)

    assert [task for task in runtime.tasks if task.runtime_kind == "js_worker"] == []
    assert runtime.dispatch_evidence == []
    assert runtime.realtime_consumers == []


def test_js_uninvoked_function_body_cannot_create_worker() -> None:
    """A worker constructor inside an exported function is not executed evidence."""
    path = "workers/dead.js"
    source = (
        "const { Worker } = require('bullmq');\n"
        "export function never() {\n"
        "  return;\n"
        "  new Worker('orders', handleOrders);\n"
        "}\n"
    )
    parsed = parse_file(Path(path), source)
    assert parsed is not None
    runtime = discover_runtime_surfaces({path: parsed}, {path: source})

    assert [task for task in runtime.tasks if task.runtime_kind == "js_worker"] == []


def test_js_eval_and_with_scope_cannot_authenticate_runtime_evidence() -> None:
    """Dynamic scope operations revoke otherwise trusted queue/realtime roles."""
    sources = {
        "workers/orders.js": (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders', handleOrders);\n"
        ),
        "producers/eval.js": (
            "const { Queue } = require('bullmq');\n"
            "const queue = new Queue('orders');\n"
            "eval('queue.add = fakeAdd');\n"
            "queue.add('forged', {});\n"
        ),
        "producers/with.js": (
            "const { Queue } = require('bullmq');\n"
            "let queue;\n"
            "with ({ Queue: FakeQueue }) { queue = new Queue('orders'); }\n"
            "queue.add('forged', {});\n"
        ),
        "realtime/eval.js": (
            "eval('require = fakeLoader');\n"
            "const io = require('socket.io')(server);\n"
            "io.on('connection', handler);\n"
        ),
    }
    parsed = {path: _parsed_file(path, language="javascript") for path in sources}

    runtime = discover_runtime_surfaces(parsed, sources)
    worker = next(
        task for task in runtime.tasks if task.file_path == "workers/orders.js"
    )

    assert runtime.dispatch_evidence == []
    assert worker.producer_files == []
    assert runtime.realtime_consumers == []


def test_js_non_guaranteed_writes_do_not_prove_queue_receivers() -> None:
    """Nested or conditional Queue writes cannot authenticate an outer `.add()`."""
    sources = {
        "workers/orders.js": (
            "const { Worker } = require('bullmq');\n"
            "new Worker('orders', handleOrders);\n"
        ),
        "producers/uninvoked.js": (
            "const { Queue } = require('bullmq');\n"
            "let queue = { add() {} };\n"
            "function configure() { queue = new Queue('orders'); }\n"
            "queue.add('not-an-orders-job', {});\n"
        ),
        "producers/conditional.js": (
            "const { Queue } = require('bullmq');\n"
            "let queue = { add() {} };\n"
            "if (enabled) { queue = new Queue('orders'); }\n"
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
        item for item in runtime.tasks if item.file_path == "workers/orders.js"
    )
    assert worker.producer_files == []
