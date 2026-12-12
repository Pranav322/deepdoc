"""Go route detection."""

from __future__ import annotations

import re

from .base import APIEndpoint, RegisteredRouteDetector, RouteResolverContext
from .comment_mask import mask_comments
from .common import (
    extract_balanced_segment,
    join_route_path,
    line_number_for_offset,
    parse_string_arg,
    split_top_level_args,
)

GO_ASSIGN_GROUP = re.compile(
    r"""\b(\w+)\s*(?::=|=)\s*(\w+)\s*\.\s*(Group|Route|With)\s*\(""",
    re.IGNORECASE | re.MULTILINE,
)
GO_USE_CALL = re.compile(r"""\b(\w+)\s*\.\s*Use\s*\(""", re.IGNORECASE | re.MULTILINE)
GO_ROUTE_CALL = re.compile(
    r"""\b(\w+)\s*\.\s*(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|Any|Handle|Get|Post|Put|Patch|Delete|All)\s*\(""",
    re.IGNORECASE | re.MULTILINE,
)
GO_WITH_ROUTE_CALL = re.compile(
    r"""\b(\w+)\s*\.\s*With\s*\(""",
    re.IGNORECASE | re.MULTILINE,
)
GO_HANDLEFUNC = re.compile(
    r"""\b(?:http|mux|router|r)\s*\.\s*HandleFunc\s*\(""",
    re.IGNORECASE | re.MULTILINE,
)

GO_SERVEMUX_ASSIGN = re.compile(
    r"""\b(\w+)\s*(?::=|=)\s*(?:&\s*)?http\s*\.\s*"""
    r"""(?:NewServeMux\s*\(\s*\)|ServeMux\s*\{\s*\})""",
)
GO_CALLBACK_SCOPE = re.compile(r"""\b(\w+)\s*\.\s*(Route|Group)\s*\(""")
GO_FUNC_PARAM = re.compile(r"""func\s*\(\s*(\w+)\s+[^)]*\)\s*\{""")
GO_HANDLEFUNC_ANY = re.compile(
    r"""\b(\w+)\s*\.\s*HandleFunc\s*\(""",
    re.IGNORECASE | re.MULTILINE,
)
GO_CHAIN_CALL = re.compile(r"""[ \t]*\.\s*(\w+)\s*\(""")
GO_METHOD_PATTERN = re.compile(
    r"""^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|CONNECT|TRACE)\s+(\S.*)$"""
)

ROOT_ROUTE_OBJECTS = {
    "r",
    "router",
    "mux",
    "app",
    "engine",
    "e",
    "server",
}

METHOD_NAME_MAP = {
    "GET": "GET",
    "POST": "POST",
    "PUT": "PUT",
    "PATCH": "PATCH",
    "DELETE": "DELETE",
    "HEAD": "HEAD",
    "OPTIONS": "OPTIONS",
    "ANY": "ANY",
    "ALL": "ANY",
    "HANDLE": "ANY",
}


class _GoScope:
    """A callback body (chi ``r.Route("/x", func(r chi.Router) {...})``)."""

    __slots__ = ("start", "end", "name", "state")

    def __init__(self, start: int, end: int, name: str, state: dict):
        self.start = start
        self.end = end
        self.name = name
        self.state = state


class _GoRouterState:
    """Receiver state with callback-scoped prefixes and middleware."""

    def __init__(self) -> None:
        self.aliases: dict[str, dict[str, list[str] | str]] = {
            name: {"prefix": "", "middleware": []} for name in ROOT_ROUTE_OBJECTS
        }
        self.scopes: list[_GoScope] = []
        self.servemuxes: set[str] = set()

    def scope_for(self, obj: str, offset: int) -> _GoScope | None:
        best: _GoScope | None = None
        for scope in self.scopes:
            if scope.name == obj and scope.start < offset < scope.end:
                if best is None or scope.start > best.start:
                    best = scope
        return best

    def state_for(self, obj: str, offset: int) -> dict[str, list[str] | str]:
        scope = self.scope_for(obj, offset)
        if scope is not None:
            return scope.state
        return self.aliases.get(obj, {"prefix": "", "middleware": []})

    def is_known_receiver(self, obj: str) -> bool:
        return (
            obj == "http"
            or obj in self.aliases
            or obj in self.servemuxes
            or any(scope.name == obj for scope in self.scopes)
        )


