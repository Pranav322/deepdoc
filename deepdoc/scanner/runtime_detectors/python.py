"""Python dispatch, Celery, Django, scheduler, SQS and Channels detection."""

from __future__ import annotations

import ast
from bisect import bisect_right
from pathlib import Path
from typing import AbstractSet, Any

from ..common import (
    DispatchEvidence,
    RealtimeConsumer,
    RuntimeScheduler,
    RuntimeTask,
)
from .python_bindings import (
    _PYTHON_DJANGO_SIGNAL_NAMES,
    _python_assignment_names,
    _python_assignment_value,
    _python_ast_trees,
    _python_bound_signal_target,
    _python_bound_task_target,
    _python_call_root_is_shadowed,
    _python_direct_store_names,
    _python_dispatch_mutation_positions,
    _python_dotted_name,
    _python_has_unmodelled_module_mutation,
    _python_import_module_file,
    _python_local_shadows_by_call,
    _python_module_write_events,
    _python_node_position,
    _python_runtime_bindings,
    _python_setattr_root,
    _python_string_literal,
)
from .shared import (
    _dedupe_consumers,
    _dedupe_runtime_tasks,
    _dedupe_schedulers,
    _target_aliases,
)


def _python_dispatch_evidence(
    file_path: str,
    content: str,
    task_definitions_by_path: dict[str, set[Any]],
    task_exports_by_path: dict[str, set[str]],
) -> list[DispatchEvidence]:
    """Evidence from syntax-proven Celery task/Django signal bindings only."""
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return []
    bindings = _python_runtime_bindings(
        file_path, tree, task_definitions_by_path, task_exports_by_path
    )
    local_shadows_by_call = _python_local_shadows_by_call(tree)
    mutation_positions_by_root, taint_all_positions = (
        _python_dispatch_mutation_positions(tree)
    )
    calls = sorted(
        (node for node in ast.walk(tree) if isinstance(node, ast.Call)),
        key=lambda node: (node.lineno, node.col_offset),
    )
    evidence: list[DispatchEvidence] = []
    for call in calls:
        func = call.func
        if not isinstance(func, ast.Attribute):
            continue
        if _python_call_root_is_shadowed(call, func.value, local_shadows_by_call):
            continue
        receiver_root = _python_dotted_name(func.value).split(".", 1)[0]
        call_position = _python_node_position(call)
        root_mutations = mutation_positions_by_root.get(receiver_root, ())
        if (
            taint_all_positions and bisect_right(taint_all_positions, call_position) > 0
        ) or (root_mutations and bisect_right(root_mutations, call_position) > 0):
            continue
        if func.attr in {"delay", "apply_async"}:
            target = _python_bound_task_target(
                func.value,
                _python_node_position(call),
                bindings,
                task_exports_by_path,
            )
            relation = "direct"
        elif func.attr == "send":
            target = _python_bound_signal_target(
                func.value,
                _python_node_position(call),
                bindings,
            )
            relation = "signal"
        else:
            continue
        if not target:
            continue
        aliases = (
            _python_target_aliases(target)
            if relation == "direct"
            else _target_aliases(target)
        )
        evidence.append(
            DispatchEvidence(
                file_path=file_path,
                language="python",
                relation=relation,
                target_aliases=aliases,
            )
        )
    return evidence


def _python_target_aliases(target: str) -> tuple[str, ...]:
    """Preserve a defining-file task key, a dotted path, or a short name."""
    if "::" in target:
        short = target.rsplit("::", 1)[-1]
        return (target, short) if short and short != target else (target,)
    aliases = list(_target_aliases(target))
    terminal = target.rsplit(".", 1)[-1]
    if terminal and terminal not in aliases:
        aliases.append(terminal)
    return tuple(aliases)


_CELERY_DECORATOR_MEMBERS = frozenset({"shared_task", "task"})
_CELERY_RETRY_KEYWORDS = (
    "autoretry_for",
    "max_retries",
    "retry_backoff",
    "default_retry_delay",
)


