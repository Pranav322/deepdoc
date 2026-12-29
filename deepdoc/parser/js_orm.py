"""Import-backed model, schema, and query evidence for JS/TS."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from posixpath import normpath
import re

from . import js_ts_parser as js

_TS_EXTENSIONS = {".ts", ".tsx", ".mts", ".cts"}
_JS_SUFFIXES = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")
JS_ORM_EXTENSIONS = frozenset(_JS_SUFFIXES)
_EMITTED_TS_SUFFIXES = {
    ".js": (".ts", ".tsx"),
    ".jsx": (".tsx",),
    ".mjs": (".mts",),
    ".cjs": (".cts",),
}
_LOCAL_NAMESPACE = "<local namespace>"
_RELATIVE_SPEC = re.compile(r"""['"](\.\.?/[^'"\r\n]+)['"]""")
_CLIENT_ROLES = {
    "knex": {"default()", "knex()"},
    "sequelize": {"Sequelize()", "default()"},
}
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
    declaration: str = ""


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


def _model_fact(orm: str, name: str, node) -> JsOrmFact:
    parent = node.parent
    if parent is not None and parent.type == "variable_declarator":
        node = parent
        statement = parent.parent
        if (
            statement is not None
            and sum(
                child.type == "variable_declarator"
                for child in statement.named_children
            )
            == 1
        ):
            node = statement
    if node.parent is not None and node.parent.type == "export_statement":
        node = node.parent
    declaration = node.text[:2000].decode("utf-8", errors="ignore")
    return _fact(orm, "model", name, node, declaration=declaration)


def _mongoose_schema_argument(call: js.JsBoundCall, node) -> bool:
    if len(call.args) < 2 or call.args[1] == ("name", "undefined"):
        return False
    schema = js._unwrap_value(_arguments(node)[1])
    return schema is not None and schema.type not in {
        "string",
        "template_string",
        "null",
        "undefined",
        "number",
        "true",
        "false",
        "spread_element",
    }


def _resolve_local_module(path: Path, spec: str, known: set[str]) -> str:
    base = normpath((path.parent / spec).as_posix())
    emitted_suffix = Path(base).suffix
    if path.suffix.lower() in _TS_EXTENSIONS and emitted_suffix in _EMITTED_TS_SUFFIXES:
        stem = base[: -len(emitted_suffix)]
        for suffix in _EMITTED_TS_SUFFIXES[emitted_suffix]:
            candidate = f"{stem}{suffix}"
            if candidate in known:
                return candidate
    if base in known:
        return base
    candidates = [f"{base}{suffix}" for suffix in _JS_SUFFIXES]
    matches = [candidate for candidate in candidates if candidate in known]
    if not matches:
        matches = [
            f"{base}/index{suffix}"
            for suffix in _JS_SUFFIXES
            if f"{base}/index{suffix}" in known
        ]
    return matches[0] if len(matches) == 1 else ""


class _OrmBinder(js._Binder):
    def __init__(
        self,
        migration_file: bool,
        local_clients: dict[str, dict[str, js._ResolvedValue]] | None = None,
    ) -> None:
        super().__init__(_PACKAGES)
        self._migration_file = migration_file
        self._local_clients = local_clients or {}
        self._write_sites: dict[js._Declaration, list[int]] = {}
        self._binding = True
        self._deferred_mutations: dict[js._ResolvedValue, list[tuple[int, int]]] = {}

    def _tracks_mutation_at(self, node) -> bool:
        return not js._is_in_dynamic_scope(node)

    def _record_value_mutation(self, base, position: int) -> None:
        if base is None:
            return
        start, end = js._execution_scope(base)
        if (
            start <= position < end
            and not js._execution_scope_is_program(base)
            and not js._is_proven_top_level_execution(base)
        ):
            # A deferred write can invalidate later calls in its own scope.
            # The base binder separately applies proven invocation effects.
            value = self._resolve(base)
            if value is not None:
                self._deferred_mutations.setdefault(value, []).append((end, position))
            return
        super()._record_value_mutation(base, position)

    def _value_was_mutated(self, value: js._ResolvedValue, position: int) -> bool:
        return super()._value_was_mutated(value, position) or any(
            at <= position < end for end, at in self._deferred_mutations.get(value, ())
        )

    def _named_functions_by_scope(self, nodes):
        functions = super()._named_functions_by_scope(nodes)
        for function in nodes:
            declaration_node = function.parent
            if (
                function.type not in {"arrow_function", "function_expression"}
                or declaration_node is None
                or declaration_node.type != "variable_declarator"
                or declaration_node.child_by_field_name("value") != function
            ):
                continue
            statement = declaration_node.parent
            kind = (
                statement.child_by_field_name("kind") if statement is not None else None
            )
            name = declaration_node.child_by_field_name("name")
            if (
                kind is None
                or kind.type != "const"
                or name is None
                or name.type != "identifier"
            ):
                continue
            declaration = self._declaration_for(name)
            if declaration is not None:
                functions[js._execution_scope(function)] = declaration
        return functions

    def _includes_call(self, node) -> bool:
        return True

    def _prepare(self, root) -> None:
        super()._prepare(root)
        self._binding = False

    def _seed_binding(self, node) -> None:
        if node.type not in {
            "function_declaration",
            "function_expression",
            "arrow_function",
        }:
            return
        parameter = self._knex_migration_parameter(node)
        if parameter is not None:
            self._record_write(parameter, js._ResolvedValue("knex", "knex()"))
        elif self._is_sequelize_factory(node):
            self._record_write(
                _first_parameter(node), js._ResolvedValue("sequelize", "Sequelize()")
            )

    def _mark_cross_scope_write(self, name_node) -> None:
        super()._mark_cross_scope_write(name_node)
        declaration = self._declaration_for(name_node)
        if declaration is not None:
            self._write_sites.setdefault(declaration, []).append(name_node.start_byte)

    def _lookup_at(self, name_node, position: int):
        value = super()._lookup_at(name_node, position)
        declaration = self._declaration_for(name_node)
        if value is None or declaration is None:
            return value
        if declaration.execution_scope == js._execution_scope(name_node):
            return value
        if self._binding and any(
            at > position for at in self._write_sites.get(declaration, ())
        ):
            return None
        if any(
            write.at > position and write.value != value
            for write in self._writes.get(declaration, ())
        ) or self._value_mutation_positions.get(value):
            return None
        return value

    def _match(self, spec: str) -> str:
        return spec if spec in self._local_clients else super()._match(spec)

    def _as_local_client(self, value):
        if value is not None and value.module in self._local_clients:
            if value.member == _LOCAL_NAMESPACE:
                return value
            return self._local_clients[value.module].get(value.member)
        return value

    def _bind_namespace_import(self, name_node, module: str) -> None:
        if module in self._local_clients:
            self._record_write(
                name_node, js._ResolvedValue(module, _LOCAL_NAMESPACE), at=-1
            )
        else:
            super()._bind_namespace_import(name_node, module)

    def _record_write(self, name_node, value, *, at=None) -> None:
        super()._record_write(name_node, self._as_local_client(value), at=at)

    def _is_module_exports(self, target) -> bool:
        owner = _member_object(target)
        return (
            _property(target) == "exports"
            and owner is not None
            and owner.type == "identifier"
            and js._text(owner) == "module"
            and not self._is_locally_declared(owner)
        )

    def _is_sequelize_factory(self, node) -> bool:
        parent = node.parent
        if (
            parent is None
            or parent.type != "assignment_expression"
            or parent.child_by_field_name("right") != node
            or not self._is_module_exports(parent.child_by_field_name("left"))
            or not js._is_proven_top_level_execution(parent)
        ):
            return False
        owner = _member_object(parent.child_by_field_name("left"))
        args = node.child_by_field_name("parameters")
        parameter = _first_parameter(node)
        return (
            "module" not in self._nested_global_writes
            and all(
                at == owner.start_byte for at in self._global_writes.get("module", ())
            )
            and args is not None
            and len(args.named_children) >= 2
            and parameter is not None
            and js._text(parameter) == "sequelize"
            and js._text(args.named_children[1]) == "DataTypes"
        )

    def _export_definitions(self, root):
        definitions: dict[str, list[tuple[object, object, object]]] = {}
        for node in _walk_nodes(root):
            if node.type == "export_statement":
                if node.child_by_field_name("source") is not None:
                    continue
                if any(child.type == "type" for child in node.children):
                    continue
                if re.match(r"export\s+default\b", js._text(node)):
                    definitions.setdefault(js._MODULE_EXPORT, []).append(
                        (node, node.child_by_field_name("value"), None)
                    )
                    continue
                declaration = node.child_by_field_name("declaration")
                if declaration is not None and declaration.type in {
                    "lexical_declaration",
                    "variable_declaration",
                }:
                    for declarator in declaration.named_children:
                        if declarator.type != "variable_declarator":
                            continue
                        name_node = declarator.child_by_field_name("name")
                        if name_node is not None and name_node.type == "identifier":
                            definitions.setdefault(js._text(name_node), []).append(
                                (
                                    node,
                                    declarator.child_by_field_name("value"),
                                    name_node,
                                )
                            )
                    continue
                for child in node.named_children:
                    if child.type != "export_clause":
                        continue
                    for spec in child.named_children:
                        if spec.type != "export_specifier" or any(
                            token.type == "type" for token in spec.children
                        ):
                            continue
                        local = spec.child_by_field_name("name")
                        alias = spec.child_by_field_name("alias")
                        if local is not None and local.type == "identifier":
                            definitions.setdefault(js._text(alias or local), []).append(
                                (node, local, local)
                            )
            elif node.type == "assignment_expression" and self._is_module_exports(
                node.child_by_field_name("left")
            ):
                definitions.setdefault(js._MODULE_EXPORT, []).append(
                    (node, node.child_by_field_name("right"), None)
                )
        return definitions

    def _is_binding_reassigned(self, binding_node) -> bool:
        if binding_node is None:
            return False
        declaration = self._declaration_for(binding_node)
        if declaration is None:
            return False
        return (
            declaration in self._cross_scope_invalidations
            or any(
                at != declaration.start for at in self._write_sites.get(declaration, ())
            )
            or any(
                at != declaration.start
                for at in self._write_positions.get(declaration, ())
            )
            or len(self._writes.get(declaration, ())) > 1
        )

    def exported_clients(self, root) -> dict[str, js._ResolvedValue]:
        """Prove unconditional top-level default, CommonJS, and named client exports."""
        self._prepare(root)
        clients: dict[str, js._ResolvedValue] = {}
        for export_name, entries in self._export_definitions(root).items():
            if len(entries) != 1:
                continue
            statement, expression, binding_node = entries[0]
            if expression is None or not js._is_proven_top_level_execution(statement):
                continue
            if self._is_binding_reassigned(binding_node):
                continue
            if statement.type == "assignment_expression":
                owner = _member_object(statement.child_by_field_name("left"))
                if "module" in self._nested_global_writes or any(
                    at != owner.start_byte
                    for at in self._global_writes.get("module", ())
                ):
                    continue
            value = self._resolve(expression)
            if (
                value is not None
                and value.member in _CLIENT_ROLES.get(value.module, ())
                and not self._value_mutation_positions.get(value)
                and not self._deferred_mutations.get(value)
            ):
                clients[export_name] = value
        return clients

    def exported_client(self, root):
        """Prove a single unconditional default ESM or CommonJS client export."""
        return self.exported_clients(root).get(js._MODULE_EXPORT)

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
        node = js._unwrap_value(node)
        value = self._as_local_client(super()._resolve(node))
        if value is not None:
            return value
        prop = _property(node)
        if not prop:
            return None
        base = self._resolve(_member_object(node))
        if base is None:
            return None
        if base.member == _LOCAL_NAMESPACE:
            client = self._local_clients[base.module].get(prop)
            if client is None or self._value_was_mutated(client, node.start_byte):
                return None
            return client
        if prop == "schema" and base.module == "knex" and base.member in _KNEX_CLIENT:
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
            and js._execution_scope(owner) == declaration.execution_scope
            and declaration not in self._cross_scope_invalidations
            and not any(
                at <= owner.start_byte
                for at in self._write_positions.get(declaration, ())
            )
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
            return _model_fact("sequelize", js._text(name), node)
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
                    found.append(_model_fact("typeorm", js._text(owner_name), owner))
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
                        and _mongoose_schema_argument(call, node)
                    )
                    or (
                        call.module == "sequelize"
                        and call.symbol == "define"
                        and call.receiver in {"Sequelize()", "default()"}
                    )
                )
            ):
                orm = "drizzle" if call.module == "drizzle-orm" else call.module
                found.append(_model_fact(orm, name, node))
        for node in _walk_nodes(root):
            model = self._sequelize_class(node)
            if model is not None:
                found.append(model)
        return tuple(
            sorted(set(found), key=lambda f: (f.start_line, f.end_line, f.name))
        )


def _parse_orm_source(path: Path, source: str):
    if not js._TS_AVAILABLE or js.Parser is None:
        return None
    language = "typescript" if path.suffix.lower() in _TS_EXTENSIONS else "javascript"
    root = (
        js.Parser(js._grammar_for(path, language))
        .parse(source.encode("utf-8"))
        .root_node
    )
    return None if root.has_error else root


def js_orm_client_exports(
    files: dict[str, str],
) -> dict[str, dict[str, js._ResolvedValue]]:
    """Index directly exported clients once, with no cross-file AST retention."""
    clients = {}
    for file, source in files.items():
        path = Path(file)
        if (
            path.suffix.lower() not in JS_ORM_EXTENSIONS
            or "export" not in source
            or not any(orm in source for orm in _CLIENT_ROLES)
        ):
            continue
        try:
            root = _parse_orm_source(path, source)
            exported = (
                _OrmBinder(False).exported_clients(root) if root is not None else {}
            )
            if exported:
                clients[file] = {
                    name: value._replace(identity=f"{file}:{name}:{value.identity}")
                    for name, value in exported.items()
                }
        except (ValueError, UnicodeError, RecursionError):
            continue
    return clients


def js_orm_facts(
    path: Path,
    source: str,
    *,
    migration_file: bool = False,
    client_exports: dict[str, dict[str, js._ResolvedValue]] | None = None,
    known_files: set[str] | None = None,
) -> tuple[JsOrmFact, ...]:
    local_clients = {}
    if client_exports and known_files:
        for spec in set(_RELATIVE_SPEC.findall(source)):
            target = _resolve_local_module(path, spec, known_files)
            if target != path.as_posix() and target in client_exports:
                local_clients[spec] = client_exports[target]
    if (
        not migration_file
        and not local_clients
        and not any(package in source for package in _PACKAGES)
        and not all(
            token in source for token in ("module", "exports", "sequelize", "DataTypes")
        )
    ):
        return ()
    try:
        root = _parse_orm_source(path, source)
        if root is not None:
            return _OrmBinder(migration_file, local_clients).facts(root)
    except (ValueError, UnicodeError, RecursionError):
        pass
    return ()