def detect_go_routes(context: RouteResolverContext) -> list[APIEndpoint]:
    content = mask_comments(context.content)
    endpoints: list[APIEndpoint] = []
    alias_state = _build_go_alias_state(content)

    for match in GO_ROUTE_CALL.finditer(content):
        endpoints.extend(
            _route_endpoints_from_call(context, content, match, alias_state)
        )

    for match in GO_WITH_ROUTE_CALL.finditer(content):
        endpoints.extend(
            _route_endpoints_from_with_call(context, content, match, alias_state)
        )

    for match in GO_HANDLEFUNC_ANY.finditer(content):
        if not alias_state.is_known_receiver(match.group(1)):
            continue
        endpoints.extend(
            _route_endpoints_from_handlefunc(context, content, match, alias_state)
        )

    return endpoints


def _build_go_alias_state(content: str) -> _GoRouterState:
    state = _GoRouterState()

    for match in GO_SERVEMUX_ASSIGN.finditer(content):
        state.servemuxes.add(match.group(1))

    # Definitions are replayed in source order so a child router inherits the
    # prefix and middleware its parent had at that point, and so `Use` inside a
    # callback body only affects that callback.
    events: list[tuple[int, str, re.Match[str]]] = []
    for match in GO_ASSIGN_GROUP.finditer(content):
        events.append((match.start(), "assign", match))
    for match in GO_CALLBACK_SCOPE.finditer(content):
        events.append((match.start(), "scope", match))
    for match in GO_USE_CALL.finditer(content):
        events.append((match.start(), "use", match))
    events.sort(key=lambda item: item[0])

    for _, kind, match in events:
        if kind == "assign":
            _apply_assign_group(content, match, state)
        elif kind == "scope":
            _apply_callback_scope(content, match, state)
        else:
            _apply_use(content, match, state)

    return state


def _apply_assign_group(
    content: str, match: re.Match[str], state: _GoRouterState
) -> None:
    alias, parent, method = match.group(1), match.group(2), match.group(3).lower()
    call_text = extract_balanced_segment(content, match.end() - 1)
    if not call_text:
        return
    args = split_top_level_args(call_text[1:-1])
    parent_state = state.state_for(parent, match.start())
    prefix = str(parent_state.get("prefix", "") or "")
    middleware = list(parent_state.get("middleware", []) or [])

    if method in {"group", "route"}:
        group_path = parse_string_arg(args[0]) if args else None
        if group_path:
            prefix = join_route_path(prefix, group_path)
        middleware.extend(_extract_go_identifier_names(args[1:]))
    elif method == "with":
        middleware.extend(_extract_go_identifier_names(args))

    state.aliases[alias] = {
        "prefix": prefix,
        "middleware": _ordered_unique(middleware),
    }


def _apply_callback_scope(
    content: str, match: re.Match[str], state: _GoRouterState
) -> None:
    obj = match.group(1)
    open_idx = match.end() - 1
    call_text = extract_balanced_segment(content, open_idx)
    if not call_text:
        return
    call_end = open_idx + len(call_text)
    func_match = GO_FUNC_PARAM.search(content, open_idx)
    if func_match is None or func_match.start() >= call_end:
        return
    brace = func_match.end() - 1
    body = extract_balanced_segment(content, brace, "{", "}")
    if not body:
        return

    args = split_top_level_args(call_text[1:-1])
    parent_state = state.state_for(obj, match.start())
    prefix = str(parent_state.get("prefix", "") or "")
    group_path = parse_string_arg(args[0]) if args else None
    if group_path:
        prefix = join_route_path(prefix, group_path)

    state.scopes.append(
        _GoScope(
            start=brace,
            end=brace + len(body),
            name=func_match.group(1),
            state={
                "prefix": prefix,
                "middleware": list(parent_state.get("middleware", []) or []),
            },
        )
    )


