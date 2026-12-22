from __future__ import annotations

from pathlib import Path

from deepdoc.parser import js_ts_parser
from deepdoc.parser.registry import parse_file
from deepdoc.scanner import (
    discover_runtime_surfaces,
)

from .builders import _parsed_file


def test_generic_js_process_and_consume_are_not_queue_workers() -> None:
    """`.process(`/`.consume(` are ordinary method names without a queue import."""
    parsed_files = {
        "src/vs/base/browser/ui/tree/compressedObjectTreeModel.ts": _parsed_file(
            "src/vs/base/browser/ui/tree/compressedObjectTreeModel.ts",
            language="typescript",
        ),
    }
    file_contents = {
        "src/vs/base/browser/ui/tree/compressedObjectTreeModel.ts": (
            "import { Iterable } from '../../../common/iterator.js';\n"
            "export function build(nodes, lineProcessor, replyProcessor) {\n"
            "    Iterable.consume(nodes, 1);\n"
            "    lineProcessor.process(line, context);\n"
            "    return replyProcessor.process(reply);\n"
            "}\n"
        ),
    }

    runtime = discover_runtime_surfaces(parsed_files, file_contents)

    assert [task for task in runtime.tasks if task.runtime_kind == "js_worker"] == []

    # Same `.consume(` shape, but the file really is a broker consumer.
    parsed_files["src/jobs/orderConsumer.ts"] = _parsed_file(
        "src/jobs/orderConsumer.ts", language="typescript"
    )
    file_contents["src/jobs/orderConsumer.ts"] = (
        "import amqplib from 'amqplib';\n"
        "const channel = await (await amqplib.connect(url)).createChannel();\n"
        "channel.consume('orders-sync', handleOrder);\n"
    )

    runtime = discover_runtime_surfaces(parsed_files, file_contents)

    assert [
        task.name for task in runtime.tasks if task.runtime_kind == "js_worker"
    ] == ["orders-sync"]


def test_generic_js_new_worker_is_not_a_queue_worker() -> None:
    """A browser/Node `new Worker(...)` is not a queue job without a queue import."""
    parsed_files = {
        "src/vs/editor/common/services/editorWorkerService.ts": _parsed_file(
            "src/vs/editor/common/services/editorWorkerService.ts",
            language="typescript",
        ),
    }
    file_contents = {
        "src/vs/editor/common/services/editorWorkerService.ts": (
            "import { URI } from '../../../base/common/uri.js';\n"
            "const worker = new Worker('vs/editor/common/services/editorSimpleWorker');\n"
            "worker.postMessage({ type: 'init' });\n"
        ),
    }

    runtime = discover_runtime_surfaces(parsed_files, file_contents)

    assert [task for task in runtime.tasks if task.runtime_kind == "js_worker"] == []


def test_agenda_jobs_need_agenda_evidence() -> None:
    """`agenda.define(...)` only counts when the file really uses Agenda."""
    coincidence = {
        "src/vs/workbench/contrib/notes/browser/agendaView.ts": (
            "const agenda = this.buildAgenda();\n"
            "agenda.define('nightly-report', view => view.render());\n"
            "agenda.every('5 minutes', 'nightly-report');\n"
        ),
    }
    real = {
        "src/jobs/reports.ts": (
            "import Agenda from 'agenda';\n"
            "const agenda = new Agenda({ db: { address: process.env.MONGO_URL } });\n"
            "agenda.define('nightly-report', async () => {});\n"
            "agenda.every('5 minutes', 'nightly-report');\n"
        ),
    }
    parsed = {
        path: _parsed_file(path, language="typescript")
        for path in (*coincidence, *real)
    }

    noise = discover_runtime_surfaces(parsed, coincidence)
    assert [task for task in noise.tasks if task.runtime_kind == "js_worker"] == []
    assert [s for s in noise.schedulers if s.scheduler_type == "agenda"] == []

    detected = discover_runtime_surfaces(parsed, real)
    assert [
        task.name for task in detected.tasks if task.runtime_kind == "js_worker"
    ] == ["nightly-report"]
    assert [s.scheduler_type for s in detected.schedulers] == ["agenda"]


