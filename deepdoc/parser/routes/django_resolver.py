"""Resolve Django URL configurations, includes and handler ownership."""

from __future__ import annotations

import ast
import copy
import re
from pathlib import Path

from .base import APIEndpoint
from .common import dedupe_endpoints, join_route_path
from .django import (
    extract_django_class_views,
    extract_django_function_methods,
    extract_django_handler_name,
    extract_django_router_endpoints,
    infer_django_handler_methods,
    normalize_django_route,
    unwrap_django_handler_expr,
)
from .python_index import (
    PythonImportIndex,
    _resolve_python_constant,
    _resolve_python_module_path,
)
from .python_shared import call_argument, call_name
from .resolver_paths import _normalize_endpoint


def _resolve_django_repo_endpoints(
    repo_root: Path,
    file_contents: dict[str, str],
    py_index: dict[str, PythonImportIndex],
) -> list[APIEndpoint]:
    """Resolve Django URL trees with settings prefixes, includes, and view ownership."""
    root_files = _find_django_root_url_files(file_contents, py_index)
    if not root_files:
        return []

    known_files = set(file_contents)
    resolved: list[APIEndpoint] = []
    for root_file in root_files:
        resolved.extend(
            _expand_django_urlpatterns(
                repo_root,
                root_file,
                prefix="",
                file_contents=file_contents,
                py_index=py_index,
                known_files=known_files,
                stack=set(),
            )
        )
    return dedupe_endpoints(resolved)


def _find_django_root_url_files(
    file_contents: dict[str, str],
    py_index: dict[str, PythonImportIndex],
) -> list[str]:
    known_files = set(file_contents)
    root_files: list[str] = []

    for rel_path in sorted(file_contents):
        if not rel_path.endswith("settings.py"):
            continue
        root_module = _resolve_python_constant("ROOT_URLCONF", rel_path, py_index)
        if not root_module:
            continue
        root_file = _resolve_python_module_path(
            rel_path,
            root_module,
            known_files,
            imported_name=None,
        )
        if root_file:
            root_files.append(root_file)

    if root_files:
        return sorted(set(root_files))

    return sorted(
        rel_path
        for rel_path in file_contents
        if rel_path.endswith("/urls.py") or rel_path == "urls.py"
    )


def _expand_django_urlpatterns(
    repo_root: Path,
    rel_path: str,
    *,
    prefix: str,
    file_contents: dict[str, str],
    py_index: dict[str, PythonImportIndex],
    known_files: set[str],
    stack: set[str],
) -> list[APIEndpoint]:
    if rel_path in stack:
        return []
    stack.add(rel_path)

    content = file_contents.get(rel_path, "")
    if not content:
        stack.discard(rel_path)
        return []

    try:
        module = ast.parse(content)
    except SyntaxError:
        stack.discard(rel_path)
        return []

    bindings = _collect_python_bindings(module)
    class_views = extract_django_class_views(content)
    routers = extract_django_router_endpoints(content, class_views)
    route_nodes = _extract_urlpattern_nodes(module)

    endpoints: list[APIEndpoint] = []
    for node in route_nodes:
        endpoints.extend(
            _expand_django_pattern_node(
                repo_root,
                rel_path,
                content,
                node,
                prefix=prefix,
                file_contents=file_contents,
                py_index=py_index,
                known_files=known_files,
                bindings=bindings,
                routers=routers,
                stack=stack,
            )
        )

    stack.discard(rel_path)
    return endpoints


def _extract_urlpattern_nodes(module: ast.Module) -> list[ast.AST]:
    for node in module.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "urlpatterns":
                    return _flatten_urlpattern_value(node.value)
        if isinstance(node, ast.AnnAssign):
            target = node.target
            if (
                isinstance(target, ast.Name)
                and target.id == "urlpatterns"
                and node.value
            ):
                return _flatten_urlpattern_value(node.value)
    return []


def _flatten_urlpattern_value(value: ast.AST) -> list[ast.AST]:
    if isinstance(value, ast.List):
        return list(value.elts)
    if isinstance(value, ast.Tuple):
        return list(value.elts)
    return []


