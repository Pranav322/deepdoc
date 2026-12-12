"""FastAPI route detection."""

from __future__ import annotations

import ast
import re

from .base import APIEndpoint, RegisteredRouteDetector, RouteResolverContext
from .python_shared import call_argument, call_name


_DECORATORS = {"get", "post", "put", "patch", "delete", "head", "options", "api_route", "websocket"}

_ROUTER_NAME = re.compile(r"(?i)(?:^|_)(?:router|routers|api|app)$|router$")
# Imported-receiver rule (fail closed). A name imported from another module is a
# proven router only when (a) the module path has no HTTP-client-looking segment
# and (b) either the name itself says "router" (``api_router``, ``users_router``)
# or, for the ambiguous bare ``api``/``app``, the module path is plainly a routing
# module (``routers``, ``routes``, ``api``, ``endpoints``, ``main`` ...). So
# ``from http_client import api`` and ``from .utils import app`` are rejected.
_STRONG_ROUTER_NAME = re.compile(r"(?i)(?:^|_)routers?$|router$")
_ROUTING_SEGMENT = re.compile(
    r"(?i)^(?:routers?|routes?|routing|api|apis|endpoints?|views|handlers?|controllers?|"
    r"app|main|web|server|resources|v\d+)$"
)
_CLIENT_SEGMENT = re.compile(r"(?i)client|http|request|session|sdk|fetch|mock|test")


def _imported_router_ok(module: str | None, names: tuple[str, str]) -> bool:
    segments = [seg for seg in (module or "").split(".") if seg]
    if any(_CLIENT_SEGMENT.search(seg) for seg in segments):
        return False
    if any(_STRONG_ROUTER_NAME.search(name) for name in names):
        return True
    return any(_ROUTING_SEGMENT.match(seg) for seg in segments)
_FASTAPI_CLASSES = {"FastAPI", "APIRouter"}


def _framework_receivers(module: ast.Module) -> tuple[set[str], set[str], set[str]]:
    """Return (proven receivers, imported router-like names, imported modules).

    A receiver is proven by construction (``x = FastAPI()``/``APIRouter()``, incl.
    aliases and subclasses), by a ``FastAPI``/``APIRouter`` annotated parameter, or
    by being imported from another module under a router-like name, since routers
    are routinely defined in one file and decorated in another. HTTP clients
    (``client.get``) are none of these.
    """
    class_names = set(_FASTAPI_CLASSES)
    imported_names: set[str] = set()
    imported_modules: set[str] = set()
    nodes = list(ast.walk(module))
    for node in nodes:
        if isinstance(node, ast.ImportFrom):
            from_fastapi = bool(node.module) and node.module.split(".")[0] == "fastapi"
            for alias in node.names:
                bound = alias.asname or alias.name
                if from_fastapi and alias.name in _FASTAPI_CLASSES:
                    class_names.add(bound)
                elif (
                    not from_fastapi
                    and (_ROUTER_NAME.search(alias.name) or _ROUTER_NAME.search(bound))
                    and _imported_router_ok(node.module, (alias.name, bound))
                ):
                    imported_names.add(bound)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                imported_modules.add(bound)
    for node in nodes:
        if isinstance(node, ast.ClassDef) and any(
            call_name(base) in class_names for base in node.bases
        ):
            class_names.add(node.name)

    def is_constructor(name: str) -> bool:
        return name in class_names

    receivers: set[str] = set()
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
            if not is_constructor(call_name(node.value.func)):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            receivers.update(t.id for t in targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.arg) and node.annotation is not None:
            if is_constructor(call_name(node.annotation)):
                receivers.add(node.arg)
    return receivers, imported_names, imported_modules


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = _dotted(node.value)
        return f"{head}.{node.attr}" if head else ""
    return ""


def _is_receiver(name: str, state: tuple[set[str], set[str], set[str]]) -> bool:
    receivers, imported_names, imported_modules = state
    if name in receivers or name in imported_names:
        return True
    head, _, tail = name.rpartition(".")
    return bool(head) and head.split(".")[0] in imported_modules and bool(_ROUTER_NAME.search(tail))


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

    receivers = _framework_receivers(module)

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
        receiver = _dotted(call.func.value)
        if not receiver or not _is_receiver(receiver, receivers):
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