def test_unbound_queue_receivers_are_not_queue_jobs() -> None:
    """A real queue import does not make every same-file call a queue job."""
    path = "src/media/codec.ts"
    content = (
        'import { Queue } from "bullmq";\n'
        'const realQueue = new Queue("real");\n'
        "const codec = { process(_name: string) {} };\n"
        'codec.process("not-a-queue-job");\n'
        'const webWorker = new Worker("browser-worker");\n'
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: content})

    assert [task for task in runtime.tasks if task.runtime_kind == "js_worker"] == []


def test_bullmq_worker_alias_binds_but_a_shadowed_worker_does_not() -> None:
    """The bound alias is the queue job; a nested rebinding of it is not."""
    path = "src/jobs/orders.ts"
    content = (
        'import { Worker as BullWorker } from "bullmq";\n'
        'new BullWorker("orders", handler);\n'
        "export function spawn(BullWorker: typeof globalThis.Worker) {\n"
        '    return new BullWorker("browser-worker");\n'
        "}\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: content})

    assert [
        task.name for task in runtime.tasks if task.runtime_kind == "js_worker"
    ] == ["orders"]


def test_queue_and_agenda_instances_bind_by_symbol_not_by_variable_name() -> None:
    """Binding follows the constructor, so the variable may be named anything."""
    files = {
        "src/jobs/emails.ts": (
            'import Bull from "bull";\n'
            'const mailer = new Bull("emails");\n'
            'mailer.process("send-digest", handleDigest);\n'
        ),
        "src/jobs/reports.ts": (
            'import Agenda from "agenda";\n'
            "const jobs = new Agenda({ db: { address: url } });\n"
            "jobs.define('nightly-report', async () => {});\n"
            "jobs.every('5 minutes', 'nightly-report');\n"
        ),
    }
    parsed = {path: _parsed_file(path, language="typescript") for path in files}

    runtime = discover_runtime_surfaces(parsed, files)

    assert sorted(
        task.name for task in runtime.tasks if task.runtime_kind == "js_worker"
    ) == ["nightly-report", "send-digest"]
    assert [s.scheduler_type for s in runtime.schedulers] == ["agenda"]


def test_agenda_constructor_without_an_agenda_import_is_not_a_job() -> None:
    """`new Agenda()` only binds when the constructor came from the library."""
    path = "src/ui/calendar/agendaView.ts"
    content = (
        "import { View } from './view.js';\n"
        "const agenda = new Agenda();\n"
        "agenda.define('nightly-report', view => view.render());\n"
        "agenda.every('5 minutes', 'nightly-report');\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: content})

    assert [task for task in runtime.tasks if task.runtime_kind == "js_worker"] == []
    assert [s for s in runtime.schedulers if s.scheduler_type == "agenda"] == []


def test_uninvoked_broker_function_cannot_create_worker() -> None:
    """An uninvoked exported broker function is not runtime execution evidence."""
    path = "src/jobs/orderChannel.ts"
    content = (
        'import amqplib from "amqplib";\n'
        "export async function boot() {\n"
        "    const channel = await (await amqplib.connect(url)).createChannel();\n"
        '    channel.consume("orders-sync", handleOrder);\n'
        "}\n"
        "export function drain(channel: LocalChannel) {\n"
        '    channel.consume("not-a-broker-queue", noop);\n'
        "}\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: content})

    assert [
        task.name for task in runtime.tasks if task.runtime_kind == "js_worker"
    ] == []


def test_template_literal_prompt_examples_are_not_queue_workers() -> None:
    """Queue code quoted inside a prompt template literal never executes."""
    path = "src/prompts/worker_examples.ts"
    content = (
        "export const WORKER_PROMPT = `\n"
        '  import { Worker } from "bullmq";\n'
        '  new Worker("fake-example", async job => job);\n'
        '  queue.process("also-fake", handler);\n'
        "`;\n"
        "export function buildPrompt(): string {\n"
        "    return WORKER_PROMPT;\n"
        "}\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None and parsed.language == "typescript"

    runtime = discover_runtime_surfaces({path: parsed}, {path: content})

    assert [task for task in runtime.tasks if task.runtime_kind == "js_worker"] == []


def test_real_queue_import_with_embedded_example_emits_no_fake_workers() -> None:
    """A genuine bullmq import does not make quoted example calls real jobs."""
    path = "src/prompts/queue_examples.ts"
    content = (
        'import { Queue } from "bullmq";\n'
        'const realQueue = new Queue("real");\n'
        "export const EXAMPLE = `\n"
        '  new Worker("fake-example", async job => job);\n'
        '  queue.process("also-fake", handler);\n'
        "`;\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: content})

    assert [task for task in runtime.tasks if task.runtime_kind == "js_worker"] == []


def _js_worker_names(path: str, content: str) -> list[str]:
    parsed = parse_file(Path(path), content)
    assert parsed is not None
    runtime = discover_runtime_surfaces({path: parsed}, {path: content})
    return [task.name for task in runtime.tasks if task.runtime_kind == "js_worker"]


def test_bullmq_queue_is_producer_only_and_never_a_consumer() -> None:
    """BullMQ splits producer from consumer: only `Worker` consumes."""
    assert (
        _js_worker_names(
            "src/jobs/emails.ts",
            'import { Queue } from "bullmq";\n'
            'new Queue("emails").process("send-digest", handleDigest);\n'
            'const queue = new Queue("reports");\n'
            'queue.process("nightly-report", buildReport);\n'
            "queue.add('send-digest', {});\n",
        )
        == []
    )
    # The same file's `Worker` is the real consumer role.
    assert _js_worker_names(
        "src/jobs/both.ts",
        'import { Queue, Worker } from "bullmq";\n'
        'const queue = new Queue("emails");\n'
        'queue.process("not-a-job", handleDigest);\n'
        'new Worker("send-digest", handleDigest);\n',
    ) == ["send-digest"]


def test_amqp_consume_needs_the_connect_create_channel_role() -> None:
    """Only a channel consumes; other amqplib-derived values do not."""
    assert (
        _js_worker_names(
            "src/jobs/orders.ts",
            'import amqplib from "amqplib";\n'
            'amqplib.createCodec().consume("orders-sync", handleOrder);\n'
            "const connection = await amqplib.connect(url);\n"
            'connection.consume("orders-direct", handleOrder);\n',
        )
        == []
    )
    assert _js_worker_names(
        "src/jobs/channel.ts",
        'import * as amqp from "amqplib";\n'
        "const connection = await amqp.connect(url);\n"
        "const channel = await connection.createChannel();\n"
        'channel.consume("orders-sync", handleOrder);\n',
    ) == ["orders-sync"]


def test_agenda_jobs_need_the_agenda_constructor_role() -> None:
    """Any other `agenda` export is not a job scheduler instance."""
    assert (
        _js_worker_names(
            "src/jobs/plainJob.ts",
            'import { Job } from "agenda";\n'
            "const job = new Job({});\n"
            "job.define('nightly-report', buildReport);\n",
        )
        == []
    )
    path = "src/jobs/reports.ts"
    content = (
        'import { Agenda } from "@hokify/agenda";\n'
        "const jobs = new Agenda({ db: { address: url } });\n"
        "jobs.define('nightly-report', buildReport);\n"
        "jobs.every('5 minutes', 'nightly-report');\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None
    runtime = discover_runtime_surfaces({path: parsed}, {path: content})
    assert [t.name for t in runtime.tasks if t.runtime_kind == "js_worker"] == [
        "nightly-report"
    ]
    assert [s.scheduler_type for s in runtime.schedulers] == ["agenda"]


def test_bull_legacy_queue_process_is_a_consumer() -> None:
    """Bull v3 has one class: the instance both produces and consumes."""
    assert _js_worker_names(
        "src/jobs/legacy.js",
        "const Bull = require('bull');\n"
        "const emails = new Bull('emails');\n"
        "emails.process('send-digest', handleDigest);\n",
    ) == ["send-digest"]


def test_queue_roles_follow_aliases_but_not_unrelated_receivers() -> None:
    """The role travels with the bound symbol, whatever it is renamed to."""
    assert _js_worker_names(
        "src/jobs/aliased.ts",
        'import * as bullmq from "bullmq";\n'
        'const { Worker: QueueWorker } = require("bullmq");\n'
        'new bullmq.Worker("orders-sync", handleOrder);\n'
        'new QueueWorker("orders-retry", handleRetry);\n'
        'new bullmq.Queue("emails").process("not-a-job", handleDigest);\n',
    ) == ["orders-sync", "orders-retry"]


def test_unmodelled_queue_apis_fail_closed() -> None:
    """A real library value with an unmapped API shape makes no claim."""
    assert _js_worker_names(
        "src/jobs/unmapped.ts",
        'import { Worker, Queue } from "bullmq";\n'
        'const worker = new Worker("orders-sync", handleOrder);\n'
        'worker.getQueue().process("derived-job", handleOrder);\n'
        'Queue.prototype.process.call(queue, "reflected-job", handleOrder);\n',
    ) == ["orders-sync"]


def test_js_runtime_fails_closed_without_tree_sitter(monkeypatch) -> None:
    """No syntax nodes means no evidence - never fall back to raw text."""
    monkeypatch.setattr(js_ts_parser, "_TS_AVAILABLE", False)
    path = "workers/orders.js"
    content = (
        "const { Worker } = require('bullmq');\n"
        "new Worker('orders-sync', async job => syncOrders(job));\n"
    )

    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="javascript")}, {path: content}
    )

    assert [task for task in runtime.tasks if task.runtime_kind == "js_worker"] == []


def test_js_queue_worker_accepts_whitespace_before_process_call() -> None:
    """A real bound Bull call remains valid with whitespace before `(`."""
    source = (
        "const Bull = require('bull');\n"
        "const queue = new Bull('emails');\n"
        "queue.process ('send-digest', handler);\n"
    )
    parsed = parse_file(Path("workers/email.js"), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces(
        {"workers/email.js": parsed}, {"workers/email.js": source}
    )

    assert [(task.name, task.runtime_kind, task.queue) for task in runtime.tasks] == [
        ("send-digest", "js_worker", "send-digest")
    ]


def test_js_queue_evidence_uses_bound_constructor_queue_identity() -> None:
    """Queue producer evidence uses Queue's name, not BullMQ's job name."""
    producer = "producers/email.js"
    sources = {
        producer: (
            "const Queue = require('bullmq').Queue;\n"
            "const queue = new Queue('email-events');\n"
            "queue.add('send-digest', {});\n"
        ),
        "producers/dynamic.js": (
            "const Queue = require('bullmq').Queue;\n"
            "const queue = new Queue(queueName);\n"
            "queue.add('send-digest', {});\n"
        ),
        "workers/email.js": (
            "const Worker = require('bullmq').Worker;\n"
            "new Worker('email-events', handleEmail);\n"
        ),
        "workers/job.js": (
            "const Worker = require('bullmq').Worker;\n"
            "new Worker('send-digest', handleDigest);\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)
    workers = {
        task.queue: task for task in runtime.tasks if task.runtime_kind == "js_worker"
    }

    assert [
        (item.file_path, item.target_aliases) for item in runtime.dispatch_evidence
    ] == [(producer, ("email-events",))]
    assert workers["email-events"].producer_files == [producer]
    assert workers["send-digest"].producer_files == []