def _discover_celery_tasks(
    file_contents: dict[str, str],
    trees: dict[str, ast.Module] | None = None,
) -> tuple[
    list[RuntimeTask],
    list[RuntimeScheduler],
    dict[str, set[str]],
    dict[str, set[tuple[str, tuple[int, int]]]],
]:
    """Discover Celery declarations from valid AST nodes and proven bindings."""
    tasks: list[RuntimeTask] = []
    schedulers: list[RuntimeScheduler] = []
    task_exports: dict[str, set[str]] = {}
    task_definitions: dict[str, set[tuple[str, tuple[int, int]]]] = {}
    for file_path, tree in (trees or _python_ast_trees(file_contents)).items():
        content = file_contents[file_path]
        (
            file_tasks,
            file_schedulers,
            file_task_exports,
            file_task_definitions,
        ) = _discover_celery_file_runtime(file_path, content, tree)
        tasks.extend(file_tasks)
        schedulers.extend(file_schedulers)
        task_exports[file_path] = file_task_exports
        task_definitions[file_path] = file_task_definitions
    return (
        _dedupe_runtime_tasks(tasks),
        _dedupe_schedulers(schedulers),
        task_exports,
        task_definitions,
    )


def _discover_celery_file_runtime(
    file_path: str,
    content: str,
    tree: ast.Module,
) -> tuple[
    list[RuntimeTask],
    list[RuntimeScheduler],
    set[str],
    set[tuple[str, tuple[int, int]]],
]:
    """Celery facts for one valid module in exact top-level source order."""
    if _python_has_unmodelled_module_mutation(tree):
        return [], [], set(), set()
    tasks: list[RuntimeTask] = []
    schedulers: list[RuntimeScheduler] = []
    decorator_names: set[str] = set()
    celery_module_names: set[str] = set()
    constructor_names: set[str] = set()
    app_names: set[str] = set()
    task_exports: set[str] = set()
    task_definitions: set[tuple[str, tuple[int, int]]] = set()

    def revoke(names: set[str]) -> None:
        decorator_names.difference_update(names)
        celery_module_names.difference_update(names)
        constructor_names.difference_update(names)
        app_names.difference_update(names)
        task_exports.difference_update(names)

    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                revoke({local})
                if module == "celery" and alias.name in _CELERY_DECORATOR_MEMBERS:
                    decorator_names.add(local)
                elif module == "celery" and alias.name == "Celery":
                    constructor_names.add(local)
                elif module == "celery" and alias.name == "current_app":
                    app_names.add(local)

            continue
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".", 1)[0]
                revoke({local})
                if alias.name == "celery":
                    celery_module_names.add(local)
            continue
        if isinstance(node, ast.AnnAssign) and node.value is None:
            # A bare module annotation does not evaluate or rebind the name.
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            is_beat_schedule = _python_is_beat_schedule_assignment(node, app_names)
            direct_names = _python_direct_store_names(node)
            write_names = {name for name, _ in _python_module_write_events(node)}
            if direct_names and _python_is_celery_app_factory(
                _python_assignment_value(node), constructor_names, celery_module_names
            ):
                revoke(write_names)
                app_names.update(direct_names)
            elif not is_beat_schedule:
                revoke(write_names)
            if is_beat_schedule:
                for target, schedule in _python_beat_entries(
                    _python_assignment_value(node), content
                ):
                    runtime_name = target.rsplit(".", 1)[-1]
                    tasks.append(
                        RuntimeTask(
                            name=runtime_name,
                            file_path=file_path,
                            runtime_kind="celery",
                            schedule_sources=[schedule],
                        )
                    )
                    schedulers.append(
                        RuntimeScheduler(
                            name=runtime_name,
                            file_path=file_path,
                            scheduler_type="beat",
                            cron=schedule,
                            invoked_targets=[target],
                        )
                    )
            continue
        if isinstance(node, ast.AugAssign):
            revoke(_python_assignment_names(node))
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            decorator = _python_celery_decorator(
                node, decorator_names, celery_module_names, app_names
            )
            revoke({node.name})
            if decorator is not None:
                queue, retry_policy = _python_celery_decorator_metadata(decorator)
                tasks.append(
                    RuntimeTask(
                        name=node.name,
                        file_path=file_path,
                        runtime_kind="celery",
                        decorator=_python_dotted_name(
                            decorator.func
                            if isinstance(decorator, ast.Call)
                            else decorator
                        ),
                        queue=queue,
                        retry_policy=retry_policy,
                    )
                )
                task_exports.add(node.name)
                task_definitions.add((node.name, _python_node_position(node)))
            continue
        if isinstance(node, ast.ClassDef):
            revoke({node.name})
            continue
        # Any remaining top-level construct that may bind/delete a task name is
        # dynamic from this scanner's perspective, so its export fails closed.
        revoke({name for name, _ in _python_module_write_events(node)})
    return tasks, schedulers, task_exports, task_definitions


