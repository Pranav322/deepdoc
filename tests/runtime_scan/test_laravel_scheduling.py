from __future__ import annotations

from deepdoc.scanner import (
    discover_runtime_surfaces,
)

from .builders import _parsed_file


def test_php_non_laravel_shouldqueue_interface_cannot_create_job() -> None:
    """A matching terminal interface name is not Laravel framework proof."""
    path = "app/Worker.php"
    source = (
        "<?php\nnamespace Vendor;\nclass Worker implements Contracts\\ShouldQueue {}\n"
    )
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="php")}, {path: source}
    )

    assert [task for task in runtime.tasks if task.runtime_kind == "laravel_job"] == []


def test_php_shouldqueue_job_with_typed_service_handle_is_not_listener() -> None:
    """A queued job dependency is not proof that its `handle()` receives an event."""
    path = "app/Jobs/Archive.php"
    source = (
        "<?php\n"
        "use Illuminate\\Contracts\\Queue\\ShouldQueue;\n"
        "class Archive implements ShouldQueue {\n"
        "    public function handle(Mailer $mailer) {}\n"
        "}\n"
    )
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="php")}, {path: source}
    )

    assert [
        (task.name, task.runtime_kind, task.triggers)
        for task in runtime.tasks
        if task.name == "Archive"
    ] == [("Archive", "laravel_job", [])]


def test_php_unbound_schedule_parameter_cannot_create_laravel_scheduler() -> None:
    """A generic PHP parameter named `$schedule` is not Laravel proof."""
    path = "app/Schedule.php"
    source = "<?php\nfunction run($schedule) { $schedule->command('not:laravel')->daily(); }\n"
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="php")}, {path: source}
    )

    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "laravel_schedule"
    ] == []


def test_php_reassigned_or_closure_shadowed_schedule_cannot_create_scheduler() -> None:
    """Only the original typed Laravel `$schedule` parameter is trusted."""
    sources = {
        "app/Console/ReassignedKernel.php": (
            "<?php\n"
            "use Illuminate\\Console\\Scheduling\\Schedule;\n"
            "use Illuminate\\Foundation\\Console\\Kernel as ConsoleKernel;\n"
            "class Kernel extends ConsoleKernel {\n"
            "    protected function schedule(Schedule $schedule): void {\n"
            "        $schedule = new FakeScheduler();\n"
            "        $schedule->command('forged:run')->daily();\n"
            "    }\n"
            "}\n"
        ),
        "app/Console/ClosureKernel.php": (
            "<?php\n"
            "use Illuminate\\Console\\Scheduling\\Schedule;\n"
            "use Illuminate\\Foundation\\Console\\Kernel as ConsoleKernel;\n"
            "class Kernel extends ConsoleKernel {\n"
            "    protected function schedule(Schedule $schedule): void {\n"
            "        (function ($schedule) {\n"
            "            $schedule->command('forged:closure')->daily();\n"
            "        })(new FakeScheduler());\n"
            "    }\n"
            "}\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="php") for path in sources}, sources
    )

    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "laravel_schedule"
    ] == []


def test_php_reference_rebound_schedule_cannot_create_scheduler() -> None:
    """A by-reference rebind replaces the trusted Schedule parameter binding."""
    path = "app/Console/ReferenceKernel.php"
    source = (
        "<?php\n"
        "use Illuminate\\Console\\Scheduling\\Schedule;\n"
        "use Illuminate\\Foundation\\Console\\Kernel as ConsoleKernel;\n"
        "class Kernel extends ConsoleKernel {\n"
        "    protected function schedule(Schedule $schedule): void {\n"
        "        $other = new FakeScheduler();\n"
        "        $schedule =& $other;\n"
        "        $schedule->command('forged:reference')->daily();\n"
        "    }\n"
        "}\n"
    )
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="php")}, {path: source}
    )

    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "laravel_schedule"
    ] == []


def test_php_by_reference_closure_invocation_revokes_schedule_binding() -> None:
    """An invoked closure capturing `&$schedule` mutates the outer binding."""
    path = "app/Console/IifeKernel.php"
    source = (
        "<?php\n"
        "use Illuminate\\Console\\Scheduling\\Schedule;\n"
        "use Illuminate\\Foundation\\Console\\Kernel as ConsoleKernel;\n"
        "class Kernel extends ConsoleKernel {\n"
        "    protected function schedule(Schedule $schedule): void {\n"
        "        (function () use (&$schedule) {\n"
        "            $schedule = new FakeScheduler();\n"
        "        })();\n"
        "        $schedule->command('forged:iife')->daily();\n"
        "    }\n"
        "}\n"
    )
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="php")}, {path: source}
    )

    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "laravel_schedule"
    ] == []


