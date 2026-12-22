from __future__ import annotations

from pathlib import Path

from deepdoc.parser.php_parser import php_dispatches
from deepdoc.parser.registry import parse_file
from deepdoc.scanner import (
    discover_runtime_surfaces,
)
from deepdoc.scanner.common import (
    DispatchEvidence,
    RuntimeScan,
    RuntimeTask,
)
from deepdoc.scanner.runtime import (
    _collect_dispatch_evidence,
    _link_runtime_evidence,
)

from .builders import _parsed_file


def test_qualified_laravel_dispatch_keeps_its_producer_link() -> None:
    """Exact indexes must retain valid qualified PHP class dispatches."""
    task = RuntimeTask(
        name=r"App\Jobs\SyncOrders",
        file_path="app/Jobs/SyncOrders.php",
        runtime_kind="laravel_job",
        target_identities=(r"App\Jobs\SyncOrders",),
    )
    evidence = _collect_dispatch_evidence(
        {
            "app/Http/OrderController.php": "<?php\ndispatch(new App\\Jobs\\SyncOrders($order));\n"
        },
        {"app/Http/OrderController.php": "php"},
    )
    _link_runtime_evidence(RuntimeScan(tasks=[task]), evidence, [])
    assert task.producer_files == ["app/Http/OrderController.php"]


def test_php_same_file_duplicate_short_names_keep_distinct_canonical_tasks() -> None:
    """Laravel task dedupe must never collapse parser-proven FQCN identities."""
    task_path = "app/Jobs/MultipleSends.php"
    producer_path = "app/Http/SendController.php"
    sources = {
        task_path: (
            "<?php\n"
            "namespace App\\Jobs;\n"
            "use Illuminate\\Contracts\\Queue\\ShouldQueue;\n"
            "class Send implements ShouldQueue {}\n"
            "namespace Billing\\Events;\n"
            "use Illuminate\\Contracts\\Queue\\ShouldQueue;\n"
            "class Send implements ShouldQueue {}\n"
        ),
        producer_path: "<?php\n\\Billing\\Events\\Send::dispatch($event);\n",
    }
    parsed = {
        task_path: _parsed_file(task_path, language="php"),
        producer_path: _parsed_file(producer_path, language="php"),
    }

    runtime = discover_runtime_surfaces(parsed, sources)
    jobs = [task for task in runtime.tasks if task.runtime_kind == "laravel_job"]
    by_identity = {task.target_identities[0]: task for task in jobs}

    assert sorted(by_identity) == [r"App\Jobs\Send", r"Billing\Events\Send"]
    assert by_identity[r"App\Jobs\Send"].producer_files == []
    assert by_identity[r"Billing\Events\Send"].producer_files == [producer_path]


def test_php_dispatch_evidence_links_fqcn_and_short_discovered_targets() -> None:
    """Structural PHP dispatches normalize leading-root and short-name aliases."""
    path = "app/Http/OrderController.php"
    source = """<?php
    \\App\\Jobs\\SyncOrders::dispatch($order);
    dispatch(\\App\\Jobs\\SyncOrders::class);
    dispatch(new App\\Jobs\\SyncOrders($order));
    event(new \\App\\Events\\OrderShipped($order));
    """
    runtime = RuntimeScan(
        tasks=[
            RuntimeTask(
                name="SyncOrders",
                file_path="app/Jobs/SyncOrders.php",
                runtime_kind="laravel_job",
                target_identities=(r"App\Jobs\SyncOrders",),
            ),
            RuntimeTask(
                name="OrderShipped",
                file_path="app/Events/OrderShipped.php",
                runtime_kind="laravel_event",
                target_identities=(r"App\Events\OrderShipped",),
            ),
        ]
    )

    evidence = _collect_dispatch_evidence({path: source}, {path: "php"})
    _link_runtime_evidence(runtime, evidence, [])

    assert [(item.relation, item.target_aliases) for item in evidence] == [
        ("direct", (r"App\Jobs\SyncOrders", "SyncOrders")),
        ("direct", (r"App\Jobs\SyncOrders", "SyncOrders")),
        ("direct", (r"App\Jobs\SyncOrders", "SyncOrders")),
        ("direct", (r"App\Events\OrderShipped", "OrderShipped")),
    ]
    assert runtime.tasks[0].producer_files == [path]
    assert runtime.tasks[1].producer_files == [path]


