"""Syntax-backed HTTP calls in JavaScript and TypeScript source."""

from bisect import bisect_right
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

from . import js_ts_parser as js

JS_HTTP_EXTENSIONS = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"})
_MODULES = frozenset({"axios", "undici", "cross-fetch", "node-fetch"})
_HOST = "<js-host>"
_HOST_NAMES = frozenset({"globalThis", "window", "self"})
_HOST_OBJECT = js._ResolvedValue(_HOST, js._MODULE_EXPORT)
_FETCH = js._ResolvedValue(_HOST, "fetch")
_AXIOS_METHODS = frozenset(
    {"default", "request", "get", "post", "put", "patch", "delete", "head", "options"}
)


class JsHttpCall(NamedTuple):
    url: str | None
    evidence: str
    confidence: float


def _member(node) -> str:
    if node.type == "member_expression":
        property_node = node.child_by_field_name("property")
        return js._text(property_node) if property_node is not None else ""
    if node.type == "subscript_expression":
        index = node.child_by_field_name("index")
        return (
            js._unquote(index) if index is not None and index.type == "string" else ""
        )
    return ""


class _HttpBinder(js._Binder):
    """Prove HTTP bindings in module code and deferred application functions."""

    def __init__(self, modules: frozenset[str]) -> None:
        super().__init__(modules)
        self._deferred_mutations: dict[
            js._ResolvedValue, list[tuple[int, int, int]]
        ] = {}

    def _tracks_mutation_at(self, node) -> bool:
        return not js._is_in_dynamic_scope(node)

    def _value_was_mutated(self, value: js._ResolvedValue, position: int) -> bool:
        return super()._value_was_mutated(value, position) or any(
            start <= at <= position < end
            for start, end, at in self._deferred_mutations.get(value, ())
        )

    def _includes_call(self, node) -> bool:
        return node.type == "call_expression"

    def _match(self, spec: str) -> str:
        return spec if spec in self._modules else ""

    def _unshadowed_host(self, node, name: str) -> bool:
        if not self._is_unshadowed_global_name(node, name):
            return False
        return js._execution_scope_is_program(node) or not self._global_writes.get(name)

    def _lookup_at(self, name_node, position: int):
        value = super()._lookup_at(name_node, position)
        declaration = self._declaration_for(name_node)
        if (
            value is None
            or declaration is None
            or declaration.execution_scope == js._execution_scope(name_node)
        ):
            return value
        # A closure can run after source-order writes that follow its definition.
        if any(
            write.at > position and write.value != value
            for write in self._writes.get(declaration, ())
        ) or self._value_mutation_positions.get(value):
            return None
        return value

    def _resolve(self, node):
        resolved = super()._resolve(node)
        node = js._unwrap_value(node)
        if resolved is not None:
            if resolved == _FETCH and _member(node) and self._host_fetch_replaced(node):
                return None
            return resolved
        if (
            node is None
            or node.type != "identifier"
            or js._is_in_dynamic_scope(node)
            or self._scope_has_direct_eval(node)
        ):
            return None
        name = js._text(node)
        if name not in _HOST_NAMES and name != "fetch":
            return None
        if not self._unshadowed_host(node, name):
            return None
        if name == "fetch" and not self._host_fetch_replaced(node):
            return _FETCH
        if name in _HOST_NAMES:
            return _HOST_OBJECT
        return None

    def _host_fetch_replaced(self, node) -> bool:
        fetch_writes = self._global_writes.get("fetch", ())
        deferred = not js._execution_scope_is_program(node)
        return (
            self._value_was_mutated(_HOST_OBJECT, node.start_byte)
            or (deferred and bool(self._value_mutation_positions.get(_HOST_OBJECT)))
            or bool((_HOST_NAMES | {"fetch"}) & self._nested_global_writes)
            or (deferred and bool(fetch_writes))
            or bisect_right(fetch_writes, node.start_byte) > 0
        )

    def _record_value_mutation(self, base, position: int) -> None:
        if base is None:
            return
        is_host = (
            base.type == "identifier"
            and js._text(base) in _HOST_NAMES
            and self._is_unshadowed_global_name(base, js._text(base))
        )
        start, end = js._execution_scope(base)
        if (
            start <= position < end
            and not js._execution_scope_is_program(base)
            and not js._is_proven_top_level_execution(base)
        ):
            value = _HOST_OBJECT if is_host else self._resolve(base)
            if value is not None:
                self._deferred_mutations.setdefault(value, []).append(
                    (start, end, position)
                )
            return
        if is_host:
            positions = self._value_mutation_positions.setdefault(_HOST_OBJECT, [])
            positions.append(position)
            positions.sort()
            return
        super()._record_value_mutation(base, position)

    def http_calls(self, root, *, partial: bool) -> tuple[JsHttpCall, ...]:
        found = []
        for node, call in self._iter_bound_calls(root):
            if not _is_http_api(call) or (partial and not _is_clean_call(node)):
                continue
            callee = js._unwrap_value(node.child_by_field_name("function"))
            if (
                call.module == _HOST
                and _member(callee)
                and self._host_fetch_replaced(callee)
            ):
                continue
            arguments = node.child_by_field_name("arguments")
            args = (
                [arg for arg in arguments.named_children if arg.type != "comment"]
                if arguments is not None
                else []
            )
            url_node = js._unwrap_value(args[0]) if args else None
            if (
                call.module == "axios"
                and call.symbol in {"default", "request", "create()"}
                and url_node is not None
                and url_node.type == "object"
            ):
                url_node = _config_url(url_node)
            evidence = " ".join(js._text(node).strip().splitlines())[:200]
            url = _static_url(url_node)
            if url is not None:
                url = _external_url(url)
                if url is None:
                    continue
            found.append(JsHttpCall(url, evidence, 0.4 if partial else 0.6))
        return tuple(found)