def test_php_by_value_closure_invocation_preserves_schedule_binding() -> None:
    """A by-value capture cannot rebind the caller's Schedule parameter."""
    path = "app/Console/ByValueKernel.php"
    source = (
        "<?php\n"
        "use Illuminate\\Console\\Scheduling\\Schedule;\n"
        "use Illuminate\\Foundation\\Console\\Kernel as ConsoleKernel;\n"
        "class Kernel extends ConsoleKernel {\n"
        "    protected function schedule(Schedule $schedule): void {\n"
        "        (function () use ($schedule) {\n"
        "            $schedule = new FakeScheduler();\n"
        "        })();\n"
        '        $schedule->command("orders:sync")->daily();\n'
        "    }\n"
        "}\n"
    )
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="php")}, {path: source}
    )

    laravel = [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "laravel_schedule"
    ]
    assert len(laravel) == 1
    assert laravel[0].invoked_targets == ["orders:sync"]


def test_php_destructured_schedule_rebind_cannot_create_scheduler() -> None:
    """Destructuring assignment replaces the trusted Schedule parameter binding."""
    path = "app/Console/DestructuredKernel.php"
    source = (
        "<?php\n"
        "use Illuminate\\Console\\Scheduling\\Schedule;\n"
        "use Illuminate\\Foundation\\Console\\Kernel as ConsoleKernel;\n"
        "class Kernel extends ConsoleKernel {\n"
        "    protected function schedule(Schedule $schedule): void {\n"
        "        [$schedule] = [new FakeScheduler()];\n"
        "        $schedule->command('forged:destructure')->daily();\n"
        "    }\n"
        "}\n"
    )
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="php")}, {path: source}
    )

    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "laravel_schedule"
    ] == []


def test_php_foreach_schedule_rebind_cannot_create_scheduler() -> None:
    """A foreach value variable replaces the typed Schedule parameter binding."""
    path = "app/Console/ForeachKernel.php"
    source = (
        "<?php\n"
        "use Illuminate\\Console\\Scheduling\\Schedule;\n"
        "use Illuminate\\Foundation\\Console\\Kernel as ConsoleKernel;\n"
        "class Kernel extends ConsoleKernel {\n"
        "    protected function schedule(Schedule $schedule): void {\n"
        "        foreach ([new FakeScheduler()] as $schedule) {}\n"
        "        $schedule->command('forged:foreach')->daily();\n"
        "    }\n"
        "}\n"
    )
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="php")}, {path: source}
    )

    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "laravel_schedule"
    ] == []


def test_php_condition_only_schedule_chain_creates_no_scheduler() -> None:
    """A Laravel conditional modifier is not a scheduling cadence."""
    path = "app/Console/Kernel.php"
    source = (
        "<?php\n"
        "use Illuminate\\Console\\Scheduling\\Schedule;\n"
        "use Illuminate\\Foundation\\Console\\Kernel as ConsoleKernel;\n"
        "class Kernel extends ConsoleKernel {\n"
        "    protected function schedule(Schedule $schedule): void {\n"
        "        $schedule->command('orders:sync')->when(fn () => true);\n"
        "    }\n"
        "}\n"
    )
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="php")}, {path: source}
    )

    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "laravel_schedule"
    ] == []


