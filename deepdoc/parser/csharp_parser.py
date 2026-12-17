"""Extract C# declarations and using directives from the source syntax tree."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from .base import ParsedFile, ParseStatus, Symbol, SymbolKind

if TYPE_CHECKING:
    from tree_sitter import Node


_SYMBOL_KINDS: dict[str, SymbolKind] = {
    "class_declaration": "class",
    "record_declaration": "class",
    "struct_declaration": "class",
    "interface_declaration": "interface",
    "enum_declaration": "enum",
    "delegate_declaration": "type",
    "method_declaration": "method",
    "constructor_declaration": "method",
}
_SCOPES = {
    "namespace_declaration",
    "file_scoped_namespace_declaration",
    "declaration_list",
    "preproc_if",
    "preproc_elif",
    "preproc_else",
}
_ACCESS_MODIFIERS = {"public", "internal", "private", "protected", "file"}


def parse_csharp(path: Path, content: str, language: str) -> ParsedFile:
    from tree_sitter import Language, Parser
    import tree_sitter_c_sharp

    source = content.encode("utf-8")
    root = Parser(Language(tree_sitter_c_sharp.language())).parse(source).root_node
    parsed = ParsedFile(path=path, language=language, raw_content=content[:12000])
    if root.has_error:
        parsed.parse_status = ParseStatus.PARTIAL
    _read_declarations(root, source, parsed, owner=None)
    return parsed


def _read_declarations(
    scope: Node, source: bytes, parsed: ParsedFile, owner: Symbol | None
) -> None:
    for node in scope.named_children:
        if node.type in _SCOPES:
            _read_declarations(node, source, parsed, owner)
        elif node.type == "using_directive":
            parsed.imports.append(node.text.decode("utf-8"))
        elif node.type in _SYMBOL_KINDS:
            name = node.child_by_field_name("name")
            if name is None or name.is_missing:
                continue
            body = node.child_by_field_name("body")
            symbol = _make_symbol(node, name, body, source, owner)
            parsed.symbols.append(symbol)
            if body is not None and body.type in {
                "declaration_list",
                "enum_member_declaration_list",
            }:
                _read_declarations(body, source, parsed, symbol)
        elif owner is not None and node.type in {
            "property_declaration",
            "enum_member_declaration",
        }:
            name = node.child_by_field_name("name")
            if name is not None and not name.is_missing:
                owner.fields.append(name.text.decode("utf-8"))
        elif owner is not None and node.type == "field_declaration":
            for child in node.named_children:
                if child.type == "variable_declaration":
                    for item in child.named_children:
                        if item.type == "variable_declarator":
                            name = item.child_by_field_name("name")
                            if name is not None and not name.is_missing:
                                owner.fields.append(name.text.decode("utf-8"))


def _make_symbol(
    node: Node,
    name: Node,
    body: Node | None,
    source: bytes,
    owner: Symbol | None,
) -> Symbol:
    access = []
    attributes = []
    start = node.start_byte
    for child in node.named_children:
        if child.type == "attribute_list":
            attributes.append(child.text.decode("utf-8")[:200])
            start = child.end_byte
        elif child.type == "modifier":
            modifier = child.text.decode("utf-8")
            if modifier in _ACCESS_MODIFIERS:
                access.append(modifier)

    if owner is None:
        default_access = "internal"
    elif owner.kind == "interface":
        default_access = "public"
    else:
        default_access = "private"
    visibility = " ".join(access) or default_access
    end = node.end_byte if body is None else body.start_byte
    signature = (
        source[start : min(end, start + 1200)].decode("utf-8", errors="ignore").strip()
    )
    preview = ""
    if body is not None and _SYMBOL_KINDS[node.type] == "method":
        snippet = source[body.start_byte : min(body.end_byte, body.start_byte + 1200)]
        preview = "\n".join(snippet.decode("utf-8", errors="ignore").splitlines()[:8])
    return Symbol(
        name=name.text.decode("utf-8"),
        kind=_SYMBOL_KINDS[node.type],
        signature=signature[:300],
        body_preview=preview,
        decorators=attributes,
        start_line=node.start_point.row + 1,
        end_line=node.end_point.row + 1,
        visibility=visibility,
        is_exported=visibility == "public" and (owner is None or owner.is_exported),
    )
