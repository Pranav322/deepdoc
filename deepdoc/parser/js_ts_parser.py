"""JavaScript / TypeScript parser using tree-sitter.

Extracts: functions, arrow functions, classes, methods, interfaces, type aliases,
enums, constants, React components, custom hooks — with JSDoc/TSDoc, body previews,
export tracking, and decorator extraction.
"""

from __future__ import annotations

from pathlib import Path

from .base import ParsedFile, ParseStatus, Symbol

# Keep the binding API used by Vue, HTTP and ORM consumers available here.
from .js_bindings import _MODULE_EXPORT as _MODULE_EXPORT
from .js_bindings import JsBoundCall as JsBoundCall
from .js_bindings import _arg_token as _arg_token
from .js_bindings import _Binder as _Binder
from .js_bindings import _Declaration as _Declaration
from .js_bindings import _execution_scope as _execution_scope
from .js_bindings import _execution_scope_is_program as _execution_scope_is_program
from .js_bindings import _is_in_dynamic_scope as _is_in_dynamic_scope
from .js_bindings import (
    _is_proven_top_level_execution as _is_proven_top_level_execution,
)
from .js_bindings import _literal_arg as _literal_arg
from .js_bindings import _ResolvedValue as _ResolvedValue
from .js_bindings import _text as _text
from .js_bindings import _unquote as _unquote
from .js_bindings import _unwrap_value as _unwrap_value
from .js_fallback import _regex_fallback
from .js_symbols import _tag_react_symbols, _walk

try:
    import tree_sitter_javascript as tsjs
    import tree_sitter_typescript as tsts
    from tree_sitter import Language, Parser

    JS_LANGUAGE = Language(tsjs.language())
    TS_LANGUAGE = Language(tsts.language_typescript())
    TSX_LANGUAGE = Language(tsts.language_tsx())
    _TS_AVAILABLE = True
except Exception:
    Parser = None  # type: ignore[assignment]
    _TS_AVAILABLE = False


def parse_js_ts(path: Path, content: str, language: str) -> ParsedFile:
    symbols: list[Symbol] = []
    imports: list[str] = []

    if _TS_AVAILABLE and Parser is not None:
        parser = Parser(_grammar_for(path, language))
        tree = parser.parse(bytes(content, "utf8"))
        lines = content.splitlines()
        _walk(tree.root_node, lines, symbols, imports, exported=False)
        status = ParseStatus.PARTIAL if tree.root_node.has_error else ParseStatus.FULL
    else:
        symbols, imports = _regex_fallback(content, language)
        status = ParseStatus.FALLBACK

    # Post-process: detect React components and hooks by naming convention
    _tag_react_symbols(symbols, content)

    return ParsedFile(
        path=path,
        language=language,
        symbols=symbols,
        imports=imports,
        raw_content=content[:12000],
        parse_status=status,
    )


def js_bound_calls(
    path: Path, content: str, language: str, modules: frozenset[str]
) -> tuple[JsBoundCall, ...] | None:
    """Executable calls bound to `modules`, resolved inside this file only.

    Returns None when tree-sitter cannot supply syntax nodes, so callers fail
    closed instead of matching raw text: library code quoted inside a template
    literal or a comment never runs and must not read as evidence. A call is
    reported only when its callee or receiver traces back, through local
    declarations, to a real import/require of one of `modules` - importing a
    library does not vouch for every other call in the same file - and each call
    carries the role of the value it was made on, so callers can require the API
    a library really documents instead of trusting the module name alone.
    """
    if not _TS_AVAILABLE or Parser is None:
        return None
    try:
        tree = Parser(_grammar_for(path, language)).parse(bytes(content, "utf8"))
    except Exception:
        return None
    root = tree.root_node
    if root.type == "ERROR" or root.has_error:
        return None
    try:
        return _Binder(modules).run(root)
    except RecursionError:
        return None


def _grammar_for(path: Path, language: str):
    if path.suffix.lower() == ".tsx":
        return TSX_LANGUAGE
    return TS_LANGUAGE if language == "typescript" else JS_LANGUAGE
