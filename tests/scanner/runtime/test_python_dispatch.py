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


def test_python_dispatch_evidence_uses_executable_ast_calls() -> None:
    """Whitespace-valid calls count; comments and strings never do."""
    path = "handlers/orders.py"
    source = (
        'example = "sync.delay(payload)"\n'
        "# post_save.send(sender=Order)\n"
        "from .tasks import sync\n"
        "from django.db.models.signals import post_save\n"
        "sync . delay(payload)\n"
        "post_save . send(sender=Order)\n"
    )

    evidence = _collect_dispatch_evidence(
        {path: source},
        {path: "python"},
        {"handlers/tasks.py": {"sync"}},
    )

    assert [(item.relation, item.target_aliases) for item in evidence] == [
        ("direct", ("handlers/tasks.py::sync", "sync")),
        ("signal", ("post_save",)),
    ]


def test_python_only_the_decorated_same_name_declaration_authenticates_delay() -> None:
    """Task proof follows the exact AST declaration, not a name-wide set."""
    path = "orders/tasks.py"
    source = (
        "from celery import shared_task\n"
        "def actual():\n"
        "    return None\n"
        "actual.delay()\n"
        "@shared_task\n"
        "def actual():\n"
        "    return None\n"
        "actual.delay()\n"
        "def actual():\n"
        "    return None\n"
        "actual.delay()\n"
    )
    parsed = parse_file(Path(path), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: source})

    assert [
        (item.file_path, item.target_aliases) for item in runtime.dispatch_evidence
    ] == [(path, ("actual",))]


def test_python_exception_and_match_captures_revoke_imported_task_proof() -> None:
    """Post-scope captures cannot retain an imported task binding."""
    sources = {
        "pkg/tasks.py": (
            "from celery import shared_task\n@shared_task\ndef actual():\n    pass\n"
        ),
        "pkg/except_api.py": (
            "from .tasks import actual\n"
            "try:\n"
            "    raise RuntimeError()\n"
            "except RuntimeError as actual:\n"
            "    pass\n"
            "actual.delay()\n"
        ),
        "pkg/match_api.py": (
            "from .tasks import actual\n"
            "subject = object()\n"
            "match subject:\n"
            "    case actual:\n"
            "        pass\n"
            "actual.delay()\n"
        ),
    }
    parsed = {path: _parsed_file(path) for path in sources}
    runtime = discover_runtime_surfaces(parsed, sources)

    assert runtime.dispatch_evidence == []


