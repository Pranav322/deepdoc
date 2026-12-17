"""Resolve Django model bases within a scanned Python repository."""

from collections import defaultdict, deque

from .python_imports import absolute_import
from ..parser.base import ParsedFile
from ..parser.python_facts import (
    ClassFact,
    local_python_import_roots,
    python_module_name,
)

_DJANGO_BASES = frozenset(
    {
        "django.db.models.Model",
        "django.db.models.base.Model",
        "django.contrib.gis.db.models.Model",
        "django.contrib.auth.models.AbstractUser",
        "django.contrib.auth.models.AbstractBaseUser",
        "django.contrib.auth.models.PermissionsMixin",
        "django.contrib.auth.base_user.AbstractBaseUser",
    }
)

ClassKey = tuple[str, str]


def find_django_models(
    parsed_files: dict[str, ParsedFile], file_contents: dict[str, str]
) -> dict[str, list[str]]:
    """Follow proven model bases and unambiguous repository-local imports."""
    if "django" in local_python_import_roots(file_contents):
        return {}

    classes: dict[ClassKey, ClassFact] = {}
    local_modules = {python_module_name(path) for path in file_contents}
    exports: dict[str, list[ClassKey]] = defaultdict(list)
    for path, parsed in parsed_files.items():
        module = python_module_name(path)
        if not module:
            continue
        facts = parsed.python_facts_for_source(file_contents.get(path, ""))
        for cls in facts.classes if facts is not None else ():
            key = (path, cls.identity)
            classes[key] = cls
            if cls.module_level:
                exports[f"{module}.{cls.name}"].append(key)

    derived: dict[ClassKey, list[ClassKey]] = defaultdict(list)
    seeds: set[ClassKey] = set()
    for key, cls in classes.items():
        path, _ = key
        for base in cls.bases:
            if base.startswith("@"):
                derived[path, base].append(key)
                continue
            absolute = absolute_import(path, base)
            if absolute in _DJANGO_BASES:
                seeds.add(key)
            elif len(targets := exports.get(absolute, [])) == 1:
                derived[targets[0]].append(key)
            elif (
                absolute
                and not targets
                and not absolute.startswith("django.")
                and absolute.rpartition(".")[0] not in local_modules
                and cls.has_django_fields
            ):
                # Preserve legacy model evidence when an external base cannot be
                # inspected. An executable Django field corroborates the class.
                seeds.add(key)

    proven = set(seeds)
    pending = deque(seeds)
    while pending:
        for child in derived.get(pending.popleft(), ()):
            if child not in proven:
                proven.add(child)
                pending.append(child)

    by_path: dict[str, list[str]] = defaultdict(list)
    for key, cls in classes.items():
        if key in proven and cls.name not in by_path[key[0]]:
            by_path[key[0]].append(cls.name)
    return dict(by_path)
