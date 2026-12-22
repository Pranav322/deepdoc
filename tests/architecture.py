"""Static checks for direct dependencies introduced by the Phase 4 extractions."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt

# Source and target prefixes are relative to deepdoc. Match whole module names.
# Public facades can import their implementations. Leaves must not call back
# into coordinators, including via their package-level re-exports.
RULES = (
    (("scanner",), ("planner", "pipeline_v2", "smart_update_v2")),
    (
        (
            "scanner.inventory",
            "scanner.documentation",
            "scanner.sources",
            "scanner.indexing",
        ),
        ("scanner.repository",),
    ),
    (
        ("planner.local_steps",),
        (
            "planner.engine",
            "planner.plan_docs",
            "planner.scan_repo",
            "planner.run_phase2_scans",
        ),
    ),
    (("cli_workflows",), ("cli",)),
    (
        ("persistence",),
        ("persistence_v2", "cli", "cli_workflows", "pipeline_v2", "smart_update_v2"),
    ),
    (
        ("scanner.runtime_detectors",),
        ("scanner.runtime", "scanner.discover_runtime_surfaces"),
    ),
    (
        (
            "generator.evidence_sources",
            "generator.evidence_format",
            "generator.evidence_contexts",
            "generator.evidence_budget",
        ),
        (
            "generator.evidence",
            "generator.EvidenceAssembler",
            "generator.generation",
            "generator.BucketGenerationEngine",
            "generator.page_lifecycle",
            "generator.page_prompt",
            "generator.PageGenerator",
        ),
    ),
)


def _matches(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def _imports(source: str, path: Path) -> Iterator[tuple[int, str]]:
    package = ".".join(path.parent.parts)
    for node in ast.walk(ast.parse(source, filename=path.as_posix())):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            for alias in node.names:
                yield node.lineno, f"{module}.{alias.name}"


def check_imports(path: Path, source: str) -> list[str]:
    """Check a repository-relative Python file without importing or executing it."""
    name = ".".join(path.with_suffix("").parts[1:]).removesuffix(".__init__")
    blocked = {
        "deepdoc." + target
        for owners, targets in RULES
        if any(_matches(name, owner) for owner in owners)
        for target in targets
    }
    if not blocked:
        return []
    return [
        f"{path.as_posix()}:{line} must not import {target} (see .github/docs/architecture.md)"
        for line, target in _imports(source, path)
        if any(_matches(target, prefix) for prefix in blocked)
    ]


def check_package(root: Path) -> list[str]:
    errors = []
    for path in sorted((root / "deepdoc").rglob("*.py")):
        if "node_modules" in path.parts:
            continue
        errors.extend(
            check_imports(path.relative_to(root), path.read_text(encoding="utf-8"))
        )
    return errors


def check_map(root: Path) -> list[str]:
    """Validate repository file and directory links in the architecture map."""
    document = root / ".github/docs/architecture.md"
    text = document.read_text(encoding="utf-8")
    errors = []
    for token in MarkdownIt().parse(text):
        for child in token.children or []:
            if child.type != "link_open":
                continue
            url = urlsplit(child.attrGet("href") or "")
            if url.scheme or url.netloc or not url.path:
                continue
            path = (document.parent / unquote(url.path)).resolve()
            if not path.is_relative_to(root.resolve()) or not path.exists():
                errors.append(
                    f".github/docs/architecture.md links to missing or external path {url.path}"
                )
    return errors
