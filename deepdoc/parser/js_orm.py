"""Import-backed model, schema, and query evidence for JS/TS."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import js_ts_parser as js

JS_ORM_EXTENSIONS = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"})
_PACKAGES = frozenset({"drizzle-orm", "typeorm", "sequelize", "mongoose", "knex"})
_DRIZZLE_TABLES = {"pgTable", "mysqlTable", "sqliteTable", "singlestoreTable"}
_KNEX_CLIENT = {"default()", "knex()"}
_COLUMN_METHODS = {
    "string",
    "text",
    "integer",
    "bigInteger",
    "increments",
    "bigIncrements",
    "uuid",
    "boolean",
    "timestamp",
    "dateTime",
    "date",
    "json",
    "jsonb",
    "enu",
    "float",
    "decimal",
    "binary",
    "specificType",
}


@dataclass(frozen=True)
class JsOrmFact:
    orm: str
    kind: str
    name: str
    start_line: int
    end_line: int
    columns: tuple[str, ...] = ()
    foreign_keys: tuple[str, ...] = ()
    query: str = ""


def _literal(node) -> str:
    if node is None:
        return ""
    kind, value = js._arg_token(node)
    return value if kind == "str" else ""


def _arguments(node):
    args = node.child_by_field_name("arguments")
    return (
        [child for child in args.named_children if child.type != "comment"]
        if args
        else []
    )


def _first_parameter(node):
    single = node.child_by_field_name("parameter")
    parameters = node.child_by_field_name("parameters")
    if single is None and parameters and parameters.named_children:
        single = parameters.named_children[0]
    if single is not None and single.type in {
        "required_parameter",
        "optional_parameter",
    }:
        single = single.child_by_field_name("pattern")
    return single if single is not None and single.type == "identifier" else None


def _property(node) -> str:
    if node is None or node.type not in {"member_expression", "subscript_expression"}:
        return ""
    if node.type == "subscript_expression":
        return _literal(node.child_by_field_name("index"))
    prop = node.child_by_field_name("property")
    return js._text(prop) if prop is not None else ""


def _member_object(node):
    return node.child_by_field_name("object") if _property(node) else None


def _walk_nodes(root):
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(reversed(node.named_children))


def _class_for_decorator(call):
    decorator = call.parent
    if decorator is None or decorator.type != "decorator":
        return None
    owner = decorator.parent
    if owner is not None and owner.type == "export_statement":
        owner = owner.child_by_field_name("declaration")
    if owner is not None and owner.type in {"class_declaration", "class"}:
        return owner
    return None


def _fact(orm: str, kind: str, name: str, node, **details) -> JsOrmFact:
    return JsOrmFact(
        orm, kind, name, node.start_point.row + 1, node.end_point.row + 1, **details
    )


class _OrmBinder(js._Binder):
    def __init__(self, migration_file: bool) -> None:
        super().__init__(_PACKAGES)
        self._migration_file = migration_file

    def _includes_call(self, node) -> bool:
        return True

    def _prepare(self, root) -> None:
        super()._prepare(root)
        for node in _walk_nodes(root):
            parameter = self._knex_migration_parameter(node)
            if parameter is not None:
                self._record_write(parameter, js._ResolvedValue("knex", "knex()"))

    def _knex_migration_parameter(self, node):
        if node.type not in {
            "function_declaration",
            "function_expression",
            "arrow_function",
        }:
            return None
        parent = node.parent
        if parent is None:
            return None
        if parent.type == "export_statement" and self._migration_file:
            name = node.child_by_field_name("name")
            if name is None or js._text(name) not in {"up", "down"}:
                return None
        elif (
            parent.type == "assignment_expression"
            and parent.child_by_field_name("right") == node
        ):
            target = parent.child_by_field_name("left")
            if _property(target) not in {"up", "down"}:
                return None
            owner = _member_object(target)
            if _property(owner) == "exports":
                owner = _member_object(owner)
                expected = "module"
            else:
                expected = "exports"
            if (
                owner is None
                or js._text(owner) != expected
                or self._is_locally_declared(owner)
                or any(
                    at < owner.start_byte
                    for at in self._global_writes.get(expected, ())
                )
            ):
                return None
        else:
            return None
        parameter = _first_parameter(node)
        if parameter is not None and (
            self._migration_file or js._text(parameter) == "knex"
        ):
            return parameter
        return None

    def _resolve(self, node):
        value = super()._resolve(node)
        if value is not None or _property(node) != "schema":
            return value
        base = super()._resolve(_member_object(node))
        if base is not None and base.module == "knex" and base.member in _KNEX_CLIENT:
            return base._replace(member="schema")
        return None

    def _resolve_at_call(self, callee):
        node = js._unwrap_value(callee)
        return self._resolve(node) if node is not None else None

    def _column_chain(self, call, declaration) -> bool:
        callee = call.child_by_field_name("function")
        owner = _member_object(callee)
        while owner is not None and owner.type == "call_expression":
            owner = _member_object(owner.child_by_field_name("function"))
        return (
            owner is not None
            and owner.type == "identifier"
            and self._declaration_for(owner) == declaration
        )

    def _knex_columns(self, callback) -> tuple[tuple[str, ...], tuple[str, ...]]:
        if callback is None or callback.type not in {
            "arrow_function",
            "function_expression",
        }:
            return (), ()
        parameter = _first_parameter(callback)
        declaration = (
            self._declaration_for(parameter) if parameter is not None else None
        )
        body = callback.child_by_field_name("body")
        if declaration is None or body is None:
            return (), ()
        columns, keys = [], []
        for node in _walk_nodes(body):
            if node.type != "call_expression" or not self._column_chain(
                node, declaration
            ):
                continue
            method = _property(node.child_by_field_name("function"))
            args = _arguments(node)
            name = _literal(args[0]) if args else ""
            if name and method in _COLUMN_METHODS and name not in columns:
                columns.append(name)
            elif name and method == "references" and name not in keys:
                keys.append(name)
        return tuple(columns[:30]), tuple(keys[:20])

    def _knex_fact(self, node, call: js.JsBoundCall, name: str) -> JsOrmFact | None:
        if call.is_new or not name:
            return None
        if call.receiver == "schema" and call.symbol in {
            "createTable",
            "alterTable",
            "table",
            "createTableIfNotExists",
        }:
            args = _arguments(node)
            columns, keys = self._knex_columns(args[1] if len(args) > 1 else None)
            return _fact(
                "knex", "schema", name, node, columns=columns, foreign_keys=keys
            )
        if call.symbol in _KNEX_CLIENT and not call.receiver:
            chain = node
            while chain.parent is not None and _member_object(chain.parent) == chain:
                parent_call = chain.parent.parent
                if parent_call is None or parent_call.type != "call_expression":
                    break
                chain = parent_call
            return _fact("knex", "query", name, chain, query=js._text(chain)[:200])
        return None

    def _sequelize_class(self, node) -> JsOrmFact | None:
        if node.type != "class_declaration":
            return None
        heritage = next(
            (c for c in node.named_children if c.type == "class_heritage"), None
        )
        name = node.child_by_field_name("name")
        if heritage is None or name is None:
            return None
        value = next(
            (
                c.child_by_field_name("value")
                for c in heritage.named_children
                if c.type == "extends_clause"
            ),
            None,
        )
        if value is None and heritage.named_children:
            value = heritage.named_children[0]  # JavaScript grammar
        base = self._resolve_at_call(value)
        if base is not None and base.module == "sequelize" and base.member == "Model":
            return _fact("sequelize", "model", js._text(name), node)
        return None

    def facts(self, root) -> tuple[JsOrmFact, ...]:
        found: list[JsOrmFact] = []
        for node, call in self._iter_bound_calls(root):
            name = js._literal_arg(call.args, 0)
            if call.module == "knex":
                artifact = self._knex_fact(node, call, name)
                if artifact is not None:
                    found.append(artifact)
            elif (
                call.module == "typeorm"
                and call.symbol == "Entity"
                and not call.receiver
            ):
                owner = _class_for_decorator(node)
                owner_name = (
                    owner.child_by_field_name("name") if owner is not None else None
                )
                if owner_name is not None:
                    found.append(_fact("typeorm", "model", js._text(owner_name), owner))
            elif (
                name
                and not call.is_new
                and (
                    (
                        call.module == "drizzle-orm"
                        and call.symbol in _DRIZZLE_TABLES
                        and not call.receiver
                    )
                    or (
                        call.module == "mongoose"
                        and call.symbol == "model"
                        and call.receiver in {"", "createConnection()"}
                    )
                    or (
                        call.module == "sequelize"
                        and call.symbol == "define"
                        and call.receiver in {"Sequelize()", "default()"}
                    )
                )
            ):
                orm = "drizzle" if call.module == "drizzle-orm" else call.module
                found.append(_fact(orm, "model", name, node))
        for node in _walk_nodes(root):
            model = self._sequelize_class(node)
            if model is not None:
                found.append(model)
        return tuple(
            sorted(set(found), key=lambda f: (f.start_line, f.end_line, f.name))
        )


def js_orm_facts(
    path: Path, source: str, *, migration_file: bool = False
) -> tuple[JsOrmFact, ...]:
    if not js._TS_AVAILABLE or js.Parser is None:
        return ()
    if not migration_file and not any(package in source for package in _PACKAGES):
        return ()
    language = "typescript" if path.suffix.lower() in {".ts", ".tsx"} else "javascript"
    try:
        root = (
            js.Parser(js._grammar_for(path, language))
            .parse(source.encode("utf-8"))
            .root_node
        )
        if not root.has_error:
            return _OrmBinder(migration_file).facts(root)
    except (ValueError, UnicodeError, RecursionError):
        pass
    return ()
