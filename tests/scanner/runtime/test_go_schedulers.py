from __future__ import annotations

from deepdoc.scanner import (
    discover_runtime_surfaces,
)

from .builders import _parsed_file


def test_go_comments_strings_and_invalid_syntax_never_create_runtime_surfaces() -> None:
    """Go runtime facts require complete Go AST nodes, never source text markers."""
    path = "cmd/worker/main.go"
    source = (
        "package main\n\n"
        "// go forgedComment()\n"
        'var prompt = "go forgedString()"\n'
        "func broken( {\n"
    )
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="go")}, {path: source}
    )

    assert [task for task in runtime.tasks if task.runtime_kind == "go_worker"] == []
    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type in {"go_cron", "go_schedule"}
    ] == []


def test_go_generic_scheduler_method_names_create_no_runtime_surfaces() -> None:
    """Local APIs named `AddFunc`/`Every().Do()` are not scheduler proof."""
    path = "internal/faux.go"
    source = (
        "package internal\n\n"
        "type Faux struct{}\n"
        "func (Faux) AddFunc(string, func()) {}\n"
        "func (Faux) Every(int) Faux { return Faux{} }\n"
        "func (Faux) Do(func()) {}\n"
        "func task() {}\n"
        "func boot() {\n"
        "    var fake Faux\n"
        '    fake.AddFunc("* * * * *", task)\n'
        "    fake.Every(5).Do(task)\n"
        "}\n"
    )
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="go")}, {path: source}
    )

    assert [task for task in runtime.tasks if task.runtime_kind == "go_worker"] == []
    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type in {"go_cron", "go_schedule"}
    ] == []


def test_go_shadowed_or_reassigned_scheduler_bindings_create_no_facts() -> None:
    """A local import shadow or later receiver write revokes scheduler proof."""
    sources = {
        "internal/shadow.go": (
            "package internal\n"
            'import cron "github.com/robfig/cron/v3"\n'
            "type Faux struct{}\n"
            "func (Faux) AddFunc(string, func()) {}\n"
            "func task() {}\n"
            "func boot() {\n"
            "    cron := Faux{}\n"
            '    cron.AddFunc("@every 1m", task)\n'
            "}\n"
        ),
        "internal/reassigned.go": (
            "package internal\n"
            'import cron "github.com/robfig/cron/v3"\n'
            "type Scheduler interface { AddFunc(string, func()) }\n"
            "type Faux struct{}\n"
            "func (Faux) AddFunc(string, func()) {}\n"
            "func task() {}\n"
            "func boot() {\n"
            "    var c Scheduler = cron.New()\n"
            "    c = Faux{}\n"
            '    c.AddFunc("@every 1m", task)\n'
            "}\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="go") for path in sources}, sources
    )

    assert [task for task in runtime.tasks if task.runtime_kind == "go_worker"] == []
    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type in {"go_cron", "go_schedule"}
    ] == []


def test_go_inner_block_scheduler_binding_cannot_escape_its_scope() -> None:
    """A scheduler receiver declared in an inner block is undefined outside it."""
    path = "internal/escaped_scope.go"
    source = (
        "package internal\n"
        'import cron "github.com/robfig/cron/v3"\n'
        "func task() {}\n"
        "func boot() {\n"
        "    { c := cron.New(); _ = c }\n"
        '    c.AddFunc("@every 1m", task)\n'
        "}\n"
    )
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="go")}, {path: source}
    )

    assert [task for task in runtime.tasks if task.runtime_kind == "go_worker"] == []
    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type in {"go_cron", "go_schedule"}
    ] == []


def test_go_nested_assignment_revokes_outer_scheduler_receiver() -> None:
    """An ordinary nested assignment mutates, rather than shadows, an outer receiver."""
    sources = {
        "internal/block_assignment.go": (
            "package internal\n"
            'import cron "github.com/robfig/cron/v3"\n'
            "type Scheduler interface { AddFunc(string, func()) }\n"
            "type Faux struct{}\n"
            "func (Faux) AddFunc(string, func()) {}\n"
            "func task() {}\n"
            "func boot() {\n"
            "    var c Scheduler = cron.New()\n"
            "    { c = Faux{} }\n"
            '    c.AddFunc("@every 1m", task)\n'
            "}\n"
        ),
        "internal/closure_assignment.go": (
            "package internal\n"
            'import cron "github.com/robfig/cron/v3"\n'
            "type Scheduler interface { AddFunc(string, func()) }\n"
            "type Faux struct{}\n"
            "func (Faux) AddFunc(string, func()) {}\n"
            "func task() {}\n"
            "func boot() {\n"
            "    var c Scheduler = cron.New()\n"
            "    func() { c = Faux{} }()\n"
            '    c.AddFunc("@every 1m", task)\n'
            "}\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="go") for path in sources}, sources
    )

    assert [task for task in runtime.tasks if task.runtime_kind == "go_worker"] == []
    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type in {"go_cron", "go_schedule"}
    ] == []