def _python_is_celery_app_factory(
    value: ast.expr | None,
    constructor_names: set[str],
    celery_module_names: set[str],
) -> bool:
    if not isinstance(value, ast.Call):
        return False
    dotted = _python_dotted_name(value.func)
    if dotted in constructor_names:
        return True
    parts = dotted.split(".") if dotted else []
    return len(parts) == 2 and parts[0] in celery_module_names and parts[1] == "Celery"


def _python_celery_decorator(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    decorator_names: set[str],
    celery_module_names: set[str],
    app_names: set[str],
) -> ast.expr | None:
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        dotted = _python_dotted_name(target)
        if dotted in decorator_names:
            return decorator
        parts = dotted.split(".") if dotted else []
        if (
            len(parts) == 2
            and parts[0] in celery_module_names
            and parts[1] in _CELERY_DECORATOR_MEMBERS
        ):
            return decorator
        if len(parts) == 2 and parts[0] in app_names and parts[1] == "task":
            return decorator
    return None


def _python_celery_decorator_metadata(decorator: ast.expr) -> tuple[str, str]:
    if not isinstance(decorator, ast.Call):
        return "", ""
    queue = ""
    retry_values: list[str] = []
    for keyword in decorator.keywords:
        if keyword.arg in {"queue", "routing_key"}:
            value = _python_string_literal(keyword.value)
            if value:
                queue = value
        if keyword.arg in _CELERY_RETRY_KEYWORDS:
            retry_values.append(keyword.arg)
    return queue, ", ".join(retry_values[:4])


def _python_is_beat_schedule_assignment(
    node: ast.Assign | ast.AnnAssign, app_names: set[str]
) -> bool:
    """Whether a proven Celery app receives a literal beat schedule mapping."""
    targets = node.targets if isinstance(node, ast.Assign) else (node.target,)
    for target in targets:
        if not isinstance(target, ast.Attribute) or target.attr != "beat_schedule":
            continue
        receiver = target.value
        while isinstance(receiver, (ast.Attribute, ast.Subscript)):
            receiver = receiver.value
        if isinstance(receiver, ast.Name) and receiver.id in app_names:
            return True
    return False


def _python_beat_entries(value: ast.expr | None, content: str) -> list[tuple[str, str]]:
    if not isinstance(value, ast.Dict):
        return []
    entries: list[tuple[str, str]] = []
    for entry in value.values:
        if not isinstance(entry, ast.Dict):
            continue
        fields = {
            _python_string_literal(key): item
            for key, item in zip(entry.keys, entry.values)
            if _python_string_literal(key)
        }
        target = _python_string_literal(fields.get("task"))
        schedule_node = fields.get("schedule")
        schedule = (
            ast.get_source_segment(content, schedule_node) if schedule_node else ""
        )
        if target and schedule:
            entries.append((target, schedule.strip()[:120]))
    return entries


def _discover_schedulers(
    file_contents: dict[str, str],
    trees: dict[str, ast.Module] | None = None,
) -> list[RuntimeScheduler]:
    """Discover proven Celery ``crontab(...)`` calls from valid Python ASTs."""
    schedulers: list[RuntimeScheduler] = []
    for file_path, tree in (trees or _python_ast_trees(file_contents)).items():
        if _python_has_unmodelled_module_mutation(tree):
            continue
        bindings, revokes = _python_crontab_bindings(tree)
        local_shadows_by_call = _python_local_shadows_by_call(tree)
        count = 0
        for call in sorted(
            (node for node in ast.walk(tree) if isinstance(node, ast.Call)),
            key=_python_node_position,
        ):
            if _python_call_root_is_shadowed(call, call.func, local_shadows_by_call):
                continue
            dotted = _python_dotted_name(call.func)
            binding = bindings.get(dotted)
            call_position = _python_node_position(call)
            if binding is None or binding > call_position:
                continue
            root = dotted.split(".", 1)[0]
            if any(binding < write <= call_position for write in revokes.get(root, ())):
                continue
            count += 1
            source = ast.get_source_segment(file_contents[file_path], call) or ""
            schedulers.append(
                RuntimeScheduler(
                    name=f"crontab-{count}",
                    file_path=file_path,
                    scheduler_type="crontab",
                    cron=source.strip()[:120],
                )
            )
    return _dedupe_schedulers(schedulers)


