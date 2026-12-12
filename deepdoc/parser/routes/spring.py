"""Spring Web request mappings declared directly on Java controllers."""

from __future__ import annotations

import re
from itertools import product

from ..java_parser import parse_java_tree
from .base import APIEndpoint, RegisteredRouteDetector, RouteResolverContext

_WEB = "org.springframework.web.bind.annotation."
_CONTROLLERS = {_WEB + "RestController", "org.springframework.stereotype.Controller"}
_SHORTCUTS = {
    _WEB + verb.title() + "Mapping": verb for verb in ("GET", "POST", "PUT", "DELETE", "PATCH")
}
_REQUEST = _WEB + "RequestMapping"
_MAPPINGS = {*_SHORTCUTS, _REQUEST}
_METHODS = {
    _WEB + "RequestMethod." + verb
    for verb in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE")
}
_NAMES = _CONTROLLERS | _MAPPINGS | _METHODS | {_WEB + "RequestMethod"}


def _text(node) -> str:
    return node.text.decode() if node is not None else ""


_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "s": " ",
            '"': '"', "'": "'", "\\": "\\", "0": "\0"}


def _java_string(literal: str) -> str | None:
    """Decode a Java string literal (incl. ``\\'``, unlike JSON); None if malformed."""
    if len(literal) < 2 or literal[0] != '"' or literal[-1] != '"':
        return None
    body, out, i = literal[1:-1], [], 0
    while i < len(body):
        char = body[i]
        if char != "\\":
            out.append(char)
            i += 1
            continue
        i += 1
        if i >= len(body):
            return None
        esc = body[i]
        if esc == "u":
            match = re.match(r"u+([0-9a-fA-F]{4})", body[i:])
            if not match:
                return None
            out.append(chr(int(match.group(1), 16)))
            i += match.end()
        elif esc in _ESCAPES:
            out.append(_ESCAPES[esc])
            i += 1
        else:
            return None
    return "".join(out)


def _compact(text: str) -> str:
    """Names may be written ``RequestMethod . GET``; drop whitespace around dots."""
    return re.sub(r"\s+", "", text)


def _imports(root) -> dict[str, str]:
    """Explicit imports override on-demand imports, including foreign namesakes."""
    names = {}
    explicit = {}
    for decl in root.named_children:
        if decl.type != "import_declaration":
            continue
        name = next(
            (_text(n) for n in decl.named_children if n.type in {"identifier", "scoped_identifier"}), ""
        )
        if any(n.type == "asterisk" for n in decl.named_children):
            for target in _NAMES:
                package, _, short = target.rpartition(".")
                if package == name:
                    names[short] = target
        else:
            explicit[name.rsplit(".", 1)[-1]] = name
    names.update(explicit)
    return _without_local_types(names, root)


def _without_local_types(imports, scope):
    local = {
        _text(decl.child_by_field_name("name"))
        for decl in scope.named_children
        if decl.type in {"annotation_type_declaration", "class_declaration", "enum_declaration",
                         "interface_declaration", "record_declaration"}
    }
    return {name: target for name, target in imports.items() if name not in local}


def _resolve(name: str, imports: dict[str, str]) -> str:
    first, dot, rest = name.partition(".")
    return imports.get(first, first) + dot + rest


def _annotations(decl, imports):
    modifiers = next((n for n in decl.named_children if n.type == "modifiers"), None)
    if modifiers is not None:
        for ann in modifiers.named_children:
            if ann.type in {"annotation", "marker_annotation"}:
                yield _resolve(_compact(_text(ann.child_by_field_name("name"))), imports), ann


def _values(node):
    if node.type == "element_value_array_initializer":
        return [n for n in node.named_children if not n.is_extra]
    return [node]


def _mapping(name, annotation, imports):
    """Return literal paths and explicit methods. An unresolved mapping has no paths."""
    methods = [_SHORTCUTS[name]] if name in _SHORTCUTS else []
    paths = [""]
    arguments = annotation.child_by_field_name("arguments")
    if not arguments:
        return paths, methods
    if arguments.has_error:
        return [], []
    for arg in arguments.named_children:
        if arg.is_extra:
            continue
        key = _text(arg.child_by_field_name("key")) or "value"
        value = arg.child_by_field_name("value") or arg
        if key in {"value", "path"}:
            paths = []
            values = _values(value)
            for literal in values:
                if literal.type != "string_literal":
                    continue
                path = _java_string(_text(literal))
                if path is None:
                    continue
                # Ant-style wildcards are patterns, not literal routes. A single
                # trailing ``/*`` is kept so a type-level prefix can combine the
                # way AntPathMatcher does; anything else with ``*`` is skipped.
                wildcard_ok = "*" not in path or (
                    path.count("*") == 1 and path.endswith("/*")
                )
                if (
                    path.isprintable()
                    and "${" not in path
                    and "#{" not in path
                    and wildcard_ok
                ):
                    paths.append(path)
            if not values:
                paths = [""]
        elif key == "method":
            for verb in _values(value):
                qualified = _resolve(_compact(_text(verb)), imports)
                if qualified not in _METHODS:
                    return [], []
                methods.append(qualified.rsplit(".", 1)[-1])
    return paths, methods


def _combine_path(base: str, path: str) -> str | None:
    """Join type- and method-level paths like Spring's AntPathMatcher.

    ``/api/*`` + ``/items`` is ``/api/items``. A result that still contains a
    wildcard is a pattern, not a concrete route, so it is dropped (None).
    """
    if path and base.endswith("/*"):
        base = base[:-2]
    combined = base.rstrip("/") + "/" + path.lstrip("/") if path else base
    if "*" in combined:
        return None
    return "/" + combined.lstrip("/")


def detect_spring(context: RouteResolverContext) -> list[APIEndpoint]:
    if "org.springframework." not in context.content:
        return []
    tree = parse_java_tree(context.content)
    if tree is None:
        return []
    imports = _imports(tree.root_node)
    endpoints = []
    for decl in tree.root_node.named_children:
        if decl.type != "class_declaration":
            continue
        body = decl.child_by_field_name("body")
        if not body:
            continue
        annotations = list(_annotations(decl, imports))
        if not any(name in _CONTROLLERS for name, _ in annotations):
            continue
        modifiers = next(n for n in decl.named_children if n.type == "modifiers")
        if any(n.type == "abstract" for n in modifiers.children):
            continue
        bases, class_methods = [""], []
        for name, ann in annotations:
            if name == _REQUEST:
                bases, class_methods = _mapping(name, ann, imports)
                break
        member_imports = _without_local_types(imports, body)
        for member in body.named_children:
            if member.type != "method_declaration" or not member.child_by_field_name("body"):
                continue
            for name, ann in _annotations(member, member_imports):
                if name not in _MAPPINGS:
                    continue
                paths, methods = _mapping(name, ann, member_imports)
                # Spring combines type- and method-level HTTP methods by union.
                verbs = dict.fromkeys(class_methods + methods or ["ANY"])
                for method, base, path in product(verbs, bases, paths):
                    full_path = _combine_path(base, path)
                    if full_path is None:
                        continue
                    endpoints.append(APIEndpoint(
                        method=method, path=full_path,
                        handler=_text(member.child_by_field_name("name")),
                        file=str(context.path), line=ann.start_point.row + 1,
                    ))
                break  # Spring uses the first mapping annotation on a method.
    return endpoints


DETECTOR = RegisteredRouteDetector(name="spring", detect=detect_spring)
