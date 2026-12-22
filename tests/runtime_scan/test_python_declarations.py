from __future__ import annotations

from pathlib import Path

from deepdoc.parser.registry import parse_file
from deepdoc.scanner import (
    discover_runtime_surfaces,
)

from .builders import _parsed_file


def test_python_runtime_discovery_requires_framework_bound_ast_declarations() -> None:
    """Raw decorator/connect text and malformed Python cannot create runtime facts."""
    sources = {
        "workers/faux.py": (
            "@faux.task\n"
            "def unrelated(value):\n"
            "    return value\n"
            "unrelated.delay(value)\n"
        ),
        "workers/quoted.py": (
            'example = """\n@shared_task\ndef ghost(value):\n    return value\n"""\n'
        ),
        "workers/broken.py": (
            "from celery import shared_task\n@shared_task\ndef broken(\n"
        ),
        "signals/generic.py": "socket.connect(callback)\n",
    }
    parsed = {}
    for path, source in sources.items():
        parsed_file = parse_file(Path(path), source)
        assert parsed_file is not None
        parsed[path] = parsed_file

    runtime = discover_runtime_surfaces(parsed, sources)

    assert runtime.tasks == []
    assert runtime.dispatch_evidence == []


def test_python_channels_comments_strings_and_invalid_source_create_no_consumers() -> (
    None
):
    """Channels consumers require a valid AST and a bound framework base class."""
    sources = {
        "realtime/comment.py": "# class CommentGhost(AsyncWebsocketConsumer):\n",
        "realtime/string.py": 'example = "class StringGhost(WebsocketConsumer):"\n',
        "realtime/broken.py": "class BrokenGhost(WebsocketConsumer):\n",
        "realtime/faux.py": "class Faux(AsyncWebsocketConsumer):\n    pass\n",
    }
    parsed = {path: _parsed_file(path) for path in sources}

    runtime = discover_runtime_surfaces(parsed, sources)

    assert runtime.realtime_consumers == []


