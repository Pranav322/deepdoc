"""Extract PHP symbols and imports when the grammar is unavailable."""

from __future__ import annotations

import re

from .base import Symbol
from .php_symbols import _clean_phpdoc


def _regex_fallback(content: str):
    """Fallback parser when tree-sitter is not available."""
    symbols = []
    imports = []
    lines = content.splitlines()
    pending_doc = ""
    pending_attrs = []
    in_class = False

    for i, line in enumerate(lines):
        stripped = line.strip()

        # Track PHPDoc blocks
        if stripped.startswith("/**"):
            doc_lines = [stripped]
            if "*/" not in stripped:
                for j in range(i + 1, min(i + 40, len(lines))):
                    doc_lines.append(lines[j].strip())
                    if "*/" in lines[j]:
                        break
            pending_doc = _clean_phpdoc("\n".join(doc_lines))
            continue

        # Track PHP 8 attributes
        if stripped.startswith("#["):
            pending_attrs.append(stripped)
            continue

        # Imports
        if stripped.startswith("use ") and not in_class:
            imports.append(stripped[:200])
            pending_doc = ""
            pending_attrs = []
            continue

        # Enum (PHP 8.1)
        m = re.match(r"enum\s+(\w+)", stripped)
        if m:
            name = m.group(1)
            # Collect cases
            cases = []
            for j in range(i + 1, min(i + 50, len(lines))):
                cline = lines[j].strip()
                if cline == "}" or cline.startswith("}"):
                    break
                cm = re.match(r"case\s+(\w+)", cline)
                if cm:
                    cases.append(cline.rstrip(";"))
            symbols.append(
                Symbol(
                    name=name,
                    kind="enum",
                    signature=stripped,
                    docstring=pending_doc,
                    body_preview="\n".join(lines[i : i + min(len(cases) + 3, 15)]),
                    start_line=i + 1,
                    decorators=pending_attrs,
                    fields=cases[:20],
                    is_exported=True,
                )
            )
            pending_doc = ""
            pending_attrs = []
            continue

        # Class / trait / interface
        m = re.match(
            r"(?:abstract\s+)?(?:final\s+)?(class|trait|interface)\s+(\w+)", stripped
        )
        if m:
            kind_str = m.group(1)
            name = m.group(2)
            kind = (
                "class"
                if kind_str == "class"
                else ("interface" if kind_str == "interface" else "type")
            )
            symbols.append(
                Symbol(
                    name=name,
                    kind=kind,
                    signature=stripped,
                    docstring=pending_doc,
                    body_preview="\n".join(lines[i : i + 5]),
                    start_line=i + 1,
                    decorators=pending_attrs,
                    is_exported=True,
                )
            )
            in_class = True
            pending_doc = ""
            pending_attrs = []
            continue

        # Method / function
        m = re.match(
            r"(?:(public|protected|private)\s+)?(?:static\s+)?function\s+(\w+)\s*\(",
            stripped,
        )
        if m:
            visibility = m.group(1) or ""
            name = m.group(2)
            kind = "method" if in_class else "function"
            symbols.append(
                Symbol(
                    name=name,
                    kind=kind,
                    signature=stripped,
                    docstring=pending_doc,
                    body_preview="\n".join(lines[i : i + 5]),
                    start_line=i + 1,
                    decorators=pending_attrs,
                    visibility=visibility,
                )
            )
            pending_doc = ""
            pending_attrs = []
            continue

        # Class constants
        m = re.match(r"(?:public|protected|private)?\s*const\s+(\w+)\s*=", stripped)
        if m and in_class:
            name = m.group(1)
            symbols.append(
                Symbol(
                    name=name,
                    kind="constant",
                    signature=stripped.rstrip(";"),
                    docstring=pending_doc,
                    start_line=i + 1,
                    end_line=i + 1,
                    is_exported=True,
                )
            )
            pending_doc = ""
            pending_attrs = []
            continue

        # Reset on non-comment non-blank non-attr lines
        if stripped and not stripped.startswith(("*", "//", "#[")):
            pending_doc = ""
            pending_attrs = []

    return symbols, imports
