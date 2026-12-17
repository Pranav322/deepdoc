"""File-local Python facts for evidence-based scanners."""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass


@dataclass(frozen=True)
class SourceSpan:
    """One-based lines and zero-based UTF-8 byte columns."""

    start_line: int
    start_column: int
    end_line: int
    end_column: int

    @classmethod
    def from_node(cls, node: ast.expr | ast.stmt) -> SourceSpan:
        return cls(
            node.lineno,
            node.col_offset,
            node.end_lineno or node.lineno,
            node.end_col_offset if node.end_col_offset is not None else node.col_offset,
        )


@dataclass(frozen=True)
class ImportFact:
    local_name: str
    target: str | None
    span: SourceSpan


@dataclass(frozen=True)
class BindingFact:
    name: str
    span: SourceSpan


@dataclass(frozen=True)
class CallFact:
    target: str
    span: SourceSpan
    first_argument: str | None
    keyword_url: str | None


@dataclass(frozen=True)
class ClassFact:
    name: str
    span: SourceSpan
    identity: str
    bases: tuple[str, ...]
    module_level: bool = False
    has_django_fields: bool = False


@dataclass(frozen=True)
class PythonFacts:
    """Facts for the full file identified by the owning ParsedFile."""

    imports: tuple[ImportFact, ...]
    bindings: tuple[BindingFact, ...]
    calls: tuple[CallFact, ...]
    classes: tuple[ClassFact, ...]
    module_writes: frozenset[str]
    module_wildcards: tuple[str, ...]


def _imports(node: ast.Import | ast.ImportFrom) -> dict[str, str]:
    if isinstance(node, ast.Import):
        return {
            item.asname or item.name.split(".")[0]: (
                item.name if item.asname else item.name.split(".")[0]
            )
            for item in node.names
        }
    prefix = "." * node.level + (f"{node.module}." if node.module else "")
    return {
        item.asname or item.name: prefix + item.name
        if item.name != "*"
        else prefix.removesuffix(".")
        if node.module
        else prefix
        for item in node.names
    }


