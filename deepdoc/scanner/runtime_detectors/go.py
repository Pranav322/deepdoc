"""Translate proven Go runtime facts into tasks and schedules."""

from __future__ import annotations

from ...parser.go_parser import go_runtime_facts
from ..common import (
    RuntimeScheduler,
    RuntimeTask,
)
from .shared import _dedupe_runtime_tasks, _dedupe_schedulers


def _discover_go_runtime(
    file_contents: dict[str, str],
) -> tuple[list[RuntimeTask], list[RuntimeScheduler]]:
    """Discover only parser-proven Go goroutines and scheduler registrations."""
    tasks: list[RuntimeTask] = []
    schedulers: list[RuntimeScheduler] = []
    for file_path, content in file_contents.items():
        if not file_path.endswith(".go"):
            continue
        for fact in go_runtime_facts(content):
            if fact.kind == "goroutine":
                tasks.append(
                    RuntimeTask(
                        name=fact.target,
                        file_path=file_path,
                        runtime_kind="go_worker",
                        decorator="goroutine",
                    )
                )
                continue
            scheduler_type = fact.kind
            decorator = "cron.AddFunc" if scheduler_type == "go_cron" else "Every.Do"
            schedulers.append(
                RuntimeScheduler(
                    name=fact.target,
                    file_path=file_path,
                    scheduler_type=scheduler_type,
                    cron=fact.schedule,
                    invoked_targets=[fact.target],
                )
            )
            tasks.append(
                RuntimeTask(
                    name=fact.target,
                    file_path=file_path,
                    runtime_kind="go_worker",
                    decorator=decorator,
                    schedule_sources=[fact.schedule],
                )
            )
    return _dedupe_runtime_tasks(tasks), _dedupe_schedulers(schedulers)
