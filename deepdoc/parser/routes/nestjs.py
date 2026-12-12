"""NestJS decorator-based route detection."""

from __future__ import annotations

import re

from .base import APIEndpoint, RegisteredRouteDetector, RouteResolverContext
from .comment_mask import mask_comments
from .common import (
    extract_balanced_segment,
    line_number_for_offset,
    split_top_level_args,
)

NESTJS_CONTROLLER = re.compile(r"@Controller\s*\(")
NESTJS_METHOD = re.compile(r"@(Get|Post|Put|Patch|Delete|All|Options|Head)\s*\(")
_CLASS_DECL = re.compile(r"\bclass\s+\w+[^{;]*\{")
_QUOTED = re.compile(r"""['"`]([^'"`]*)['"`]""")
_PATH_KEY = re.compile(r"""\bpath\s*:\s*(\[[^\]]*\]|['"`][^'"`]*['"`])""")
_DECORATOR = re.compile(r"@\w+(?:\.\w+)*")
_HANDLER_NAME = re.compile(
    r"(?:(?:public|private|protected|static|async|readonly)\s+)*(\w+)\s*[(<]"
)


def _paths_from_args(args_text: str) -> list[str]:
    """Return route paths from a decorator argument list.

    Handles no argument, a string, a list of strings, and `{ path: ... }`.
    """
    text = args_text.strip()
    if not text:
        return [""]
    if text.startswith("{"):
        key = _PATH_KEY.search(text)
        if not key:
            return [""]
        return _QUOTED.findall(key.group(1)) or [""]
    first = split_top_level_args(text)[0].strip()
    if first.startswith("["):
        return _QUOTED.findall(first) or [""]
    quoted = _QUOTED.fullmatch(first)
    if quoted:
        return [quoted.group(1)]
    return []


def _normalize(path: str) -> str:
    if path and not path.startswith("/"):
        return "/" + path
    return path


def _handler_after(content: str, pos: int) -> str:
    """Name of the method that follows the decorator(s) ending at `pos`."""
    while True:
        while pos < len(content) and content[pos].isspace():
            pos += 1
        deco = _DECORATOR.match(content, pos)
        if not deco:
            break
        pos = deco.end()
        if pos < len(content) and content[pos] == "(":
            call = extract_balanced_segment(content, pos)
            if not call:
                return ""
            pos += len(call)
    name = _HANDLER_NAME.match(content, pos)
    return name.group(1) if name else ""


def detect_nestjs(context: RouteResolverContext) -> list[APIEndpoint]:
    if "@Controller" not in context.content:
        return []
    # Comments are blanked (offsets preserved) so commented-out decorators are
    # never read as routes.
    content = mask_comments(context.content)

    # Each @Controller owns exactly the class declared right after it.
    controllers: list[tuple[int, int, list[str]]] = []
    for ctrl in NESTJS_CONTROLLER.finditer(content):
        args = extract_balanced_segment(content, ctrl.end() - 1)
        if not args:
            continue
        class_match = _CLASS_DECL.search(content, ctrl.end() - 1 + len(args))
        if not class_match:
            continue
        body = extract_balanced_segment(content, class_match.end() - 1, "{", "}")
        if not body:
            continue
        bases = _paths_from_args(args[1:-1])
        if not bases:
            continue
        start = class_match.end() - 1
        controllers.append((start, start + len(body), [_normalize(b) for b in bases]))

    endpoints: list[APIEndpoint] = []
    for match in NESTJS_METHOD.finditer(content):
        owner = next(
            (c for c in controllers if c[0] < match.start() < c[1]),
            None,
        )
        if owner is None:
            continue
        call = extract_balanced_segment(content, match.end() - 1)
        if not call:
            continue
        subs = _paths_from_args(call[1:-1])
        if not subs:
            continue
        method = match.group(1).upper()
        line_num = line_number_for_offset(content, match.start())
        handler = _handler_after(content, match.end() - 1 + len(call))

        for base in owner[2]:
            for sub in subs:
                full_path = base + _normalize(sub)
                endpoints.append(
                    APIEndpoint(
                        method=method,
                        path=full_path or "/",
                        handler=handler,
                        file=str(context.path),
                        line=line_num,
                    )
                )
    return endpoints


DETECTOR = RegisteredRouteDetector(name="nestjs", detect=detect_nestjs)
