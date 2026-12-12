"""Falcon route detection."""

from __future__ import annotations

import ast
import re

from .base import APIEndpoint, RegisteredRouteDetector, RouteResolverContext
from .common import (
    extract_balanced_segment,
    line_number_for_offset,
    parse_string_arg,
    split_top_level_args,
)

FALCON_ADD_ROUTE = re.compile(r"""\b(\w+)\s*\.\s*add_route\s*\(""", re.MULTILINE)
_LEGACY_RECEIVERS = {"app", "api"}

FALCON_RESPONDER = re.compile(
    r"""def\s+(on_(?:get|post|put|patch|delete|head|options))\s*\(\s*self""",
    re.IGNORECASE,
)


def detect_falcon(context: RouteResolverContext) -> list[APIEndpoint]:
    content = context.content
    if "falcon" not in content.lower() and "add_route" not in content:
        return []

    endpoints: list[APIEndpoint] = []
    app_middleware = _extract_falcon_app_middleware(content)
    receivers = _falcon_receivers(content) | _LEGACY_RECEIVERS
    loop_paths = _loop_registrations(content, receivers)

    for match in FALCON_ADD_ROUTE.finditer(content):
        if match.group(1) not in receivers:
            continue
        line_start = content.rfind("\n", 0, match.start()) + 1
        prefix = content[line_start : match.start()]
        if prefix.lstrip().startswith("#"):
            continue
        call_text = extract_balanced_segment(content, match.end() - 1)
        if not call_text:
            continue
        args = split_top_level_args(call_text[1:-1])
        if len(args) < 2:
            continue
        path_expr = args[0].strip()
        resource_ref = re.sub(r"""\(\s*\)\s*$""", "", args[1].strip())
        line_num = line_number_for_offset(content, match.start())
        route_pairs: list[tuple[str, str]]
        literal = parse_string_arg(path_expr) or _fallback_falcon_path(path_expr)
        if re.fullmatch(r"[A-Za-z_]\w*", path_expr) and re.fullmatch(
            r"[A-Za-z_]\w*", resource_ref
        ):
            # ``add_route(path, resource)`` inside a loop: only emit routes the
            # iterated literal proves; an unresolved variable is never a path.
            route_pairs = loop_paths.get(line_num, [])
        elif not re.search(r"""['"]""", path_expr):
            route_pairs = []
        else:
            route_pairs = [(literal, resource_ref)]
        for route_path, resource_ref in route_pairs:
            endpoints.extend(
                _falcon_endpoints(
                    content, context, route_path, resource_ref, path_expr, line_num, app_middleware
                )
            )

    if (
        not endpoints
        and "class " in content
        and ("on_get" in content or "on_post" in content)
    ):
        endpoints.extend(_unrouted_responders(content, context, app_middleware))
    return endpoints


def _falcon_endpoints(
    content: str,
    context: RouteResolverContext,
    route_path: str,
    resource_ref: str,
    path_expr: str,
    line_num: int,
    app_middleware: list[str],
) -> list[APIEndpoint]:
    endpoints: list[APIEndpoint] = []
    resource_class = resource_ref.split(".")[-1]
    methods = find_falcon_responders(content, resource_class)
    if methods:
        for method in methods:
            endpoints.append(
                APIEndpoint(
                    method=method,
                    path=route_path,
                    handler=f"{resource_ref}.on_{method.lower()}",
                    file=str(context.path),
                    route_file=str(context.path),
                    handler_file=str(context.path),
                    line=line_num,
                    middleware=list(app_middleware),
                    raw_path=path_expr,
                    provenance={"resource_ref": resource_ref},
                )
            )
    else:
        endpoints.append(
            APIEndpoint(
                method="ANY",
                path=route_path,
                handler=resource_ref,
                file=str(context.path),
                route_file=str(context.path),
                handler_file=str(context.path),
                line=line_num,
                middleware=list(app_middleware),
                raw_path=path_expr,
                provenance={"resource_ref": resource_ref},
            )
        )
    return endpoints


