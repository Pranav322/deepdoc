"""Source-ordered Python bindings, shadowing and mutation tracking."""

from __future__ import annotations

import ast
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence


def _python_ast_trees(file_contents: dict[str, str]) -> dict[str, ast.Module]:
    """One strict Python AST per source file; syntax errors yield no facts."""
    trees: dict[str, ast.Module] = {}
    for file_path, content in file_contents.items():
        try:
            trees[file_path] = ast.parse(content)
        except SyntaxError:
            continue
    return trees


def _python_has_unmodelled_module_mutation(tree: ast.Module) -> bool:
    """Whether unmodelled execution can rebind arbitrary module runtime names.

    Direct ``exec`` and a reflected module write through a non-literal key both
    leave every binding in the module unknowable, so the module fails closed.
    """
    if _python_has_module_locals_mutation(tree):
        return True
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id == "exec":
                return True
            if (
                isinstance(node.func, ast.Name)
                and node.func.id == "setattr"
                and len(node.args) >= 2
                and _python_is_globals_call(node.args[0])
                and not _python_string_literal(node.args[1])
            ):
                return True
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in {"update", "setdefault", "pop", "__setitem__"}
                and _python_is_globals_call(node.func.value)
            ):
                return True
        if isinstance(node, ast.Subscript) and _python_is_globals_call(node.value):
            if isinstance(
                node.ctx, (ast.Store, ast.Del)
            ) and not _python_string_literal(node.slice):
                return True
    return False


def _python_has_module_locals_mutation(tree: ast.Module) -> bool:
    """Whether module-level ``locals()`` is used as a mutable globals alias."""

    def visit(node: ast.AST) -> bool:
        if node is not tree and isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
        ):
            return False
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in {
                "update",
                "setdefault",
                "pop",
                "__setitem__",
            } and _python_is_locals_call(node.func.value):
                return True
        if isinstance(node, ast.Subscript) and _python_is_locals_call(node.value):
            if isinstance(node.ctx, (ast.Store, ast.Del)):
                return True
        return any(visit(child) for child in ast.iter_child_nodes(node))

    return visit(tree)


_PYTHON_DJANGO_SIGNAL_NAMES = frozenset(
    {
        "pre_init",
        "post_init",
        "pre_save",
        "post_save",
        "pre_delete",
        "post_delete",
        "m2m_changed",
        "class_prepared",
        "request_started",
        "request_finished",
        "got_request_exception",
    }
)


def _python_string_literal(node: ast.AST | None) -> str:
    return (
        node.value
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        else ""
    )


def _python_dispatch_mutation_positions(
    tree: ast.Module,
) -> tuple[dict[str, tuple[tuple[int, int], ...]], tuple[tuple[int, int], ...]]:
    """Source-ordered receiver mutations that invalidate later dispatch proof."""
    root_positions: dict[str, list[tuple[int, int]]] = {}
    taint_all_positions: list[tuple[int, int]] = []

    def record_root(name: str, position: tuple[int, int]) -> None:
        if name:
            root_positions.setdefault(name, []).append(position)

    def record_target(target: ast.expr, position: tuple[int, int]) -> None:
        if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Call):
            if (
                isinstance(target.value.func, ast.Name)
                and target.value.func.id == "globals"
            ):
                name = _python_string_literal(target.slice)
                if name:
                    record_root(name, position)
                else:
                    taint_all_positions.append(position)
                return
        if isinstance(target, ast.Name):
            return
        root = target
        while isinstance(root, (ast.Attribute, ast.Subscript)):
            root = root.value
        if isinstance(root, ast.Name):
            record_root(root.id, position)

    for node in ast.walk(tree):
        position = _python_node_position(node)
        if isinstance(node, ast.Assign):
            for target in node.targets:
                record_target(target, position)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            record_target(node.target, position)
        elif isinstance(node, ast.Delete):
            for target in node.targets:
                record_target(target, position)
        elif isinstance(node, ast.Call):
            record_root(_python_setattr_root(node), position)
    return (
        {name: tuple(sorted(positions)) for name, positions in root_positions.items()},
        tuple(sorted(taint_all_positions)),
    )


@dataclass(frozen=True)
class _PythonBindingEvent:
    """One source-ordered module binding, or an explicit invalidation."""

    role: str = ""
    target: str = ""


