"""Laravel route detection."""

from __future__ import annotations

import re

from .base import APIEndpoint, RegisteredRouteDetector, RouteResolverContext
from .comment_mask import mask_comments
from .common import (
    extract_balanced_segment,
    line_number_for_offset,
    parse_string_arg,
    split_top_level_args,
)

LARAVEL_CALL = re.compile(
    r"""\bRoute\s*::\s*(get|post|put|patch|delete|any|match|options|resource|apiResource)\s*\(""",
    re.IGNORECASE,
)

LARAVEL_GROUP = re.compile(
    r"""Route\s*::\s*group\s*\(\s*(?:array\s*\(|)"""
    r"""[^)]*?['"]prefix['"]\s*(?:=>|:)\s*['"]([^'"]+)['"]""",
    re.IGNORECASE | re.DOTALL,
)

# Fluent style: Route::prefix('api')->group(function () { ... })
LARAVEL_PREFIX_GROUP = re.compile(
    r"""Route\s*::\s*prefix\s*\(\s*['"]([^'"]+)['"]\s*\)\s*->\s*group\s*\(""",
    re.IGNORECASE | re.DOTALL,
)

_CHAIN_CALL = re.compile(r"""\s*->\s*(\w+)\s*\(""")
_QUOTED = re.compile(r"""['"]([^'"]+)['"]""")
_CLASS_REF = re.compile(r"""([\w\\]+)::class""")
_ARRAY_MIDDLEWARE = re.compile(
    r"""['"](?:before|middleware)['"]\s*=>\s*['"]([^'"]+)['"]"""
)

# Resource action -> (HTTP methods, path suffix, included for apiResource)
_RESOURCE_ACTIONS: list[tuple[str, tuple[str, ...], str, bool]] = [
    ("index", ("GET",), "", True),
    ("create", ("GET",), "/create", False),
    ("store", ("POST",), "", True),
    ("show", ("GET",), "/{id}", True),
    ("edit", ("GET",), "/{id}/edit", False),
    ("update", ("PUT", "PATCH"), "/{id}", True),
    ("destroy", ("DELETE",), "/{id}", True),
]


def detect_laravel(context: RouteResolverContext) -> list[APIEndpoint]:
    if "Route::" not in context.content:
        return []
    content = mask_comments(context.content, hash_comments=True)
    if "Route::" not in content:
        return []

    endpoints: list[APIEndpoint] = []
    group_prefixes = build_laravel_group_prefixes(content)

    for match in LARAVEL_CALL.finditer(content):
        kind = match.group(1).lower()
        call_text = extract_balanced_segment(content, match.end() - 1)
        if not call_text:
            continue
        args = split_top_level_args(call_text[1:-1])
        chain = _parse_chain(content, match.end() - 1 + len(call_text))
        line_num = line_number_for_offset(content, match.start())
        prefix = resolve_prefix(match.start(), group_prefixes)

        if kind in {"resource", "apiresource"}:
            endpoints.extend(
                _resource_endpoints(
                    context, kind == "apiresource", args, chain, prefix, line_num
                )
            )
            continue

        if kind == "match":
            if len(args) < 2:
                continue
            methods = [m.upper() for m in _QUOTED.findall(args[0])]
            route_arg, handler_args = args[1], args[2:]
        else:
            if not args:
                continue
            methods = ["ANY" if kind == "any" else kind.upper()]
            route_arg, handler_args = args[0], args[1:]

        route_path = parse_string_arg(route_arg)
        if route_path is None or not methods:
            continue
        route_path = _with_prefix(prefix, route_path)

        handler_text = ", ".join(handler_args)
        middleware = _chain_middleware(chain)
        if not middleware:
            array_mw = _ARRAY_MIDDLEWARE.search(handler_text)
            if array_mw:
                middleware = [m.strip() for m in array_mw.group(1).split("|")]

        handler = _handler_from_args(handler_args)
        for method in methods:
            endpoints.append(
                APIEndpoint(
                    method=method,
                    path=route_path,
                    handler=handler,
                    file=str(context.path),
                    line=line_num,
                    middleware=list(middleware),
                )
            )

    return endpoints


def _with_prefix(prefix: str, route_path: str) -> str:
    if prefix:
        route_path = prefix.rstrip("/") + "/" + route_path.lstrip("/")
    if not route_path.startswith("/"):
        route_path = "/" + route_path
    return route_path