def test_python_function_exception_and_match_captures_shadow_imported_task() -> None:
    """Function-local captures cannot authenticate an imported task receiver."""
    sources = {
        "pkg/tasks.py": (
            "from celery import shared_task\n@shared_task\ndef actual():\n    pass\n"
        ),
        "pkg/except_api.py": (
            "from .tasks import actual\n"
            "def run():\n"
            "    try:\n"
            "        raise RuntimeError()\n"
            "    except RuntimeError as actual:\n"
            "        pass\n"
            "    actual.delay()\n"
        ),
        "pkg/match_api.py": (
            "from .tasks import actual\n"
            "def run(subject):\n"
            "    match subject:\n"
            "        case actual:\n"
            "            pass\n"
            "    actual.delay()\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert runtime.dispatch_evidence == []


def test_python_task_receiver_mutation_or_globals_rebind_revokes_dispatch_proof() -> (
    None
):
    """Task receiver authority cannot survive direct or reflective mutation."""
    sources = {
        "pkg/tasks.py": (
            "from celery import shared_task\n@shared_task\ndef actual():\n    pass\n"
        ),
        "pkg/local_api.py": (
            "from .tasks import actual\n"
            "def run():\n"
            "    actual.delay = lambda *args: None\n"
            "    actual.delay()\n"
        ),
        "pkg/global_api.py": (
            "from .tasks import actual\n"
            "globals()['actual'] = object()\n"
            "actual.delay()\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert runtime.dispatch_evidence == []


def test_python_dispatch_before_later_receiver_mutation_remains_evidence() -> None:
    """Later reflective/member mutation cannot erase an already-run dispatch."""
    sources = {
        "pkg/tasks.py": (
            "from celery import shared_task\n@shared_task\ndef actual():\n    pass\n"
        ),
        "pkg/member_api.py": (
            "from .tasks import actual\n"
            "actual.delay()\n"
            "actual.delay = lambda *args: None\n"
        ),
        "pkg/global_api.py": (
            "from .tasks import actual\n"
            "actual.delay()\n"
            "globals()['actual'] = object()\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert [
        (item.file_path, item.target_aliases) for item in runtime.dispatch_evidence
    ] == [
        ("pkg/member_api.py", ("pkg/tasks.py::actual", "actual")),
        ("pkg/global_api.py", ("pkg/tasks.py::actual", "actual")),
    ]


def test_python_dispatch_binding_obeys_exact_statement_order() -> None:
    """Imports bind only after their exact statement position, not their line."""
    sources = {
        "pkg/tasks.py": (
            "from celery import shared_task\n"
            "@shared_task\n"
            "def actual(value):\n"
            "    return value\n"
        ),
        "pkg/before.py": "actual.delay(1); from .tasks import actual\n",
        "pkg/after.py": "from .tasks import actual; actual.delay(1)\n",
        "pkg/rebound.py": (
            "from .tasks import actual; actual = dynamic_task(); actual.delay(1)\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)
    task = next(item for item in runtime.tasks if item.name == "actual")

    assert [(item.file_path, item.relation) for item in runtime.dispatch_evidence] == [
        ("pkg/after.py", "direct")
    ]
    assert task.producer_files == ["pkg/after.py"]


def test_python_comprehension_binding_cannot_authenticate_imported_task() -> None:
    """A comprehension target shadows an imported task in its own expression."""
    sources = {
        "pkg/tasks.py": (
            "from celery import shared_task\n"
            "@shared_task\n"
            "def actual():\n"
            "    return None\n"
        ),
        "pkg/api.py": (
            "from .tasks import actual\n[actual.delay(1) for actual in values]\n"
        ),
    }
    parsed = {path: _parsed_file(path) for path in sources}

    runtime = discover_runtime_surfaces(parsed, sources)

    assert [
        item for item in runtime.dispatch_evidence if item.file_path == "pkg/api.py"
    ] == []


def test_python_exception_target_cannot_authenticate_imported_task() -> None:
    """An exception target shadows an imported task in its handler body."""
    sources = {
        "pkg/tasks.py": (
            "from celery import shared_task\n"
            "@shared_task\n"
            "def actual():\n"
            "    return None\n"
        ),
        "pkg/api.py": (
            "from .tasks import actual\n"
            "try:\n"
            "    raise RuntimeError()\n"
            "except Exception as actual:\n"
            "    actual.delay(1)\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert [
        item for item in runtime.dispatch_evidence if item.file_path == "pkg/api.py"
    ] == []


def test_python_match_capture_cannot_authenticate_imported_task() -> None:
    """A structural pattern capture shadows an imported task in its case body."""
    sources = {
        "pkg/tasks.py": (
            "from celery import shared_task\n"
            "@shared_task\n"
            "def actual():\n"
            "    return None\n"
        ),
        "pkg/api.py": (
            "from .tasks import actual\n"
            "match subject:\n"
            "    case actual:\n"
            "        actual.delay(1)\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert [
        item for item in runtime.dispatch_evidence if item.file_path == "pkg/api.py"
    ] == []


def test_python_signal_binding_obeys_exact_statement_order() -> None:
    """A signal send before its same-line import cannot establish evidence."""
    sources = {
        "signals/before.py": (
            "post_save.send(sender=object); "
            "from django.db.models.signals import post_save\n"
        ),
        "signals/after.py": (
            "from django.db.models.signals import post_save; "
            "post_save.send(sender=object)\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)

    assert [
        (item.file_path, item.relation, item.target_aliases)
        for item in runtime.dispatch_evidence
    ] == [
        ("signals/after.py", "signal", ("post_save",)),
    ]


def test_python_module_imports_and_bare_annotations_preserve_task_bindings() -> None:
    """Normal dotted imports and annotations do not erase proven task values."""
    sources = {
        "pkg/tasks.py": (
            "from celery import shared_task\n"
            "@shared_task\n"
            "def actual(value):\n"
            "    return value\n"
        ),
        "pkg/module_import.py": "import pkg.tasks\npkg.tasks.actual.delay(1)\n",
        "pkg/annotation.py": (
            "from .tasks import actual\nactual: object\nactual.delay(1)\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)
    task = next(item for item in runtime.tasks if item.name == "actual")

    assert [
        (item.file_path, item.target_aliases) for item in runtime.dispatch_evidence
    ] == [
        ("pkg/module_import.py", ("pkg/tasks.py::actual", "actual")),
        ("pkg/annotation.py", ("pkg/tasks.py::actual", "actual")),
    ]
    assert task.producer_files == ["pkg/module_import.py", "pkg/annotation.py"]


def test_python_bare_annotation_does_not_revoke_decorated_task_export() -> None:
    """`task: Type` annotates without rebinding the exported Celery callable."""
    sources = {
        "orders/tasks.py": (
            "from celery import shared_task\n"
            "@shared_task\n"
            "def actual():\n"
            "    return None\n"
            "actual: object\n"
        ),
        "orders/api.py": "from .tasks import actual\nactual.delay()\n",
    }
    parsed = {path: _parsed_file(path) for path in sources}

    runtime = discover_runtime_surfaces(parsed, sources)
    task = next(item for item in runtime.tasks if item.name == "actual")

    assert [
        (item.file_path, item.target_aliases) for item in runtime.dispatch_evidence
    ] == [("orders/api.py", ("orders/tasks.py::actual", "actual"))]
    assert task.producer_files == ["orders/api.py"]


def test_python_rebound_task_export_cannot_authenticate_cross_file_dispatch() -> None:
    """A later top-level rebinding revokes a previously decorated task export."""
    sources = {
        "stale/tasks.py": (
            "from celery import shared_task\n"
            "@shared_task\n"
            "def actual():\n"
            "    return None\n"
            "actual = object()\n"
        ),
        "stale/api.py": "from .tasks import actual\nactual.delay()\n",
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)
    task = next(item for item in runtime.tasks if item.name == "actual")

    assert runtime.dispatch_evidence == []
    assert task.producer_files == []


def test_python_local_task_binding_remains_valid_before_a_later_rebind() -> None:
    """A module-local call uses its source-position binding, not final exports."""
    path = "stale/tasks.py"
    source = (
        "from celery import shared_task\n"
        "@shared_task\n"
        "def actual():\n"
        "    return None\n"
        "actual.delay()\n"
        "actual = object()\n"
        "actual.delay()\n"
    )
    parsed = parse_file(Path(path), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: source})
    task = next(item for item in runtime.tasks if item.name == "actual")

    assert [
        (item.file_path, item.target_aliases) for item in runtime.dispatch_evidence
    ] == [(path, ("actual",))]
    assert task.producer_files == [path]


def test_python_schedule_entry_cannot_prove_a_same_name_plain_function() -> None:
    """A beat target is runtime metadata, not a local decorated task binding."""
    path = "orders/schedules.py"
    source = (
        "from celery.schedules import crontab\n"
        "app.conf.beat_schedule = {\n"
        "  'nightly': {\n"
        "    'task': 'orders.tasks.actual',\n"
        "    'schedule': crontab(hour='2'),\n"
        "  },\n"
        "}\n"
        "def actual():\n"
        "    return None\n"
        "actual.delay()\n"
    )
    parsed = parse_file(Path(path), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: source})

    assert [
        item for item in runtime.dispatch_evidence if item.relation == "direct"
    ] == []


def test_python_binding_history_uses_one_indexed_probe_per_dispatch(
    monkeypatch,
) -> None:
    """Large rebinding histories do not trigger a linear scan for each call."""
    calls: list[tuple[int, tuple[int, int]]] = []
    from deepdoc.scanner.runtime_detectors import python, python_bindings

    original_bisect = python_bindings.bisect_right

    def counted_bisect(
        positions: tuple[tuple[int, int], ...], position: tuple[int, int]
    ) -> int:
        calls.append((len(positions), position))
        return original_bisect(positions, position)

    for module in (python, python_bindings):
        monkeypatch.setattr(module, "bisect_right", counted_bisect)
    source_lines = ["from .tasks import actual"]
    for index in range(64):
        source_lines.extend(
            [
                f"actual.delay({index})",
                "actual = dynamic_task()",
                "from .tasks import actual",
            ]
        )
    sources = {
        "pkg/tasks.py": (
            "from celery import shared_task\n"
            "@shared_task\n"
            "def actual(value):\n"
            "    return value\n"
        ),
        "pkg/api.py": "\n".join(source_lines) + "\n",
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)

    assert len(runtime.dispatch_evidence) == 64
    assert len(calls) == 64
    assert max(history_length for history_length, _ in calls) >= 129


def test_python_dispatch_requires_a_resolved_task_binding() -> None:
    """An ordinary object's `.delay` cannot impersonate a discovered Celery task."""
    sources = {
        "orders/tasks.py": (
            "from celery import shared_task\n\n"
            "@shared_task\n"
            "def actual(order_id):\n"
            "    return order_id\n"
        ),
        "orders/api.py": (
            "from .tasks import actual\n\n"
            "def enqueue(order_id):\n"
            "    actual.delay(order_id)\n"
            "    ordinary.delay(order_id)\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)
    task = next(item for item in runtime.tasks if item.name == "actual")

    assert [
        (item.relation, item.target_aliases) for item in runtime.dispatch_evidence
    ] == [("direct", ("orders/tasks.py::actual", "actual"))]
    assert task.producer_files == ["orders/api.py"]


def test_python_imported_task_survives_unrelated_inner_shadow() -> None:
    """A parameter in one function cannot erase an import used by another."""
    sources = {
        "orders/tasks.py": (
            "from celery import shared_task\n\n"
            "@shared_task\n"
            "def actual(order_id):\n"
            "    return order_id\n"
        ),
        "orders/api.py": (
            "from .tasks import actual\n\n"
            "def enqueue(order_id):\n"
            "    actual.delay(order_id)\n\n"
            "def unrelated(actual):\n"
            "    return actual\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)
    task = next(item for item in runtime.tasks if item.name == "actual")

    assert [
        (item.relation, item.target_aliases) for item in runtime.dispatch_evidence
    ] == [("direct", ("orders/tasks.py::actual", "actual"))]
    assert task.producer_files == ["orders/api.py"]


def test_python_dispatch_before_later_module_rebind_remains_evidence() -> None:
    """A later module assignment cannot erase a prior executable task call."""
    sources = {
        "orders/tasks.py": (
            "from celery import shared_task\n\n"
            "@shared_task\n"
            "def actual(order_id):\n"
            "    return order_id\n"
        ),
        "orders/api.py": (
            "from .tasks import actual\n\n"
            "actual.delay(1)\n"
            "actual = make_dynamic_task()\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)
    task = next(item for item in runtime.tasks if item.name == "actual")

    assert [
        (item.relation, item.target_aliases) for item in runtime.dispatch_evidence
    ] == [("direct", ("orders/tasks.py::actual", "actual"))]
    assert task.producer_files == ["orders/api.py"]


def test_python_local_rebind_does_not_reuse_imported_task() -> None:
    """A function-local write shadows an imported task before `.delay` is called."""
    sources = {
        "orders/tasks.py": (
            "from celery import shared_task\n\n"
            "@shared_task\n"
            "def actual(order_id):\n"
            "    return order_id\n"
        ),
        "orders/api.py": (
            "from .tasks import actual\n\n"
            "def enqueue(order_id):\n"
            "    actual = make_dynamic_task()\n"
            "    actual.delay(order_id)\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)
    task = next(item for item in runtime.tasks if item.name == "actual")

    assert runtime.dispatch_evidence == []
    assert task.producer_files == []


def test_python_qualified_dispatch_alias_links_short_task_name() -> None:
    """A dotted Python task reference keeps its full and terminal aliases."""
    path = "handlers/orders.py"
    task = RuntimeTask(
        name="sync",
        file_path="workers/tasks.py",
        runtime_kind="celery",
    )
    evidence = _collect_dispatch_evidence(
        {path: "import tasks as tasks\ntasks.sync . delay(order_id)\n"},
        {path: "python"},
        {"tasks.py": {"sync"}},
    )

    _link_runtime_evidence(RuntimeScan(tasks=[task]), evidence, [])

    assert evidence[0].target_aliases == ("tasks.py::sync", "sync")
    assert task.producer_files == [path]
