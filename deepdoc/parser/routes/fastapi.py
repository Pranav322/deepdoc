"""FastAPI route detection."""

from __future__ import annotations

import ast

from .base import APIEndpoint, RegisteredRouteDetector, RouteResolverContext
from .python_shared import call_argument, call_name


_DECORATORS = {"get", "post", "put", "patch", "delete", "head", "options", "api_route", "websocket"}


def detect_fastapi(context: RouteResolverContext) -> list[APIEndpoint]:
    content = context.content
    if (
        "fastapi" not in content.lower()
        and "APIRouter" not in content
        and "add_api_route" not in content
    ):
        return []
    try:
        module = ast.parse(content)
    except (SyntaxError, ValueError):
        return []

    registrations: list[tuple[ast.Call, str]] = []
    for node in ast.walk(module):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                if (
                    isinstance(decorator, ast.Call)
                    and isinstance(decorator.func, ast.Attribute)
                    and decorator.func.attr in _DECORATORS
                ):
                    registrations.append((decorator, node.name))
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_api_route"
        ):
            handler = call_argument(node, "endpoint", 1)
            if handler is not None:
                registrations.append((node, ast.unparse(handler)))

    endpoints: list[APIEndpoint] = []
    for call, handler in sorted(registrations, key=lambda item: (item[0].lineno, item[0].col_offset)):
        receiver = call_name(call.func.value)
        if not receiver:
            continue
        path = call_argument(call, "path", 0)
        if not isinstance(path, ast.Constant) or not isinstance(path.value, str):
            continue
        if not path.value.startswith("/"):
            continue

        for method in _route_methods(call):
            endpoints.append(
                APIEndpoint(
                    method=method,
                    path=path.value,
                    handler=handler,
                    file=str(context.path),
                    route_file=str(context.path),
                    handler_file=str(context.path),
                    line=call.lineno,
                    middleware=_route_dependencies(call),
                    raw_path=path.value,
                    provenance={"router_var": receiver},
                )
            )
    return endpoints


def _route_methods(call: ast.Call) -> list[str]:
    if call.func.attr not in {"api_route", "add_api_route"}:
        return [call.func.attr.upper()]
    methods = call_argument(call, "methods")
    if methods is None:
        # **kwargs can supply methods even when the call has no literal methods=.
        return ["ANY"] if any(kw.arg is None for kw in call.keywords) else ["GET"]
    if isinstance(methods, ast.Constant) and methods.value is None:
        return ["GET"]
    if isinstance(methods, (ast.List, ast.Tuple, ast.Set)) and all(
        isinstance(item, ast.Constant) and isinstance(item.value, str) for item in methods.elts
    ):
        return [item.value.upper() for item in methods.elts]
    return ["ANY"]


def _route_dependencies(call: ast.Call) -> list[str]:
    values = call_argument(call, "dependencies")
    if not isinstance(values, (ast.List, ast.Tuple)):
        return []
    dependencies = []
    for item in values.elts:
        if not isinstance(item, ast.Call) or call_name(item.func) != "Depends":
            continue
        dependency = call_argument(item, "dependency", 0)
        if isinstance(dependency, (ast.Name, ast.Attribute)):
            dependencies.append(ast.unparse(dependency))
    return dependencies


DETECTOR = RegisteredRouteDetector(name="fastapi", detect=detect_fastapi)