def _apply_use(content: str, match: re.Match[str], state: _GoRouterState) -> None:
    obj = match.group(1)
    call_text = extract_balanced_segment(content, match.end() - 1)
    if not call_text:
        return
    args = split_top_level_args(call_text[1:-1])
    if not args:
        return
    scope = state.scope_for(obj, match.start())
    if scope is not None:
        current = scope.state
    else:
        current = state.aliases.setdefault(obj, {"prefix": "", "middleware": []})
    current["middleware"] = _ordered_unique(
        list(current.get("middleware", []) or []) + _extract_go_identifier_names(args)
    )


def _split_method_pattern(route_path: str) -> tuple[str | None, str]:
    """Split a Go 1.22 ServeMux pattern ("GET /users/{id}") into method and path."""
    match = GO_METHOD_PATTERN.match(route_path.strip())
    if not match:
        return None, route_path
    return match.group(1), match.group(2)


def _route_endpoints_from_call(
    context: RouteResolverContext,
    content: str,
    match: re.Match[str],
    alias_state: _GoRouterState,
) -> list[APIEndpoint]:
    obj = match.group(1)
    method_name = match.group(2)
    call_text = extract_balanced_segment(content, match.end() - 1)
    if not call_text:
        return []

    args = split_top_level_args(call_text[1:-1])
    if len(args) < 2:
        return []

    route_path = parse_string_arg(args[0])
    if route_path is None:
        return []

    line_num = line_number_for_offset(content, match.start())
    method_tokens = _normalize_go_methods(method_name)
    if method_name.upper() == "HANDLE":
        pattern_method, route_path = _split_method_pattern(route_path)
        if pattern_method:
            method_tokens = [pattern_method]
    if method_tokens == ["ANY"]:
        method_tokens = _extract_go_chained_methods(
            content, match.end() - 1 + len(call_text)
        ) or ["ANY"]

    state = alias_state.state_for(obj, match.start())
    details = _extract_go_handler_details(args[1:])
    middleware = _ordered_unique(
        list(state.get("middleware", []) or []) + list(details["middleware"])
    )
    full_path = join_route_path(str(state.get("prefix", "") or ""), route_path)

    return [
        APIEndpoint(
            method=method,
            path=full_path,
            handler=str(details["handler"]),
            file=str(context.path),
            route_file=str(context.path),
            handler_file=str(context.path),
            line=line_num,
            middleware=middleware,
            raw_path=args[0].strip(),
            provenance={"router_object": obj},
        )
        for method in method_tokens
    ]


def _route_endpoints_from_with_call(
    context: RouteResolverContext,
    content: str,
    match: re.Match[str],
    alias_state: _GoRouterState,
) -> list[APIEndpoint]:
    obj = match.group(1)
    call_text = extract_balanced_segment(content, match.end() - 1)
    if not call_text:
        return []

    with_call_end = match.end() - 1 + len(call_text)
    suffix = content[with_call_end : with_call_end + 120]
    method_match = re.match(
        r"""\s*\.\s*(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|Any|Handle|Get|Post|Put|Patch|Delete|All)\s*\(""",
        suffix,
        re.IGNORECASE,
    )
    if not method_match:
        return []

    method_name = method_match.group(1)
    call_start = with_call_end + method_match.end() - 1
    route_call = extract_balanced_segment(content, call_start)
    if not route_call:
        return []

    args = split_top_level_args(route_call[1:-1])
    if len(args) < 2:
        return []

    route_path = parse_string_arg(args[0])
    if route_path is None:
        return []

    inline_middleware = _extract_go_identifier_names(
        split_top_level_args(call_text[1:-1])
    )
    state = alias_state.state_for(obj, match.start())
    details = _extract_go_handler_details(args[1:])
    middleware = _ordered_unique(
        list(state.get("middleware", []) or [])
        + inline_middleware
        + list(details["middleware"])
    )
    full_path = join_route_path(str(state.get("prefix", "") or ""), route_path)
    line_num = line_number_for_offset(content, match.start())
    method_tokens = _normalize_go_methods(method_name)
    if method_tokens == ["ANY"]:
        method_tokens = _extract_go_chained_methods(
            content, call_start + len(route_call)
        ) or ["ANY"]

    return [
        APIEndpoint(
            method=method,
            path=full_path,
            handler=str(details["handler"]),
            file=str(context.path),
            route_file=str(context.path),
            handler_file=str(context.path),
            line=line_num,
            middleware=middleware,
            raw_path=args[0].strip(),
            provenance={"router_object": obj},
        )
        for method in method_tokens
    ]