def test_python_plain_module_import_cannot_shorten_runtime_receivers() -> None:
    """`import a.b.c` binds only `a`; a shortened receiver proves nothing."""
    sources = {
        "realtime/consumers.py": (
            "import channels.generic.websocket\n"
            "class Forged(channels.AsyncWebsocketConsumer):\n"
            "    pass\n"
        ),
        "schedules/faux.py": (
            "import celery.schedules\nSCHEDULE = celery.crontab(hour=1)\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert runtime.realtime_consumers == []
    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "crontab"
    ] == []


def test_python_exact_module_import_receivers_are_preserved() -> None:
    """The full dotted path and an explicit alias both stay valid receivers."""
    sources = {
        "realtime/dotted.py": (
            "import channels.generic.websocket\n"
            "class Dotted(channels.generic.websocket.AsyncWebsocketConsumer):\n"
            "    pass\n"
        ),
        "realtime/aliased.py": (
            "import channels.generic.websocket as websocket\n"
            "class Aliased(websocket.AsyncWebsocketConsumer):\n"
            "    pass\n"
        ),
        "schedules/dotted.py": (
            "import celery.schedules\nSCHEDULE = celery.schedules.crontab(hour=1)\n"
        ),
        "schedules/aliased.py": (
            "import celery.schedules as schedules\n"
            "SCHEDULE = schedules.crontab(hour=1)\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert sorted(item.name for item in runtime.realtime_consumers) == [
        "Aliased",
        "Dotted",
    ]
    assert sorted(
        scheduler.file_path
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "crontab"
    ) == ["schedules/aliased.py", "schedules/dotted.py"]


def test_python_celery_submodules_cannot_authenticate_task_roles_or_factories() -> None:
    """Only canonical `celery` imports may establish task API authority."""
    sources = {
        "workers/submodule.py": (
            "from celery.schedules import task\n@task\ndef forged():\n    pass\n"
        ),
        "workers/factory.py": (
            "import celery.schedules as sched\n"
            "app = sched.Celery('x')\n"
            "@app.task\n"
            "def forged_factory():\n"
            "    pass\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert [
        task for task in runtime.tasks if task.name in {"forged", "forged_factory"}
    ] == []


def test_python_unbound_beat_schedule_cannot_create_celery_surfaces() -> None:
    """A lookalike config object cannot authenticate Celery beat metadata."""
    path = "config/schedule.py"
    source = (
        "class Fake:\n"
        "    pass\n"
        "app = Fake()\n"
        "app.conf = Fake()\n"
        "app.conf.beat_schedule = {\n"
        "    'nightly': {'task': 'forged.task', 'schedule': 1},\n"
        "}\n"
    )
    runtime = discover_runtime_surfaces({path: _parsed_file(path)}, {path: source})

    assert [task for task in runtime.tasks if task.runtime_kind == "celery"] == []
    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "beat"
    ] == []


def test_python_channels_plain_redefinition_revokes_prior_consumer() -> None:
    """Only the latest AST class binding can establish a Channels consumer."""
    sources = {
        "app/consumers.py": (
            "from channels.generic.websocket import AsyncWebsocketConsumer\n\n"
            "class OrdersConsumer(AsyncWebsocketConsumer):\n"
            "    pass\n\n"
            "class OrdersConsumer:\n"
            "    pass\n"
        )
    }
    parsed = {path: _parsed_file(path) for path in sources}

    runtime = discover_runtime_surfaces(parsed, sources)

    assert runtime.realtime_consumers == []


def test_python_channels_base_class_redefinition_cannot_authenticate_consumer() -> None:
    """A same-name plain class cannot retain an imported Channels base role."""
    path = "realtime/consumers.py"
    source = (
        "from channels.generic.websocket import AsyncWebsocketConsumer\n"
        "class AsyncWebsocketConsumer:\n"
        "    pass\n"
        "class Forged(AsyncWebsocketConsumer):\n"
        "    pass\n"
    )
    runtime = discover_runtime_surfaces({path: _parsed_file(path)}, {path: source})

    assert runtime.realtime_consumers == []


def test_python_plain_command_redefinition_revokes_django_command() -> None:
    """Only the final module class binding may establish a Django command."""
    path = "app/management/commands/demo.py"
    source = (
        "from django.core.management.base import BaseCommand\n"
        "class Command(BaseCommand):\n"
        "    pass\n"
        "class Command:\n"
        "    pass\n"
    )
    runtime = discover_runtime_surfaces({path: _parsed_file(path)}, {path: source})

    assert [
        task for task in runtime.tasks if task.runtime_kind == "django_command"
    ] == []


def test_python_command_assignment_or_delete_revokes_django_command() -> None:
    """Only the final module `Command` binding can be a Django command."""
    sources = {
        "app/management/commands/reassigned.py": (
            "from django.core.management.base import BaseCommand\n"
            "class Command(BaseCommand):\n"
            "    pass\n"
            "Command = object\n"
        ),
        "app/management/commands/deleted.py": (
            "from django.core.management.base import BaseCommand\n"
            "class Command(BaseCommand):\n"
            "    pass\n"
            "del Command\n"
        ),
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert [
        task for task in runtime.tasks if task.runtime_kind == "django_command"
    ] == []


def test_python_control_flow_command_rebind_revokes_django_command() -> None:
    """Any nested module write can replace the final Django `Command` binding."""
    prefix = (
        "from django.core.management.base import BaseCommand\n"
        "class Command(BaseCommand):\n"
        "    pass\n"
    )
    sources = {
        "app/management/commands/assigned.py": prefix
        + "if True:\n    Command = object\n",
        "app/management/commands/deleted.py": prefix + "if True:\n    del Command\n",
        "app/management/commands/imported.py": prefix
        + "if True:\n    from somewhere import Command\n",
        "app/management/commands/function.py": prefix
        + "if True:\n    def Command():\n        pass\n",
    }
    runtime = discover_runtime_surfaces(
        {path: _parsed_file(path) for path in sources}, sources
    )

    assert [
        task for task in runtime.tasks if task.runtime_kind == "django_command"
    ] == []


def test_python_channels_local_route_and_auth_shadows_create_no_metadata() -> None:
    """Function-local lookalikes cannot add Channels routes or auth evidence."""
    path = "realtime/consumers.py"
    source = (
        "from channels.generic.websocket import AsyncWebsocketConsumer\n"
        "from channels.auth import AuthMiddlewareStack\n"
        "from django.urls import path\n"
        "class RealConsumer(AsyncWebsocketConsumer):\n"
        "    pass\n"
        "def configure(path, AuthMiddlewareStack):\n"
        "    path('forged/', RealConsumer.as_asgi())\n"
        "    AuthMiddlewareStack(None)\n"
    )
    runtime = discover_runtime_surfaces({path: _parsed_file(path)}, {path: source})

    assert [(item.routes, item.auth_hints) for item in runtime.realtime_consumers] == [
        ([], [])
    ]


def test_python_channels_route_and_auth_imports_require_prior_source_position() -> None:
    """Later framework imports cannot authenticate earlier route/auth calls."""
    path = "realtime/consumers.py"
    source = (
        "from channels.generic.websocket import AsyncWebsocketConsumer\n"
        "class Valid(AsyncWebsocketConsumer):\n"
        "    pass\n"
        "path('bad/', Valid.as_asgi())\n"
        "AuthMiddlewareStack(None)\n"
        "from django.urls import path\n"
        "from channels.auth import AuthMiddlewareStack\n"
    )
    runtime = discover_runtime_surfaces({path: _parsed_file(path)}, {path: source})

    assert [
        (item.name, item.routes, item.auth_hints) for item in runtime.realtime_consumers
    ] == [("Valid", [], [])]


def test_python_channels_auth_requires_imported_receiver_identity() -> None:
    """An unrelated `.AuthMiddlewareStack` spelling is not Channels auth proof."""
    path = "realtime/consumers.py"
    source = (
        "from channels.auth import AuthMiddlewareStack\n"
        "from channels.generic.websocket import AsyncWebsocketConsumer\n"
        "class Valid(AsyncWebsocketConsumer):\n"
        "    pass\n"
        "bogus.AuthMiddlewareStack(None)\n"
    )
    runtime = discover_runtime_surfaces({path: _parsed_file(path)}, {path: source})

    consumer = next(item for item in runtime.realtime_consumers if item.name == "Valid")
    assert "AuthMiddlewareStack" not in consumer.auth_hints


def test_python_crontab_parameter_shadow_cannot_create_scheduler() -> None:
    """A local parameter cannot authenticate the imported `crontab` factory."""
    path = "schedules/config.py"
    source = (
        "from celery.schedules import crontab\n"
        "def configure(crontab):\n"
        "    return crontab(hour=1)\n"
    )
    runtime = discover_runtime_surfaces({path: _parsed_file(path)}, {path: source})

    assert [
        scheduler
        for scheduler in runtime.schedulers
        if scheduler.scheduler_type == "crontab"
    ] == []


def test_python_celery_aliases_multiline_decorators_and_bound_app_are_discovered() -> (
    None
):
    """Valid AST-bound Celery forms remain surfaces without raw decorator matching."""
    path = "workers/tasks.py"
    source = (
        "from celery import shared_task as background\n"
        "import celery as celery_lib\n"
        "app = celery_lib.Celery('workers')\n\n"
        "@background(\n"
        "    queue='critical',\n"
        "    retry_backoff=True,\n"
        ")\n"
        "def aliased(value):\n"
        "    return value\n\n"
        "@app.task\n"
        "def app_task(value):\n"
        "    return value\n"
    )
    parsed = parse_file(Path(path), source)
    assert parsed is not None

    runtime = discover_runtime_surfaces({path: parsed}, {path: source})
    tasks = {task.name: task for task in runtime.tasks}

    assert sorted(tasks) == ["aliased", "app_task"]
    assert tasks["aliased"].queue == "critical"
    assert tasks["aliased"].retry_policy == "retry_backoff"
    assert tasks["app_task"].decorator == "app.task"
