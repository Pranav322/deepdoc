from __future__ import annotations

from pathlib import Path

from deepdoc.parser.routes.base import RouteResolverContext


def _ctx(path: str, content: str, language: str) -> RouteResolverContext:
    return RouteResolverContext(path=Path(path), content=content, language=language)


def _routes(endpoints):
    return sorted((e.method, e.path) for e in endpoints)
