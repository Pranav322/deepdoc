from __future__ import annotations

from pathlib import Path

from deepdoc.parser.registry import parse_file
from deepdoc.scanner import (
    discover_runtime_surfaces,
)

from .builders import _parsed_file


def test_python_framework_member_writes_revoke_celery_and_signal_proof() -> None:
    """Mutated framework APIs cannot authenticate decorators or `.connect()` calls."""
    sources = {
        "workers/faux.py": (
            "import celery\n"
            "celery.shared_task = fake_decorator\n"
            "@celery.shared_task\n"
            "def ghost():\n"
            "    return None\n"
        ),
        "signals/faux.py": (
            "from django.db.models.signals import post_save\n"
            "post_save.connect = fake_connect\n"
            "post_save.connect(handler)\n"
        ),
    }
    parsed = {path: _parsed_file(path) for path in sources}

    runtime = discover_runtime_surfaces(parsed, sources)

    assert [task for task in runtime.tasks if task.name in {"ghost", "handler"}] == []


def test_python_literal_setattr_revokes_celery_decorator_proof() -> None:
    """A literal reflective mutation cannot leave `celery.shared_task` trusted."""
    path = "workers/faux.py"
    source = (
        "import celery\n"
        "setattr(celery, 'shared_task', lambda fn: fn)\n"
        "@celery.shared_task\n"
        "def forged():\n"
        "    return None\n"
    )
    runtime = discover_runtime_surfaces({path: _parsed_file(path)}, {path: source})

    assert [task for task in runtime.tasks if task.name == "forged"] == []