def _python_crontab_bindings(
    tree: ast.Module,
) -> tuple[dict[str, tuple[int, int]], dict[str, tuple[tuple[int, int], ...]]]:
    """Top-level crontab imports plus later writes that revoke them after that point."""
    bindings: dict[str, tuple[int, int]] = {}
    revoke_positions: dict[str, list[tuple[int, int]]] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                if module == "celery.schedules" and alias.name == "crontab":
                    bindings[local] = _python_node_position(node)
                elif module == "celery" and alias.name == "schedules":
                    bindings[f"{local}.crontab"] = _python_node_position(node)
            continue
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".", 1)[0]
                if alias.name == "celery.schedules":
                    binding = alias.asname or alias.name
                    bindings[f"{binding}.crontab"] = _python_node_position(node)
            continue
        for name, write_position in _python_module_write_events(node):
            revoke_positions.setdefault(name, []).append(write_position)
    return bindings, {
        name: tuple(sorted(positions)) for name, positions in revoke_positions.items()
    }


def _discover_django_runtime(
    file_contents: dict[str, str],
    trees: dict[str, ast.Module] | None = None,
) -> list[RuntimeTask]:
    """Discover Django commands/signals only through proven AST bindings."""
    tasks: list[RuntimeTask] = []
    for file_path, tree in (trees or _python_ast_trees(file_contents)).items():
        tasks.extend(_discover_django_file_runtime(file_path, tree))
    return _dedupe_runtime_tasks(tasks)


def _discover_django_file_runtime(
    file_path: str, tree: ast.Module
) -> list[RuntimeTask]:
    """Django module facts in source order, rejecting generic lookalikes."""
    if _python_has_unmodelled_module_mutation(tree):
        return []
    tasks: list[RuntimeTask] = []
    defined_functions = {
        item.name
        for item in tree.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    commands_by_name: dict[str, RuntimeTask] = {}
    receiver_names: set[str] = set()
    signal_names: dict[str, str] = {}
    signal_module_names: set[str] = set()
    signal_module_paths: set[str] = set()
    base_command_names: set[str] = set()
    base_command_modules: set[str] = set()

    def revoke(names: set[str]) -> None:
        receiver_names.difference_update(names)
        signal_module_names.difference_update(names)
        base_command_names.difference_update(names)
        for module_path in tuple(signal_module_paths):
            if module_path.split(".", 1)[0] in names:
                signal_module_paths.discard(module_path)
        for module_path in tuple(base_command_modules):
            if module_path.split(".", 1)[0] in names:
                base_command_modules.discard(module_path)
        for name in names:
            signal_names.pop(name, None)

    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                commands_by_name.pop(local, None)
                revoke({local})
                if module == "django.dispatch" and alias.name == "receiver":
                    receiver_names.add(local)
                elif (
                    module == "django.db.models.signals"
                    and alias.name in _PYTHON_DJANGO_SIGNAL_NAMES
                ):
                    signal_names[local] = alias.name
                elif module == "django.db.models" and alias.name == "signals":
                    signal_module_names.add(local)
                elif (
                    module == "django.core.management.base"
                    and alias.name == "BaseCommand"
                ):
                    base_command_names.add(local)
            continue
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".", 1)[0]
                commands_by_name.pop(local, None)
                revoke({local})
                if alias.name == "django.db.models.signals":
                    signal_module_names.add(local)
                    signal_module_paths.add(alias.name)
                elif alias.name == "django.core.management.base":
                    base_command_modules.add(alias.name)
            continue
        if isinstance(node, ast.ClassDef):
            commands_by_name.pop(node.name, None)
            if any(
                _python_dotted_name(base) in base_command_names
                or (
                    _python_dotted_name(base).rsplit(".", 1)[0] in base_command_modules
                    and _python_dotted_name(base).endswith(".BaseCommand")
                )
                for base in node.bases
            ):
                commands_by_name[node.name] = RuntimeTask(
                    name=Path(file_path).stem.replace("_", "-"),
                    file_path=file_path,
                    runtime_kind="django_command",
                    decorator="BaseCommand",
                    triggers=["manage.py"],
                )
            revoke({node.name})
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            commands_by_name.pop(node.name, None)
            signal = _python_receiver_signal(
                node,
                receiver_names,
                signal_names,
                signal_module_names | signal_module_paths,
            )
            if signal:
                tasks.append(
                    RuntimeTask(
                        name=node.name,
                        file_path=file_path,
                        runtime_kind="django_signal",
                        decorator="receiver",
                        triggers=[signal],
                    )
                )
            revoke({node.name})
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            setattr_roots = {
                root
                for call in ast.walk(node.value)
                if isinstance(call, ast.Call) and (root := _python_setattr_root(call))
            }
            if setattr_roots:
                revoke(setattr_roots)
                continue
            signal, handler = _python_signal_connect(
                node.value, signal_names, signal_module_names | signal_module_paths
            )
            if signal and handler and handler in defined_functions:
                tasks.append(
                    RuntimeTask(
                        name=handler,
                        file_path=file_path,
                        runtime_kind="django_signal",
                        decorator="connect",
                        triggers=[signal],
                    )
                )
            continue
        rebound_names = {name for name, _ in _python_module_write_events(node)}
        for name in rebound_names:
            commands_by_name.pop(name, None)
        revoke(rebound_names)
    return [*tasks, *commands_by_name.values()]


