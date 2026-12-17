"""Rust parser using tree-sitter.

Extracts: functions, structs (with fields), enums (with variants), traits
(with method signatures), impl blocks (associated functions/methods), type
aliases, constants/statics — with doc comments, body previews, visibility
tracking, and attribute extraction (derive macros, framework attributes).

Covers Actix-web, Axum, Rocket patterns via attribute recording (route
detection comes later).
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal
import re

from .base import ParsedFile, ParseStatus, Symbol

try:
    from tree_sitter import Language, Parser
    import tree_sitter_rust as tsrust

    RUST_LANGUAGE = Language(tsrust.language())
    _TS_AVAILABLE = True
except Exception:
    _TS_AVAILABLE = False


def parse_rust(path: Path, content: str, language: str) -> ParsedFile:
    symbols: list[Symbol] = []
    imports: list[str] = []

    if _TS_AVAILABLE:
        parser = Parser(RUST_LANGUAGE)
        tree = parser.parse(bytes(content, "utf8"))
        lines = content.splitlines()
        _walk(tree.root_node, lines, symbols, imports)
        status = ParseStatus.PARTIAL if tree.root_node.has_error else ParseStatus.FULL
    else:
        symbols, imports = _regex_fallback(content)
        status = ParseStatus.FALLBACK

    return ParsedFile(
        path=path,
        language=language,
        symbols=symbols,
        imports=imports,
        raw_content=content[:12000],
        parse_status=status,
    )


# ---------------------------------------------------------------------------
# Tree-sitter walk
# ---------------------------------------------------------------------------


def _walk(node, lines: list[str], symbols: list[Symbol], imports: list[str]) -> None:
    """Walk the tree, collecting preceding attribute items for each declaration."""
    _walk_with_attrs(node, lines, symbols, imports, [])


def _walk_with_attrs(
    node,
    lines: list[str],
    symbols: list[Symbol],
    imports: list[str],
    pending_attrs: list[str],
) -> None:
    t = node.type

    if t == "use_declaration":
        imports.append(_node_text(node)[:200])
        return

    if t == "attribute_item":
        pending_attrs.append(_node_text(node)[:120])
        return

    if t == "function_item":
        _add_fn(node, lines, symbols, pending_attrs)
        pending_attrs.clear()
        return

    if t == "struct_item":
        _add_struct(node, lines, symbols, pending_attrs)
        pending_attrs.clear()
        return

    if t == "enum_item":
        _add_enum(node, lines, symbols, pending_attrs)
        pending_attrs.clear()
        return

    if t == "trait_item":
        _add_trait(node, lines, symbols, pending_attrs)
        pending_attrs.clear()
        return

    if t == "impl_item":
        _add_impl(node, lines, symbols, pending_attrs)
        pending_attrs.clear()
        return

    if t == "type_item":
        _add_type(node, lines, symbols, pending_attrs)
        pending_attrs.clear()
        return

    if t in ("const_item", "static_item"):
        _add_const_static(node, lines, symbols, t, pending_attrs)
        pending_attrs.clear()
        return

    for child in node.children:
        _walk_with_attrs(child, lines, symbols, imports, pending_attrs)


# ---------------------------------------------------------------------------
# Extractors
# ---------------------------------------------------------------------------


def _add_fn(
    node,
    lines: list[str],
    symbols: list[Symbol],
    attrs: list[str],
    *,
    kind: Literal["function", "method"] = "function",
) -> None:
    name = _item_name(node)
    if not name:
        return
    pub = _has_visibility(node)
    doc = _gather_doc_comments(node, lines)
    sig = _node_text(node)[:300]
    body = _node_body_preview(node, lines, 8)
    symbols.append(
        Symbol(
            name=name,
            kind=kind,
            signature=sig,
            docstring=doc,
            body_preview=body,
            start_line=node.start_point[0] + 1,
            end_line=node.end_point[0] + 1,
            decorators=list(attrs),
            visibility="public" if pub else "",
            is_exported=pub,
        )
    )


def _add_struct(
    node, lines: list[str], symbols: list[Symbol], attrs: list[str]
) -> None:
    name = _item_name(node)
    if not name:
        return
    pub = _has_visibility(node)
    doc = _gather_doc_comments(node, lines)
    sig = _node_text(node)[:300]
    fields = _extract_fields(node)
    symbols.append(
        Symbol(
            name=name,
            kind="class",
            signature=sig,
            docstring=doc,
            fields=fields,
            start_line=node.start_point[0] + 1,
            end_line=node.end_point[0] + 1,
            decorators=list(attrs),
            visibility="public" if pub else "",
            is_exported=pub,
        )
    )


def _add_enum(node, lines: list[str], symbols: list[Symbol], attrs: list[str]) -> None:
    name = _item_name(node)
    if not name:
        return
    pub = _has_visibility(node)
    doc = _gather_doc_comments(node, lines)
    sig = _node_text(node)[:300]
    variants = _extract_enum_variants(node)
    symbols.append(
        Symbol(
            name=name,
            kind="enum",
            signature=sig,
            docstring=doc,
            fields=variants,
            start_line=node.start_point[0] + 1,
            end_line=node.end_point[0] + 1,
            decorators=list(attrs),
            visibility="public" if pub else "",
            is_exported=pub,
        )
    )


def _add_trait(node, lines: list[str], symbols: list[Symbol], attrs: list[str]) -> None:
    name = _item_name(node)
    if not name:
        return
    pub = _has_visibility(node)
    doc = _gather_doc_comments(node, lines)
    sig = _node_text(node)[:300]
    method_sigs = []
    body = node.child_by_field_name("body")
    if body:
        for item in body.named_children:
            if item.type in {"function_item", "function_signature_item"}:
                block = item.child_by_field_name("body")
                declaration = (
                    item.text[: block.start_byte - item.start_byte]
                    if block
                    else item.text
                )
                method_sigs.append(declaration.decode("utf-8").rstrip()[:120])
    symbols.append(
        Symbol(
            name=name,
            kind="interface",
            signature=sig,
            docstring=doc,
            fields=method_sigs,
            start_line=node.start_point[0] + 1,
            end_line=node.end_point[0] + 1,
            decorators=list(attrs),
            visibility="public" if pub else "",
            is_exported=pub,
        )
    )


def _add_impl(node, lines: list[str], symbols: list[Symbol], attrs: list[str]) -> None:
    body = node.child_by_field_name("body")
    if body is None:
        return
    for item in body.named_children:
        if item.type == "function_item":
            _add_fn(
                item, lines, symbols, attrs + _outer_attributes(item), kind="method"
            )


def _add_type(node, lines: list[str], symbols: list[Symbol], attrs: list[str]) -> None:
    name = _item_name(node)
    if not name:
        return
    sig = _node_text(node)[:300]
    symbols.append(
        Symbol(
            name=name,
            kind="type",
            signature=sig,
            start_line=node.start_point[0] + 1,
            end_line=node.end_point[0] + 1,
            is_exported=_has_visibility(node),
        )
    )


def _add_const_static(
    node, lines: list[str], symbols: list[Symbol], kind: str, attrs: list[str]
) -> None:
    name = _item_name(node)
    if not name:
        return
    sig = _node_text(node)[:200]
    symbols.append(
        Symbol(
            name=name,
            kind="constant",
            signature=sig,
            start_line=node.start_point[0] + 1,
            end_line=node.end_point[0] + 1,
            is_exported=_has_visibility(node),
        )
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _node_text(node) -> str:
    return node.text.decode("utf-8")


def _node_body_preview(node, lines: list[str], limit: int = 8) -> str:
    body = _find_block_child(node)
    if not body:
        return ""
    start = body.start_point[0]
    end = min(body.end_point[0], start + limit)
    return "\n".join(lines[start : end + 1])


def _item_name(node) -> str:
    name = node.child_by_field_name("name")
    return _node_text(name) if name is not None else ""


def _find_block_child(node):
    for child in node.children:
        if child.type == "block":
            return child
    return None


def _has_visibility(node) -> bool:
    for child in node.children:
        if child.type == "visibility_modifier":
            return True
    return False


def _outer_attributes(node) -> list[str]:
    attrs = []
    sibling = node.prev_named_sibling
    while sibling and sibling.type in {
        "attribute_item",
        "line_comment",
        "block_comment",
    }:
        if sibling.type == "attribute_item":
            attrs.append(_node_text(sibling)[:120])
        sibling = sibling.prev_named_sibling
    return list(reversed(attrs))


def _gather_doc_comments(node, lines: list[str]) -> str:
    """Collect /// and //! doc comments from the node's leading comments."""
    sl = node.start_point[0]
    if sl == 0:
        return ""
    docs = []
    for line_idx in range(sl - 1, max(sl - 15, -1), -1):
        line = lines[line_idx].strip()
        if line.startswith("///") or line.startswith("//!"):
            docs.append(line)
        elif docs:
            break
    return "\n".join(reversed(docs))


