"""FastAPI route detection and AST mount fact extraction."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
import re

from .base import APIEndpoint, RegisteredRouteDetector, RouteResolverContext
from .python_shared import call_argument, call_name


_DECORATORS = {
    "get",
    "post",
    "put",
    "patch",
    "delete",
    "head",
    "options",
    "api_route",
    "websocket",
}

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
_FASTAPI_CLASSES = {"FastAPI", "APIRouter"}
_MAX_ROUTE_TEXT = 16_384


@dataclass(frozen=True)
class FastAPIIncludeMount:
    """One AST-verified ``include_router`` call."""

    receiver_var: str
    target_expr: str
    prefix: str = ""
    prefix_expr: str = ""
    line: int = 0
    column: int = 0
    region: str = ""
    branches: tuple[str, ...] = ()


@dataclass
class FastAPIModuleFacts:
    """File-local AST facts for FastAPI routes and router mounts."""

    endpoints: list[APIEndpoint] = field(default_factory=list)
    router_prefixes: dict[str, str] = field(default_factory=dict)
    router_prefix_exprs: dict[str, str] = field(default_factory=dict)
    includes: list[FastAPIIncludeMount] = field(default_factory=list)
    router_aliases: dict[str, str] = field(default_factory=dict)
    router_alternatives: dict[str, tuple[str, str]] = field(default_factory=dict)


@dataclass
class _FastAPIScope:
    receivers: set[str]
    router_prefixes: dict[str, str]
    router_prefix_exprs: dict[str, str]
    str_bindings: dict[str, str]
    router_aliases: dict[str, str] = field(default_factory=dict)

    fastapi_module_aliases: set[str] = field(default_factory=set)
    class_names: set[str] = field(default_factory=set)
    imported_modules: set[str] = field(default_factory=set)
    region: str = "module"
    branches: tuple[str, ...] = ()

    def copy(self) -> _FastAPIScope:
        return _FastAPIScope(
            receivers=set(self.receivers),
            router_prefixes=dict(self.router_prefixes),
            router_prefix_exprs=dict(self.router_prefix_exprs),
            str_bindings=dict(self.str_bindings),
            router_aliases=dict(self.router_aliases),
            fastapi_module_aliases=set(self.fastapi_module_aliases),
            class_names=set(self.class_names),
            imported_modules=set(self.imported_modules),
            region=self.region,
            branches=self.branches,
        )

    def router_identity(self, name: str) -> str:
        return self.router_aliases.get(name, name)

    def discard_receiver(self, name: str) -> None:
        self.receivers.discard(name)
        self.router_prefixes.pop(name, None)
        self.router_prefix_exprs.pop(name, None)
        self.router_aliases.pop(name, None)

    def unbind(self, name: str) -> None:
        self.discard_receiver(name)
        self.str_bindings.pop(name, None)
        self.class_names.discard(name)
        self.imported_modules.discard(name)
        self.fastapi_module_aliases = {
            alias
            for alias in self.fastapi_module_aliases
            if alias.split(".", 1)[0] != name
        }

    def join_branches(
        self,
        left: _FastAPIScope,
        right: _FastAPIScope,
        statement: ast.stmt,
        facts: FastAPIModuleFacts,
    ) -> None:
        """Keep proven receiver types and only the prefix shared by both paths."""
        self.str_bindings = {
            name: value
            for name, value in left.str_bindings.items()
            if right.str_bindings.get(name) == value
        }
        self.receivers = left.receivers & right.receivers
        self.fastapi_module_aliases = (
            left.fastapi_module_aliases & right.fastapi_module_aliases
        )
        self.class_names = left.class_names & right.class_names
        self.imported_modules = left.imported_modules & right.imported_modules
        self.router_prefixes = {}
        self.router_prefix_exprs = {}
        self.router_aliases = {}
        joined_objects: dict[tuple[str, str], str] = {}
        for name in sorted(self.receivers):
            left_id, right_id = left.router_identity(name), right.router_identity(name)
            prefix = left.router_prefixes.get(name, "")
            prefix_expr = left.router_prefix_exprs.get(name, "")
            if prefix != right.router_prefixes.get(name, ""):
                prefix = ""
            if prefix_expr != right.router_prefix_exprs.get(name, ""):
                prefix_expr = ""
            identity = left_id
            if left_id != right_id:
                identity = joined_objects.setdefault(
                    (left_id, right_id),
                    f"@join:{statement.lineno}:{statement.col_offset}:{name}:{len(facts.router_alternatives)}",
                )
                facts.router_alternatives[identity] = (left_id, right_id)
                if prefix_expr:
                    facts.router_prefix_exprs[identity] = prefix_expr
                else:
                    facts.router_prefixes[identity] = prefix
            if name != identity:
                self.router_aliases[name] = identity
            if prefix:
                self.router_prefixes[name] = prefix
            if prefix_expr:
                self.router_prefix_exprs[name] = prefix_expr


def _imported_router_ok(module: str | None, names: tuple[str, str]) -> bool:
    segments = [seg for seg in (module or "").split(".") if seg]
    if any(_CLIENT_SEGMENT.search(seg) for seg in segments):
        return False
    if any(_STRONG_ROUTER_NAME.search(name) for name in names):
        return True
    return any(_ROUTING_SEGMENT.match(seg) for seg in segments)


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = _dotted(node.value)
        return f"{head}.{node.attr}" if head else ""
    return ""


def _resolve_static_str(
    expr: ast.AST | None, str_bindings: dict[str, str]
) -> str | None:
    if expr is None:
        return None

    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value if len(expr.value) <= _MAX_ROUTE_TEXT else None

    if isinstance(expr, ast.Name):
        return str_bindings.get(expr.id)

    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        left = _resolve_static_str(expr.left, str_bindings)
        right = _resolve_static_str(expr.right, str_bindings)

        if (
            left is not None
            and right is not None
            and len(left) + len(right) <= _MAX_ROUTE_TEXT
        ):
            return left + right

    if isinstance(expr, ast.JoinedStr):
        parts = []

        for value in expr.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)

            elif isinstance(value, ast.FormattedValue):
                if value.conversion != -1 or value.format_spec is not None:
                    return None

                part = _resolve_static_str(value.value, str_bindings)
                if part is None:
                    return None

                parts.append(part)

            else:
                return None

        result = "".join(parts)
        return result if len(result) <= _MAX_ROUTE_TEXT else None

    return None


def _bind_import(stmt: ast.Import | ast.ImportFrom, scope: _FastAPIScope) -> None:
    for alias in stmt.names:
        bound = alias.asname or alias.name.split(".", 1)[0]
        scope.unbind(bound)
        if isinstance(stmt, ast.Import):
            if alias.name.split(".", 1)[0] == "fastapi":
                scope.fastapi_module_aliases.add(alias.asname or alias.name)
                if alias.asname is None:
                    scope.fastapi_module_aliases.add("fastapi")
            else:
                scope.imported_modules.add(bound)
        elif (
            not stmt.level and stmt.module and stmt.module.split(".", 1)[0] == "fastapi"
        ):
            if alias.name in _FASTAPI_CLASSES:
                scope.class_names.add(bound)
        elif (
            _ROUTER_NAME.search(alias.name) or _ROUTER_NAME.search(bound)
        ) and _imported_router_ok(stmt.module, (alias.name, bound)):
            scope.receivers.add(bound)


def compose_fastapi_path(prefix: str, child: str) -> str:
    """Preserve a trailing slash as part of the registered FastAPI path."""
    return prefix.rstrip("/") + child


def _is_fastapi_type_expr(
    node: ast.AST | None,
    fastapi_module_aliases: set[str],
    class_names: set[str],
) -> bool:
    if node is None:
        return False
    if isinstance(node, ast.Name):
        return node.id in class_names
    if isinstance(node, ast.Attribute):
        owner = _dotted(node.value)
        if owner in fastapi_module_aliases and node.attr in _FASTAPI_CLASSES:
            return True
        return node.attr in class_names and owner == ""
    return False


def _is_receiver(name: str, scope: _FastAPIScope) -> bool:
    if name in scope.receivers:
        return True
    head, _, tail = name.rpartition(".")
    return (
        bool(head)
        and head.split(".")[0] in scope.imported_modules
        and bool(_ROUTER_NAME.search(tail))
    )


def _invalidate_target(target: ast.expr, scope: _FastAPIScope) -> None:
    for node in ast.walk(target):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            scope.unbind(node.id)
        elif isinstance(node, ast.Attribute) and isinstance(
            node.ctx, (ast.Store, ast.Del)
        ):
            receiver = _dotted(node.value).split(".", 1)[0]
            if receiver and any(
                alias.split(".", 1)[0] == receiver
                for alias in scope.fastapi_module_aliases
            ):
                scope.unbind(receiver)


def _function_local_names(body: list[ast.stmt]) -> set[str]:
    names: set[str] = set()
    outer: set[str] = set()
    pending: list[ast.AST] = list(body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            continue
        if isinstance(
            node,
            (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp),
        ):
            continue
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            outer.update(node.names)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(
                alias.asname or alias.name.split(".", 1)[0] for alias in node.names
            )
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        elif (
            isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar))
            and node.name
        ):
            names.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            names.add(node.rest)
        pending.extend(ast.iter_child_nodes(node))
    return names - outer


def _apply_assignment(
    targets: list[ast.expr],
    value: ast.AST | None,
    scope: _FastAPIScope,
    facts: FastAPIModuleFacts,
) -> None:
    target_names = [t.id for t in targets if isinstance(t, ast.Name)]
    static_str = _resolve_static_str(value, scope.str_bindings)
    constructor = isinstance(value, ast.Call) and _is_fastapi_type_expr(
        value.func, scope.fastapi_module_aliases, scope.class_names
    )
    value_name = value.id if isinstance(value, ast.Name) else ""
    alias_identity = (
        scope.router_identity(value_name) if value_name in scope.receivers else ""
    )
    alias_prefix = scope.router_prefixes.get(value_name, "")
    alias_prefix_expr = scope.router_prefix_exprs.get(value_name, "")
    previous_strings = scope.str_bindings.copy() if constructor else {}
    for target in targets:
        _invalidate_target(target, scope)
    for name in target_names:
        if static_str is not None:
            scope.str_bindings[name] = static_str

    if constructor and target_names:
        prefix_arg = call_argument(value, "prefix")
        resolved_prefix = _resolve_static_str(prefix_arg, previous_strings)
        prefix_expr = (
            _dotted(prefix_arg)
            if resolved_prefix is None
            and isinstance(prefix_arg, (ast.Name, ast.Attribute))
            else ""
        )
        # A constructor call identifies the object even if a variable is reused.
        identity = f"@{value.lineno}:{value.col_offset}:{target_names[0]}"
        if prefix_expr:
            facts.router_prefix_exprs[identity] = prefix_expr
        else:
            facts.router_prefixes[identity] = resolved_prefix or ""
        for name in target_names:
            scope.receivers.add(name)
            scope.router_aliases[name] = identity
            if resolved_prefix:
                scope.router_prefixes[name] = resolved_prefix
                scope.router_prefix_exprs.pop(name, None)
            elif prefix_expr:
                scope.router_prefixes.pop(name, None)
                scope.router_prefix_exprs[name] = prefix_expr
            else:
                scope.router_prefixes.pop(name, None)
                scope.router_prefix_exprs.pop(name, None)
        return

    if alias_identity:
        for name in target_names:
            scope.receivers.add(name)
            if name != alias_identity:
                scope.router_aliases[name] = alias_identity
            if alias_prefix:
                scope.router_prefixes[name] = alias_prefix
            if alias_prefix_expr:
                scope.router_prefix_exprs[name] = alias_prefix_expr


def _record_call_if_fastapi(
    call: ast.Call,
    *,
    handler: str | None,
    scope: _FastAPIScope,
    context_path: str,
    facts: FastAPIModuleFacts,
) -> None:
    if not isinstance(call.func, ast.Attribute):
        return
    attr = call.func.attr
    receiver = _dotted(call.func.value)
    if not receiver or not _is_receiver(receiver, scope):
        return

    if attr == "include_router" and handler is None:
        target_arg = call_argument(call, "router", 0)
        target_expr = _dotted(target_arg) if target_arg is not None else ""
        if not target_expr:
            return
        prefix_arg = call_argument(call, "prefix")
        prefix = _resolve_static_str(prefix_arg, scope.str_bindings)
        prefix_expr = (
            _dotted(prefix_arg)
            if prefix is None and isinstance(prefix_arg, (ast.Name, ast.Attribute))
            else ""
        )
        facts.includes.append(
            FastAPIIncludeMount(
                receiver_var=scope.router_identity(receiver),
                target_expr=scope.router_identity(target_expr),
                prefix=prefix or "",
                prefix_expr=prefix_expr,
                line=call.lineno,
                column=call.col_offset,
                region=scope.region,
                branches=scope.branches,
            )
        )
        return

    is_decorator = handler is not None and attr in _DECORATORS
    is_add_api_route = handler is None and attr == "add_api_route"
    if not is_decorator and not is_add_api_route:
        return

    if is_add_api_route:
        endpoint_arg = call_argument(call, "endpoint", 1)
        if endpoint_arg is None:
            return
        handler_name = ast.unparse(endpoint_arg)
    else:
        handler_name = handler or ""

    path_arg = call_argument(call, "path", 0)
    raw_route_path = _resolve_static_str(path_arg, scope.str_bindings)
    if raw_route_path is None:
        return

    router_prefix = scope.router_prefixes.get(receiver, "")
    router_prefix_expr = scope.router_prefix_exprs.get(receiver, "")
    if raw_route_path and not raw_route_path.startswith("/"):
        return

    full_path = compose_fastapi_path(router_prefix, raw_route_path)
    provenance: dict[str, str] = {
        "router_var": receiver,
        "_fastapi_region": scope.region,
        "_fastapi_column": str(call.col_offset),
        "_fastapi_branches": ",".join(scope.branches),
    }
    if raw_route_path == "":
        provenance["_fastapi_empty_path"] = "true"
    if scope.router_identity(receiver) != receiver:
        provenance["router_identity"] = scope.router_identity(receiver)
    if router_prefix:
        provenance["router_prefix"] = router_prefix
    if router_prefix_expr:
        provenance["router_prefix_expr"] = router_prefix_expr

    for method in _route_methods(call):
        facts.endpoints.append(
            APIEndpoint(
                method=method,
                path=full_path,
                handler=handler_name,
                file=context_path,
                route_file=context_path,
                handler_file=context_path,
                line=call.lineno,
                middleware=_route_dependencies(call),
                raw_path=raw_route_path,
                provenance=dict(provenance),
            )
        )


def _walk_function_def(
    stmt: ast.FunctionDef | ast.AsyncFunctionDef,
    scope: _FastAPIScope,
    context_path: str,
    facts: FastAPIModuleFacts,
) -> None:
    for decorator in stmt.decorator_list:
        if isinstance(decorator, ast.Call):
            _record_call_if_fastapi(
                decorator,
                handler=stmt.name,
                scope=scope,
                context_path=context_path,
                facts=facts,
            )
    fn_scope = scope.copy()
    fn_scope.region = f"function:{stmt.lineno}:{stmt.col_offset}"
    for name in _function_local_names(stmt.body):
        fn_scope.unbind(name)
    all_args = [
        *stmt.args.posonlyargs,
        *stmt.args.args,
        *stmt.args.kwonlyargs,
    ]
    if stmt.args.vararg is not None:
        all_args.append(stmt.args.vararg)
    if stmt.args.kwarg is not None:
        all_args.append(stmt.args.kwarg)
    for arg in all_args:
        fn_scope.unbind(arg.arg)
        if _is_fastapi_type_expr(
            arg.annotation, scope.fastapi_module_aliases, scope.class_names
        ):
            fn_scope.receivers.add(arg.arg)
    _walk_statements(stmt.body, fn_scope, context_path, facts)
    scope.unbind(stmt.name)


def _walk_statements(
    stmts: list[ast.stmt],
    scope: _FastAPIScope,
    context_path: str,
    facts: FastAPIModuleFacts,
) -> None:
    for stmt in stmts:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            _bind_import(stmt, scope)
            continue
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _walk_function_def(stmt, scope, context_path, facts)
            continue

        if isinstance(stmt, ast.ClassDef):
            is_subclass = any(
                _is_fastapi_type_expr(
                    base, scope.fastapi_module_aliases, scope.class_names
                )
                for base in stmt.bases
            )
            cls_scope = scope.copy()
            _walk_statements(stmt.body, cls_scope, context_path, facts)
            scope.unbind(stmt.name)
            if is_subclass:
                scope.class_names.add(stmt.name)
            continue

        if isinstance(stmt, ast.If):
            if isinstance(stmt.test, ast.Constant) and isinstance(
                stmt.test.value, bool
            ):
                reachable = stmt.body if stmt.test.value else stmt.orelse
                _walk_statements(reachable, scope, context_path, facts)
            else:
                left, right = scope.copy(), scope.copy()
                tag = f"{stmt.lineno}:{stmt.col_offset}"
                left.branches += (f"{tag}:yes",)
                right.branches += (f"{tag}:no",)
                _walk_statements(stmt.body, left, context_path, facts)
                _walk_statements(stmt.orelse, right, context_path, facts)
                scope.join_branches(left, right, stmt, facts)
            continue

        if isinstance(stmt, (ast.Try, getattr(ast, "TryStar", ast.Try))):
            success = scope.copy()
            _walk_statements(stmt.body, success, context_path, facts)
            tag = f"{stmt.lineno}:{stmt.col_offset}"
            success.branches += (f"{tag}:success",)
            _walk_statements(stmt.orelse, success, context_path, facts)
            for index, handler in enumerate(stmt.handlers):
                failure = scope.copy()
                failure.branches += (f"{tag}:handler{index}",)
                if handler.name:
                    failure.unbind(handler.name)
                _walk_statements(handler.body, failure, context_path, facts)
                merged = scope.copy()
                merged.join_branches(success, failure, stmt, facts)
                success = merged
            scope.join_branches(success, success, stmt, facts)
            _walk_statements(stmt.finalbody, scope, context_path, facts)
            continue

        # The call executes before its return value is bound to an assignment.
        if isinstance(
            stmt, (ast.Assign, ast.AnnAssign, ast.Expr, ast.Return)
        ) and isinstance(stmt.value, ast.Call):
            _record_call_if_fastapi(
                stmt.value,
                handler=None,
                scope=scope,
                context_path=context_path,
                facts=facts,
            )

        if isinstance(stmt, ast.Assign):
            _apply_assignment(stmt.targets, stmt.value, scope, facts)
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            _apply_assignment([stmt.target], stmt.value, scope, facts)
        elif isinstance(stmt, (ast.Delete, ast.AugAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Delete) else [stmt.target]
            for target in targets:
                _invalidate_target(target, scope)

        for child_body in _nested_control_blocks(stmt):
            _walk_statements(child_body, scope, context_path, facts)


def _nested_control_blocks(stmt: ast.stmt) -> list[list[ast.stmt]]:
    blocks: list[list[ast.stmt]] = []
    if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
        blocks.extend([stmt.body, stmt.orelse])
    elif isinstance(stmt, (ast.With, ast.AsyncWith)):
        blocks.append(stmt.body)
    elif hasattr(ast, "Match") and isinstance(stmt, ast.Match):
        blocks.extend(case.body for case in stmt.cases)
    return [block for block in blocks if block]


def extract_fastapi_file_facts(content: str, *, path: str = "") -> FastAPIModuleFacts:
    """Parse one Python file and extract FastAPI endpoints, router prefixes, and mounts."""
    if (
        "fastapi" not in content.lower()
        and "APIRouter" not in content
        and "add_api_route" not in content
        and "include_router" not in content
        and not ("@" in content and "import" in content)
    ):
        return FastAPIModuleFacts()
    try:
        module = ast.parse(content)
    except (SyntaxError, ValueError):
        return FastAPIModuleFacts()

    scope = _FastAPIScope(
        receivers=set(),
        router_prefixes={},
        router_prefix_exprs={},
        str_bindings={},
    )
    facts = FastAPIModuleFacts()
    _walk_statements(module.body, scope, path, facts)
    facts.router_aliases = dict(scope.router_aliases)
    facts.endpoints.sort(key=lambda ep: (ep.line, ep.method, ep.path))
    return facts


def detect_fastapi(context: RouteResolverContext) -> list[APIEndpoint]:
    return extract_fastapi_file_facts(context.content, path=str(context.path)).endpoints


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
        isinstance(item, ast.Constant) and isinstance(item.value, str)
        for item in methods.elts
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