def _is_http_api(call: js.JsBoundCall) -> bool:
    if call.module == "axios":
        # An Axios instance has the same request methods as the module export.
        if call.symbol == "create()":
            return not call.receiver
        return call.symbol in _AXIOS_METHODS and call.receiver in {"", "create()"}
    if call.receiver:
        return False
    if call.module in {"node-fetch", "cross-fetch"}:
        return call.symbol in {"default", "fetch"}
    return call.module in {_HOST, "undici"} and call.symbol == "fetch"


def _config_url(node):
    url = None
    for prop in node.named_children:
        if prop.type == "comment":
            continue
        if prop.type == "shorthand_property_identifier":
            if js._text(prop) == "url":
                url = None
            continue
        if prop.type != "pair":
            url = None
            continue
        key = prop.child_by_field_name("key")
        if key is None or key.type == "computed_property_name":
            url = None
        elif js._unquote(key) == "url":
            url = prop.child_by_field_name("value")
    return url


def _static_url(node) -> str | None:
    node = js._unwrap_value(node)
    if node is None:
        return None
    if node.type == "string":
        return js._unquote(node)
    if node.type == "template_string":
        literal = js._text(node)[1:-1]
        first_substitution = next(
            (
                child
                for child in node.named_children
                if child.type == "template_substitution"
            ),
            None,
        )
        if first_substitution is None:
            return literal
        prefix = node.text[1 : first_substitution.start_byte - node.start_byte].decode(
            "utf-8", "replace"
        )
        return _known_url_prefix(prefix)
    if node.type == "binary_expression":
        operator = node.child_by_field_name("operator")
        if operator is not None and js._text(operator) == "+":
            left_node = node.child_by_field_name("left")
            right_node = node.child_by_field_name("right")
            if left_node is not None and left_node.type == "string":
                prefix = js._unquote(left_node)
                if right_node is not None and right_node.type == "string":
                    return prefix + js._unquote(right_node)
                return _known_url_prefix(prefix)
    return None


def _known_url_prefix(prefix: str) -> str | None:
    if prefix.startswith(("./", "../", "?", "#")) or (
        prefix.startswith("/") and len(prefix) > 1 and not prefix.startswith("//")
    ):
        return prefix
    scheme, _, suffix = prefix.partition("://")
    if scheme in {"http", "https"} and any(char in suffix for char in "/?#"):
        return prefix
    if prefix.startswith("//") and any(char in prefix[2:] for char in "/?#"):
        return prefix
    first_segment, slash, _ = prefix.partition("/")
    if first_segment and slash and ":" not in first_segment:
        return prefix
    return None


def _external_url(url: str) -> str | None:
    """Filter known same-origin paths and keep protocol-relative external URLs."""
    url = url.strip()
    if url.startswith("//"):
        url = "https:" + url
    try:
        parts = urlsplit(url)
        if parts.scheme in {"https", "http"} and parts.hostname:
            return url
    except ValueError:
        pass
    return None


def _can_recover_jsx(root) -> bool:
    """Only recover when parser errors are confined to JSX children."""
    pending = [root]
    while pending:
        node = pending.pop()
        if node.is_error or node.is_missing:
            if node.parent is None or node.parent.type not in {
                "jsx_element",
                "jsx_fragment",
            }:
                return False
        elif node.has_error:
            pending.extend(node.children)
    return True


def _is_clean_call(node) -> bool:
    if node.has_error:
        return False
    parent = node.parent
    while parent is not None:
        if parent.is_error:
            return False
        parent = parent.parent
    return True


def js_http_calls(path: Path, content: str, language: str) -> tuple[JsHttpCall, ...]:
    if not js._TS_AVAILABLE or js.Parser is None:
        return ()
    if not any(name in content for name in _MODULES | {"fetch"}):
        return ()
    try:
        root = (
            js.Parser(js._grammar_for(path, language))
            .parse(content.encode("utf-8"))
            .root_node
        )
        if not root.has_error or _can_recover_jsx(root):
            return _HttpBinder(_MODULES).http_calls(root, partial=root.has_error)
    except (ValueError, UnicodeError, RecursionError):
        pass
    return ()