def _extract_fields(node) -> list[str]:
    """Extract struct field names from field_declaration_list."""
    fields = []
    for child in node.children:
        if child.type == "field_declaration_list":
            for fc in child.children:
                if fc.type == "field_declaration":
                    name = _item_name(fc)
                    if name:
                        fields.append(name)
    return fields


def _extract_enum_variants(node) -> list[str]:
    """Extract enum variant names."""
    variants = []
    for child in node.children:
        if child.type == "enum_variant_list":
            for vc in child.children:
                if vc.type == "enum_variant":
                    name = _item_name(vc) or _node_text(vc)[:40]
                    if name:
                        variants.append(name)
    return variants


# ---------------------------------------------------------------------------
# Regex fallback
# ---------------------------------------------------------------------------


def _regex_fallback(content: str) -> tuple[list[Symbol], list[str]]:
    symbols: list[Symbol] = []
    imports: list[str] = []

    for match in re.finditer(r"^\s*pub\s+fn\s+(\w+)", content, re.MULTILINE):
        symbols.append(
            Symbol(
                name=match.group(1),
                kind="function",
                signature=match.group(0).strip(),
                is_exported=True,
            )
        )
    for match in re.finditer(r"^pub\s+struct\s+(\w+)", content, re.MULTILINE):
        symbols.append(
            Symbol(
                name=match.group(1),
                kind="class",
                signature=match.group(0).strip(),
                is_exported=True,
            )
        )
    for match in re.finditer(r"^pub\s+enum\s+(\w+)", content, re.MULTILINE):
        symbols.append(
            Symbol(
                name=match.group(1),
                kind="enum",
                signature=match.group(0).strip(),
                is_exported=True,
            )
        )
    for match in re.finditer(r"^pub\s+trait\s+(\w+)", content, re.MULTILINE):
        symbols.append(
            Symbol(
                name=match.group(1),
                kind="interface",
                signature=match.group(0).strip(),
                is_exported=True,
            )
        )
    for match in re.finditer(r"^use\s+(.+);", content, re.MULTILINE):
        imports.append(match.group(0).strip())

    return symbols, imports


__all__ = ["parse_rust"]
