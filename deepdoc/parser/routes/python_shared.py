"""Shared Python route-detection helpers."""

from __future__ import annotations

import ast
import re


def call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def call_argument(call: ast.Call, name: str, position: int | None = None) -> ast.expr | None:
    """Return an explicitly supplied argument by keyword or positional index."""
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    if position is not None and position < len(call.args):
        if not any(isinstance(arg, ast.Starred) for arg in call.args[: position + 1]):
            return call.args[position]
    return None
