"""One look at the whole outline: page titles, sidebar sections and repeated topics.

Pages are planned in separate steps, so nothing before this sees them side by side.
The model proposes changes here and this module decides which of them are safe.
"""

from __future__ import annotations

import re
from typing import Any

from ..llm import fit_prompt_sections
from ..v2_models import DocBucket, DocPlan, RepoScan
from .common import LLMClient, console
from .heuristics import _llm_step
from .page_budget import extra_kind, is_reference, unit_of
from .page_groups import GENERIC_FOLDER_NAMES, file_lines, page_slug
from .plan_edits import fold_bucket, is_introduction, rename_slug

# Set on pages whose title was made from file names.
NAMED_AFTER_FILES = "named_after_files"
_MIN_PAGES = 8
# A page about more files than this is not improved by adding another one.
_MAX_MERGED_FILES = 40
_FIXED_SECTIONS = {"start here", "testing", "ci/cd and release", "supporting material"}

_SYSTEM = (
    "You are the editor of a documentation site. You improve its table of contents so "
    "that a new developer finds things quickly. Answer with JSON only."
)
_PROMPT = """\
These are the planned pages of the documentation for one code base.

{pages}

Other pages, which you cannot change: {fixed}

1. **Titles.** Give a page a new title when its title is a file, class or folder name, or does \
not tell a reader what the page is about. Use plain words for the topic, at most 6, such as \
"Coupon Rules" for `CouponValidation`. Leave every other title out of your answer.
2. **Sections.** Put every page not marked `reference` into a sidebar section. Use 3 to 8 sections, \
each with 2 or more pages, named after what a reader looks for, such as "Orders and Payments". \
Never use a file name, a folder name or a layer such as "Controllers" or "Utils".
3. **Repeated topics.** When two pages would answer the same questions, merge the narrower one \
into the broader one. Pages about different steps or parts of a topic stay apart, and so do an API \
reference and a guide to how a feature works. When in doubt, do not merge. A `reference` page \
cannot be merged into another page.

Return JSON. Refer to pages by their number:
{{
  "titles": {{"12": "Coupon Rules"}},
  "sections": {{"Orders and Payments": [3, 12]}},
  "merge": [{{"page": 7, "into": 4}}]
}}
"""


def review_outline(
    plan: DocPlan,
    scan: RepoScan,
    llm: LLMClient,
    units: dict[str, set[str]] | None = None,
) -> DocPlan:
    """Let the model fix the outline. Without a usable answer the plan stays as it is."""
    pages = [b for b in plan.buckets if not is_introduction(b) and not extra_kind(b)]
    unclear = any(_named_after_files(b) for b in pages)
    if len(pages) < _MIN_PAGES and not unclear:
        return plan

    listing = "\n".join(_line(n, b, scan) for n, b in enumerate(pages, 1))
    fixed = ", ".join(b.title for b in plan.buckets if b not in pages) or "none"
    try:
        prompt = fit_prompt_sections(
            llm.capabilities,
            system=_SYSTEM,
            render_prompt=lambda sections: _PROMPT.format(**sections),
            required_sections={"pages": listing, "fixed": fixed},
            optional_sections=[],
            output_reserve_tokens=llm.output_reserve_tokens,
            step_name="outline review",
        ).prompt
        console.print("[dim]Reviewing the outline...[/dim]")
        answer = _llm_step(llm, _SYSTEM, prompt, "outline review")
    except Exception as exc:
        # The outline is usable without this step, so never lose a run over it.
        console.print(f"[yellow]⚠ Outline review skipped: {exc}[/yellow]")
        return plan
    if answer:
        numbered = {str(n): b for n, b in enumerate(pages, 1)}
        slugs = sorted(units or {}, key=len, reverse=True)
        _apply_sections(answer.get("sections"), numbered)
        _apply_titles(plan, answer.get("titles"), numbered, slugs)
        _apply_merges(plan, answer.get("merge"), numbered, slugs)
    return plan


def _named_after_files(bucket: DocBucket) -> bool:
    return bool((bucket.generation_hints or {}).get(NAMED_AFTER_FILES))


def _is_code_name(bucket: DocBucket) -> bool:
    """True for "CouponValidation" or "utils.py", not for a title a person would write."""
    return _named_after_files(bucket) or bool(
        re.search(r"[a-z][A-Z]|_|\.\w{1,4}\b|/", bucket.title)
        and not re.search(r"\s\S+\s", bucket.title)
    )


def _line(number: int, bucket: DocBucket, scan: RepoScan) -> str:
    files = sorted(
        bucket.owned_files, key=lambda f: -file_lines(f, scan.file_line_counts)
    )
    more = f" and {len(files) - 5} more" if len(files) > 5 else ""
    lines = sum(file_lines(f, scan.file_line_counts) for f in files)
    kind = " | reference" if is_reference(bucket) else ""
    return (
        f"{number}. {bucket.title}{kind} | {bucket.description[:160]} | "
        f"{lines} lines: {', '.join(files[:5])}{more}"
    )


def _apply_sections(sections: Any, pages: dict[str, DocBucket]) -> None:
    if not isinstance(sections, dict):
        return
    for name, members in sections.items():
        name = " ".join(str(name).split())
        if (
            not name
            or len(name) > 40
            or name == name.lower()
            or name.lower() in GENERIC_FOLDER_NAMES | _FIXED_SECTIONS
            or any(mark in name for mark in "/\\>_")
            or not isinstance(members, list)
        ):
            continue
        for number in members:
            bucket = pages.get(str(number))
            if bucket is not None and not is_reference(bucket):
                bucket.section = name


def _apply_titles(plan, titles: Any, pages: dict[str, DocBucket], units) -> None:
    if not isinstance(titles, dict):
        return
    for number, title in titles.items():
        bucket = pages.get(str(number))
        title = " ".join(str(title or "").split())
        if bucket is None or not 3 <= len(title) <= 70 or not _is_code_name(bucket):
            continue
        if title.lower() in {b.title.lower() for b in plan.buckets if b is not bucket}:
            continue
        bucket.title = title
        if not _named_after_files(bucket):
            continue
        # Nobody links to this page yet, so its address can follow the title.
        bucket.generation_hints.pop(NAMED_AFTER_FILES)
        bucket.description = f"What {title} covers and how it works"
        unit = unit_of(bucket, units)
        slug = f"{unit}/{page_slug(title)}" if unit else page_slug(title)
        # "index" is the home page and "whats-changed" is written on every run.
        reserved = {"index", "whats-changed"} | {b.slug.lower() for b in plan.buckets}
        if slug not in reserved:
            rename_slug(plan, bucket, slug)


def _apply_merges(plan, merges: Any, pages: dict[str, DocBucket], units) -> None:
    if not isinstance(merges, list):
        return
    # Reviewing the outline must not empty it.
    allowed = len(pages) // 3
    into: dict[int, DocBucket] = {}
    for item in merges:
        if not isinstance(item, dict) or len(into) >= allowed:
            continue
        page = pages.get(str(item.get("page")))
        target = pages.get(str(item.get("into")))
        while target is not None and id(target) in into:
            target = into[id(target)]
        if (
            page is None
            or target is None
            or page is target
            or id(page) in into
            or is_reference(page)
            or is_reference(target)
            or unit_of(page, units) != unit_of(target, units)
            or len({*page.owned_files, *target.owned_files}) > _MAX_MERGED_FILES
        ):
            continue
        console.print(f"[dim]  ↳ {page.title} is part of {target.title}[/dim]")
        into[id(page)] = target
        fold_bucket(plan, page, target)


__all__ = ["NAMED_AFTER_FILES", "review_outline"]