def test_php_dispatch_evidence_rejects_malformed_source() -> None:
    """Tree-sitter recovery nodes cannot authenticate executable dispatches."""
    path = "app/Http/BrokenController.php"
    source = "<?php\ndispatch(new SyncOrders($order);\n"

    assert _collect_dispatch_evidence({path: source}, {path: "php"}) == []


def test_php_dispatch_import_alias_resolves_to_its_actual_class() -> None:
    """A `use ... as Alias` dispatch cannot link an unrelated short-name task."""
    path = "app/Http/OrderController.php"
    source = """<?php
use App\\Other\\ExportJob as SyncOrders;
dispatch(new SyncOrders($order));
"""
    unrelated = RuntimeTask(
        name="SyncOrders",
        file_path="app/Jobs/SyncOrders.php",
        runtime_kind="laravel_job",
        target_identities=(r"App\Jobs\SyncOrders",),
    )
    actual = RuntimeTask(
        name="ExportJob",
        file_path="app/Other/ExportJob.php",
        runtime_kind="laravel_job",
        target_identities=(r"App\Other\ExportJob",),
    )
    runtime = RuntimeScan(tasks=[unrelated, actual])

    evidence = _collect_dispatch_evidence({path: source}, {path: "php"})
    _link_runtime_evidence(runtime, evidence, [])

    assert [(item.relation, item.target_aliases) for item in evidence] == [
        ("direct", (r"App\Other\ExportJob", "ExportJob"))
    ]
    assert unrelated.producer_files == []
    assert actual.producer_files == [path]


def test_php_dispatch_plain_import_keeps_short_task_link() -> None:
    """A normal Laravel class import retains the valid short discovered target."""
    path = "app/Http/OrderController.php"
    source = """<?php
use App\\Jobs\\SyncOrders;
dispatch(new SyncOrders($order));
"""
    task = RuntimeTask(
        name="SyncOrders",
        file_path="app/Jobs/SyncOrders.php",
        runtime_kind="laravel_job",
        target_identities=(r"App\Jobs\SyncOrders",),
    )

    evidence = _collect_dispatch_evidence({path: source}, {path: "php"})
    _link_runtime_evidence(RuntimeScan(tasks=[task]), evidence, [])

    assert evidence[0].target_aliases == (r"App\Jobs\SyncOrders", "SyncOrders")
    assert task.producer_files == [path]


def test_php_dispatch_class_aliases_are_case_insensitive() -> None:
    """PHP class imports resolve regardless of the call site's alias casing."""
    source = """<?php
use App\\Jobs\\ActualJob as JobAlias;
dispatch(new jobalias());
"""

    assert [item.target for item in php_dispatches(source)] == [r"App\Jobs\ActualJob"]


def test_php_static_dispatch_and_global_helper_preserve_valid_case_forms() -> None:
    """PHP static methods are case-insensitive and global helpers may be rooted."""
    static_source = """<?php
namespace App\\Jobs;
Real::DISPATCH($payload);
"""
    global_source = """<?php
\\dispatch(new \\App\\Jobs\\Real($payload));
"""

    assert [item.target for item in php_dispatches(static_source)] == [r"App\Jobs\Real"]
    assert [item.target for item in php_dispatches(global_source)] == [r"App\Jobs\Real"]


def test_php_shadowed_laravel_helpers_never_emit_dispatch_evidence() -> None:
    """Imported or local helper names must not impersonate Laravel dispatch APIs."""
    imported = """<?php
use function Vendor\\Helpers\\dispatch;
dispatch(new \\App\\Jobs\\Real());
"""
    local = """<?php
function event($value) {}
event(new \\App\\Events\\Real());
"""

    assert php_dispatches(imported) == ()
    assert php_dispatches(local) == ()


