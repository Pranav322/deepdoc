"""Extract JS/TS symbols and imports when the grammar is unavailable."""

from __future__ import annotations

import re

from .base import Symbol
from .js_symbols import _clean_jsdoc


def _regex_fallback(content: str, language: str):
    """Fallback parser when tree-sitter is not available."""
    symbols = []
    imports = []
    lines = content.splitlines()
    pending_jsdoc = ""

    for i, line in enumerate(lines):
        stripped = line.strip()

        # Track JSDoc blocks
        if stripped.startswith("/**"):
            # Collect until */
            doc_lines = [stripped]
            if "*/" not in stripped:
                for j in range(i + 1, min(i + 30, len(lines))):
                    doc_lines.append(lines[j].strip())
                    if "*/" in lines[j]:
                        break
            pending_jsdoc = _clean_jsdoc("\n".join(doc_lines))
            continue

        # Imports
        if stripped.startswith(("import ", "require(")):
            imports.append(stripped[:200])
            continue

        # Exported function
        is_exported = stripped.startswith("export ")
        clean = re.sub(r"^export\s+(default\s+)?", "", stripped)

        # Function declaration
        m = re.match(r"(?:async\s+)?function\s+(\w+)\s*\(", clean)
        if m:
            symbols.append(
                Symbol(
                    name=m.group(1),
                    kind="function",
                    signature=stripped,
                    docstring=pending_jsdoc,
                    body_preview="\n".join(lines[i : i + 5]),
                    start_line=i + 1,
                    is_exported=is_exported,
                )
            )
            pending_jsdoc = ""
            continue

        # Class declaration
        m = re.match(r"class\s+(\w+)", clean)
        if m:
            symbols.append(
                Symbol(
                    name=m.group(1),
                    kind="class",
                    signature=stripped,
                    docstring=pending_jsdoc,
                    body_preview="\n".join(lines[i : i + 5]),
                    start_line=i + 1,
                    is_exported=is_exported,
                )
            )
            pending_jsdoc = ""
            continue

        # Arrow function / const assignment
        m = re.match(r"(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?\(", clean)
        if m:
            symbols.append(
                Symbol(
                    name=m.group(1),
                    kind="function",
                    signature=stripped,
                    docstring=pending_jsdoc,
                    body_preview="\n".join(lines[i : i + 5]),
                    start_line=i + 1,
                    is_exported=is_exported,
                )
            )
            pending_jsdoc = ""
            continue

        # Enum
        m = re.match(r"(?:const\s+)?enum\s+(\w+)", clean)
        if m:
            symbols.append(
                Symbol(
                    name=m.group(1),
                    kind="enum",
                    signature=stripped,
                    docstring=pending_jsdoc,
                    body_preview="\n".join(lines[i : i + 8]),
                    start_line=i + 1,
                    is_exported=is_exported,
                )
            )
            pending_jsdoc = ""
            continue

        # Interface
        m = re.match(r"interface\s+(\w+)", clean)
        if m:
            symbols.append(
                Symbol(
                    name=m.group(1),
                    kind="interface",
                    signature=stripped,
                    docstring=pending_jsdoc,
                    body_preview="\n".join(lines[i : i + 8]),
                    start_line=i + 1,
                    is_exported=is_exported,
                )
            )
            pending_jsdoc = ""
            continue

        # Type alias
        m = re.match(r"type\s+(\w+)", clean)
        if m:
            symbols.append(
                Symbol(
                    name=m.group(1),
                    kind="type",
                    signature=stripped,
                    docstring=pending_jsdoc,
                    start_line=i + 1,
                    end_line=i + 1,
                    is_exported=is_exported,
                )
            )
            pending_jsdoc = ""
            continue

        # UPPER_CASE constants
        m = re.match(r"(?:const|let|var)\s+([A-Z][A-Z_0-9]+)\s*=", clean)
        if m:
            symbols.append(
                Symbol(
                    name=m.group(1),
                    kind="constant",
                    signature=stripped,
                    docstring=pending_jsdoc,
                    start_line=i + 1,
                    end_line=i + 1,
                    is_exported=is_exported,
                )
            )
            pending_jsdoc = ""
            continue

        # Reset pending jsdoc if we hit a non-comment, non-blank line
        if stripped and not stripped.startswith(("*", "//")):
            pending_jsdoc = ""

    return symbols, imports
