from __future__ import annotations

from pathlib import Path

from deepdoc.parser.registry import parse_file
from deepdoc.scanner import (
    discover_runtime_surfaces,
)
from deepdoc.scanner.common import (
    RuntimeScan,
    RuntimeTask,
)
from deepdoc.scanner.runtime import (
    _collect_dispatch_evidence,
    _link_runtime_evidence,
)

from .builders import _parsed_file


def test_typescript_import_equals_requires_prior_source_position() -> None:
    """`import = require` executes in source order, not as an ESM-hoisted binding."""
    sources = {
        "schedules/before.ts": (
            "cron.schedule('* * * * *', beforeJob);\n"
            "import cron = require('node-cron');\n"
        ),
        "schedules/after.ts": (
            "import cron = require('node-cron');\n"
            "cron.schedule('* * * * *', afterJob);\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="typescript") for path in sources}, sources
    )

    assert [(item.file_path, item.scheduler_type) for item in runtime.schedulers] == [
        ("schedules/after.ts", "node_cron")
    ]


def test_js_shadowed_require_is_not_runtime_evidence() -> None:
    """A local parameter named require is not Node's module loader."""
    source = (
        "function configure(require) {\n"
        "  const io = require('socket.io')(server);\n"
        "  io.on('connection', handleConnection);\n"
        "}\n"
    )
    parsed = parse_file(Path("realtime/shadowed-require.js"), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces(
        {"realtime/shadowed-require.js": parsed},
        {"realtime/shadowed-require.js": source},
    )

    assert runtime.realtime_consumers == []


def test_js_function_named_require_is_not_runtime_evidence() -> None:
    """A local hoisted function named require also shadows Node's loader."""
    source = (
        "function require(moduleName) { return () => moduleName; }\n"
        "const io = require('socket.io')(server);\n"
        "io.on('connection', handleConnection);\n"
    )
    parsed = parse_file(Path("realtime/function-require.js"), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces(
        {"realtime/function-require.js": parsed},
        {"realtime/function-require.js": source},
    )

    assert runtime.realtime_consumers == []


def test_js_scope_forms_shadow_require_before_runtime_binding() -> None:
    """All lexical forms that bind `require` suppress CommonJS runtime evidence."""
    sources = {
        "realtime/var.js": (
            "function configure() {\n"
            "  if (flag) { var require = loader; }\n"
            "  const io = require('socket.io')(server);\n"
            "  io.on('connection', handler);\n"
            "}\n"
        ),
        "realtime/var-newline.js": (
            "function configure() {\n"
            "  if (flag) { var\nrequire = loader; }\n"
            "  const io = require('socket.io')(server);\n"
            "  io.on('connection', handler);\n"
            "}\n"
        ),
        "realtime/var-tab.js": (
            "function configure() {\n"
            "  if (flag) { var\trequire = loader; }\n"
            "  const io = require('socket.io')(server);\n"
            "  io.on('connection', handler);\n"
            "}\n"
        ),
        "realtime/function-expression.js": (
            "const configure = function require() {\n"
            "  const io = require('socket.io')(server);\n"
            "  io.on('connection', handler);\n"
            "};\n"
        ),
        "realtime/class-expression.js": (
            "const Configure = class require {\n"
            "  boot() {\n"
            "    const io = require('socket.io')(server);\n"
            "    io.on('connection', handler);\n"
            "  }\n"
            "};\n"
        ),
        "realtime/import-alias.ts": (
            "import require = shim.require;\n"
            "const io = require('socket.io')(server);\n"
            "io.on('connection', handler);\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)

    assert runtime.realtime_consumers == []


def test_js_member_alias_queue_add_requires_bound_queue_role() -> None:
    """A literal enqueue is evidence only through a proven queue API role."""
    bound_path = "producers/bound.js"
    generic_path = "producers/generic.js"
    sources = {
        bound_path: (
            "const Queue = require('bullmq').Queue;\n"
            "const queue = new Queue('---');\n"
            "queue . add('---', payload);\n"
        ),
        generic_path: "const queue = getQueue();\nqueue.add('---', payload);\n",
    }
    evidence = _collect_dispatch_evidence(
        sources, {path: "javascript" for path in sources}
    )
    task = RuntimeTask(
        name="---",
        queue="---",
        file_path="workers/punctuation.js",
        runtime_kind="js_worker",
    )
    runtime = RuntimeScan(tasks=[task])

    _link_runtime_evidence(runtime, evidence, [])

    assert [
        (item.file_path, item.relation, item.target_aliases) for item in evidence
    ] == [
        (bound_path, "queue", ("---",)),
    ]
    assert task.producer_files == [bound_path]


def test_malformed_js_never_creates_runtime_evidence() -> None:
    """Tree-sitter recovery nodes cannot authenticate JS runtime APIs."""
    path = "workers/broken.js"
    source = "const { Worker } = require('bullmq');\nnew Worker('broken', handler;\n"
    parsed = parse_file(Path(path), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: source})

    assert runtime.tasks == []


def test_type_only_typescript_imports_do_not_bind_runtime_apis() -> None:
    """Erased imports cannot authenticate queue or realtime values at runtime."""
    sources = {
        "workers/type-only.ts": (
            "import type { Queue, Worker } from 'bullmq';\n"
            "const queue = new Queue('orders');\n"
            "queue.add('send-order', {});\n"
            "new Worker('orders', handleOrder);\n"
        ),
        "realtime/type-only.ts": (
            "import type { Server } from 'socket.io';\n"
            "const io = new Server(server);\n"
            "io.on('connection', handleConnection);\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)

    assert runtime.tasks == []
    assert runtime.realtime_consumers == []
    assert runtime.dispatch_evidence == []


def test_mixed_type_and_value_imports_bind_only_runtime_values() -> None:
    """A `type Queue` specifier cannot piggyback on a real `Worker` import."""
    path = "workers/mixed.ts"
    source = (
        "import { type Queue, Worker } from 'bullmq';\n"
        "const queue = new Queue('orders');\n"
        "queue.add('send-order', {});\n"
        "new Worker('orders', handleOrder);\n"
    )
    parsed = parse_file(Path(path), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: source})

    assert [(task.name, task.queue) for task in runtime.tasks] == [("orders", "orders")]
    assert runtime.dispatch_evidence == []


def test_js_aliased_node_cron_schedule_bindings_are_discovered() -> None:
    """A proven node-cron schedule export may be renamed at its binding site."""
    sources = {
        "jobs/import-alias.ts": (
            "import { schedule as later } from 'node-cron';\n"
            "later('* * * * *', importedTask);\n"
        ),
        "jobs/member-alias.js": (
            "const later = require('node-cron').schedule;\n"
            "later('*/5 * * * *', memberTask);\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)

    assert [
        (scheduler.file_path, scheduler.cron, scheduler.invoked_targets)
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "node_cron"
    ] == [
        ("jobs/import-alias.ts", "* * * * *", ["importedTask"]),
        ("jobs/member-alias.js", "*/5 * * * *", ["memberTask"]),
    ]


def test_js_destructuring_from_a_proven_default_module_binds_runtime_exports() -> None:
    """A default module binding can safely feed a renamed local export binding."""
    path = "jobs/cron-alias.ts"
    content = (
        "import cron from 'node-cron';\n"
        "const { schedule: later } = cron;\n"
        "later('* * * * *', syncReports);\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: content})

    assert [
        (item.scheduler_type, item.invoked_targets) for item in runtime.schedulers
    ] == [("node_cron", ["syncReports"])]


def test_js_static_import_bindings_are_hoisted_for_runtime_calls() -> None:
    """Static ES imports exist for the whole module, not only after their text."""
    path = "jobs/hoisted-schedule.ts"
    content = (
        "schedule('* * * * *', syncReports);\nimport { schedule } from 'node-cron';\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: content})

    assert [
        (item.scheduler_type, item.invoked_targets) for item in runtime.schedulers
    ] == [("node_cron", ["syncReports"])]


def test_typescript_import_equals_require_binds_runtime_module_exports() -> None:
    """TypeScript `import x = require()` is a runtime module binding, not only a shadow."""
    path = "jobs/import-equals.ts"
    content = (
        "import cron = require('node-cron');\n"
        "cron.schedule('* * * * *', syncReports);\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: content})

    assert [
        (item.scheduler_type, item.invoked_targets) for item in runtime.schedulers
    ] == [("node_cron", ["syncReports"])]


def test_js_named_node_cron_schedule_bindings_are_discovered() -> None:
    """Named and CommonJS-member scheduler bindings survive prefiltering."""
    sources = {
        "jobs/named.ts": (
            "import { schedule } from 'node-cron';\nschedule('* * * * *', namedTask);\n"
        ),
        "jobs/member.js": (
            "const schedule = require('node-cron').schedule;\n"
            "schedule('*/5 * * * *', memberTask);\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)

    assert [
        (scheduler.file_path, scheduler.cron, scheduler.invoked_targets)
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "node_cron"
    ] == [
        ("jobs/named.ts", "* * * * *", ["namedTask"]),
        ("jobs/member.js", "*/5 * * * *", ["memberTask"]),
    ]


def test_js_static_import_is_available_before_its_source_position() -> None:
    """A hoisted ESM import can prove a top-level preceding initializer."""
    path = "producers/orders.ts"
    source = (
        "const q = new Queue('orders');\n"
        "q.add('job', {});\n"
        "import { Queue } from 'bullmq';\n"
    )
    parsed = parse_file(Path(path), source)
    assert parsed is not None
    runtime = discover_runtime_surfaces({path: parsed}, {path: source})

    assert [
        (item.relation, item.target_aliases) for item in runtime.dispatch_evidence
    ] == [("queue", ("orders",))]
