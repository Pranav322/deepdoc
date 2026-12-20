"""Resolve FastAPI mount graphs, router prefixes and handler ownership."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path

from .base import APIEndpoint
from .common import join_route_path, parse_string_arg
from .fastapi import compose_fastapi_path, extract_fastapi_file_facts
from .python_index import PythonImportIndex
from .resolver_paths import _normalize_endpoint


@dataclass(frozen=True)
class _FastAPISite:
    file: str
    region: str
    position: tuple[int, int]
    branches: tuple[str, ...] = ()


@dataclass(frozen=True)
class _FastAPIMount:
    parent: tuple[str, str]
    prefix: str
    site: _FastAPISite


@dataclass
class FastAPIMountIndex:
    """AST-derived FastAPI router mount graph and per-router prefixes."""

    incoming_edges: dict[tuple[str, str], list[_FastAPIMount]] = field(
        default_factory=dict
    )
    router_prefixes: dict[tuple[str, str], str] = field(default_factory=dict)
    router_aliases: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)
    known_routers: set[tuple[str, str]] = field(default_factory=set)


def _follow_python_symbol_reexport(
    file_path: str,
    symbol_name: str,
    py_index: dict[str, PythonImportIndex],
    known_routers: set[tuple[str, str]],
) -> tuple[str, str]:
    current = (file_path, symbol_name)
    visited: set[tuple[str, str]] = set()
    while current not in visited:
        visited.add(current)
        cur_file, cur_sym = current
        if (cur_file, cur_sym) in known_routers:
            return current
        file_idx = py_index.get(cur_file)
        if not file_idx or cur_sym not in file_idx.import_symbols:
            return current
        next_file, next_sym = file_idx.import_symbols[cur_sym]
        current = (next_file, next_sym or cur_sym)
    return current


def _resolve_fastapi_mount_target(
    rel_path: str,
    target_expr: str,
    py_index: dict[str, PythonImportIndex],
    known_routers: set[tuple[str, str]],
) -> tuple[str, str]:
    file_idx = py_index.get(rel_path)
    if file_idx:
        if target_expr in file_idx.import_symbols:
            target_file, orig_sym = file_idx.import_symbols[target_expr]
            return _follow_python_symbol_reexport(
                target_file, orig_sym or target_expr, py_index, known_routers
            )
        if "." in target_expr:
            head, _, tail = target_expr.rpartition(".")
            if head in file_idx.import_symbols:
                target_file, _ = file_idx.import_symbols[head]
                return _follow_python_symbol_reexport(
                    target_file, tail, py_index, known_routers
                )
            top = target_expr.split(".", 1)[0]
            if top in file_idx.import_symbols:
                target_file, _ = file_idx.import_symbols[top]
                return _follow_python_symbol_reexport(
                    target_file, target_expr.rsplit(".", 1)[-1], py_index, known_routers
                )
    return rel_path, target_expr


def _resolve_fastapi_constant(
    expr: str, file: str, py_index: dict[str, PythonImportIndex]
) -> str | None:
    """Resolve module constants and attributes on statically known objects."""
    name = expr
    visited: set[tuple[str, str]] = set()

    while (file, name) not in visited:
        visited.add((file, name))
        index = py_index.get(file)

        if index is None:
            break

        if name in index.constants:
            return index.constants[name]

        if "." in name:
            qualifier, _, member = name.rpartition(".")

            # Resolve attributes on known settings objects.
            class_name = index.object_classes.get(qualifier)
            if class_name:
                attributes = index.class_constants.get(class_name, {})
                if member in attributes:
                    return attributes[member]

            # Resolve imported objects and their attributes.
            origin = index.import_symbols.get(qualifier)
            if origin and member:
                file, name = (
                    origin[0],
                    (f"{origin[1]}.{member}" if origin[1] else member),
                )
                continue

        origin = index.import_symbols.get(name)
        if origin and origin[1]:
            file, name = origin
            continue

        break

    return None


def _router_alternatives(identity: str, alternatives: dict[str, tuple[str, str]]):
    pending = [identity]
    visited: set[str] = set()
    while pending:
        candidate = pending.pop()
        if candidate in visited:
            continue
        visited.add(candidate)
        yield candidate
        pending.extend(reversed(alternatives.get(candidate, ())))


def _extract_fastapi_routers(
    file_contents: dict[str, str], py_index: dict[str, PythonImportIndex]
) -> FastAPIMountIndex:
    mount_index = FastAPIMountIndex()
    per_file_facts = {}
    known_routers = mount_index.known_routers

    for rel_path, content in file_contents.items():
        if Path(rel_path).suffix.lower() != ".py":
            continue
        facts = extract_fastapi_file_facts(content, path=rel_path)
        if not (
            facts.router_prefixes
            or facts.router_prefix_exprs
            or facts.includes
            or facts.router_aliases
            or facts.endpoints
        ):
            continue
        per_file_facts[rel_path] = facts
        for alias, router in facts.router_aliases.items():
            mount_index.router_aliases[(rel_path, alias)] = (rel_path, router)
            known_routers.add((rel_path, alias))
        for router_var, prefix in facts.router_prefixes.items():
            mount_index.router_prefixes[(rel_path, router_var)] = prefix
            known_routers.add((rel_path, router_var))
        for router_var, expr in facts.router_prefix_exprs.items():
            resolved_prefix = _resolve_fastapi_constant(expr, rel_path, py_index) or ""
            mount_index.router_prefixes[(rel_path, router_var)] = resolved_prefix
            known_routers.add((rel_path, router_var))

    for rel_path, facts in per_file_facts.items():
        for inc in facts.includes:
            prefix = inc.prefix
            if not prefix and inc.prefix_expr:
                prefix = (
                    _resolve_fastapi_constant(inc.prefix_expr, rel_path, py_index) or ""
                )
            target = _resolve_fastapi_mount_target(
                rel_path, inc.target_expr, py_index, known_routers
            )
            target = mount_index.router_aliases.get(target, target)
            owner, identity = target
            owner_facts = per_file_facts.get(owner)
            alternatives = owner_facts.router_alternatives if owner_facts else {}
            edge = _FastAPIMount(
                (rel_path, inc.receiver_var),
                prefix,
                _FastAPISite(
                    rel_path, inc.region, (inc.line, inc.column), inc.branches
                ),
            )
            for candidate in _router_alternatives(identity, alternatives):
                mount_index.incoming_edges.setdefault((owner, candidate), []).append(
                    edge
                )

    return mount_index


def _extend_fastapi_branches(
    selected: dict[tuple[str, str], str], site: _FastAPISite
) -> dict[tuple[str, str], str] | None:
    result = selected.copy()
    for branch in site.branches:
        condition, _, arm = branch.rpartition(":")
        key = (site.file, condition)
        if key in result and result[key] != arm:
            return None
        result[key] = arm
    return result


def _resolve_fastapi_router_prefixes(
    target: tuple[str, str],
    fastapi_mounts: FastAPIMountIndex,
    py_index: dict[str, PythonImportIndex],
    *,
    origin: _FastAPISite,
    selected: dict[tuple[str, str], str],
    fallback_router_prefix: str = "",
    stack: frozenset[tuple[str, str]] = frozenset(),
) -> list[str]:

    route_file, router_var = target
    if target not in fastapi_mounts.router_prefixes:
        target = _resolve_fastapi_mount_target(
            route_file, router_var, py_index, fastapi_mounts.known_routers
        )
    target = fastapi_mounts.router_aliases.get(target, target)
    if target in stack:
        return []

    local_prefix = fastapi_mounts.router_prefixes.get(target, fallback_router_prefix)
    composed = []
    for mount in fastapi_mounts.incoming_edges.get(target, ()):
        site = mount.site
        if (
            site.file == origin.file
            and site.region == origin.region
            and site.position < origin.position
        ):
            continue
        choices = _extend_fastapi_branches(selected, site)
        if choices is None:
            continue
        for parent_prefix in _resolve_fastapi_router_prefixes(
            mount.parent,
            fastapi_mounts,
            py_index,
            origin=site,
            selected=choices,
            stack=stack | {target},
        ):
            parts = (parent_prefix, mount.prefix, local_prefix)
            composed.append(join_route_path(*parts) if any(parts) else "")
    return list(dict.fromkeys(composed)) or [local_prefix]


def _resolve_fastapi_endpoint(
    repo_root: Path,
    endpoint: APIEndpoint,
    py_index: dict[str, PythonImportIndex],
    fastapi_mounts: FastAPIMountIndex,
) -> list[APIEndpoint]:

    resolved = _normalize_endpoint(repo_root, endpoint)
    route_file = resolved.route_file

    handler_file = _resolve_fastapi_handler_file(
        resolved.handler, py_index.get(route_file), route_file
    )
    resolved.handler_file = handler_file or resolved.handler_file
    resolved.file = resolved.handler_file or resolved.file

    provenance = resolved.provenance or {}
    router_var = str(
        provenance.pop("router_identity", "") or provenance.get("router_var") or ""
    )
    fallback_router_prefix = str(provenance.get("router_prefix") or "")
    if not fallback_router_prefix and provenance.get("router_prefix_expr"):
        fallback_router_prefix = (
            _resolve_fastapi_constant(
                str(provenance["router_prefix_expr"]), route_file, py_index
            )
            or ""
        )

    origin = _FastAPISite(
        route_file,
        str(provenance.pop("_fastapi_region", "")),
        (resolved.line, int(provenance.pop("_fastapi_column", "0"))),
        tuple(filter(None, str(provenance.pop("_fastapi_branches", "")).split(","))),
    )
    empty_child = bool(provenance.pop("_fastapi_empty_path", ""))
    prefixes = (
        _resolve_fastapi_router_prefixes(
            (route_file, router_var),
            fastapi_mounts,
            py_index,
            fallback_router_prefix=fallback_router_prefix,
            origin=origin,
            selected=_extend_fastapi_branches({}, origin) or {},
        )
        if router_var
        else [fallback_router_prefix or ""]
    )

    route_path = (
        ""
        if empty_child
        else (
            parse_string_arg(resolved.raw_path or "")
            or resolved.raw_path
            or resolved.path
        )
    )

    endpoints: list[APIEndpoint] = []
    for prefix in prefixes:
        if empty_child and not prefix.strip("/"):
            continue
        ep = copy.deepcopy(resolved)
        ep.path = compose_fastapi_path(prefix, route_path)
        endpoints.append(ep)

    return endpoints


def _resolve_fastapi_handler_file(
    handler_name: str,
    index: PythonImportIndex | None,
    current_file: str,
) -> str:
    if not handler_name or not index:
        return current_file
    qualifier = handler_name.split(".")[0]
    if qualifier in index.imports:
        return index.imports[qualifier]
    return current_file