def _route_endpoints_from_handlefunc(
    context: RouteResolverContext,
    content: str,
    match: re.Match[str],
    alias_state: _GoRouterState,
) -> list[APIEndpoint]:
    call_text = extract_balanced_segment(content, match.end() - 1)
    if not call_text:
        return []

    args = split_top_level_args(call_text[1:-1])
    if len(args) < 2:
        return []

    route_path = parse_string_arg(args[0])
    if route_path is None:
        return []

    details = _extract_go_handler_details(args[1:])
    obj = match.group(1)
    state = alias_state.state_for(obj, match.start())
    pattern_method, route_path = _split_method_pattern(route_path)
    if pattern_method:
        methods = [pattern_method]
    else:
        methods = _extract_go_chained_methods(
            content, match.end() - 1 + len(call_text)
        ) or ["ANY"]
    full_path = join_route_path(str(state.get("prefix", "") or ""), route_path)
    line_num = line_number_for_offset(content, match.start())

    return [
        APIEndpoint(
            method=method,
            path=full_path,
            handler=str(details["handler"]),
            file=str(context.path),
            route_file=str(context.path),
            handler_file=str(context.path),
            line=line_num,
            middleware=list(state.get("middleware", []) or []),
            raw_path=args[0].strip(),
            provenance={"router_object": obj},
        )
        for method in methods
    ]


def _extract_go_handler_details(args: list[str]) -> dict[str, list[str] | str]:
    identifiers = _extract_go_identifier_names(args)
    if not identifiers:
        return {"handler": "", "middleware": []}
    if len(identifiers) == 1:
        return {"handler": identifiers[0], "middleware": []}
    return {"handler": identifiers[-1], "middleware": identifiers[:-1]}


def _extract_go_identifier_names(parts: list[str]) -> list[str]:
    identifiers: list[str] = []
    for part in parts:
        stripped = part.strip()
        if not stripped:
            continue
        if stripped.startswith("func"):
            name = "inline_handler"
        else:
            match = re.search(r"""(\w+(?:\.\w+)*)""", stripped)
            if not match:
                continue
            name = match.group(1)
        if name not in identifiers:
            identifiers.append(name)
    return identifiers


def _extract_go_chained_methods(content: str, start: int) -> list[str]:
    """Read `.Methods(...)` only from the call chain that continues the route.

    The chain ends at the first token that is not `.Name(...)`, so a `.Methods`
    belonging to a later registration is never attributed to this one.
    """
    methods: list[str] = []
    pos = start
    while True:
        chain = GO_CHAIN_CALL.match(content, pos)
        if chain is None:
            break
        call = extract_balanced_segment(content, chain.end() - 1)
        if not call:
            break
        if chain.group(1).lower() == "methods":
            for method_match in re.finditer(
                r"""['\"](\w+)['\"]|\bhttp\.Method(\w+)""", call
            ):
                method = (method_match.group(1) or method_match.group(2)).upper()
                if method and method not in methods:
                    methods.append(method)
        pos = chain.end() - 1 + len(call)
    return methods


def _normalize_go_methods(method_name: str) -> list[str]:
    method = METHOD_NAME_MAP.get(method_name.upper(), method_name.upper())
    return [method]


def _ordered_unique(items: list[str]) -> list[str]:
    ordered: list[str] = []
    for item in items:
        if item and item not in ordered:
            ordered.append(item)
    return ordered


DETECTOR = RegisteredRouteDetector(name="go", detect=detect_go_routes)
