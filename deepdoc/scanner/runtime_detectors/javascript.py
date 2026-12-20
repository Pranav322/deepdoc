"""Bound JS, TS and Vue runtime calls and the inactive NestJS detector."""

from __future__ import annotations

import re
from pathlib import Path

from ...parser.js_ts_parser import JsBoundCall, js_bound_calls
from ...parser.registry import language_for_extension
from ...parser.vue_parser import vue_script_inputs
from ..common import (
    DispatchEvidence,
    RealtimeConsumer,
    RuntimeScheduler,
    RuntimeTask,
)
from .shared import _dedupe_consumers, _dedupe_runtime_tasks, _dedupe_schedulers

# `new Worker(...)`, `.process(...)` and `.consume(...)` are ordinary JS/TS
# idioms - browser/Node workers and plain domain methods - so they only describe
# a queue job when that specific callee or receiver resolves, inside the same
# file, to a symbol imported from one of these libraries. A library import alone
# vouches for nothing: it left `codec.process()` and `new Worker('browser')`
# reading as background jobs next to an unrelated `bullmq` import.
# Importing a library is also not the same as using the part of it that runs
# jobs, so each rule below names the API role that consumes rather than the
# module: BullMQ's `Queue` only produces and has no `.process()`, and an AMQP
# connection is not the channel it opens. Roles come from `JsBoundCall.receiver`:
# `""` is the module's own export, and `X()`/`X().Y()` a value that bound call
# returned. Anything unlisted - another export, another shape, a value from
# another file - makes no claim.
JS_BULLMQ_MODULES = frozenset({"bullmq"})
# The single class Bull v3 and Bee-Queue construct both produces and consumes;
# Kue hands its queue out from the module instead. BullMQ is absent by design.
JS_QUEUE_INSTANCE_ROLES = {
    "bull": ("default()",),
    "bee-queue": ("default()",),
    "kue": ("createQueue()",),
}
# BullMQ's Queue only produces, while the older queue APIs can both produce and
# consume. Producer linkage accepts only these verified receiver roles.
JS_QUEUE_PRODUCER_ROLES = {"bullmq": ("Queue()",), **JS_QUEUE_INSTANCE_ROLES}
JS_AMQP_MODULES = frozenset({"amqplib", "amqp-connection-manager"})
JS_AMQP_CHANNEL_ROLE = "connect().createChannel()"
JS_AGENDA_MODULES = frozenset({"agenda", "@hokify/agenda"})
# `new Agenda(...)`, whether the constructor arrived as the module export or as
# a named `Agenda` import.
JS_AGENDA_INSTANCE_ROLES = ("default()", "Agenda()")
# `sqs-consumer` is a long-polling consumer library: `Consumer.create(...)` and
# `new Consumer(...)` both start one. Its queue URL lives in an options object,
# which bound calls do not expose, so the task is named for the library and
# carries no queue identity rather than guessing one.
JS_SQS_MODULES = frozenset({"sqs-consumer"})
JS_SCHEDULER_MODULES = frozenset({"node-cron"})
JS_REALTIME_MODULES = frozenset({"socket.io", "ws"})
JS_SOCKET_IO_INSTANCE_ROLES = ("Server()", "default()")
JS_WS_INSTANCE_ROLE = "WebSocketServer()"
JS_RUNTIME_MODULES = (
    JS_BULLMQ_MODULES
    | frozenset(JS_QUEUE_INSTANCE_ROLES)
    | JS_AMQP_MODULES
    | JS_AGENDA_MODULES
    | JS_SQS_MODULES
)
# The parser runs once per JS/TS/Vue candidate and returns only executable calls
# bound to these supported modules. Scheduler/realtime roles join the same
# evidence path so template literals and comments cannot create runtime facts.
JS_BOUND_RUNTIME_MODULES = (
    JS_RUNTIME_MODULES | JS_SCHEDULER_MODULES | JS_REALTIME_MODULES
)
# Binding cannot succeed unless the module name appears literally, and every
# fact below needs one of these call shapes. This keeps tree-sitter off files
# that were never candidates while retaining legal whitespace before `(`.
JS_EVIDENCE_TOKENS = tuple(sorted(JS_BOUND_RUNTIME_MODULES))
JS_CALL_SHAPE_RE = re.compile(
    r"\bworker\b|\bConsumer\b|\bschedule\s*\(|(?:\.\s*|\[\s*['\"])(?:process|consume|define|every|schedule|on|add)(?:['\"]\s*\])?\s*\(",
    re.IGNORECASE,
)


