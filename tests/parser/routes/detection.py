from __future__ import annotations

from pathlib import Path

from deepdoc.parser.routes import detect_endpoints


def _routes(path: str, content: str, language: str) -> set[tuple[str, str]]:
    return {(e.method, e.path) for e in detect_endpoints(Path(path), content, language)}