def _parse_chain(content: str, start: int) -> list[tuple[str, str]]:
    """Parse the fluent `->name(args)` calls that continue one registration.

    The chain stops at the first token that is not `->name(`, so calls that
    belong to a later statement are never attributed to this route.
    """
    chain: list[tuple[str, str]] = []
    pos = start
    while True:
        match = _CHAIN_CALL.match(content, pos)
        if match is None:
            break
        call = extract_balanced_segment(content, match.end() - 1)
        if not call:
            break
        chain.append((match.group(1).lower(), call[1:-1]))
        pos = match.end() - 1 + len(call)
    return chain


def _chain_middleware(chain: list[tuple[str, str]]) -> list[str]:
    middleware: list[str] = []
    for name, args in chain:
        if name != "middleware":
            continue
        values = _QUOTED.findall(args) + [
            ref.rsplit("\\", 1)[-1] for ref in _CLASS_REF.findall(args)
        ]
        for value in values:
            value = value.strip()
            if value and value not in middleware:
                middleware.append(value)
    return middleware


def _handler_from_args(handler_args: list[str]) -> str:
    text = ", ".join(handler_args).strip()
    if not text:
        return ""
    # [UserController::class, 'index']
    pair = re.match(
        r"""\[\s*([\w\\]+)::class\s*,\s*['"](\w+)['"]\s*\]""", text
    )
    if pair:
        return f"{pair.group(1)}@{pair.group(2)}"
    # 'UserController@index' or "App\Http\Controllers\UserController@index"
    string = re.search(r"""['"]([\w\\]+Controller)(?:@(\w+))?['"]""", text)
    if string:
        return (
            f"{string.group(1)}@{string.group(2)}"
            if string.group(2)
            else string.group(1)
        )
    ref = re.match(r"""([\w\\]+)::class""", text)
    if ref:
        return ref.group(1)
    return ""


def _resource_endpoints(
    context: RouteResolverContext,
    api_only: bool,
    args: list[str],
    chain: list[tuple[str, str]],
    prefix: str,
    line_num: int,
) -> list[APIEndpoint]:
    if not args:
        return []
    resource = parse_string_arg(args[0])
    if not resource:
        return []

    controller = ""
    if len(args) > 1:
        ref = _CLASS_REF.match(args[1].strip())
        if ref:
            controller = ref.group(1)
        else:
            quoted = parse_string_arg(args[1])
            controller = quoted or ""
    if not controller:
        controller = f"{resource.split('.')[-1].title()}Controller"

    only: list[str] | None = None
    except_: list[str] = []
    for name, call_args in chain:
        if name == "only":
            only = (only or []) + _QUOTED.findall(call_args)
        elif name == "except":
            except_ += _QUOTED.findall(call_args)

    segments = [seg for seg in resource.strip("/").split(".") if seg]
    base = ""
    for seg in segments[:-1]:
        base += f"/{seg}/{{{seg.rstrip('s') or seg}}}"
    base += f"/{segments[-1]}" if segments else ""
    base = _with_prefix(prefix, base)
    middleware = _chain_middleware(chain)

    endpoints: list[APIEndpoint] = []
    for action, methods, suffix, in_api in _RESOURCE_ACTIONS:
        if api_only and not in_api:
            continue
        if only is not None and action not in only:
            continue
        if action in except_:
            continue
        for method in methods:
            endpoints.append(
                APIEndpoint(
                    method=method,
                    path=base + suffix,
                    handler=f"{controller}@{action}",
                    file=str(context.path),
                    line=line_num,
                    middleware=list(middleware),
                )
            )
    return endpoints


def build_laravel_group_prefixes(content: str) -> list[tuple[int, int, str]]:
    """Build list of (start, end, prefix) for each Route::group in the file."""
    groups: list[tuple[int, int, str]] = []
    for pattern in (LARAVEL_GROUP, LARAVEL_PREFIX_GROUP):
        for match in pattern.finditer(content):
            prefix = match.group(1)
            brace_start = content.find("{", match.end())
            if brace_start == -1:
                continue
            depth = 1
            pos = brace_start + 1
            while pos < len(content) and depth > 0:
                if content[pos] == "{":
                    depth += 1
                elif content[pos] == "}":
                    depth -= 1
                pos += 1
            groups.append((brace_start, pos, prefix))
    # Outermost first, so nested prefixes compose in source order.
    groups.sort(key=lambda item: item[0])
    return groups


def resolve_prefix(offset: int, groups: list[tuple[int, int, str]]) -> str:
    """Resolve the full prefix for a route at the given offset."""
    prefixes: list[str] = []
    for start, end, prefix in groups:
        if start < offset < end:
            prefixes.append(prefix)
    if not prefixes:
        return ""
    return "/" + "/".join(p.strip("/") for p in prefixes)


DETECTOR = RegisteredRouteDetector(name="laravel", detect=detect_laravel)