@dataclass(frozen=True)
class _PythonBindingHistory:
    """Binary-searchable source positions for one Python module name."""

    positions: tuple[tuple[int, int], ...]
    events: tuple[_PythonBindingEvent, ...]

    def at(self, position: tuple[int, int]) -> _PythonBindingEvent | None:
        index = bisect_right(self.positions, position) - 1
        return self.events[index] if index >= 0 else None


@dataclass(frozen=True)
class _PythonRuntimeBindings:
    """All top-level bindings relevant to dispatch evidence in one file."""

    histories: dict[str, _PythonBindingHistory]


_PYTHON_TASK_ROLE = "task"
_PYTHON_TASK_MODULE_ROLE = "task_module"
_PYTHON_SIGNAL_ROLE = "signal"
_PYTHON_SIGNAL_MODULE_ROLE = "signal_module"


def _python_runtime_bindings(
    file_path: str,
    tree: ast.Module,
    task_definitions_by_path: dict[str, set[Any]],
    task_exports_by_path: dict[str, set[str]],
) -> _PythonRuntimeBindings:
    """Exact-position module binding histories for task and signal receivers."""
    if _python_has_unmodelled_module_mutation(tree):
        return _PythonRuntimeBindings({})
    raw_histories: dict[str, list[tuple[tuple[int, int], _PythonBindingEvent]]] = {}

    def record(
        name: str,
        position: tuple[int, int],
        role: str = "",
        target: str = "",
    ) -> None:
        if name:
            raw_histories.setdefault(name, []).append(
                (position, _PythonBindingEvent(role, target))
            )

    local_task_definitions = task_definitions_by_path.get(file_path, set())
    for node in tree.body:
        position = _python_node_position(node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            is_task_definition = (node.name, position) in local_task_definitions
            record(
                node.name,
                position,
                _PYTHON_TASK_ROLE if is_task_definition else "",
                node.name if is_task_definition else "",
            )
            continue
        if isinstance(node, ast.ClassDef):
            record(node.name, position)
            continue
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            task_path = _python_import_module_file(file_path, module, node.level)
            imported_tasks = task_exports_by_path.get(task_path, set())
            for alias in node.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                if alias.name in imported_tasks:
                    record(
                        local,
                        position,
                        _PYTHON_TASK_ROLE,
                        f"{task_path}::{alias.name}",
                    )
                elif (
                    module == "django.db.models.signals"
                    and alias.name in _PYTHON_DJANGO_SIGNAL_NAMES
                ):
                    record(local, position, _PYTHON_SIGNAL_ROLE, alias.name)
                elif module == "django.db.models" and alias.name == "signals":
                    record(local, position, _PYTHON_SIGNAL_MODULE_ROLE, local)
                else:
                    module_path = _python_import_module_file(
                        file_path,
                        f"{module}.{alias.name}" if module else alias.name,
                        node.level,
                    )
                    if module_path in task_exports_by_path:
                        record(
                            local,
                            position,
                            _PYTHON_TASK_MODULE_ROLE,
                            f"{module_path}::{local}",
                        )
                    else:
                        record(local, position)
            continue
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".", 1)[0]
                if alias.name == "django.db.models.signals":
                    record(local, position, _PYTHON_SIGNAL_MODULE_ROLE, alias.name)
                    continue
                task_path = _python_import_module_file(file_path, alias.name, 0)
                if task_path in task_exports_by_path:
                    record(
                        local,
                        position,
                        _PYTHON_TASK_MODULE_ROLE,
                        f"{task_path}::{alias.asname or alias.name}",
                    )
                else:
                    record(local, position)
            continue
        for name, write_position in _python_module_write_events(node):
            record(name, write_position)

    global_stores = _python_function_global_stores(tree)
    for node in tree.body:
        if not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call):
            continue
        func = node.value.func
        if not isinstance(func, ast.Name):
            continue
        for name in global_stores.get(func.id, ()):
            record(name, _python_node_position(node.value))

    histories: dict[str, _PythonBindingHistory] = {}
    for name, events in raw_histories.items():
        ordered = sorted(events, key=lambda item: item[0])
        histories[name] = _PythonBindingHistory(
            tuple(position for position, _ in ordered),
            tuple(event for _, event in ordered),
        )
    return _PythonRuntimeBindings(histories)


