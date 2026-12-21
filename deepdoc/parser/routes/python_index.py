"""Index Python imports and resolve shared module and constant references."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from .common import parse_string_arg


@dataclass
class PythonImportIndex:
    """Minimal Python import + constant index for Falcon, Django, and FastAPI."""

    imports: dict[str, str] = field(default_factory=dict)
    constants: dict[str, str] = field(default_factory=dict)
    import_symbols: dict[str, tuple[str, str]] = field(default_factory=dict)
    class_constants: dict[str, dict[str, str]] = field(default_factory=dict)
    object_classes: dict[str, str] = field(default_factory=dict)


_CONST_NAME_RE = re.compile(r"""^[A-Z][A-Z0-9_]*$""")


def _index_python_module(
    rel_path: str, content: str, known_files: set[str]
) -> PythonImportIndex:
    imports: dict[str, str] = {}
    constants: dict[str, str] = {}
    import_symbols: dict[str, tuple[str, str]] = {}
    class_constants: dict[str, dict[str, str]] = {}
    object_classes: dict[str, str] = {}

    try:
        module = ast.parse(content)
    except SyntaxError:
        return PythonImportIndex()

    for node in module.body:
        if isinstance(node, ast.Import):
            for alias_node in node.names:
                module_spec = alias_node.name
                alias = alias_node.asname or module_spec.split(".")[-1]
                resolved = _resolve_python_module_path(
                    rel_path, module_spec, known_files, imported_name=None
                )
                if resolved:
                    imports[alias] = resolved
                    symbol_key = alias_node.asname or module_spec
                    import_symbols[symbol_key] = (resolved, "")
                    if "." not in symbol_key:
                        import_symbols[alias] = (resolved, "")

        elif isinstance(node, ast.ImportFrom):
            module_spec = f"{'.' * node.level}{node.module or ''}"
            for alias_node in node.names:
                if alias_node.name == "*":
                    continue
                clean_name = alias_node.name
                alias = alias_node.asname or clean_name
                resolved = _resolve_python_module_path(
                    rel_path, module_spec, known_files, imported_name=clean_name
                )
                if resolved:
                    imports[alias] = resolved
                    import_symbols[alias] = (resolved, clean_name)

        elif isinstance(node, ast.Assign):
            if isinstance(node.value, ast.Constant) and isinstance(
                node.value.value, str
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name) and _CONST_NAME_RE.match(target.id):
                        constants[target.id] = node.value.value

            elif isinstance(node.value, ast.Call) and isinstance(
                node.value.func, ast.Name
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        object_classes[target.id] = node.value.func.id

        elif isinstance(node, ast.AnnAssign):
            if (
                isinstance(node.target, ast.Name)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
                and _CONST_NAME_RE.match(node.target.id)
            ):
                constants[node.target.id] = node.value.value

        elif isinstance(node, ast.ClassDef):
            attributes: dict[str, str] = {}

            for class_node in node.body:
                if isinstance(class_node, (ast.Assign, ast.AnnAssign)):
                    value = class_node.value
                    if not isinstance(value, ast.Constant) or not isinstance(
                        value.value, str
                    ):
                        continue

                    targets = (
                        class_node.targets
                        if isinstance(class_node, ast.Assign)
                        else [class_node.target]
                    )

                    for target in targets:
                        if isinstance(target, ast.Name):
                            attributes[target.id] = value.value

            if attributes:
                class_constants[node.name] = attributes

    return PythonImportIndex(
        imports=imports,
        constants=constants,
        import_symbols=import_symbols,
        class_constants=class_constants,
        object_classes=object_classes,
    )


def _build_python_index(file_contents: dict[str, str]) -> dict[str, PythonImportIndex]:
    known_files = set(file_contents)
    return {
        rel_path: _index_python_module(rel_path, content, known_files)
        for rel_path, content in file_contents.items()
        if Path(rel_path).suffix.lower() == ".py"
    }


def _resolve_python_module_path(
    current_file: str,
    module_spec: str,
    known_files: set[str],
    imported_name: str | None,
) -> str:
    current_dir = Path(current_file).parent
    if module_spec.startswith("."):
        parts = current_dir.parts
        relative = module_spec
        level = len(relative) - len(relative.lstrip("."))
        tail = relative[level:]
        base_parts = list(parts[: max(0, len(parts) - max(level - 1, 0))])
        if tail:
            base_parts.extend(part for part in tail.split(".") if part)
        module_parts = base_parts
    else:
        module_parts = [part for part in module_spec.split(".") if part]

    candidates: list[str] = []
    if module_parts:
        module_path = "/".join(module_parts)
        package_dir = Path(module_path)
        if imported_name:
            candidates.extend(
                [
                    f"{package_dir.as_posix()}/{imported_name}.py",
                    f"{package_dir.as_posix()}/{imported_name}/__init__.py",
                ]
            )
        candidates.extend([f"{module_path}.py", f"{module_path}/__init__.py"])
    elif imported_name:
        candidates.extend([f"{imported_name}.py", f"{imported_name}/__init__.py"])

    for candidate in candidates:
        if candidate in known_files:
            return candidate

    if module_spec.startswith("."):
        return ""
    # An absolute import is resolved against sys.path, which in a ``src/`` (or
    # ``backend/``, ``services/x/``) layout is a directory above the importing file,
    # not the repo root: ``from app.api import notes`` in ``src/app/main.py`` means
    # ``src/app/api/notes.py``. Try the file's own ancestors after the repo root, so
    # repo-root matches keep winning. Which ancestor is actually on sys.path is
    # unknown, so resolve only when exactly one ancestor yields a match: with both
    # ``src/api.py`` and ``src/app/api.py`` present, ``import api`` is ambiguous and
    # stays unresolved rather than guessed.
    matches: list[str] = []
    for root in (current_dir, *current_dir.parents):
        if not root.parts:
            continue  # the repo root was already tried above
        for candidate in candidates:
            prefixed = f"{root.as_posix()}/{candidate}"
            if prefixed in known_files:
                matches.append(prefixed)
                break  # candidates are ordered by preference within one root
    return matches[0] if len(matches) == 1 else ""


def _resolve_python_path_expr(
    expr: str, current_file: str, py_index: dict[str, PythonImportIndex]
) -> str:
    stripped = expr.strip()
    literal = parse_string_arg(stripped)
    if literal is not None:
        return literal

    parts = _split_python_concat(stripped)
    if not parts:
        return ""

    resolved: list[str] = []
    for part in parts:
        literal = parse_string_arg(part)
        if literal is not None:
            resolved.append(literal)
            continue

        const_value = _resolve_python_constant(part, current_file, py_index)
        if const_value is None:
            return ""
        resolved.append(const_value)
    return "".join(resolved)


def _split_python_concat(expr: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    quote = ""
    escape = False
    depth = 0

    for ch in expr:
        if quote:
            buf.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == quote:
                quote = ""
            continue

        if ch in {'"', "'"}:
            quote = ch
            buf.append(ch)
            continue
        if ch in "([{":
            depth += 1
            buf.append(ch)
            continue
        if ch in ")]}":
            depth = max(depth - 1, 0)
            buf.append(ch)
            continue
        if ch == "+" and depth == 0:
            part = "".join(buf).strip()
            if part:
                parts.append(part)
            buf = []
            continue
        buf.append(ch)

    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _resolve_python_constant(
    ref: str,
    current_file: str,
    py_index: dict[str, PythonImportIndex],
    stack: set[tuple[str, str]] | None = None,
) -> str | None:
    if stack is None:
        stack = set()

    stripped = ref.strip()
    if "." in stripped:
        alias, name = stripped.split(".", 1)
        alias_file = py_index.get(current_file, PythonImportIndex()).imports.get(alias)
        if not alias_file:
            return None
        return _resolve_python_constant(name, alias_file, py_index, stack)

    key = (current_file, stripped)
    if key in stack:
        return None
    stack.add(key)

    info = py_index.get(current_file, PythonImportIndex())
    if stripped in info.constants:
        return info.constants[stripped]

    imported_file = info.imports.get(stripped)
    if imported_file:
        imported_info = py_index.get(imported_file, PythonImportIndex())
        if stripped in imported_info.constants:
            return imported_info.constants[stripped]
    return None