def _python_receiver_signal(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    receiver_names: set[str],
    signal_names: dict[str, str],
    signal_module_names: set[str],
) -> str:
    for decorator in node.decorator_list:
        if not isinstance(decorator, ast.Call):
            continue
        if _python_dotted_name(decorator.func) not in receiver_names:
            continue
        if decorator.args:
            return _python_django_signal_name(
                decorator.args[0], signal_names, signal_module_names
            )
    return ""


def _python_signal_connect(
    call: ast.Call,
    signal_names: dict[str, str],
    signal_module_names: set[str],
) -> tuple[str, str]:
    if not isinstance(call.func, ast.Attribute) or call.func.attr != "connect":
        return "", ""
    signal = _python_django_signal_name(
        call.func.value, signal_names, signal_module_names
    )
    handler = (
        call.args[0].id if call.args and isinstance(call.args[0], ast.Name) else ""
    )
    return signal, handler


def _python_django_signal_name(
    node: ast.expr,
    signal_names: dict[str, str],
    signal_module_names: set[str],
) -> str:
    dotted = _python_dotted_name(node)
    if dotted in signal_names:
        return signal_names[dotted]
    parts = dotted.split(".") if dotted else []
    if parts and parts[-1] in _PYTHON_DJANGO_SIGNAL_NAMES:
        module_path = ".".join(parts[:-1])
        if module_path in signal_module_names:
            return parts[-1]
    return ""


_CHANNELS_CONSUMER_TYPES = frozenset({"AsyncWebsocketConsumer", "WebsocketConsumer"})
_CHANNELS_WEBSOCKET_MODULE = "channels.generic.websocket"
_DJANGO_ROUTE_MODULES = frozenset({"django.urls", "django.conf.urls"})


def _python_boto3_bindings(tree: ast.Module) -> tuple[set[str], set[str]]:
    """Names bound to the ``boto3`` module and to its ``client``/``resource`` factories."""
    modules: set[str] = set()
    factories: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "boto3":
                    modules.add(alias.asname or "boto3")
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module == "boto3"
            and not node.level
        ):
            for alias in node.names:
                if alias.name in {"client", "resource"}:
                    factories.add(alias.asname or alias.name)
    return modules, factories


def _python_is_sqs_factory_call(
    node: ast.expr | None, modules: set[str], factories: set[str]
) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute):
        if not (
            func.attr in {"client", "resource"}
            and isinstance(func.value, ast.Name)
            and func.value.id in modules
        ):
            return False
    elif not (isinstance(func, ast.Name) and func.id in factories):
        return False
    service = node.args[0] if node.args else None
    if service is None:
        service = next(
            (kw.value for kw in node.keywords if kw.arg == "service_name"), None
        )
    return _python_string_literal(service) == "sqs"