def _collect_python_bindings(module: ast.Module) -> dict[str, ast.AST]:
    bindings: dict[str, ast.AST] = {}
    for node in module.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    bindings[target.id] = node.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.value
        ):
            bindings[node.target.id] = node.value
    return bindings


def _expand_django_pattern_node(
    repo_root: Path,
    rel_path: str,
    content: str,
    node: ast.AST,
    *,
    prefix: str,
    file_contents: dict[str, str],
    py_index: dict[str, PythonImportIndex],
    known_files: set[str],
    bindings: dict[str, ast.AST],
    routers: dict[str, list[APIEndpoint]],
    stack: set[str],
) -> list[APIEndpoint]:
    if not isinstance(node, ast.Call):
        return []

    route_type = call_name(node.func)
    if route_type not in {"path", "re_path"}:
        return []

    route = call_argument(node, "route", 0)
    handler_node = call_argument(node, "view", 1)
    if route is None or handler_node is None:
        return []
    route_raw = _resolve_django_ast_string(route, rel_path, bindings, py_index)
    if route_raw is None:
        return []

    route_path = normalize_django_route(route_raw, is_regex=route_type == "re_path")
    full_prefix = join_route_path(prefix, route_path)
    line_num = getattr(node, "lineno", 0)

    include_info = _extract_django_include_info(
        handler_node,
        rel_path,
        bindings,
        py_index,
        known_files,
        routers,
    )
    if include_info["kind"] == "module":
        child_file = include_info["file"]
        if not child_file:
            return []
        return _expand_django_urlpatterns(
            repo_root,
            child_file,
            prefix=full_prefix,
            file_contents=file_contents,
            py_index=py_index,
            known_files=known_files,
            stack=stack,
        )
    if include_info["kind"] == "inline":
        endpoints: list[APIEndpoint] = []
        for child in include_info["nodes"]:
            endpoints.extend(
                _expand_django_pattern_node(
                    repo_root,
                    rel_path,
                    content,
                    child,
                    prefix=full_prefix,
                    file_contents=file_contents,
                    py_index=py_index,
                    known_files=known_files,
                    bindings=bindings,
                    routers=routers,
                    stack=stack,
                )
            )
        return endpoints
    if include_info["kind"] == "router":
        endpoints: list[APIEndpoint] = []
        for endpoint in include_info["endpoints"]:
            ep = copy.deepcopy(endpoint)
            ep.path = join_route_path(full_prefix, endpoint.path)
            ep.route_file = rel_path
            ep.handler_file = rel_path
            ep.file = rel_path
            ep.line = line_num
            ep.framework = "django"
            ep.raw_path = route_raw
            endpoints.append(_normalize_endpoint(repo_root, ep))
        return endpoints

    handler_expr = ast.get_source_segment(content, handler_node) or ""
    handler_file = _resolve_django_handler_file(
        rel_path, handler_expr, file_contents, py_index
    )
    handler_content = file_contents.get(handler_file, "")
    function_methods = extract_django_function_methods(handler_content)
    class_views = extract_django_class_views(handler_content)
    methods = infer_django_handler_methods(handler_expr, function_methods, class_views)
    handler_name = extract_django_handler_name(handler_expr)

    endpoints: list[APIEndpoint] = []
    for method in methods:
        endpoints.append(
            _normalize_endpoint(
                repo_root,
                APIEndpoint(
                    method=method,
                    path=full_prefix,
                    handler=handler_name,
                    file=handler_file,
                    route_file=rel_path,
                    handler_file=handler_file,
                    line=line_num,
                    raw_path=route_raw,
                    framework="django",
                    provenance={"mount_prefix": prefix},
                ),
            )
        )
    return endpoints


def _resolve_django_ast_string(
    expr: ast.AST,
    current_file: str,
    bindings: dict[str, ast.AST],
    py_index: dict[str, PythonImportIndex],
    stack: set[str] | None = None,
) -> str | None:
    if stack is None:
        stack = set()

    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.Name):
        if expr.id in stack:
            return None
        if expr.id in bindings:
            stack.add(expr.id)
            return _resolve_django_ast_string(
                bindings[expr.id], current_file, bindings, py_index, stack
            )
        return _resolve_python_constant(expr.id, current_file, py_index)
    if isinstance(expr, ast.Attribute):
        chain = _ast_attribute_chain(expr)
        if chain:
            if chain.startswith("settings."):
                setting_value = _resolve_django_project_setting(
                    chain.split(".", 1)[1], py_index
                )
                if setting_value is not None:
                    return setting_value
            return _resolve_python_constant(chain, current_file, py_index)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        left = _resolve_django_ast_string(
            expr.left, current_file, bindings, py_index, stack
        )
        right = _resolve_django_ast_string(
            expr.right, current_file, bindings, py_index, stack
        )
        if left is not None and right is not None:
            return left + right
    return None


