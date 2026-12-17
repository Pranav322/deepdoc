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


@dataclass(frozen=True)
class PythonFacts:
    """Facts for the full file identified by the owning ParsedFile."""

    imports: tuple[ImportFact, ...]
    bindings: tuple[BindingFact, ...]
    calls: tuple[CallFact, ...]
    classes: tuple[ClassFact, ...]


def _imports(node: ast.Import | ast.ImportFrom) -> dict[str, str]:
    if isinstance(node, ast.Import):
        return {
            item.asname or item.name.split(".")[0]: (
                item.name if item.asname else item.name.split(".")[0]
            )
            for item in node.names
        }
    return {
        item.asname or item.name: (
            f"{node.module}.{item.name}"
            if node.module and not node.level and item.name != "*"
            else ""
        )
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
    return None


class _Extractor:
    def __init__(self, module: ast.Module) -> None:
        self.imports: list[ImportFact] = []
        self.bindings: list[BindingFact] = []
        self.calls: list[CallFact] = []
        self.classes: list[ClassFact] = []
        writes = Counter(name for stmt in module.body for name in _written_names(stmt))
        global_writes = {
            name
            for node in ast.walk(module)
            if isinstance(node, ast.Global)
            for name in node.names
        }
        self.stable_globals = {
            name
            for name, count in writes.items()
            if count == 1 and name not in global_writes and "*" not in writes
        }

    def expression(self, node: ast.AST, bindings: dict[str, str]) -> None:
        # Comprehensions and lambdas have their own bindings.
        if isinstance(
            node,
            (
                ast.stmt,
                ast.Lambda,
                ast.ListComp,
                ast.SetComp,
                ast.DictComp,
                ast.GeneratorExp,
            ),
        ):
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

    def function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        bindings: dict[str, str],
        nested: bool,
    ) -> None:
        args = node.args
        parameters = {
            argument.arg
            for argument in (
                *args.posonlyargs,
                *args.args,
                *args.kwonlyargs,
                args.vararg,
                args.kwarg,
            )
            if argument is not None
        }
        shadowed = parameters | {
            name for stmt in node.body for name in _written_names(stmt)
        }
        inherited = {
            name: value
            for name, value in bindings.items()
            if name not in shadowed and not nested and name in self.stable_globals
        }
        self.block(node.body, inherited, nested=True)

    def block(
        self, body: list[ast.stmt], bindings: dict[str, str], *, nested: bool = False
    ) -> None:
        for node in body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                imported = [
                    ImportFact(name, target or None, SourceSpan.from_node(node))
                    for name, target in _imports(node).items()
                ]
                self.imports.extend(imported)
                if any(fact.local_name == "*" for fact in imported):
                    bindings.clear()
                else:
                    bindings.update(
                        (fact.local_name, fact.target or "") for fact in imported
                    )
                continue
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.bindings.append(BindingFact(node.name, SourceSpan.from_node(node)))
                bindings.pop(node.name, None)
                self.function(node, bindings, nested)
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
                    )
                )
                # Class locals do not form the lexical scope of their methods.
                for member in node.body:
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        self.function(member, bindings, nested)
                bindings[node.name] = identity
                continue

            names = set(_written_names(node))
            compound = any(
                isinstance(child, ast.stmt) for child in ast.iter_child_nodes(node)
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
                for child in ast.iter_child_nodes(node):
                    if isinstance(child, ast.stmt):
                        self.block([child], bindings.copy(), nested=nested)
                    else:
                        self.expression(child, bindings)
            for name in names:
                bindings.pop(name, None)


def extract_python_facts(source: str) -> PythonFacts | None:
    """Extract conservative facts without retaining the native AST."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return None
    extractor = _Extractor(tree)
    extractor.block(tree.body, {})
    return PythonFacts(
        tuple(extractor.imports),
        tuple(extractor.bindings),
        tuple(extractor.calls),
        tuple(extractor.classes),
    )


def local_python_import_roots(paths: dict[str, str]) -> set[str]:
    """Possible repository-local absolute import roots, including src layouts."""
    roots = set()
    for path in paths:
        parts = path.split("/")
        if not parts[-1].endswith(".py"):
            continue
        for part in parts:
            roots.add(part.removesuffix(".py"))
    return roots