def _discover_python_sqs_consumers(
    python_files: dict[str, str], python_trees: dict[str, ast.Module]
) -> list[RuntimeTask]:
    """SQS pollers proven by a boto3 SQS client's ``receive_message`` call.

    The receiver must be a name or attribute whose every assignment in the file
    is ``boto3.client('sqs')``; a same-named parameter, a reassignment, or a
    client of any other service voids it. Quoted text and comments are never
    parsed because the whole check runs on the AST.
    """
    tasks: list[RuntimeTask] = []
    for file_path in python_files:
        tree = python_trees.get(file_path)
        if tree is None:
            continue
        modules, factories = _python_boto3_bindings(tree)
        if not modules and not factories:
            continue
        verdict: dict[str, bool] = {}
        for node in ast.walk(tree):
            targets: list[ast.expr] = []
            value: ast.expr | None = None
            if isinstance(node, ast.Assign):
                targets, value = list(node.targets), node.value
            elif isinstance(node, ast.AnnAssign):
                targets, value = [node.target], node.value
            elif isinstance(node, (ast.AugAssign, ast.NamedExpr)):
                targets = [node.target]
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                targets = [node.target]
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                targets = [i.optional_vars for i in node.items if i.optional_vars]
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                args = node.args
                for arg in (
                    *args.posonlyargs,
                    *args.args,
                    *args.kwonlyargs,
                    *([args.vararg] if args.vararg else []),
                    *([args.kwarg] if args.kwarg else []),
                ):
                    verdict[arg.arg] = False
            for target in targets:
                for leaf in ast.walk(target):
                    if isinstance(leaf, (ast.Name, ast.Attribute)):
                        name = _python_dotted_name(leaf)
                        if not name:
                            continue
                        is_sqs = target is leaf and _python_is_sqs_factory_call(
                            value, modules, factories
                        )
                        verdict[name] = verdict.get(name, True) and is_sqs
        sqs_clients = {name for name, ok in verdict.items() if ok}
        if not sqs_clients:
            continue

        def visit(node: ast.AST, function: str) -> None:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                function = node.name
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "receive_message"
                and _python_dotted_name(node.func.value) in sqs_clients
            ):
                url = next(
                    (
                        _python_string_literal(kw.value)
                        for kw in node.keywords
                        if kw.arg == "QueueUrl"
                    ),
                    "",
                )
                queue = url.rstrip("/").rsplit("/", 1)[-1] if url else ""
                tasks.append(
                    RuntimeTask(
                        name=queue or function or "sqs_consumer",
                        file_path=file_path,
                        runtime_kind="sqs_consumer",
                        decorator="receive_message",
                        queue=queue,
                    )
                )
            for child in ast.iter_child_nodes(node):
                visit(child, function)

        visit(tree, "")
    return _dedupe_runtime_tasks(tasks)


