"""Fastify route detection."""

from __future__ import annotations

import re

from .base import APIEndpoint, RegisteredRouteDetector, RouteResolverContext
from .common import (
    extract_balanced_segment,
    join_route_path,
    line_number_for_offset,
    parse_string_arg,
    split_top_level_args,
)
from .js_shared import (
    FASTIFY_ROUTE_CALL,
    JS_ROUTE_CALL,
    extract_fastify_hooks,
    extract_fastify_receivers,
    extract_fastify_hooks_from_args,
    extract_fastify_mounts,
    extract_fastify_plugin_aliases,
    extract_fastify_schema,
    extract_fastify_schema_from_args,
    extract_js_handler_details,
    resolve_js_prefixes,
)


def detect_fastify(context: RouteResolverContext) -> list[APIEndpoint]:
    content = context.content
    if (
        "fastify" not in content.lower()
        and "addHook" not in content
        and not re.search(
            r"""\b(?:instance|server|app|fastify)\s*\.\s*(?:get|post|put|patch|delete|route)\s*\(""",
            content,
            re.IGNORECASE,
        )
    ):
        return []

    endpoints: list[APIEndpoint] = []
    seen: set[str] = set()
    plugin_aliases = extract_fastify_plugin_aliases(content)
    mounts = extract_fastify_mounts(content, plugin_aliases)
    receivers = extract_fastify_receivers(content) | set(mounts) | set(plugin_aliases.values())

    for match in JS_ROUTE_CALL.finditer(content):
        obj, method = match.group(1), match.group(2).upper()
        if obj not in receivers:
            continue
        call_text = extract_balanced_segment(content, match.end() - 1)
        if not call_text:
            continue
        args = split_top_level_args(call_text[1:-1])
        if not args:
            continue
        route_path = parse_string_arg(args[0])
        if route_path is None:
            continue
        details = extract_js_handler_details(args[1:])
        schema = extract_fastify_schema_from_args(args[1:])
        hooks = extract_fastify_hooks_from_args(args[1:])
        line_num = line_number_for_offset(content, match.start())
        for prefix in resolve_js_prefixes(obj, mounts):
            full_path = join_route_path(prefix, route_path)
            key = f"{method}:{full_path}:{line_num}"
            if key in seen:
                continue
            seen.add(key)
            endpoints.append(
                APIEndpoint(
                    method=method,
                    path=full_path,
                    handler=details["handler"],
                    file=str(context.path),
                    route_file=str(context.path),
                    handler_file=str(context.path),
                    line=line_num,
                    middleware=list(
                        dict.fromkeys([*(details["middleware"] or []), *hooks])
                    ),
                    request_body=schema.get("body", ""),
                    response_type=schema.get("response", ""),
                    raw_path=args[0].strip(),
                    provenance={"router_object": obj},
                )
            )

    for match in FASTIFY_ROUTE_CALL.finditer(content):
        obj = match.group(1)
        if obj not in receivers:
            continue
        call_text = extract_balanced_segment(content, match.end() - 1)
        if not call_text:
            continue
        body = call_text[1:-1]
        methods = _route_methods(body)
        url_match = re.search(
            r"""\b(?:url|path)\s*:\s*['\"`]([^'\"`]+)['\"`]""", body, re.IGNORECASE
        )
        if not methods or not url_match:
            continue
        route_path = url_match.group(1)
        handler_match = re.search(r"""handler\s*:\s*(\w+(?:\.\w+)*)""", body)
        schema = extract_fastify_schema(body, 0)
        hooks = extract_fastify_hooks(body)
        line_num = line_number_for_offset(content, match.start())
        for method in methods:
            for prefix in resolve_js_prefixes(obj, mounts):
                full_path = join_route_path(prefix, route_path)
                key = f"{method}:{full_path}:{line_num}"
                if key in seen:
                    continue
                seen.add(key)
                endpoints.append(
                    APIEndpoint(
                        method=method,
                        path=full_path,
                        handler=handler_match.group(1) if handler_match else "route()",
                        file=str(context.path),
                        route_file=str(context.path),
                        handler_file=str(context.path),
                        line=line_num,
                        middleware=hooks,
                        request_body=schema.get("body", ""),
                        response_type=schema.get("response", ""),
                        raw_path=route_path,
                        provenance={"router_object": obj},
                    )
                )

    return endpoints


def _route_methods(body: str) -> list[str]:
    """HTTP methods from ``method: 'GET'`` or ``method: ['GET', 'POST']``."""
    match = re.search(r"""\bmethod\s*:\s*(\[[^\]]*\]|['\"`]\w+['\"`])""", body)
    if not match:
        return []
    methods = re.findall(r"""['\"`](\w+)['\"`]""", match.group(1))
    return list(dict.fromkeys(m.upper() for m in methods))


DETECTOR = RegisteredRouteDetector(name="fastify", detect=detect_fastify)