def _python_module_write_events(node: ast.AST) -> list[tuple[str, tuple[int, int]]]:
    """Potential module writes, excluding nested execution scopes and bare annotations."""
    writes: list[tuple[str, tuple[int, int]]] = []

    def visit(current: ast.AST) -> None:
        if isinstance(current, ast.ExceptHandler):
            if current.name:
                writes.append((current.name, _python_after_node_position(current)))
            for child in ast.iter_child_nodes(current):
                visit(child)
            return
        if isinstance(current, ast.Match):
            capture_names = {
                name
                for case in current.cases
                for name in _python_match_capture_names(case.pattern)
            }
            for child in ast.iter_child_nodes(current):
                visit(child)
            for name in capture_names:
                writes.append((name, _python_after_node_position(current)))
            return
        if isinstance(current, ast.Call):
            root = _python_setattr_root(current)
            if root:
                writes.append((root, _python_node_position(current)))
            for child in ast.iter_child_nodes(current):
                visit(child)
            return
        if isinstance(current, ast.Delete):
            for name in _python_delete_names(current):
                writes.append((name, _python_node_position(current)))
            return
        if isinstance(current, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            if isinstance(current, ast.AnnAssign) and current.value is None:
                return
            for name in _python_assignment_names(current):
                writes.append((name, _python_node_position(current)))
            value = current.value
            if value is not None:
                visit(value)
            return
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            writes.append((current.name, _python_node_position(current)))
            return
        if isinstance(current, ast.Lambda):
            return
        if isinstance(current, ast.Import):
            for alias in current.names:
                writes.append(
                    (
                        alias.asname or alias.name.split(".", 1)[0],
                        _python_node_position(current),
                    )
                )
            return
        if isinstance(current, ast.ImportFrom):
            for alias in current.names:
                if alias.name != "*":
                    writes.append(
                        (alias.asname or alias.name, _python_node_position(current))
                    )
            return
        if isinstance(current, ast.AnnAssign) and current.value is None:
            return
        if isinstance(current, ast.Name) and isinstance(
            current.ctx, (ast.Store, ast.Del)
        ):
            writes.append((current.id, _python_node_position(current)))
        for child in ast.iter_child_nodes(current):
            visit(child)

    visit(node)
    return writes


def _python_is_globals_call(node: Optional[ast.AST]) -> bool:
    """A bare ``globals()`` call, which exposes the module binding namespace."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "globals"
        and not node.args
        and not node.keywords
    )


def _python_is_locals_call(node: Optional[ast.AST]) -> bool:
    """A bare module ``locals()`` candidate; caller establishes module scope."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "locals"
        and not node.args
        and not node.keywords
    )


def _python_setattr_root(node: ast.Call) -> str:
    """Root object changed by direct ``setattr(receiver, member, value)``.

    ``setattr(globals(), "name", value)`` rebinds the module name itself, so a
    literal member there names the binding it revokes.
    """
    if (
        not isinstance(node.func, ast.Name)
        or node.func.id != "setattr"
        or len(node.args) < 2
    ):
        return ""
    target = node.args[0]
    if _python_is_globals_call(target):
        return _python_string_literal(node.args[1])
    while isinstance(target, (ast.Attribute, ast.Subscript)):
        target = target.value
    return target.id if isinstance(target, ast.Name) else ""


def _python_binding_at(
    bindings: _PythonRuntimeBindings, name: str, position: tuple[int, int]
) -> _PythonBindingEvent | None:
    history = bindings.histories.get(name)
    return history.at(position) if history is not None else None


