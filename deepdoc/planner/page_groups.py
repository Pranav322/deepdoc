"""Deterministic page grouping and naming, used when no model output is available.

Directories are only a starting point: large ones are split by subsystem and small
ones share a page, so the page count follows the amount of code, not the folder count.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
import hashlib
import re

TOOLING_TITLE = "Tooling & Infrastructure"

# Below this many source lines a directory does not earn a page of its own.
SMALL_GROUP_LINES = 500
# A directory is split once it exceeds this share of the code (and the floor below).
_SPLIT_SHARE = 0.05
_MIN_SPLIT_LINES = 1500
# Used when a scan carries no line counts (tests, inventory-only files).
_DEFAULT_FILE_LINES = 50

# Prose, data and lock files support a page but do not justify one.
_NON_CODE_SUFFIXES = (
    ".cer",
    ".crt",
    ".csv",
    ".json",
    ".key",
    ".lock",
    ".log",
    ".md",
    ".mdx",
    ".pem",
    ".rst",
    ".svg",
    ".toml",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
)

# Names that say where code lives, not what it does.
GENERIC_FOLDER_NAMES = frozenset(
    {
        "app",
        "apps",
        "benchmarks",
        "docs",
        "examples",
        "internal",
        "lib",
        "libs",
        "misc",
        "packages",
        "pkg",
        "root",
        "scripts",
        "source",
        "src",
        "tools",
    }
)
SECTION_NAMES = {
    ".github": "CI and Releases",
    "benchmarks": "Testing",
    "docs": "Design & Notes",
    "examples": "Examples",
    "scripts": "Internal Tools",
    "tools": "Internal Tools",
}
_ACRONYMS = {
    "api": "API",
    "cli": "CLI",
    "db": "Database",
    "ide": "IDE",
    "js": "JavaScript",
    "llm": "LLM",
    "sdk": "SDK",
    "ui": "UI",
}


@dataclass(frozen=True)
class PageGroup:
    title: str
    files: tuple[str, ...]


def humanize(name: str) -> str:
    """Turn ``vscode-extension`` into ``Vscode Extension``."""
    words = re.split(r"[\W_]+", name)
    return " ".join(_ACRONYMS.get(w.lower(), w[:1].upper() + w[1:]) for w in words if w)


def page_slug(title: str) -> str:
    """ASCII slug for a title, never empty: an empty slug would claim the home page."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug or f"module-{hashlib.sha256(title.encode()).hexdigest()[:8]}"


def path_slugs(paths: Iterable[str]) -> set[str]:
    """How file and folder paths look once they are used as a cluster name."""
    slugs = set()
    for path in paths:
        parts = path.split("/")
        for end in range(1, len(parts) + 1):
            slug = re.sub(r"[^a-z0-9]+", "-", "/".join(parts[:end]).lower()).strip("-")
            slugs.add(slug[:64])
    return slugs


def reader_section(section: str, slugs: set[str]) -> str:
    """Drop the parts of a section name that are file paths, not words.

    A folder such as "payments" does name a topic, so it is only written properly.
    """

    def is_path(part: str) -> bool:
        # "docs-architecture-md" and its numbered copies, never "Order Management".
        return part == part.lower() and (
            part in slugs or re.sub(r"-\d+$", "", part) in slugs
        )

    parts = [part.strip() for part in section.split(" > ")]
    named = [
        humanize(part)
        if part.isalpha() and part.islower() and part not in GENERIC_FOLDER_NAMES
        else part
        for part in parts
    ]
    return " > ".join(part for part in named if part and not is_path(part))


def is_folder_title(title: str) -> bool:
    """True for a title that only repeats a dot-folder or a generic folder name."""
    value = title.strip()
    return value.startswith(".") or value.lower() in GENERIC_FOLDER_NAMES


def file_lines(path: str, line_counts: dict[str, int]) -> int:
    """Lines of code in a file, counting non-code files as a single line."""
    if path.lower().endswith(_NON_CODE_SUFFIXES):
        return 1
    return max(1, line_counts.get(path, _DEFAULT_FILE_LINES))