def test_php_dispatch_aliases_are_namespace_scoped() -> None:
    """The same local PHP alias may resolve differently in separate namespaces."""
    source = """<?php
namespace A {
    use App\\One\\First as Job;
    dispatch(new Job());
}
namespace B {
    use App\\Two\\Second as Job;
    dispatch(new Job());
}
"""

    assert [item.target for item in php_dispatches(source)] == [
        r"App\One\First",
        r"App\Two\Second",
    ]


def test_php_dispatch_aliases_are_semicolon_namespace_scoped() -> None:
    """Semicolon namespaces own aliases until the next namespace declaration."""
    source = """<?php
namespace A;
use App\\One\\First as Job;
dispatch(new Job());
namespace B;
use App\\Two\\Second as Job;
dispatch(new Job());
"""

    assert [item.target for item in php_dispatches(source)] == [
        r"App\One\First",
        r"App\Two\Second",
    ]


def test_php_static_dispatch_requires_a_canonical_discovered_runtime_identity() -> None:
    """A local static method cannot impersonate a Laravel job by short name."""
    sources = {
        "app/Jobs/Real.php": """<?php
namespace App\\Jobs;
use Illuminate\\Contracts\\Queue\\ShouldQueue;
class Real implements ShouldQueue {}
""",
        "app/Http/Controller.php": """<?php
namespace App\\Http;
class Real { public static function dispatch($payload) {} }
Real::dispatch($payload);
""",
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)
    task = next(item for item in runtime.tasks if item.file_path == "app/Jobs/Real.php")

    assert runtime.dispatch_evidence == []
    assert task.producer_files == []


def test_php_canonical_identity_links_one_of_duplicate_short_names() -> None:
    """A proven FQCN wins even when unrelated Laravel tasks share its short name."""
    first = RuntimeTask(
        name="Send",
        file_path="app/Jobs/Send.php",
        runtime_kind="laravel_job",
        target_identities=(r"App\Jobs\Send",),
    )
    second = RuntimeTask(
        name="Send",
        file_path="app/Billing/Jobs/Send.php",
        runtime_kind="laravel_job",
        target_identities=(r"Billing\Jobs\Send",),
    )
    runtime = RuntimeScan(tasks=[first, second])
    evidence = [
        DispatchEvidence(
            file_path="app/Http/SendController.php",
            language="php",
            relation="direct",
            target_aliases=(r"App\Jobs\Send", "Send"),
        )
    ]

    _link_runtime_evidence(runtime, evidence, [])

    assert first.producer_files == ["app/Http/SendController.php"]
    assert second.producer_files == []


def test_php_grouped_import_alias_resolves_to_its_actual_class() -> None:
    """Grouped `use` aliases receive the same canonical collision protection."""
    path = "app/Http/OrderController.php"
    source = """<?php
use App\\Other\\{ExportJob as SyncOrders, AnotherJob};
dispatch(new SyncOrders($order));
"""
    unrelated = RuntimeTask(
        name="SyncOrders",
        file_path="app/Jobs/SyncOrders.php",
        runtime_kind="laravel_job",
        target_identities=(r"App\Jobs\SyncOrders",),
    )
    actual = RuntimeTask(
        name="ExportJob",
        file_path="app/Other/ExportJob.php",
        runtime_kind="laravel_job",
        target_identities=(r"App\Other\ExportJob",),
    )
    runtime = RuntimeScan(tasks=[unrelated, actual])

    evidence = _collect_dispatch_evidence({path: source}, {path: "php"})
    _link_runtime_evidence(runtime, evidence, [])

    assert evidence[0].target_aliases == (r"App\Other\ExportJob", "ExportJob")
    assert unrelated.producer_files == []
    assert actual.producer_files == [path]


def test_php_grouped_function_and_const_imports_do_not_alias_classes() -> None:
    """Non-class grouped imports cannot rebind a class dispatch target."""
    path = "app/Http/OrderController.php"
    source = """<?php
use App\\Jobs\\{function helper as SyncOrders, const FLAG as ExportJob};
dispatch(new SyncOrders());
event(new ExportJob());
"""

    evidence = _collect_dispatch_evidence({path: source}, {path: "php"})

    assert [item.target_aliases for item in evidence] == [
        ("SyncOrders",),
        ("ExportJob",),
    ]