def _discover_python_realtime_consumers(
    file_contents: dict[str, str],
    trees: dict[str, ast.Module] | None = None,
) -> list[RealtimeConsumer]:
    """Discover Channels consumers only through AST-proven framework bindings."""
    consumers: list[RealtimeConsumer] = []
    imported_routes: dict[tuple[str, str], set[str]] = {}
    for file_path, tree in (trees or _python_ast_trees(file_contents)).items():
        if _python_has_unmodelled_module_mutation(tree):
            continue
        consumer_names: dict[str, str] = {}
        consumer_modules: set[str] = set()
        route_name_events: dict[str, list[tuple[tuple[int, int], bool]]] = {}
        route_module_events: dict[str, list[tuple[tuple[int, int], bool]]] = {}
        auth_name_events: dict[str, list[tuple[tuple[int, int], bool]]] = {}
        auth_module_events: dict[str, list[tuple[tuple[int, int], bool]]] = {}
        consumer_import_events: dict[
            str, list[tuple[tuple[int, int], tuple[str, str] | None]]
        ] = {}
        class_nodes: dict[str, tuple[str, ast.ClassDef]] = {}

        def record(
            events: dict[str, list[tuple[tuple[int, int], bool]]],
            name: str,
            position: tuple[int, int],
            available: bool,
        ) -> None:
            events.setdefault(name, []).append((position, available))

        def revoke(name: str, position: tuple[int, int]) -> None:
            consumer_names.pop(name, None)
            for module_path in tuple(consumer_modules):
                if module_path == name or module_path.startswith(f"{name}."):
                    consumer_modules.discard(module_path)
            record(route_name_events, name, position, False)
            record(auth_name_events, name, position, False)
            consumer_import_events.setdefault(name, []).append((position, None))
            for events in (route_module_events, auth_module_events):
                for module_name in tuple(events):
                    if module_name == name or module_name.startswith(f"{name}."):
                        record(events, module_name, position, False)

        for node in tree.body:
            position = _python_node_position(node)
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    local = alias.asname or alias.name
                    revoke(local, position)
                    if (
                        module == _CHANNELS_WEBSOCKET_MODULE
                        and alias.name in _CHANNELS_CONSUMER_TYPES
                    ):
                        consumer_names[local] = alias.name
                    elif module == "channels.generic" and alias.name == "websocket":
                        consumer_modules.add(local)
                    elif module in _DJANGO_ROUTE_MODULES and alias.name in {
                        "path",
                        "re_path",
                    }:
                        record(route_name_events, local, position, True)
                    elif (
                        module == "channels.auth"
                        and alias.name == "AuthMiddlewareStack"
                    ):
                        record(auth_name_events, local, position, True)
                    else:
                        imported_path = _python_import_module_file(
                            file_path, module, node.level
                        )
                        if imported_path:
                            consumer_import_events.setdefault(local, []).append(
                                (position, (imported_path, alias.name))
                            )
                continue
            if isinstance(node, ast.Import):
                for alias in node.names:
                    local = alias.asname or alias.name.split(".", 1)[0]
                    revoke(local, position)
                    module_binding = alias.asname or alias.name
                    if alias.name == _CHANNELS_WEBSOCKET_MODULE:
                        consumer_modules.add(module_binding)
                    elif alias.name in _DJANGO_ROUTE_MODULES:
                        record(route_module_events, module_binding, position, True)
                    elif alias.name == "channels.auth":
                        record(auth_module_events, module_binding, position, True)
                continue
            if isinstance(node, ast.ClassDef):
                revoke(node.name, position)
                class_nodes.pop(node.name, None)
                consumer_type = _python_channels_consumer_type(
                    node, consumer_names, consumer_modules
                )
                if consumer_type:
                    class_nodes[node.name] = (consumer_type, node)
                continue
            for name, write_position in _python_module_write_events(node):
                revoke(name, write_position)

        def names_at(
            events: dict[str, list[tuple[tuple[int, int], bool]]],
            position: tuple[int, int],
        ) -> set[str]:
            available: set[str] = set()
            for name, history in events.items():
                for event_position, enabled in reversed(history):
                    if event_position <= position:
                        if enabled:
                            available.add(name)
                        break
            return available

        def imported_consumer_at(
            name: str, position: tuple[int, int]
        ) -> tuple[str, str] | None:
            for event_position, target in reversed(
                consumer_import_events.get(name, ())
            ):
                if event_position <= position:
                    return target
            return None

        local_shadows_by_call = _python_local_shadows_by_call(tree)
        routes_by_consumer = {name: set() for name in class_nodes}
        auth_used = any(
            not _python_call_root_is_shadowed(call, call.func, local_shadows_by_call)
            and _python_channels_auth_call(
                call,
                names_at(auth_name_events, _python_node_position(call)),
                names_at(auth_module_events, _python_node_position(call)),
            )
            for call in ast.walk(tree)
            if isinstance(call, ast.Call)
        )
        for call in ast.walk(tree):
            if (
                not isinstance(call, ast.Call)
                or _python_call_root_is_shadowed(call, call.func, local_shadows_by_call)
                or not _python_channels_route_call(
                    call,
                    names_at(route_name_events, _python_node_position(call)),
                    names_at(route_module_events, _python_node_position(call)),
                )
            ):
                continue
            consumer_name = _python_channels_route_consumer(call)
            route = _python_string_literal(call.args[0]) if call.args else ""
            if not consumer_name or not route:
                continue
            call_position = _python_node_position(call)
            local_consumer = class_nodes.get(consumer_name)
            if (
                local_consumer is not None
                and _python_node_position(local_consumer[1]) <= call_position
            ):
                routes_by_consumer[consumer_name].add(route)
            else:
                target = imported_consumer_at(consumer_name, call_position)
                if target is not None:
                    imported_routes.setdefault(target, set()).add(route)

        for name, (consumer_type, class_node) in class_nodes.items():
            auth_hints: list[str] = []
            if auth_used:
                auth_hints.append("AuthMiddlewareStack")
            if _python_channels_scope_user(class_node):
                auth_hints.append("scope_user")
            consumers.append(
                RealtimeConsumer(
                    name=name,
                    file_path=file_path,
                    consumer_type=consumer_type,
                    routes=sorted(routes_by_consumer[name])[:10],
                    groups=sorted(_python_channels_groups(class_node))[:10],
                    auth_hints=auth_hints,
                )
            )
    for consumer in consumers:
        extra = imported_routes.get((consumer.file_path, consumer.name))
        if extra:
            consumer.routes = sorted(set(consumer.routes) | extra)[:10]
    return _dedupe_consumers(consumers)