def _js_may_have_bound_runtime_call(content: str, lowered: str) -> bool:
    """Keep fast filtering without discarding renamed node-cron exports."""
    return bool(JS_CALL_SHAPE_RE.search(content)) or "node-cron" in lowered


def _js_str_arg(call: JsBoundCall, index: int) -> str:
    """Quoted-literal argument at `index`, or "" when it is not a literal."""
    if index >= len(call.args):
        return ""
    kind, value = call.args[index]
    return value if kind == "str" else ""


def _js_bound_runtime_calls(
    file_path: str, content: str
) -> tuple[tuple[str, JsBoundCall], ...]:
    """Bound calls from each real script scope, never merged across Vue blocks."""
    path = Path(file_path)
    is_vue = path.suffix.lower() == ".vue"
    inputs = (
        vue_script_inputs(path, content)
        if is_vue
        else ((path, content, language_for_extension(path.suffix.lower()), 1),)
    )
    found: list[tuple[str, JsBoundCall]] = []
    for script_path, source, language, _ in inputs:
        calls = js_bound_calls(script_path, source, language, JS_BOUND_RUNTIME_MODULES)
        if calls is None:
            # An invalid executable companion block means no Vue block proves runtime behavior.
            if is_vue:
                return ()
            continue
        found.extend((language, call) for call in calls)
    return tuple(found)


def _js_dispatch_evidence(file_path: str, content: str) -> list[DispatchEvidence]:
    """Literal queue enqueues proven by a bound JS/TS/Vue queue API role."""
    lowered = content.lower()
    if not any(token in lowered for token in JS_EVIDENCE_TOKENS):
        return []
    if not _js_may_have_bound_runtime_call(content, lowered):
        return []
    calls = _js_bound_runtime_calls(file_path, content)
    if not calls:
        return []
    evidence: list[DispatchEvidence] = []
    for language, call in calls:
        if (
            call.is_new
            or call.symbol != "add"
            or call.receiver not in JS_QUEUE_PRODUCER_ROLES.get(call.module, ())
        ):
            continue
        # Bull/BullMQ `.add(jobName, data)` names a job. The dispatch target is
        # instead the literal identity of its proven Queue receiver.
        queue_name = call.receiver_identity
        if queue_name:
            evidence.append(
                DispatchEvidence(
                    file_path=file_path,
                    language=language,
                    relation="queue",
                    target_aliases=(queue_name,),
                )
            )
    return evidence