def test_php_static_double_quoted_schedule_command_is_preserved() -> None:
    """A static double quote is evidence; interpolation remains dynamic and inert."""
    sources = {
        "app/Console/StaticKernel.php": (
            "<?php\n"
            "use Illuminate\\Console\\Scheduling\\Schedule;\n"
            "use Illuminate\\Foundation\\Console\\Kernel as ConsoleKernel;\n"
            "class Kernel extends ConsoleKernel {\n"
            "    protected function schedule(Schedule $schedule): void {\n"
            '        $schedule->command("orders:sync")->daily();\n'
            "    }\n"
            "}\n"
        ),
        "app/Console/DynamicKernel.php": (
            "<?php\n"
            "use Illuminate\\Console\\Scheduling\\Schedule;\n"
            "use Illuminate\\Foundation\\Console\\Kernel as ConsoleKernel;\n"
            "class Kernel extends ConsoleKernel {\n"
            "    protected function schedule(Schedule $schedule): void {\n"
            '        $schedule->command("orders:$name")->daily();\n'
            "    }\n"
            "}\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="php") for path in sources}, sources
    )

    assert [
        (scheduler.file_path, scheduler.invoked_targets, scheduler.cron)
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "laravel_schedule"
    ] == [("app/Console/StaticKernel.php", ["orders:sync"], "daily")]


def test_php_canonical_scheduled_job_target_links_its_endpoint() -> None:
    """Laravel job scheduling preserves the parser-proven FQCN for linking."""
    job_path = "app/Jobs/SyncOrders.php"
    kernel_path = "app/Console/Kernel.php"
    controller_path = "app/Http/OrderController.php"
    sources = {
        job_path: (
            "<?php\n"
            "namespace App\\Jobs;\n"
            "use Illuminate\\Contracts\\Queue\\ShouldQueue;\n"
            "class SyncOrders implements ShouldQueue {}\n"
        ),
        kernel_path: (
            "<?php\n"
            "namespace App\\Console;\n"
            "use App\\Jobs\\SyncOrders;\n"
            "use Illuminate\\Console\\Scheduling\\Schedule;\n"
            "use Illuminate\\Foundation\\Console\\Kernel as ConsoleKernel;\n"
            "class Kernel extends ConsoleKernel {\n"
            "    protected function schedule(Schedule $schedule): void {\n"
            "        $schedule->job(new SyncOrders())->daily();\n"
            "    }\n"
            "}\n"
        ),
        controller_path: (
            "<?php\n"
            "namespace App\\Http;\n"
            "use App\\Jobs\\SyncOrders;\n"
            "dispatch(new SyncOrders());\n"
        ),
    }
    parsed = {path: _parsed_file(path, language="php") for path in sources}
    runtime = discover_runtime_surfaces(
        parsed,
        sources,
        api_endpoints=[
            {
                "method": "POST",
                "path": "/orders/sync",
                "file": controller_path,
                "handler_file": controller_path,
                "route_file": controller_path,
            }
        ],
    )
    scheduler = next(
        item for item in runtime.schedulers if item.scheduler_type == "laravel_schedule"
    )

    assert scheduler.invoked_targets == [r"App\Jobs\SyncOrders"]
    assert scheduler.linked_endpoints == ["POST /orders/sync"]
    assert runtime.scan_stats["link_scheduler_checks"] == 1


def test_php_listener_path_and_handle_without_laravel_role_create_no_listener() -> None:
    """Directory conventions and a method spelling are not Laravel evidence."""
    path = "app/Listeners/Fake.php"
    source = "<?php\nclass Fake { public function handle(Event $event) {} }\n"
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="php")}, {path: source}
    )

    assert [
        task for task in runtime.tasks if task.runtime_kind == "laravel_listener"
    ] == []


def test_php_event_path_without_role_proof_creates_no_event() -> None:
    """A class in an Events directory is not itself Laravel event evidence."""
    path = "app/Events/Fake.php"
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path, language="php")},
        {path: "<?php\nclass Fake {}\n"},
    )

    assert [
        task for task in runtime.tasks if task.runtime_kind == "laravel_event"
    ] == []


def test_laravel_comments_strings_and_invalid_php_never_create_runtime_surfaces() -> (
    None
):
    """Laravel facts require complete PHP syntax nodes, never raw source text."""
    sources = {
        "app/Jobs/comment.php": "<?php\n// class CommentJob implements ShouldQueue\n",
        "app/Jobs/string.php": (
            "<?php\n$example = 'class StringJob implements ShouldQueue';\n"
        ),
        "app/Jobs/broken.php": "<?php\nclass BrokenJob implements ShouldQueue {\n",
        "app/Console/Kernel.php": (
            "<?php\n// $schedule->command('fake:run')->daily();\n"
        ),
    }
    parsed = {path: _parsed_file(path, language="php") for path in sources}

    runtime = discover_runtime_surfaces(
        parsed,
        sources,
        api_endpoints=[
            {"method": "POST", "path": "/fake", "file": "app/Console/Kernel.php"}
        ],
    )

    assert [
        task for task in runtime.tasks if task.runtime_kind.startswith("laravel_")
    ] == []
    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "laravel_schedule"
    ] == []