def _unrouted_responders(
    content: str, context: RouteResolverContext, app_middleware: list[str]
) -> list[APIEndpoint]:
    endpoints: list[APIEndpoint] = []
    all_classes = re.finditer(r"class\s+(\w+)", content)
    for cls_match in all_classes:
        class_name = cls_match.group(1)
        class_methods = find_falcon_responders(content, class_name)
        for http_method in class_methods:
            method_name = f"on_{http_method.lower()}"
            endpoints.append(
                APIEndpoint(
                    method=http_method,
                    path=f"(see add_route for {class_name})",
                    handler=f"{class_name}.{method_name}",
                    file=str(context.path),
                    route_file=str(context.path),
                    handler_file=str(context.path),
                    line=0,
                    middleware=list(app_middleware),
                    raw_path=f"(see add_route for {class_name})",
                    provenance={"resource_ref": class_name},
                )
            )
    return endpoints


def _fallback_falcon_path(path_expr: str) -> str:
    string_parts = re.findall(r"""['"]([^'"]+)['"]""", path_expr)
    if not string_parts:
        return path_expr
    return "".join(string_parts)


def _base_class_name(class_body: str) -> str:
    """Return the first base class name from a class definition line, or ''."""
    m = re.match(r"class\s+\w+\s*\(\s*([A-Za-z_]\w*)", class_body)
    return m.group(1) if m else ""


def find_falcon_responders(
    content: str,
    class_name: str,
    _visited: frozenset[str] | None = None,
) -> list[str]:
    """Find all on_* methods in a Falcon resource class, including inherited ones."""
    if _visited is None:
        _visited = frozenset()
    methods: list[str] = []
    class_pattern = re.compile(
        rf"class\s+{re.escape(class_name)}\b.*?(?=\nclass\s|\Z)",
        re.DOTALL,
    )
    class_match = class_pattern.search(content)
    if class_match:
        class_body = class_match.group(0)
        for match in FALCON_RESPONDER.finditer(class_body):
            method_name = match.group(1)
            http_method = method_name.replace("on_", "").upper()
            methods.append(http_method)
        base = _base_class_name(class_body)
        if base and base not in _visited:
            inherited = find_falcon_responders(
                content, base, _visited | {class_name}
            )
            for m in inherited:
                if m not in methods:
                    methods.append(m)
    return methods


def _extract_falcon_app_middleware(content: str) -> list[str]:
    names: list[str] = []

    app_pattern = re.compile(
        r"""(?:app|api)\s*=\s*falcon\.(?:App|API)\s*\(""",
        re.MULTILINE,
    )
    add_pattern = re.compile(
        r"""(?:app|api)\s*\.\s*add_middleware\s*\(""", re.MULTILINE
    )

    for pattern in (app_pattern, add_pattern):
        for match in pattern.finditer(content):
            call_text = extract_balanced_segment(content, match.end() - 1)
            if not call_text:
                continue
            names.extend(_extract_middleware_names(call_text[1:-1]))

    ordered: list[str] = []
    for name in names:
        if name and name not in ordered:
            ordered.append(name)
    return ordered


def _extract_middleware_names(arg_text: str) -> list[str]:
    names: list[str] = []

    list_match = re.search(r"""middleware\s*=\s*(\[[^\]]*\])""", arg_text)
    if list_match:
        names.extend(_extract_identifier_names(list_match.group(1)))
    elif "middleware=" in arg_text:
        tail = arg_text.split("middleware=", 1)[1]
        names.extend(_extract_identifier_names(tail))
    else:
        names.extend(_extract_identifier_names(arg_text))

    return names


def _extract_identifier_names(text: str) -> list[str]:
    if text.startswith("[") and text.endswith("]"):
        parts = split_top_level_args(text[1:-1])
    else:
        parts = split_top_level_args(text)

    names: list[str] = []
    for part in parts:
        stripped = part.strip()
        if not stripped:
            continue
        match = re.search(r"""(\w+(?:\.\w+)*)""", stripped)
        if not match:
            continue
        name = match.group(1)
        if name not in names:
            names.append(name)
    return names