def _ast_attribute_chain(node: ast.AST) -> str:
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
        return ".".join(reversed(parts))
    return ""


def _extract_django_include_info(
    handler_node: ast.AST,
    current_file: str,
    bindings: dict[str, ast.AST],
    py_index: dict[str, PythonImportIndex],
    known_files: set[str],
    routers: dict[str, list[APIEndpoint]],
) -> dict[str, object]:
    if (
        not isinstance(handler_node, ast.Call)
        or call_name(handler_node.func) != "include"
    ):
        return {"kind": "none"}
    # Django's signature is ``include(arg, namespace=None)``; ``module=`` is kept
    # for older call styles.
    include_arg = call_argument(handler_node, "arg", 0) or call_argument(
        handler_node, "module"
    )
    if isinstance(include_arg, ast.List):
        return {"kind": "inline", "nodes": list(include_arg.elts)}
    if isinstance(include_arg, ast.Tuple):
        return {"kind": "inline", "nodes": list(include_arg.elts)}
    if isinstance(include_arg, ast.Constant) and isinstance(include_arg.value, str):
        module_file = _resolve_python_module_path(
            current_file,
            include_arg.value,
            known_files,
            imported_name=None,
        )
        return {"kind": "module", "file": module_file}
    if isinstance(include_arg, ast.Attribute):
        chain = _ast_attribute_chain(include_arg)
        if chain and chain.endswith(".urls"):
            router_name = chain.split(".", 1)[0]
            if router_name in routers:
                return {"kind": "router", "endpoints": routers[router_name]}
            module_name = chain[: -len(".urls")]
            module_file = _resolve_python_module_path(
                current_file,
                module_name,
                known_files,
                imported_name="urls",
            )
            if module_file:
                return {"kind": "module", "file": module_file}
    if isinstance(include_arg, ast.Name) and include_arg.id in bindings:
        bound = bindings[include_arg.id]
        if isinstance(bound, (ast.List, ast.Tuple)):
            return {"kind": "inline", "nodes": list(bound.elts)}

    return {"kind": "none"}


def _resolve_django_project_setting(
    name: str,
    py_index: dict[str, PythonImportIndex],
) -> str | None:
    for rel_path, info in py_index.items():
        if rel_path.endswith("settings.py") and name in info.constants:
            return info.constants[name]
    return None


def _resolve_django_handler_file(
    route_file: str,
    handler_expr: str,
    file_contents: dict[str, str],
    py_index: dict[str, PythonImportIndex],
) -> str:
    expr = unwrap_django_handler_expr(handler_expr.strip())

    current_content = file_contents.get(route_file, "")
    handler_name = extract_django_handler_name(expr)
    if re.search(
        rf"""^\s*(?:async\s+def|def|class)\s+{re.escape(handler_name)}\b""",
        current_content,
        re.MULTILINE,
    ):
        return route_file

    if "." in expr:
        alias = expr.split(".", 1)[0]
        alias_file = py_index.get(route_file, PythonImportIndex()).imports.get(alias)
        if alias_file:
            return alias_file

    imported_file = py_index.get(route_file, PythonImportIndex()).imports.get(
        handler_name
    )
    if imported_file:
        return imported_file

    sibling_views = Path(route_file).with_name("views.py").as_posix()
    sibling_viewsets = Path(route_file).with_name("viewsets.py").as_posix()
    for candidate in (sibling_views, sibling_viewsets):
        if candidate in file_contents and re.search(
            rf"""^\s*(?:async\s+def|def|class)\s+{re.escape(handler_name)}\b""",
            file_contents[candidate],
            re.MULTILINE,
        ):
            return candidate

    return route_file