def _discover_js_runtime(
    file_contents: dict[str, str],
) -> tuple[list[RuntimeTask], list[RuntimeScheduler], list[RealtimeConsumer]]:
    """Discover JS/TS/Vue runtime facts only from syntax-bound API calls."""
    tasks: list[RuntimeTask] = []
    schedulers: list[RuntimeScheduler] = []
    realtime_routes: dict[tuple[str, str], set[str]] = {}

    for file_path, content in file_contents.items():
        node_cron_count = 0
        lowered = content.lower()
        if not any(token in lowered for token in JS_EVIDENCE_TOKENS):
            continue
        if not _js_may_have_bound_runtime_call(content, lowered):
            continue

        # Fail closed without syntax nodes: raw text cannot tell executable code
        # from library examples quoted in template literals or comments.
        calls = _js_bound_runtime_calls(file_path, content)
        if not calls:
            continue

        for language, call in calls:
            if call.module in JS_SQS_MODULES and call.symbol in {"Consumer", "create"}:
                # `new Consumer(...)` constructs the poller; `Consumer.create`
                # is the factory. Neither says which queue statically.
                if (
                    call.is_new and not call.receiver and call.symbol == "Consumer"
                ) or (
                    not call.is_new
                    and call.symbol == "create"
                    and call.receiver == "Consumer"
                ):
                    tasks.append(
                        RuntimeTask(
                            name="sqs-consumer",
                            file_path=file_path,
                            runtime_kind="js_worker",
                            decorator="sqs_consumer",
                        )
                    )
                continue
            if call.is_new:
                # BullMQ names the queue in the `Worker` constructor itself.
                if (
                    call.symbol == "Worker"
                    and not call.receiver
                    and call.module in JS_BULLMQ_MODULES
                ):
                    queue_name = _js_str_arg(call, 0)
                    if queue_name:
                        tasks.append(
                            RuntimeTask(
                                name=queue_name,
                                file_path=file_path,
                                runtime_kind="js_worker",
                                decorator="Worker",
                                queue=queue_name,
                            )
                        )
                continue
            agenda_job = (
                call.module in JS_AGENDA_MODULES
                and call.receiver in JS_AGENDA_INSTANCE_ROLES
            )
            if (
                call.symbol == "process"
                and call.receiver in JS_QUEUE_INSTANCE_ROLES.get(call.module, ())
            ) or (
                call.symbol == "consume"
                and call.module in JS_AMQP_MODULES
                and call.receiver == JS_AMQP_CHANNEL_ROLE
            ):
                kind, value = call.args[0] if call.args else ("", "")
                queue_name = value if kind == "str" else ""
                tasks.append(
                    RuntimeTask(
                        name=queue_name or value or "queue-worker",
                        file_path=file_path,
                        runtime_kind="js_worker",
                        decorator="queue_process",
                        queue=queue_name,
                    )
                )
            elif agenda_job and call.symbol == "define":
                job_name = _js_str_arg(call, 0)
                if job_name:
                    tasks.append(
                        RuntimeTask(
                            name=job_name,
                            file_path=file_path,
                            runtime_kind="js_worker",
                            decorator="agenda.define",
                            queue=job_name,
                        )
                    )
            elif agenda_job and call.symbol == "every":
                cadence, job_name = _js_str_arg(call, 0), _js_str_arg(call, 1)
                if cadence and job_name:
                    schedulers.append(
                        RuntimeScheduler(
                            name=f"agenda-{job_name}",
                            file_path=file_path,
                            scheduler_type="agenda",
                            cron=cadence,
                            invoked_targets=[job_name],
                        )
                    )
            elif (
                call.module in JS_SCHEDULER_MODULES
                and call.symbol == "schedule"
                and not call.receiver
            ):
                cron = _js_str_arg(call, 0)
                if cron:
                    node_cron_count += 1
                    kind, target = call.args[1] if len(call.args) > 1 else ("", "")
                    schedulers.append(
                        RuntimeScheduler(
                            name=f"node-cron-{node_cron_count}",
                            file_path=file_path,
                            scheduler_type="node_cron",
                            cron=cron,
                            invoked_targets=[target]
                            if kind == "name" and target
                            else [],
                        )
                    )
            elif call.symbol == "on":
                event = _js_str_arg(call, 0)
                consumer_type = ""
                if (
                    call.module == "socket.io"
                    and call.receiver in JS_SOCKET_IO_INSTANCE_ROLES
                ):
                    consumer_type = "socket_io"
                elif call.module == "ws" and call.receiver == JS_WS_INSTANCE_ROLE:
                    consumer_type = "websocket"
                if event and consumer_type:
                    realtime_routes.setdefault((file_path, consumer_type), set()).add(
                        event
                    )

    consumers = [
        RealtimeConsumer(
            name=Path(file_path).stem,
            file_path=file_path,
            consumer_type=consumer_type,
            routes=sorted(routes),
            groups=[],
            auth_hints=["socket_connection"] if "connection" in routes else [],
        )
        for (file_path, consumer_type), routes in sorted(realtime_routes.items())
        if "connection" in routes
    ]
    return (
        _dedupe_runtime_tasks(tasks),
        _dedupe_schedulers(schedulers),
        _dedupe_consumers(consumers),
    )


