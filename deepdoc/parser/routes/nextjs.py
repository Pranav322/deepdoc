"""Next.js App Router route-handler detection (``app/**/route.{ts,js}``)."""

from __future__ import annotations

import re
from pathlib import PurePath

from .base import APIEndpoint, RegisteredRouteDetector, RouteResolverContext
from .common import line_number_for_offset

_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
_ROUTE_FILE = re.compile(r"^route\.(?:ts|tsx|js|jsx|mjs|cjs|mts|cts)$")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_EXPORT_FN = re.compile(
    r"^[ \t]*export\s+(?:async\s+)?function\s+(" + "|".join(_METHODS) + r")\b", re.MULTILINE
)
# ``export const GET = <value>``: only a function-ish value is a handler. Literals
# (``= 1``, ``= "x"``, ``= {}``, ``= [..]``, ``= null``) are not.
_EXPORT_CONST = re.compile(
    r"^[ \t]*export\s+(?:const|let|var)\s+(" + "|".join(_METHODS) + r")\b"
    r"(?:\s*:[^=\n]+)?\s*=\s*(?P<value>[^\n]*)",
    re.MULTILINE,
)
_FUNCTION_VALUE = re.compile(
    r"^(?:async\b|function\b|\(|[A-Za-z_$][\w$]*\s*=>|[A-Za-z_$][\w$.]*\s*\(|[A-Za-z_$][\w$]*\s*;?\s*$)"
)
_LITERAL_WORDS = {"null", "undefined", "true", "false", "NaN", "Infinity"}
_EXPORT_LIST = re.compile(r"^[ \t]*export\s*\{([^}]*)\}", re.MULTILINE)
_EXPORT_DESTRUCT = re.compile(r"^[ \t]*export\s+const\s*\{([^}]*)\}\s*=", re.MULTILINE)


def _mask_block_comments(content: str) -> str:
    """Blank block comments while keeping every newline, so line numbers hold."""
    return _BLOCK_COMMENT.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), content)


def route_path_from_file(path: PurePath) -> str | None:
    """Map ``.../app/api/users/[id]/route.ts`` to ``/api/users/{id}``.

    Returns None when the file is not an App Router route file, or when its
    folders (private ``_x``, parallel ``@slot``, intercepting ``(.)x``) mean it
    is not addressable by URL.
    """
    if not _ROUTE_FILE.match(path.name):
        return None
    parts = list(path.parts[:-1])
    if "app" not in parts:
        return None
    # The router root is the last ``app`` folder (``src/app`` or ``app``).
    segments = parts[len(parts) - parts[::-1].index("app") :]
    url: list[str] = []
    for segment in segments:
        if segment.startswith("_") or segment.startswith("@") or segment.startswith("(."):
            return None
        if segment.startswith("(") and segment.endswith(")"):
            continue  # route group: not part of the URL
        dynamic = re.fullmatch(r"\[\[?(?:\.\.\.)?(\w+)\]?\]", segment)
        if dynamic:
            url.append("{" + dynamic.group(1) + "}")
        elif "[" in segment or "]" in segment:
            return None
        else:
            url.append(segment)
    return "/" + "/".join(url)


def detect_nextjs(context: RouteResolverContext) -> list[APIEndpoint]:
    route_path = route_path_from_file(PurePath(str(context.path).replace("\\", "/")))
    if route_path is None:
        return []
    content = _mask_block_comments(context.content)
    found: dict[str, int] = {}

    def add(method: str, offset: int) -> None:
        found.setdefault(method, line_number_for_offset(content, offset))

    for match in _EXPORT_FN.finditer(content):
        add(match.group(1), match.start())
    for match in _EXPORT_CONST.finditer(content):
        value = match.group("value").strip()
        if value in _LITERAL_WORDS or value.rstrip(";") in _LITERAL_WORDS:
            continue
        if not value:  # initializer starts on the next line (e.g. wrapped call/arrow)
            add(match.group(1), match.start())
        elif _FUNCTION_VALUE.match(value):
            add(match.group(1), match.start())
    for match in _EXPORT_LIST.finditer(content):
        for part in match.group(1).split(","):
            exported = re.split(r"\s+as\s+", part.strip())[-1].strip()
            if exported in _METHODS:
                add(exported, match.start())
    for match in _EXPORT_DESTRUCT.finditer(content):
        for part in match.group(1).split(","):
            name = re.split(r"\s*:\s*", part.strip())[0].strip()
            if name in _METHODS:
                add(name, match.start())

    return [
        APIEndpoint(
            method=method,
            path=route_path,
            handler=method,
            file=str(context.path),
            route_file=str(context.path),
            handler_file=str(context.path),
            line=line,
            raw_path=route_path,
            provenance={"convention": "next-app-router"},
        )
        for method, line in sorted(found.items(), key=lambda item: item[1])
    ]


DETECTOR = RegisteredRouteDetector(name="nextjs", detect=detect_nextjs)