def _python_imported_module_member(
    dotted: str, module_paths: set[str], members: AbstractSet[str]
) -> str:
    """Exact member reached through a proven `import <module path>` binding.

    `import a.b.c` exposes `a.b.c.member`, never `a.member`; only the local
    dotted path Python actually binds may prove a framework receiver.
    """
    for prefix in module_paths:
        if dotted.startswith(f"{prefix}."):
            member = dotted[len(prefix) + 1 :]
            if member in members:
                return member
    return ""


def _python_channels_consumer_type(
    node: ast.ClassDef,
    consumer_names: dict[str, str],
    consumer_modules: set[str],
) -> str:
    """Framework consumer base proven by a prior Channels import."""
    for base in node.bases:
        dotted = _python_dotted_name(base)
        if dotted in consumer_names:
            return consumer_names[dotted]
        member = _python_imported_module_member(
            dotted, consumer_modules, _CHANNELS_CONSUMER_TYPES
        )
        if member:
            return member
    return ""


def _python_channels_route_call(
    call: ast.Call,
    route_names: set[str],
    route_modules: set[str],
) -> bool:
    """A `path`/`re_path` call bound to Django's routing module."""
    dotted = _python_dotted_name(call.func)
    if dotted in route_names:
        return True
    return bool(
        _python_imported_module_member(dotted, route_modules, {"path", "re_path"})
    )


def _python_channels_route_consumer(call: ast.Call) -> str:
    """Class name supplied as a real `Consumer.as_asgi()` route endpoint."""
    if len(call.args) < 2 or not isinstance(call.args[1], ast.Call):
        return ""
    func = call.args[1].func
    if (
        not isinstance(func, ast.Attribute)
        or func.attr != "as_asgi"
        or not isinstance(func.value, ast.Name)
    ):
        return ""
    return func.value.id


def _python_channels_groups(node: ast.ClassDef) -> set[str]:
    """Literal Channels group operations performed by one consumer class."""
    groups: set[str] = set()
    for call in ast.walk(node):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            continue
        if call.func.attr not in {"group_add", "group_discard", "group_send"}:
            continue
        layer = call.func.value
        if not (
            isinstance(layer, ast.Attribute)
            and layer.attr == "channel_layer"
            and isinstance(layer.value, ast.Name)
            and layer.value.id == "self"
        ):
            continue
        if call.args:
            group = _python_string_literal(call.args[0])
            if group:
                groups.add(group)
    return groups


def _python_channels_auth_call(
    call: ast.Call, auth_names: set[str], auth_modules: set[str]
) -> bool:
    """Whether a call resolves to an imported Channels auth middleware."""
    dotted = _python_dotted_name(call.func)
    return dotted in auth_names or any(
        dotted == f"{module}.AuthMiddlewareStack" for module in auth_modules
    )


def _python_channels_scope_user(node: ast.ClassDef) -> bool:
    """A structural `self.scope['user']` access within one consumer class."""
    for current in ast.walk(node):
        if not isinstance(current, ast.Subscript):
            continue
        if not (
            isinstance(current.value, ast.Attribute)
            and current.value.attr == "scope"
            and isinstance(current.value.value, ast.Name)
            and current.value.value.id == "self"
        ):
            continue
        if _python_string_literal(current.slice) == "user":
            return True
    return False
