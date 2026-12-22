from __future__ import annotations

from pathlib import Path

from deepdoc.parser.registry import parse_file
from deepdoc.scanner import (
    discover_runtime_surfaces,
)


def test_js_scheduler_and_realtime_require_bound_executable_calls() -> None:
    """JS template text is not runtime evidence; bound calls remain evidence."""
    template_source = (
        "const prompt = `\n"
        "const cron = require('node-cron');\n"
        "cron.schedule('* * * * *', work);\n"
        "const io = require('socket.io');\n"
        "io.on('connection', socket => socket.on('message', handler));\n"
        "`;\n"
    )
    template_parsed = parse_file(Path("src/prompt.ts"), template_source)
    assert template_parsed is not None
    template_runtime = discover_runtime_surfaces(
        {"src/prompt.ts": template_parsed}, {"src/prompt.ts": template_source}
    )
    assert template_runtime.schedulers == []
    assert template_runtime.realtime_consumers == []

    sources = {
        "jobs/cron.js": (
            "const cron = require('node-cron');\n"
            "cron.schedule('*/5 * * * *', syncInventory);\n"
        ),
        "realtime/server.js": (
            "const Server = require('socket.io').Server;\n"
            "const io = new Server(server);\n"
            "io.on('connection', handler);\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file
    runtime = discover_runtime_surfaces(parsed, sources)

    assert [
        (scheduler.scheduler_type, scheduler.cron) for scheduler in runtime.schedulers
    ] == [("node_cron", "*/5 * * * *")]
    assert [
        (consumer.consumer_type, consumer.routes)
        for consumer in runtime.realtime_consumers
    ] == [("socket_io", ["connection"])]


def test_js_node_cron_schedule_names_reset_per_file() -> None:
    """Structural node-cron discovery preserves the prior per-file name scope."""
    sources = {
        "jobs/first.js": (
            "const cron = require('node-cron');\ncron.schedule('* * * * *', first);\n"
        ),
        "jobs/second.js": (
            "const cron = require('node-cron');\n"
            "cron.schedule('*/2 * * * *', second);\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)

    assert [
        (scheduler.file_path, scheduler.name) for scheduler in runtime.schedulers
    ] == [
        ("jobs/first.js", "node-cron-1"),
        ("jobs/second.js", "node-cron-1"),
    ]


def test_js_socketio_default_factory_has_bound_connection() -> None:
    """The documented Socket.IO default factory is structural evidence too."""
    source = (
        "const socketIO = require('socket.io');\n"
        "const io = socketIO(server);\n"
        "io.on('connection', handleConnection);\n"
    )
    parsed = parse_file(Path("realtime/default-factory.js"), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces(
        {"realtime/default-factory.js": parsed},
        {"realtime/default-factory.js": source},
    )

    assert [
        (consumer.consumer_type, consumer.routes)
        for consumer in runtime.realtime_consumers
    ] == [("socket_io", ["connection"])]


def test_js_socketio_direct_require_factory_has_bound_connection() -> None:
    """A direct `require('socket.io')(server)` factory remains bound evidence."""
    source = (
        "const io = require('socket.io')(server);\n"
        "io.on('connection', handleConnection);\n"
    )
    parsed = parse_file(Path("realtime/direct-factory.js"), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces(
        {"realtime/direct-factory.js": parsed},
        {"realtime/direct-factory.js": source},
    )

    assert [
        (consumer.consumer_type, consumer.routes)
        for consumer in runtime.realtime_consumers
    ] == [("socket_io", ["connection"])]
