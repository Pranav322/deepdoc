"""PHP / Laravel parser using tree-sitter.

Extracts: functions, classes, methods, traits, interfaces, enums (PHP 8.1),
constants, class properties — with PHPDoc comments, body previews,
PHP 8 attribute extraction, visibility modifiers, and Laravel route detection.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from . import php_runtime
from .base import ParsedFile, ParseStatus, Symbol
from .php_fallback import _regex_fallback
from .php_runtime import PhpClassDeclaration as PhpClassDeclaration
from .php_runtime import PhpDispatch as PhpDispatch
from .php_runtime import PhpSchedule as PhpSchedule
from .php_symbols import _extract_laravel_routes, _is_route_file, _walk

try:
    import tree_sitter_php as tsphp
    from tree_sitter import Language, Parser

    PHP_LANGUAGE = Language(tsphp.language_php())
    _TS_AVAILABLE = True
except Exception:
    Parser = None  # type: ignore[assignment]
    _TS_AVAILABLE = False


@lru_cache(maxsize=256)
def _php_root(content: str):
    """One bounded, complete PHP syntax tree shared by runtime extractors."""
    if not _TS_AVAILABLE or Parser is None:
        return None
    root = Parser(PHP_LANGUAGE).parse(content.encode("utf8")).root_node
    return None if root.has_error else root


def php_dispatches(content: str) -> tuple[PhpDispatch, ...]:
    return php_runtime.extract_dispatches(_php_root(content))


def php_class_declarations(content: str) -> tuple[PhpClassDeclaration, ...]:
    return php_runtime.extract_class_declarations(_php_root(content))


def php_schedules(content: str) -> tuple[PhpSchedule, ...]:
    return php_runtime.extract_schedules(_php_root(content))


def parse_php(path: Path, content: str, language: str) -> ParsedFile:
    symbols: list[Symbol] = []
    imports: list[str] = []

    if _TS_AVAILABLE and Parser is not None:
        parser = Parser(PHP_LANGUAGE)
        tree = parser.parse(bytes(content, "utf8"))
        lines = content.splitlines()
        _walk(tree.root_node, lines, symbols, imports)
        status = ParseStatus.PARTIAL if tree.root_node.has_error else ParseStatus.FULL
    else:
        symbols, imports = _regex_fallback(content)
        status = ParseStatus.FALLBACK

    # Laravel-specific: detect routes from route files
    if _is_route_file(path, content):
        route_syms = _extract_laravel_routes(content)
        symbols = route_syms + symbols

    return ParsedFile(
        path=path,
        language=language,
        symbols=symbols,
        imports=imports,
        raw_content=content[:12000],
        parse_status=status,
    )
