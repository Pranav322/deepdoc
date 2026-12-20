"""Laravel queue, schedule and dispatch evidence."""

from __future__ import annotations

from pathlib import Path

from ...parser.php_parser import (
    php_class_declarations,
    php_dispatches,
    php_schedules,
)
from ..common import (
    DispatchEvidence,
    RuntimeScheduler,
    RuntimeTask,
)
from .shared import _dedupe_runtime_tasks, _dedupe_schedulers, _target_aliases


def _php_runtime_target_identities(tasks: list[RuntimeTask]) -> frozenset[str]:
    """Case-insensitive canonical PHP runtime targets, never display aliases."""
    return frozenset(
        identity.lower()
        for task in tasks
        if task.runtime_kind.startswith("laravel_")
        for identity in task.target_identities
        if identity
    )


_LARAVEL_SHOULD_QUEUE = r"Illuminate\Contracts\Queue\ShouldQueue"


def _discover_laravel_runtime(
    file_contents: dict[str, str],
) -> tuple[list[RuntimeTask], list[RuntimeScheduler]]:
    tasks: list[RuntimeTask] = []
    schedulers: list[RuntimeScheduler] = []
    declarations = [
        (file_path, declaration)
        for file_path, content in file_contents.items()
        for declaration in php_class_declarations(content)
    ]
    declarations_by_target = {
        declaration.target.lower(): declaration for _, declaration in declarations
    }
    dispatches = [
        dispatch
        for content in file_contents.values()
        for dispatch in php_dispatches(content)
    ]
    event_dispatch_targets = {
        dispatch.target.lower()
        for dispatch in dispatches
        if dispatch.relation == "event"
    }
    event_dispatch_targets.update(
        dispatch.target.lower()
        for dispatch in dispatches
        if dispatch.relation == "dispatch"
        and (declaration := declarations_by_target.get(dispatch.target.lower()))
        is not None
        and declaration.uses_dispatchable
        and not any(
            interface.strip().lstrip("\\").lower() == _LARAVEL_SHOULD_QUEUE.lower()
            for interface in declaration.interfaces
        )
    )

    for file_path, content in file_contents.items():
        for declaration in (
            declaration
            for declaration_path, declaration in declarations
            if declaration_path == file_path
        ):
            is_queued = any(
                interface.strip().lstrip("\\").lower() == _LARAVEL_SHOULD_QUEUE.lower()
                for interface in declaration.interfaces
            )
            is_listener = (
                is_queued
                and declaration.has_handle
                and declaration.handle_event.lower() in event_dispatch_targets
                and "listeners" in {part.lower() for part in Path(file_path).parts}
            )
            if is_listener:
                tasks.append(
                    RuntimeTask(
                        name=declaration.name,
                        file_path=file_path,
                        runtime_kind="laravel_listener",
                        decorator="ShouldQueue.handle",
                        queue=declaration.queue,
                        triggers=[declaration.handle_event.rsplit("\\", 1)[-1]],
                        target_identities=(declaration.target,),
                    )
                )
            elif is_queued:
                tasks.append(
                    RuntimeTask(
                        name=declaration.name,
                        file_path=file_path,
                        runtime_kind="laravel_job",
                        decorator="ShouldQueue",
                        queue=declaration.queue,
                        target_identities=(declaration.target,),
                    )
                )
        schedule_counts: dict[str, int] = {}
        for schedule in php_schedules(content):
            schedule_counts[schedule.kind] = schedule_counts.get(schedule.kind, 0) + 1
            target = schedule.target
            schedulers.append(
                RuntimeScheduler(
                    name=f"laravel-{schedule.kind}-{schedule_counts[schedule.kind]}",
                    file_path=file_path,
                    scheduler_type="laravel_schedule",
                    cron=schedule.cron,
                    invoked_targets=[target],
                )
            )

    for file_path, declaration in declarations:
        if declaration.target.lower() not in event_dispatch_targets:
            continue
        tasks.append(
            RuntimeTask(
                name=declaration.name,
                file_path=file_path,
                runtime_kind="laravel_event",
                decorator="listener_handle_type",
                target_identities=(declaration.target,),
            )
        )
    return _dedupe_runtime_tasks(tasks), _dedupe_schedulers(schedulers)


def _php_dispatch_evidence(
    file_path: str, content: str, php_runtime_targets: frozenset[str] | None
) -> list[DispatchEvidence]:
    evidence: list[DispatchEvidence] = []
    for dispatch in php_dispatches(content):
        if (
            php_runtime_targets is not None
            and dispatch.target.lower() not in php_runtime_targets
        ):
            continue
        evidence.append(
            DispatchEvidence(
                file_path=file_path,
                language="php",
                relation="direct",
                target_aliases=_target_aliases(dispatch.target),
            )
        )
    return evidence
