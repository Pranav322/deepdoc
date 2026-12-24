"""Make every internal link in the finished pages point at a page that exists.

Runs on files rather than on the plan: a planned page can fail, be renamed, or become
the introduction after other pages already linked to it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
import posixpath
import re
import subprocess
from urllib.parse import quote, unquote

from ..output_safety import write_generated_page
from ..plan_contract import bucket_output_path, bucket_site_path, published_urls
from ..v2_models import DocPlan
from .post_processors import build_internal_doc_link_maps, github_source_base

_FENCE_RE = re.compile(r"^\s*(?P<marks>`{3,}|~{3,})(?P<info>.*)$")
_PAGE_COMMIT_RE = re.compile(r'^deepdoc_generated_commit: "([0-9a-f]{7,40})"$', re.M)
# Inline code is matched first so links quoted inside it stay untouched.
_LINK_RE = re.compile(
    r"(?P<code>`+[^`\n]*`+)"
    r"|(?P<image>!\[[^\]\n]*\]\([^)\n]*\))"
    r"|\[(?P<label>(?:[^\[\]\n]|\[[^\]\n]*\])+)\]"
    r"\((?P<target>[^)\s]+)(?P<title>\s+\"[^\"\n]*\")?\)"
)


class _SourceLinks:
    """Link repository files at the commit that a page documents."""

    def __init__(self, repo_root: Path) -> None:
        self.repo_root = repo_root.resolve()
        self.remote = self._git("remote", "get-url", "origin").strip()
        self.head = self._git("rev-parse", "--short", "HEAD").strip()
        self._paths: dict[str, set[str]] = {}

    def _git(self, *args: str) -> str:
        try:
            return subprocess.check_output(
                ["git", *args],
                cwd=self.repo_root,
                text=True,
                encoding="utf-8",
                stderr=subprocess.DEVNULL,
            )
        except (OSError, UnicodeDecodeError, subprocess.CalledProcessError):
            return ""

    def _committed_paths(self, commit: str) -> set[str]:
        """Files and directories in a commit; empty when it is not available."""
        if commit not in self._paths:
            listing = self._git("ls-tree", "-r", "-t", "-z", "--name-only", commit)
            self._paths[commit] = set(filter(None, listing.split("\0")))
        return self._paths[commit]

    def page_commit(self, content: str) -> str:
        """The page's own commit, or HEAD when it is missing from this clone."""
        match = _PAGE_COMMIT_RE.search(content[:20_000])
        if match and self._committed_paths(match.group(1)):
            return match.group(1)
        return self.head

    def link(
        self, label: str, target: str, commit: str, covered: list[str]
    ) -> str | None:
        """Return the link, or None when the target is not a repository file.

        A partial path such as ``base.py`` counts only when exactly one file covered
        by the page ends with it.
        """
        match = re.match(r"([^#?:]+)(?:(?::|#L)(\d+))?", target)
        if match is None:
            return None
        path = unquote(match.group(1)).removeprefix("./").strip("/")
        line = match.group(2)
        resolved = (self.repo_root / path).resolve()
        if not path or not resolved.is_relative_to(self.repo_root):
            return None
        committed = self._committed_paths(commit) if commit else set()
        if path not in committed and not resolved.exists():
            matches = [file for file in covered if file.endswith(f"/{path}")]
            if len(matches) != 1:
                return None
            path = matches[0]
        # Code formatting keeps names such as `__init__.py` from rendering as bold.
        text = label if "`" in label or label.strip() != target else f"`{label}`"
        base = github_source_base(self.remote, commit)
        if not base or path not in committed:
            return text
        anchor = f"#L{line}" if line else ""
        return f"[{text}]({base}{quote(path, safe='/')}{anchor})"


def repair_site_links(repo_root: Path, output_dir: Path, plan: DocPlan) -> list[str]:
    """Rewrite or unlink dead internal links; return the slugs of changed pages.

    Links to repository files open on GitHub. They become plain text when no remote is
    known or the file is not in the documented commit.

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

    sources = _SourceLinks(repo_root)
    changed: list[str] = []
    for bucket in plan.buckets:
        relative = bucket_output_path(bucket)
        path = output_dir / relative
        if not path.is_file():
            continue
        original = path.read_text(encoding="utf-8")
        commit = sources.page_commit(original)
        covered = bucket.owned_files

        def link_source(
            label: str, target: str, commit: str = commit, covered=covered
        ) -> str | None:
            return sources.link(label, target, commit, covered)

        updated = repair_page_links(
            original, relative, published, titles, aliases, link_source
        )
        if updated != original:
            write_generated_page(repo_root, output_dir, path, updated)
            changed.append(bucket.slug)
    return changed


def _prose_lines(lines: list[str]) -> Iterator[int]:
    """Yield the indexes of lines outside fenced code blocks."""
    fence = ""
    for index, line in enumerate(lines):
        marker = _FENCE_RE.match(line)
        if fence:
            # Only a bare marker of the same kind, at least as long, ends a block.
            if (
                marker
                and marker["marks"].startswith(fence)
                and not marker["info"].strip()
            ):
                fence = ""
        elif marker:
            fence = marker["marks"]
        else:
            yield index


def dead_links_in_handwritten_pages(
    output_dir: Path, generated: set[Path]
) -> dict[str, list[str]]:
    """Page links without a target, by hand-written page. Those are never edited."""
    published = published_urls(output_dir)
    dead: dict[str, list[str]] = {}
    for path in sorted(set(output_dir.rglob("*.md")) - generated):
        relative = path.relative_to(output_dir)
        if any(p.startswith(".") or p == "node_modules" for p in relative.parts):
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
        for index in _prose_lines(lines):
            for match in _LINK_RE.finditer(lines[index]):
                target = match.group("target")
                if (
                    target
                    and not _is_external(target)
                    and _is_page_link(target)
                    and not _published_page(target, relative.as_posix(), published, {})
                ):
                    dead.setdefault(relative.as_posix(), []).append(target)
    return dead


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
        title = match.group("title") or ""
        url = _published_page(target, page_path, published, aliases)
        if url is not None:
            return f"[{label}]({url}{title})"
        if target.startswith("/") and not _is_page_link(target):
            return link_source(label, target) or match.group(0)

        # The page is gone. Its heading went with it, so keep only the page link.
        same_title = titles.get(re.sub(r"[^a-z0-9]+", " ", label.lower()).strip())
        by_title = (
            f"[{label}]({same_title}{title})" if same_title in published else None
        )
        source = link_source(label, target)
        # An absolute path was meant as a page; a relative one is usually a file.
        ordered = (by_title, source) if target.startswith("/") else (source, by_title)
        return next((link for link in ordered if link), label)

    lines = content.split("\n")
    for index in _prose_lines(lines):
        lines[index] = _LINK_RE.sub(replace, lines[index])
    return "\n".join(lines)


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


def _published_page(
    target: str, page_path: str, published: set[str], aliases: dict[str, str]
) -> str | None:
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
    return None


__all__ = ["dead_links_in_handwritten_pages", "repair_page_links", "repair_site_links"]