def group_files_into_pages(
    files: list[str], line_counts: dict[str, int], max_pages: int = 0
) -> list[PageGroup]:
    """Group source files into pages sized by code, with reader-facing titles.

    ``max_pages`` caps the result by combining the smallest pages; 0 means no cap.
    """
    if not files:
        return []

    def size(paths: list[str]) -> int:
        return sum(file_lines(path, line_counts) for path in paths)

    total = size(files)
    split_above = max(_MIN_SPLIT_LINES, int(total * _SPLIT_SHARE))

    top_level: dict[str, list[str]] = defaultdict(list)
    for path in sorted(files):
        top_level[path.split("/", 1)[0] if "/" in path else ""].append(path)

    pages: list[tuple[str, list[str]]] = []
    small: list[str] = []
    for folder, members in sorted(top_level.items()):
        if folder.startswith(".") or size(members) < SMALL_GROUP_LINES:
            small.extend(members)
        else:
            pages.extend(_split(folder, members, split_above, size))

    if not pages:
        # A small repository: nothing outweighs the rest, so one page covers it.
        return [PageGroup("Core Functionality", tuple(sorted(small)))]

    titles: dict[str, list[str]] = {}
    for prefix, members in pages:
        titles[_title_for(prefix, titles)] = members
    if small:
        titles.setdefault(TOOLING_TITLE, []).extend(small)
    if max_pages and len(titles) > max_pages:
        titles = _combine_smallest(titles, max_pages, size)
    return [
        PageGroup(title, tuple(sorted(members))) for title, members in titles.items()
    ]


def _combine_smallest(titles, max_pages, size) -> dict[str, list[str]]:
    by_size = sorted(titles, key=lambda title: (-size(titles[title]), title))
    kept = set(by_size[: max_pages - 1])
    result = {title: files for title, files in titles.items() if title in kept}
    rest = [f for title, files in titles.items() if title not in kept for f in files]
    result["Supporting Modules" if kept else "Core Functionality"] = rest
    return result


def _split(prefix, members, split_above, size) -> list[tuple[str, list[str]]]:
    """Split one directory by subdirectory until each page is a reasonable size."""
    if size(members) <= split_above:
        return [(prefix, members)]
    children: dict[str, list[str]] = defaultdict(list)
    for path in members:
        rest = path[len(prefix) :].lstrip("/")
        children[rest.split("/", 1)[0] if "/" in rest else ""].append(path)

    own = children.pop("", [])
    pages: list[tuple[str, list[str]]] = []
    for name, child_members in sorted(children.items()):
        if name.startswith(".") or size(child_members) < SMALL_GROUP_LINES:
            own.extend(child_members)
        else:
            child = f"{prefix}/{name}" if prefix else name
            pages.extend(_split(child, child_members, split_above, size))
    if own:
        pages.insert(0, (prefix, own))
    return pages


def _title_for(prefix: str, taken: dict[str, list[str]]) -> str:
    """Name a page after its most specific meaningful directory."""
    segments = [part for part in prefix.split("/") if part]
    meaningful = [p for p in segments if p.lower() not in GENERIC_FOLDER_NAMES]
    if not segments:
        title = "Application Entry Points"
    elif not meaningful:
        title = f"{humanize(segments[-1])} Overview"
    elif len(segments) == 1 or segments[-1] not in meaningful:
        title = f"{humanize(meaningful[-1])} Core"
    elif len(meaningful) > 2:
        title = f"{humanize(meaningful[-2])} {humanize(meaningful[-1])}"
    else:
        title = humanize(meaningful[-1])
    if title not in taken:
        return title
    # Two subsystems share a name, such as app/billing and lib/billing.
    title = unique = " ".join(filter(None, map(humanize, segments))) or title
    count = 2
    while unique in taken:
        unique = f"{title} {count}"
        count += 1
    return unique


def descriptive_title(files: list[str], section: str) -> str:
    """Replace a folder title using the files the page covers, then its section."""
    directories = [path.split("/")[:-1] for path in files]
    common: list[str] = []
    for parts in zip(*directories):
        if len(set(parts)) != 1:
            break
        common.append(parts[0])
    for name in reversed(common):
        if not name.startswith(".") and name.lower() not in GENERIC_FOLDER_NAMES:
            return f"{humanize(name)} Overview"
    kinds = {
        ".github": "CI & Repository Automation",
        "benchmarks": "Benchmarks & Performance Checks",
        "docs": "Documentation Sources",
        "examples": "Example Projects",
        "scripts": "Maintenance Scripts",
        "tools": "Developer Tooling",
    }
    if common and common[0].lower() in kinds:
        return kinds[common[0].lower()]
    top = section.split(" > ")[-1].strip()
    if top and not is_folder_title(top):
        return f"{top} Overview"
    return TOOLING_TITLE


__all__ = [
    "GENERIC_FOLDER_NAMES",
    "SECTION_NAMES",
    "SMALL_GROUP_LINES",
    "PageGroup",
    "descriptive_title",
    "file_lines",
    "group_files_into_pages",
    "humanize",
    "is_folder_title",
    "page_slug",
    "path_slugs",
    "reader_section",
]