def test_python_dynamic_setattr_revokes_all_framework_runtime_proof() -> None:
    """Unknown reflective member writes invalidate their framework roots."""
    sources = {
        "workers/faux.py": (
            "import celery\n"
            "member = 'shared_task'\n"
            "setattr(celery, member, object())\n"
            "@celery.shared_task\n"
            "def forged():\n"
            "    return None\n"
        ),
        "signals/faux.py": (
            "from django.db.models import signals\n"
            "member = 'post_save'\n"
            "setattr(signals, member, object())\n"
            "def forged(*args):\n"
            "    return None\n"
            "signals.post_save.connect(forged)\n"
        ),
        "realtime/consumers.py": (
            "from channels.generic.websocket import AsyncWebsocketConsumer\n"
            "member = 'forged'\n"
            "setattr(AsyncWebsocketConsumer, member, object())\n"
            "class Forged(AsyncWebsocketConsumer):\n"
            "    pass\n"
        ),
        "schedules/faux.py": (
            "from celery.schedules import crontab\n"
            "member = '__call__'\n"
            "setattr(crontab, member, object())\n"
            "SCHEDULE = crontab(minute='*')\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert [task for task in runtime.tasks if task.name == "forged"] == []
    assert runtime.realtime_consumers == []
    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "crontab"
    ] == []


def test_python_nested_dynamic_setattr_revokes_all_framework_runtime_proof() -> None:
    """A nested bare setattr still mutates its framework root."""
    sources = {
        "workers/faux.py": (
            "import celery\n"
            "def consume(value):\n"
            "    return None\n"
            "member = 'shared_task'\n"
            "consume(setattr(celery, member, object()))\n"
            "@celery.shared_task\n"
            "def forged():\n"
            "    return None\n"
        ),
        "signals/faux.py": (
            "from django.db.models import signals\n"
            "def consume(value):\n"
            "    return None\n"
            "member = 'post_save'\n"
            "consume(setattr(signals, member, object()))\n"
            "def forged(*args):\n"
            "    return None\n"
            "signals.post_save.connect(forged)\n"
        ),
        "realtime/consumers.py": (
            "from channels.generic.websocket import AsyncWebsocketConsumer\n"
            "def consume(value):\n"
            "    return None\n"
            "member = 'forged'\n"
            "consume(setattr(AsyncWebsocketConsumer, member, object()))\n"
            "class Forged(AsyncWebsocketConsumer):\n"
            "    pass\n"
        ),
        "schedules/faux.py": (
            "from celery.schedules import crontab\n"
            "def consume(value):\n"
            "    return None\n"
            "member = '__call__'\n"
            "consume(setattr(crontab, member, object()))\n"
            "SCHEDULE = crontab(minute='*')\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert [task for task in runtime.tasks if task.name == "forged"] == []
    assert runtime.realtime_consumers == []
    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "crontab"
    ] == []


def test_python_assignment_wrapped_nested_setattr_revokes_framework_proof() -> None:
    """A nested setattr in an assignment RHS still executes and taints its root."""
    sources = {
        "workers/faux.py": (
            "import celery\n"
            "def consume(value):\n"
            "    return None\n"
            "member = 'shared_task'\n"
            "sink = consume(setattr(celery, member, object()))\n"
            "@celery.shared_task\n"
            "def forged():\n"
            "    return None\n"
        ),
        "signals/faux.py": (
            "from django.db.models import signals\n"
            "def consume(value):\n"
            "    return None\n"
            "member = 'post_save'\n"
            "sink = consume(setattr(signals, member, object()))\n"
            "def forged(*args):\n"
            "    return None\n"
            "signals.post_save.connect(forged)\n"
        ),
        "realtime/consumers.py": (
            "from channels.generic.websocket import AsyncWebsocketConsumer\n"
            "def consume(value):\n"
            "    return None\n"
            "member = 'forged'\n"
            "sink = consume(setattr(AsyncWebsocketConsumer, member, object()))\n"
            "class Forged(AsyncWebsocketConsumer):\n"
            "    pass\n"
        ),
        "schedules/faux.py": (
            "from celery.schedules import crontab\n"
            "def consume(value):\n"
            "    return None\n"
            "member = '__call__'\n"
            "sink = consume(setattr(crontab, member, object()))\n"
            "SCHEDULE = crontab(minute='*')\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert [task for task in runtime.tasks if task.name == "forged"] == []
    assert runtime.realtime_consumers == []
    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "crontab"
    ] == []


def test_python_reflected_global_writes_revoke_all_framework_runtime_proof() -> None:
    """`setattr(globals(), ...)` replaces the named module binding it targets."""
    sources = {
        "workers/faux.py": (
            "import celery\n"
            "setattr(globals(), 'celery', object())\n"
            "@celery.shared_task\n"
            "def forged():\n"
            "    return None\n"
        ),
        "signals/faux.py": (
            "from django.db.models import signals\n"
            "setattr(globals(), 'signals', object())\n"
            "def forged(*args):\n"
            "    return None\n"
            "signals.post_save.connect(forged)\n"
        ),
        "realtime/consumers.py": (
            "from channels.generic.websocket import AsyncWebsocketConsumer\n"
            "setattr(globals(), 'AsyncWebsocketConsumer', object())\n"
            "class Forged(AsyncWebsocketConsumer):\n"
            "    pass\n"
        ),
        "schedules/faux.py": (
            "from celery.schedules import crontab\n"
            "setattr(globals(), 'crontab', object())\n"
            "SCHEDULE = crontab(minute='*')\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert [task for task in runtime.tasks if task.name == "forged"] == []
    assert runtime.realtime_consumers == []
    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "crontab"
    ] == []


def test_python_nested_reflected_global_write_revokes_framework_proof() -> None:
    """A reflected global write nested in an assignment RHS still executes."""
    path = "workers/faux.py"
    source = (
        "import celery\n"
        "def consume(value):\n"
        "    return None\n"
        "sink = consume(setattr(globals(), 'celery', object()))\n"
        "@celery.shared_task\n"
        "def forged():\n"
        "    return None\n"
    )
    runtime = discover_runtime_surfaces({path: _parsed_file(path)}, {path: source})

    assert [task for task in runtime.tasks if task.name == "forged"] == []


def test_python_reflected_global_write_keeps_earlier_dispatch_evidence() -> None:
    """Only dispatches after the reflected global write lose their receiver."""
    sources = {
        "pkg/tasks.py": (
            "from celery import shared_task\n@shared_task\ndef actual():\n    pass\n"
        ),
        "pkg/api.py": (
            "from .tasks import actual\n"
            "actual.delay('before')\n"
            "setattr(globals(), 'actual', object())\n"
            "actual.delay('after')\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert [
        (item.file_path, item.target_aliases) for item in runtime.dispatch_evidence
    ] == [("pkg/api.py", ("pkg/tasks.py::actual", "actual"))]


def test_python_nested_reflected_global_rebind_revokes_django_command() -> None:
    """A nested `globals()['Command']` write replaces the final command binding."""
    path = "app/management/commands/nested.py"
    source = (
        "from django.core.management.base import BaseCommand\n"
        "class Command(BaseCommand):\n"
        "    pass\n"
        "if True:\n"
        "    globals()['Command'] = object()\n"
    )
    runtime = discover_runtime_surfaces({path: _parsed_file(path)}, {path: source})

    assert [
        task for task in runtime.tasks if task.runtime_kind == "django_command"
    ] == []


def test_python_dynamic_reflected_global_write_suppresses_framework_proof() -> None:
    """An unknown reflected global key can rebind any name, so the module fails closed."""
    sources = {
        "workers/subscript.py": (
            "import celery\n"
            "member = 'celery'\n"
            "globals()[member] = object()\n"
            "@celery.shared_task\n"
            "def forged():\n"
            "    return None\n"
        ),
        "workers/setattr.py": (
            "import celery\n"
            "member = 'celery'\n"
            "setattr(globals(), member, object())\n"
            "@celery.shared_task\n"
            "def forged():\n"
            "    return None\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert [task for task in runtime.tasks if task.name == "forged"] == []


def test_python_direct_exec_suppresses_celery_runtime_proof() -> None:
    """Unknown direct execution makes the module's framework bindings unsafe."""
    path = "workers/faux.py"
    source = (
        "import celery\n"
        'exec("celery.shared_task = fake")\n'
        "@celery.shared_task\n"
        "def forged():\n"
        "    return None\n"
    )
    runtime = discover_runtime_surfaces({path: _parsed_file(path)}, {path: source})

    assert [task for task in runtime.tasks if task.name == "forged"] == []


def test_python_literal_setattr_revokes_django_signal_proof() -> None:
    """A literal reflective mutation cannot leave a Django signal trusted."""
    path = "signals/faux.py"
    source = (
        "from django.db.models.signals import post_save\n"
        "setattr(post_save, 'connect', lambda fn: fn)\n"
        "post_save.connect(forged)\n"
    )
    runtime = discover_runtime_surfaces({path: _parsed_file(path)}, {path: source})

    assert [task for task in runtime.tasks if task.name == "forged"] == []


def test_python_direct_exec_suppresses_django_signal_proof() -> None:
    """Unknown direct execution makes Django signal bindings unsafe."""
    path = "signals/faux.py"
    source = (
        "from django.db.models.signals import post_save\n"
        'exec("post_save.connect = fake")\n'
        "post_save.connect(forged)\n"
    )
    runtime = discover_runtime_surfaces({path: _parsed_file(path)}, {path: source})

    assert [task for task in runtime.tasks if task.name == "forged"] == []


def test_python_direct_exec_suppresses_scheduler_proof() -> None:
    """Unknown direct execution makes scheduler factory bindings unsafe."""
    path = "schedules/faux.py"
    source = (
        "from celery.schedules import crontab\n"
        "exec('crontab = fake')\n"
        "crontab(hour=1)\n"
    )
    runtime = discover_runtime_surfaces({path: _parsed_file(path)}, {path: source})

    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "crontab"
    ] == []


def test_python_direct_exec_suppresses_channels_consumer_proof() -> None:
    """Unknown direct execution makes Channels inheritance bindings unsafe."""
    path = "realtime/consumers.py"
    source = (
        "from channels.generic.websocket import AsyncWebsocketConsumer\n"
        "exec('AsyncWebsocketConsumer = Fake')\n"
        "class Forged(AsyncWebsocketConsumer):\n"
        "    pass\n"
    )
    runtime = discover_runtime_surfaces({path: _parsed_file(path)}, {path: source})

    assert runtime.realtime_consumers == []


def test_python_direct_exec_suppresses_imported_task_dispatch_proof() -> None:
    """Unknown direct execution makes imported task values unsafe at call sites."""
    sources = {
        "pkg/tasks.py": (
            "from celery import shared_task\n@shared_task\ndef actual():\n    pass\n"
        ),
        "pkg/api.py": (
            "from .tasks import actual\nexec('actual = fake')\nactual.delay(1)\n"
        ),
    }
    parsed = {}
    for path, source in sources.items():
        item = parse_file(Path(path), source)
        assert item is not None
        parsed[path] = item
    runtime = discover_runtime_surfaces(parsed, sources)

    assert runtime.dispatch_evidence == []
    assert (
        next(task for task in runtime.tasks if task.name == "actual").producer_files
        == []
    )


def test_python_framework_member_deletes_revoke_runtime_proof() -> None:
    """Deleting a framework member revokes the root's runtime authority."""
    sources = {
        "workers/deleted.py": (
            "import celery\n"
            "del celery.shared_task\n\n"
            "@celery.shared_task\n"
            "def ghost():\n"
            "    return None\n"
        ),
        "signals/deleted.py": (
            "from django.db.models.signals import post_save\n"
            "del post_save.connect\n"
            "post_save.connect(handler)\n"
        ),
    }
    parsed = {path: _parsed_file(path) for path in sources}

    runtime = discover_runtime_surfaces(parsed, sources)

    assert runtime.tasks == []