def _python_local_shadows_by_call(tree: ast.Module) -> dict[int, frozenset[str]]:
    """Lexical names shadowing an outer runtime binding at each call site."""
    shadows_by_call: dict[int, frozenset[str]] = {}

    def visit(node: ast.AST, scopes: tuple[frozenset[str], ...]) -> None:
        if isinstance(node, ast.Call):
            shadows_by_call[id(node)] = frozenset().union(*scopes)
        if isinstance(node, ast.Match):
            visit(node.subject, scopes)
            for case in node.cases:
                case_scope = _python_match_capture_names(case.pattern)
                if case.guard is not None:
                    visit(case.guard, (*scopes, case_scope))
                for statement in case.body:
                    visit(statement, (*scopes, case_scope))
            return
        if isinstance(node, ast.ExceptHandler):
            if node.type is not None:
                visit(node.type, scopes)
            handler_scope = frozenset({node.name}) if node.name else frozenset()
            for statement in node.body:
                visit(statement, (*scopes, handler_scope))
            return
        if isinstance(
            node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
        ):
            comprehension_scope = frozenset(
                _python_write_target_names(
                    tuple(generator.target for generator in node.generators)
                )
            )
            for child in ast.iter_child_nodes(node):
                visit(child, (*scopes, comprehension_scope))
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                visit(decorator, scopes)
            for default in (*node.args.defaults, *node.args.kw_defaults):
                if default is not None:
                    visit(default, scopes)
            local_scope = _python_scope_bound_names(node)
            for statement in node.body:
                visit(statement, (*scopes, local_scope))
            return
        if isinstance(node, ast.Lambda):
            for default in (*node.args.defaults, *node.args.kw_defaults):
                if default is not None:
                    visit(default, scopes)
            visit(node.body, (*scopes, _python_scope_bound_names(node)))
            return
        if isinstance(node, ast.ClassDef):
            for decorator in node.decorator_list:
                visit(decorator, scopes)
            for base in node.bases:
                visit(base, scopes)
            for keyword in node.keywords:
                visit(keyword.value, scopes)
            class_scope = _python_scope_bound_names(node)
            for statement in node.body:
                # Class attributes are not lexical variables inside methods.
                method_scopes = (
                    scopes
                    if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
                    else (*scopes, class_scope)
                )
                visit(statement, method_scopes)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, scopes)

    visit(tree, ())
    return shadows_by_call


def _python_match_capture_names(pattern: ast.pattern) -> frozenset[str]:
    """Names a structural pattern binds inside one match case."""
    names: set[str] = set()
    for node in ast.walk(pattern):
        if isinstance(node, ast.MatchAs) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.MatchStar) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            names.add(node.rest)
    return frozenset(names)


def _python_scope_bound_names(
    scope: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef,
) -> frozenset[str]:
    """Bindings created in one lexical Python scope, excluding nested bodies."""
    names: set[str] = set()
    if not isinstance(scope, ast.ClassDef):
        for argument in (
            *scope.args.posonlyargs,
            *scope.args.args,
            *scope.args.kwonlyargs,
        ):
            names.add(argument.arg)
        if scope.args.vararg is not None:
            names.add(scope.args.vararg.arg)
        if scope.args.kwarg is not None:
            names.add(scope.args.kwarg.arg)

    def collect(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            return
        if isinstance(node, ast.Lambda):
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".", 1)[0])
            return
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    names.add(alias.asname or alias.name)
            return
        if isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        if isinstance(node, ast.Match):
            for case in node.cases:
                names.update(_python_match_capture_names(case.pattern))
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            # They can redirect a reference away from the discovered import;
            # suppressing the evidence is safer than guessing the outer value.
            names.update(node.names)
        for child in ast.iter_child_nodes(node):
            collect(child)

    body = scope.body if not isinstance(scope, ast.Lambda) else (scope.body,)
    for statement in body:
        collect(statement)
    return frozenset(names)


def _python_call_root_is_shadowed(
    call: ast.Call,
    receiver: ast.expr,
    shadows_by_call: dict[int, frozenset[str]],
) -> bool:
    """Whether a receiver's root name is bound locally at this call site."""
    dotted = _python_dotted_name(receiver)
    if not dotted:
        return True
    return dotted.split(".", 1)[0] in shadows_by_call.get(id(call), frozenset())


def _python_import_module_file(file_path: str, module: str, level: int) -> str:
    """Conservative .py path for a source-level import module."""
    parent_parts = list(Path(file_path).parent.parts)
    if level:
        climb = level - 1
        if climb > len(parent_parts):
            return ""
        parts = parent_parts[: len(parent_parts) - climb]
    else:
        parts = []
    if module:
        parts.extend(module.split("."))
    return Path(*parts).with_suffix(".py").as_posix() if parts else ""


