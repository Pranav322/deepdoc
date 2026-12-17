"""Repository-local wildcard export evidence for Python scanners."""

from importlib.util import resolve_name

from ..parser.base import ParsedFile
from ..parser.python_facts import PythonFacts, extract_python_facts, python_module_name

_UNCERTAIN_EXPORTS = {"__all__", "__getattr__", "exec", "globals", "locals", "setattr"}


def absolute_import(path: str, name: str) -> str:
    if not name.startswith("."):
        return name
    module = python_module_name(path)
    package = module if path.endswith("/__init__.py") else module.rpartition(".")[0]
    if not package:
        return ""
    try:
        return resolve_name(name, package)
    except ImportError:
        return ""


class RepositoryWildcardExports:
    """Prove which names a repository-local wildcard might overwrite."""

    def __init__(self, parsed_files: dict[str, ParsedFile]) -> None:
        modules: dict[str, list[tuple[str, ParsedFile]]] = {}
        for path, parsed in parsed_files.items():
            module = python_module_name(path)
            if module:
                modules.setdefault(module, []).append((path, parsed))
        self.modules = {
            module: files[0] for module, files in modules.items() if len(files) == 1
        }
        self._cache: dict[str, frozenset[str] | None] = {}

    def _exports(self, module: str, visiting: frozenset[str]) -> frozenset[str] | None:
        if module in visiting or module not in self.modules:
            return None
        if module in self._cache:
            return self._cache[module]
        path, parsed = self.modules[module]
        facts = parsed.python_facts
        if facts is None or facts.module_writes & _UNCERTAIN_EXPORTS:
            self._cache[module] = None
            return None
        names = {name for name in facts.module_writes if not name.startswith("_")}
        names.discard("*")
        for wildcard in facts.module_wildcards:
            child = self._exports(absolute_import(path, wildcard), visiting | {module})
            if child is None:
                self._cache[module] = None
                return None
            names.update(child)
        self._cache[module] = frozenset(names)
        return self._cache[module]

    def facts_for(
        self, path: str, parsed: ParsedFile, source: str
    ) -> PythonFacts | None:
        facts = parsed.python_facts_for_source(source)
        if facts is None or not facts.module_wildcards:
            return facts
        known = {}
        for wildcard in facts.module_wildcards:
            exports = self._exports(absolute_import(path, wildcard), frozenset())
            if exports is not None:
                known[wildcard] = exports
        return extract_python_facts(source, wildcard_exports=known) if known else facts