def _falcon_receivers(content: str) -> set[str]:
    """Names bound to ``falcon.App()``/``falcon.API()``/``falcon.asgi.App()`` (aliases included)."""
    classes = {"App", "API"}
    modules = {"falcon"}
    for m in re.finditer(r"^\s*from\s+falcon(?:\.asgi)?\s+import\s+([^\n(]+)", content, re.M):
        for part in m.group(1).split(","):
            pieces = part.strip().split(" as ")
            if pieces[0].strip() in classes:
                classes.add(pieces[-1].strip())
    for m in re.finditer(r"^\s*import\s+falcon(?:\.asgi)?\s+as\s+(\w+)", content, re.M):
        modules.add(m.group(1))
    callee = (
        r"(?:" + "|".join(re.escape(c) for c in sorted(classes)) + r"|(?:"
        + "|".join(re.escape(x) for x in sorted(modules))
        + r")(?:\s*\.\s*asgi)?\s*\.\s*(?:App|API))"
    )
    pattern = re.compile(rf"^\s*(\w+)\s*(?::[^=\n]+)?=\s*{callee}\s*\(", re.M)
    return {m.group(1) for m in pattern.finditer(content)}


def _loop_registrations(content: str, receivers: set[str]) -> dict[int, list[tuple[str, str]]]:
    """Resolve ``for path, res in ROUTES.items(): app.add_route(path, res)``.

    Returns {add_route line: [(path, resource)]}. Only literal dict/list/tuple
    iterables (inline or bound once at module level) with string-constant paths
    are resolved; anything dynamic yields nothing.
    """
    try:
        module = ast.parse(content)
    except (SyntaxError, ValueError):
        return {}
    bound: dict[str, ast.expr] = {}
    counts: dict[str, int] = {}
    for node in module.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            bound[name] = node.value
            counts[name] = counts.get(name, 0) + 1
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
            bound[node.target.id] = node.value
            counts[node.target.id] = counts.get(node.target.id, 0) + 1

    def pairs(iterable: ast.expr) -> list[tuple[str, str]] | None:
        if isinstance(iterable, ast.Call) and isinstance(iterable.func, ast.Attribute) and iterable.func.attr == "items":
            iterable = iterable.func.value
        if isinstance(iterable, ast.Name):
            if counts.get(iterable.id) != 1:
                return None
            iterable = bound[iterable.id]
        result: list[tuple[str, str]] = []
        if isinstance(iterable, ast.Dict):
            for key, value in zip(iterable.keys, iterable.values):
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    result.append((key.value, _resource_name(value)))
            return result
        if isinstance(iterable, (ast.List, ast.Tuple)):
            for item in iterable.elts:
                if (
                    isinstance(item, (ast.Tuple, ast.List))
                    and len(item.elts) == 2
                    and isinstance(item.elts[0], ast.Constant)
                    and isinstance(item.elts[0].value, str)
                ):
                    result.append((item.elts[0].value, _resource_name(item.elts[1])))
            return result
        return None

    found: dict[int, list[tuple[str, str]]] = {}
    for node in ast.walk(module):
        if not isinstance(node, ast.For) or not isinstance(node.target, (ast.Tuple, ast.List)):
            continue
        if len(node.target.elts) != 2 or not all(isinstance(e, ast.Name) for e in node.target.elts):
            continue
        path_var, res_var = (e.id for e in node.target.elts)  # type: ignore[attr-defined]
        resolved = pairs(node.iter)
        if not resolved:
            continue
        for stmt in ast.walk(node):
            if not (
                isinstance(stmt, ast.Call)
                and isinstance(stmt.func, ast.Attribute)
                and stmt.func.attr == "add_route"
                and isinstance(stmt.func.value, ast.Name)
                and stmt.func.value.id in receivers
                and len(stmt.args) >= 2
                and isinstance(stmt.args[0], ast.Name)
                and stmt.args[0].id == path_var
            ):
                continue
            second = stmt.args[1]
            if isinstance(second, ast.Call):
                second = second.func
            if isinstance(second, ast.Name) and second.id == res_var:
                found.setdefault(stmt.lineno, []).extend(r for r in resolved if r[1])
    return found


def _resource_name(node: ast.expr) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, (ast.Name, ast.Attribute)):
        return ast.unparse(node)
    return ""


DETECTOR = RegisteredRouteDetector(name="falcon", detect=detect_falcon)