def _python_bound_task_target(
    node: ast.expr,
    position: tuple[int, int],
    bindings: _PythonRuntimeBindings,
    task_exports_by_path: dict[str, set[str]],
) -> str:
    dotted = _python_dotted_name(node)
    if not dotted:
        return ""
    parts = dotted.split(".")
    binding = _python_binding_at(bindings, parts[0], position)
    if binding is None:
        return ""
    if len(parts) == 1:
        return binding.target if binding.role == _PYTHON_TASK_ROLE else ""
    if binding.role != _PYTHON_TASK_MODULE_ROLE:
        return ""
    if "::" not in binding.target:
        return ""
    task_path, module_prefix = binding.target.split("::", 1)
    candidate = parts[-1]
    if ".".join(parts[:-1]) != module_prefix:
        return ""
    return (
        f"{task_path}::{candidate}"
        if candidate in task_exports_by_path.get(task_path, set())
        else ""
    )


def _python_bound_signal_target(
    node: ast.expr,
    position: tuple[int, int],
    bindings: _PythonRuntimeBindings,
) -> str:
    dotted = _python_dotted_name(node)
    if not dotted:
        return ""
    parts = dotted.split(".")
    binding = _python_binding_at(bindings, parts[0], position)
    if binding is None:
        return ""
    if len(parts) == 1:
        return binding.target if binding.role == _PYTHON_SIGNAL_ROLE else ""
    if binding.role != _PYTHON_SIGNAL_MODULE_ROLE:
        return ""
    candidate = parts[-1]
    prefix = binding.target or parts[0]
    module_path = ".".join(parts[:-1])
    if module_path != prefix:
        return ""
    return candidate if candidate in _PYTHON_DJANGO_SIGNAL_NAMES else ""


def _python_dotted_name(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _python_dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else ""
    return ""


def _python_assignment_value(node: ast.Assign | ast.AnnAssign) -> ast.expr | None:
    return node.value


def _python_write_target_names(targets: Sequence[ast.expr]) -> set[str]:
    """Lexical names or roots whose value is changed by write/delete targets."""
    names = {
        item.id
        for target in targets
        for item in ast.walk(target)
        if isinstance(item, ast.Name) and isinstance(item.ctx, (ast.Store, ast.Del))
    }
    for target in targets:
        # `globals()["name"] = ...` rebinds the module name, not a container member.
        if isinstance(target, ast.Subscript) and _python_is_globals_call(target.value):
            literal = _python_string_literal(target.slice)
            if literal:
                names.add(literal)
            continue
        root = target
        while isinstance(root, (ast.Attribute, ast.Subscript)):
            root = root.value
        if isinstance(root, ast.Name):
            names.add(root.id)
    return names


def _python_assignment_names(
    node: ast.Assign | ast.AnnAssign | ast.AugAssign,
) -> set[str]:
    """Names whose runtime binding is changed by an assignment target."""
    targets = node.targets if isinstance(node, ast.Assign) else (node.target,)
    return _python_write_target_names(targets)


def _python_function_global_stores(tree: ast.Module) -> dict[str, tuple[str, ...]]:
    """Names each top-level function assigns through a ``global`` declaration."""
    stores: dict[str, tuple[str, ...]] = {}
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        declared: set[str] = set()
        assigned: set[str] = set()
        for child in ast.walk(node):
            if isinstance(child, ast.Global):
                declared.update(child.names)
            elif isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                assigned.add(child.id)
        rebound = tuple(sorted(declared & assigned))
        if rebound:
            stores[node.name] = rebound
    return stores


def _python_direct_store_names(node: ast.Assign | ast.AnnAssign) -> set[str]:
    """Bare names rebound by this assignment, not attribute/subscript roots."""
    targets = node.targets if isinstance(node, ast.Assign) else (node.target,)
    names: set[str] = set()
    for target in targets:
        if isinstance(target, ast.Name):
            names.add(target.id)
        elif isinstance(target, ast.Tuple):
            for elt in target.elts:
                if isinstance(elt, ast.Name):
                    names.add(elt.id)
    return names


def _python_delete_names(node: ast.Delete) -> set[str]:
    """Names whose runtime binding is removed by a delete target."""
    return _python_write_target_names(tuple(node.targets))


def _python_node_position(node: ast.AST) -> tuple[int, int]:
    return (getattr(node, "lineno", 0), getattr(node, "col_offset", 0))


def _python_after_node_position(node: ast.AST) -> tuple[int, int]:
    """First source position after one AST node's lexical execution scope."""
    return (
        getattr(node, "end_lineno", getattr(node, "lineno", 0)),
        getattr(node, "end_col_offset", getattr(node, "col_offset", 0)),
    )
