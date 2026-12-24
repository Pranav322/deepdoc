"""Make every internal link in the finished pages point at a page that exists.

Runs on files rather than on the plan: a planned page can fail, be renamed, or become
the introduction after other pages already linked to it.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import posixpath
import re
import subprocess
from urllib.parse import quote, unquote

from ..persistence_v2 import atomic_write_text
from ..plan_contract import bucket_output_path, bucket_site_path, published_urls
from ..v2_models import DocPlan
from .post_processors import build_internal_doc_link_maps, github_source_base

_FENCE_RE = re.compile(r"^\s*(```|~~~)")
# Inline code is matched first so links quoted inside it stay untouched.
_LINK_RE = re.compile(
    r"(?P<code>`+[^`\n]*`+)"
    r"|(?P<image>!\[[^\]\n]*\]\([^)\n]*\))"
    r"|\[(?P<label>(?:[^\[\]\n]|\[[^\]\n]*\])+)\]"
    r"\((?P<target>[^)\s]+)(?P<title>\s+\"[^\"\n]*\")?\)"
)


def _source_base(repo_root: Path) -> str:
    def git(*args: str) -> str:
        try:
            return subprocess.check_output(
                ["git", *args], cwd=repo_root, text=True, stderr=subprocess.DEVNULL
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            return ""

    return github_source_base(
        git("remote", "get-url", "origin"), git("rev-parse", "--short", "HEAD")
    )


def repair_site_links(repo_root: Path, output_dir: Path, plan: DocPlan) -> int:
    """Rewrite or unlink dead internal links in generated pages; return pages changed.

    Links to repository files open on GitHub, or become code when no remote is known.

    Only pages owned by the plan are rewritten. Hand-written pages are valid link
    targets but are never modified.
    """
    published = published_urls(output_dir)
    _, titles, aliases = build_internal_doc_link_maps(
        [
            (bucket.title, bucket_site_path(bucket))
            for bucket in plan.buckets
            if bucket_site_path(bucket) in published
        ]
    )
    for bucket in plan.buckets:
        aliases[f"/{bucket.slug}"] = bucket_site_path(bucket)

    source_base = _source_base(repo_root)

    changed = 0
    for bucket in plan.buckets:
        relative = bucket_output_path(bucket)
        path = output_dir / relative
        covered = bucket.owned_files

        def link_source(label: str, target: str, covered=covered) -> str | None:
            return _source_link(label, target, repo_root, source_base, covered)

        if not path.is_file():
            continue
        original = path.read_text(encoding="utf-8")
        updated = repair_page_links(
            original, relative, published, titles, aliases, link_source
        )
        if updated != original:
            atomic_write_text(path, updated)
            changed += 1
    return changed


def repair_page_links(
    content: str,
    page_path: str,
    published: set[str],
    titles: dict[str, str],
    aliases: dict[str, str],
    link_source: Callable[[str, str], str | None],
) -> str:
    """Repair the links of one page, leaving code untouched."""

    def replace(match: re.Match[str]) -> str:
        target = match.group("target")
        if target is None or _is_external(target):
            return match.group(0)
        label = match.group("label")
        if not _is_page_link(target):
            if target.startswith("/"):
                return link_source(label, target) or match.group(0)
            # Pages are served from /slug/, so a relative path never reaches a file.
            return link_source(label, target) or label
        url = _resolve(target, label, page_path, published, titles, aliases)
        if url is None:
            return link_source(label, target) or label
        return f"[{label}]({url}{match.group('title') or ''})"

    lines = content.split("\n")
    in_fence = False
    for index, line in enumerate(lines):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
        elif not in_fence:
            lines[index] = _LINK_RE.sub(replace, line)
    return "\n".join(lines)


def _source_link(
    label: str, target: str, repo_root: Path, source_base: str, covered: list[str]
) -> str | None:
    """Link a repository file at its GitHub URL. None means it is not a repo file.

    A partial path such as ``base.py`` counts only when exactly one file covered by
    the page ends with it.
    """
    match = re.match(r"([^#?:]+)(?:(?::|#L)(\d+))?", target)
    if match is None:
        return None
    path, line = unquote(match.group(1)).removeprefix("./").strip("/"), match.group(2)
    if not path:
        return None
    root = repo_root.resolve()
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root):
        return None
    if not resolved.exists():
        matches = [file for file in covered if file.endswith(f"/{path}")]
        if len(matches) != 1:
            return None
        path = matches[0]
    # Code formatting keeps names such as `__init__.py` from rendering as bold.
    text = label if "`" in label or label.strip() != target else f"`{label}`"
    if not source_base:
        return text
    anchor = f"#L{line}" if line else ""
    return f"[{text}]({source_base}{quote(path, safe='/')}{anchor})"


def _is_external(target: str) -> bool:
    return target.startswith(("#", "//")) or bool(
        re.match(r"(?:https?|mailto|tel|ftp|data|vscode):", target, re.IGNORECASE)
    )


def _is_page_link(target: str) -> bool:
    path = re.split(r"[#?]", target, maxsplit=1)[0]
    if path.endswith(".md"):
        return True
    # Extensions mean assets or source files, which are not pages.
    return path.startswith("/") and not re.search(r"[^/]\.\w+$", path)


def _resolve(target, label, page_path, published, titles, aliases) -> str | None:
    path, suffix = re.match(r"([^#?]*)(.*)", target, re.DOTALL).groups()
    path = path.removesuffix(".md")

    candidates = []
    if not path.startswith("/"):
        folder = posixpath.dirname(page_path)
        candidates.append(posixpath.normpath(f"/{folder}/{path}"))
    candidates.append(posixpath.normpath(f"/{path.strip('/')}"))
    if path.startswith("/api/"):
        # Endpoint pages are published at their slug, without an /api prefix.
        candidates.append(path.removeprefix("/api").rstrip("/"))

    for candidate in candidates:
        if candidate == "/index":
            candidate = "/"
        if candidate in published:
            return candidate + suffix
        if aliases.get(candidate) in published:
            return aliases[candidate] + suffix

    # The heading belonged to a page that is gone, so keep only the page link.
    by_title = titles.get(re.sub(r"[^a-z0-9]+", " ", label.lower()).strip())
    return by_title if by_title in published else None


__all__ = ["repair_page_links", "repair_site_links"]