def _written_names(node: ast.AST) -> Iterator[str]:
    """Find names a statement may bind in its scope."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        yield node.name
        return
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        yield from _imports(node)
        return
    if isinstance(
        node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Lambda)
    ):
        for child in ast.walk(node):
            if isinstance(child, ast.NamedExpr):
                yield from _written_names(child.target)
        return
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        yield from node.names
    if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
        yield node.id
    if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(
        node.ctx, (ast.Store, ast.Del)
    ):
        root = node.value
        while isinstance(root, (ast.Attribute, ast.Subscript)):
            root = root.value
        if isinstance(root, ast.Name):
            yield root.id
    if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
        yield node.name
    if isinstance(node, ast.MatchMapping) and node.rest:
        yield node.rest
    for child in ast.iter_child_nodes(node):
        yield from _written_names(child)


def _resolve(node: ast.expr, bindings: dict[str, str]) -> str:
    if isinstance(node, ast.Name):
        return bindings.get(node.id, "")
    if isinstance(node, ast.Attribute):
        parent = _resolve(node.value, bindings)
        if parent and not parent.startswith("@"):
            return f"{parent}.{node.attr}"
    return ""


def _string(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr) and node.values:
        prefix = node.values[0]
        if isinstance(prefix, ast.Constant) and isinstance(prefix.value, str):
            # A dynamic path still identifies the host if the authority is literal.
            scheme, _, remainder = prefix.value.partition("://")
            if scheme in {"http", "https"} and "/" in remainder:
                return prefix.value
    return None


def _has_django_fields(node: ast.ClassDef, bindings: dict[str, str]) -> bool:
    """Use executable class assignments as corroboration for an unresolved base."""
    local = bindings.copy()
    for statement in node.body:
        if isinstance(statement, (ast.Assign, ast.AnnAssign)) and isinstance(
            statement.value, ast.Call
        ):
            target = _resolve(statement.value.func, local)
            if target.startswith(
                ("django.db.models.", "django.contrib.gis.db.models.")
            ):
                name = target.rsplit(".", 1)[-1]
                if name.endswith("Field") or name in {
                    "ForeignKey",
                    "OneToOneField",
                    "ManyToManyField",
                }:
                    return True
        for name in _written_names(statement):
            local.pop(name, None)
    return False


def _parameters(args: ast.arguments) -> set[str]:
    return {
        arg.arg
        for arg in (
            *args.posonlyargs,
            *args.args,
            *args.kwonlyargs,
            args.vararg,
            args.kwarg,
        )
        if arg is not None
    }


class _Extractor:
    def __init__(
        self, module: ast.Module, wildcard_exports: dict[str, frozenset[str]]
    ) -> None:
        self.imports: list[ImportFact] = []
        self.bindings: list[BindingFact] = []
        self.calls: list[CallFact] = []
        self.classes: list[ClassFact] = []
        self.wildcard_exports = wildcard_exports
        self.module_wildcards = tuple(
            _imports(node)["*"]
            for node in ast.walk(module)
            if isinstance(node, ast.ImportFrom)
            and any(item.name == "*" for item in node.names)
        )
        writes = Counter(name for stmt in module.body for name in _written_names(stmt))
        self.module_writes = frozenset(writes) | {
            node.func.id
            for node in ast.walk(module)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"exec", "globals", "locals", "setattr"}
        }
        if "*" in writes and all(
            name in wildcard_exports for name in self.module_wildcards
        ):
            del writes["*"]
            for name in self.module_wildcards:
                writes.update(wildcard_exports[name])
        global_writes = {
            name
            for node in ast.walk(module)
            if isinstance(node, (ast.Global, ast.Nonlocal))
            for name in node.names
        }
        self.stable_globals = {
            name
            for name, count in writes.items()
            if count == 1 and name not in global_writes and "*" not in writes
        }

    def expression(self, node: ast.AST, bindings: dict[str, str]) -> None:
        if isinstance(node, ast.stmt):
            return
        if isinstance(
            node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
        ):
            self.comprehension(node, bindings)
            return
        if isinstance(node, ast.Lambda):
            for default in (*node.args.defaults, *node.args.kw_defaults):
                if default is not None:
                    self.expression(default, bindings)
            local = bindings.copy()
            for name in _parameters(node.args):
                local.pop(name, None)
            self.expression(node.body, local)
            return
        if isinstance(node, ast.Call):
            target = _resolve(node.func, bindings)
            if target:
                self.calls.append(
                    CallFact(
                        target=target,
                        span=SourceSpan.from_node(node),
                        first_argument=_string(node.args[0]) if node.args else None,
                        keyword_url=next(
                            (
                                _string(kw.value)
                                for kw in node.keywords
                                if kw.arg == "url"
                            ),
                            None,
                        ),
                    )
                )
        for child in ast.iter_child_nodes(node):
            self.expression(child, bindings)

    def comprehension(
        self,
        node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp,
        bindings: dict[str, str],
    ) -> None:
        local = bindings.copy()
        for generator in node.generators:
            self.expression(generator.iter, local)
            for name in _written_names(generator.target):
                local.pop(name, None)
            for condition in generator.ifs:
                self.expression(condition, local)
        elements = (
            (node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,)
        )
        for element in elements:
            self.expression(element, local)

    def function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        bindings: dict[str, str],
        stable: set[str],
    ) -> None:
        writes = Counter(name for stmt in node.body for name in _written_names(stmt))
        shadowed = _parameters(node.args) | writes.keys()
        inherited = {
            name: value
            for name, value in bindings.items()
            if name not in shadowed and name in stable and "*" not in writes
        }
        stable_locals = {
            name
            for name, count in writes.items()
            if count == 1 and name not in _parameters(node.args) and "*" not in writes
        }
        self.block(node.body, inherited, set(inherited) | stable_locals)

    def branch(self, node: ast.AST, bindings: dict[str, str], stable: set[str]) -> None:
        for _, value in ast.iter_fields(node):
            if (
                isinstance(value, list)
                and value
                and all(isinstance(item, ast.stmt) for item in value)
            ):
                # Statements within one branch share bindings in source order.
                self.block(value, bindings.copy(), stable)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, (ast.ExceptHandler, ast.match_case)):
                        self.branch(item, bindings.copy(), stable)
                    elif isinstance(item, ast.AST):
                        self.expression(item, bindings)
            elif isinstance(value, ast.AST):
                self.expression(value, bindings)

    def block(
        self,
        body: list[ast.stmt],
        bindings: dict[str, str],
        stable: set[str],
        *,
        module_level: bool = False,
    ) -> None:
        for node in body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                imported = [
                    ImportFact(name, target or None, SourceSpan.from_node(node))
                    for name, target in _imports(node).items()
                ]
                self.imports.extend(imported)
                if imported[0].local_name == "*":
                    exported = self.wildcard_exports.get(imported[0].target or "")
                    if exported is None:
                        bindings.clear()
                    else:
                        for name in exported:
                            bindings.pop(name, None)
                else:
                    bindings.update(
                        (fact.local_name, fact.target or "") for fact in imported
                    )
                continue
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.bindings.append(BindingFact(node.name, SourceSpan.from_node(node)))
                bindings.pop(node.name, None)
                self.function(node, bindings, stable)
                continue
            if isinstance(node, ast.ClassDef):
                self.bindings.append(BindingFact(node.name, SourceSpan.from_node(node)))
                identity = f"@{node.lineno}:{node.name}"
                self.classes.append(
                    ClassFact(
                        node.name,
                        SourceSpan.from_node(node),
                        identity,
                        tuple(_resolve(base, bindings) for base in node.bases),
                        module_level,
                        _has_django_fields(node, bindings),
                    )
                )
                # Class locals do not form the lexical scope of their methods.
                for member in node.body:
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        self.function(member, bindings, stable)
                bindings[node.name] = identity
                continue

            names = set(_written_names(node))
            compound = any(
                isinstance(child, (ast.stmt, ast.match_case))
                for child in ast.iter_child_nodes(node)
            )
            if "*" in names:
                bindings.clear()
            if compound or any(
                isinstance(child, ast.NamedExpr) for child in ast.walk(node)
            ):
                for name in names:
                    bindings.pop(name, None)
            if not compound:
                self.bindings.extend(
                    BindingFact(name, SourceSpan.from_node(node))
                    for name in sorted(names)
                )
                for child in ast.iter_child_nodes(node):
                    self.expression(child, bindings)
            else:
                # Conditional writes cannot establish a binding beyond the branch.
                self.branch(node, bindings, stable)
            for name in names:
                bindings.pop(name, None)


def extract_python_facts(
    source: str, *, wildcard_exports: dict[str, frozenset[str]] | None = None
) -> PythonFacts | None:
    """Extract conservative facts without retaining the native AST."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return None
    try:
        extractor = _Extractor(tree, wildcard_exports or {})
        extractor.block(tree.body, {}, extractor.stable_globals, module_level=True)
    except RecursionError:
        return None
    return PythonFacts(
        tuple(extractor.imports),
        tuple(extractor.bindings),
        tuple(extractor.calls),
        tuple(extractor.classes),
        extractor.module_writes,
        extractor.module_wildcards,
    )


def python_module_name(path: str) -> str:
    """An absolute module name for the repository root or a src layout."""
    parts = path.split("/")
    if len(parts) > 1 and parts[0] == "src":
        parts = parts[1:]
    if not parts[-1].endswith(".py"):
        return ""
    parts[-1] = parts[-1].removesuffix(".py")
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def local_python_import_roots(paths: dict[str, str]) -> set[str]:
    """Top-level importable modules and regular packages."""
    roots = set()
    for path in paths:
        parts = path.split("/")
        if len(parts) > 1 and parts[0] == "src":
            parts = parts[1:]
        if len(parts) == 1 or (len(parts) == 2 and parts[-1] == "__init__.py"):
            module = python_module_name(path)
            if module:
                roots.add(module)
    return roots
