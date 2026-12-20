"""Normalize endpoint ownership paths relative to the repository."""

from __future__ import annotations

import copy
from pathlib import Path

from .base import APIEndpoint


def _normalize_endpoint(repo_root: Path, endpoint: APIEndpoint) -> APIEndpoint:
    resolved = copy.deepcopy(endpoint)
    route_file = _repo_rel_path(repo_root, resolved.route_file or resolved.file)
    handler_file = _repo_rel_path(
        repo_root, resolved.handler_file or resolved.file or route_file
    )
    resolved.route_file = route_file
    resolved.handler_file = handler_file or route_file
    resolved.file = resolved.handler_file or resolved.route_file
    return resolved


def _repo_rel_path(repo_root: Path, path_str: str) -> str:
    if not path_str:
        return ""
    path = Path(path_str)
    if not path.is_absolute():
        return path.as_posix()
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return path.as_posix()