def _discover_nestjs_runtime(file_contents: dict[str, str]) -> list[RuntimeTask]:
    tasks: list[RuntimeTask] = []
    cron_pattern = re.compile(
        r"""@Cron\s*\(\s*['"]([^'"]+)['"]\s*(?:,\s*\{[^}]*\})?\s*\)\s*\n\s*(?:async\s+)?(\w+)\s*\(""",
    )
    interval_pattern = re.compile(
        r"""@Interval\s*\(\s*(\d+)\s*\)\s*\n\s*(?:async\s+)?(\w+)\s*\(""",
    )
    timeout_pattern = re.compile(
        r"""@Timeout\s*\(\s*(\d+)\s*\)\s*\n\s*(?:async\s+)?(\w+)\s*\(""",
    )
    bull_inject_pattern = re.compile(r"""@InjectQueue\s*\(\s*['"]([^'"]+)['"]?\s*\)""")
    bull_processor_pattern = re.compile(r"""@Processor\s*\(\s*['"]([^'"]+)['"]?\s*\)""")
    bull_process_pattern = re.compile(
        r"""@Process\s*\(\s*(?:['"]([^'"]+)['"]?\s*)?\)\s*\n\s*(?:async\s+)?(\w+)\s*\(""",
    )

    for file_path, content in file_contents.items():
        if Path(file_path).suffix.lower() not in {".ts", ".js"}:
            continue
        is_nestjs = (
            "@nestjs" in content
            or "@Cron(" in content
            or "@InjectQueue(" in content
            or "@Processor(" in content
        )
        if not is_nestjs:
            continue

        for cron_expr, handler in cron_pattern.findall(content):
            tasks.append(
                RuntimeTask(
                    name=handler,
                    file_path=file_path,
                    runtime_kind="nestjs_cron",
                    triggers=[cron_expr],
                )
            )

        for interval_ms, handler in interval_pattern.findall(content):
            tasks.append(
                RuntimeTask(
                    name=handler,
                    file_path=file_path,
                    runtime_kind="nestjs_interval",
                    triggers=[f"every_{interval_ms}ms"],
                )
            )

        for timeout_ms, handler in timeout_pattern.findall(content):
            tasks.append(
                RuntimeTask(
                    name=handler,
                    file_path=file_path,
                    runtime_kind="nestjs_timeout",
                    triggers=[f"after_{timeout_ms}ms"],
                )
            )

        for queue_name in bull_inject_pattern.findall(content):
            tasks.append(
                RuntimeTask(
                    name=f"bull_queue_{queue_name}",
                    file_path=file_path,
                    runtime_kind="nestjs_bull_producer",
                    queue=queue_name,
                    triggers=["injected"],
                )
            )

        for queue_name in bull_processor_pattern.findall(content):
            tasks.append(
                RuntimeTask(
                    name=f"bull_processor_{queue_name}",
                    file_path=file_path,
                    runtime_kind="nestjs_bull_consumer",
                    queue=queue_name,
                    triggers=["queue_message"],
                )
            )

        for job_name, handler in bull_process_pattern.findall(content):
            name = job_name or handler or "unknown"
            tasks.append(
                RuntimeTask(
                    name=handler or name,
                    file_path=file_path,
                    runtime_kind="nestjs_bull_handler",
                    triggers=[f"job:{name}"],
                )
            )

    return _dedupe_runtime_tasks(tasks)
