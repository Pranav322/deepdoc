"""Keep the number of pages in proportion to the code they describe."""

from __future__ import annotations

from collections import Counter, defaultdict
from math import ceil
from pathlib import PurePosixPath
import re

from rich.console import Console

from ..source_metadata import (
    LOW_TRUST_KINDS,
    SOURCE_KIND_CORE,
    SOURCE_KIND_SUPPORTING,
    classify_source_kind,
)
from ..v2_models import DocBucket, DocPlan, RepoScan
from .page_groups import (
    GENERIC_FOLDER_NAMES,
    SMALL_GROUP_LINES,
    file_lines,
    humanize,
    page_slug,
)
from .plan_edits import (
    drop_bucket,
    fold_bucket,
    is_introduction,
    remove_from_nav,
    rename_slug,
)

console = Console()

MIN_PAGES = 7
MAX_PAGES = 40
_LINES_PER_PAGE = 2000
# Fewer lines of code than this cannot fill a page of their own.
_MIN_PAGE_LINES = 60
# A product file of this size must be described somewhere.
_SUBSTANTIAL_LINES = 150
# Uncovered files of one folder become a page of their own from this size on.
_OWN_PAGE_LINES = 600
# Templates and styles belong to the page about the code that uses them.
_MARKUP_SUFFIXES = (".css", ".ejs", ".htm", ".html", ".less", ".sass", ".scss")
_COMMAND_FILES = {"cli", "command", "commands"}

SUPPORTING_TITLES = {
    "Testing": "Testing",
    "Examples": "Examples and Fixtures",
    "Generated Artifacts": "Generated Artifacts",
    "Internal Tools": "Internal Tools",
    "CI/CD and Release": "CI and Releases",
    "Design & Notes": "Design Notes",
    "Supporting Material": "Supporting Material",
}
_SHARED_SERVICES_SLUG = "supporting-services"


def page_budget(scan: RepoScan, cfg: dict) -> int:
    """Number of pages about the product. ``max_pages`` overrides the default.

    Setup, glossary, debugging and supporting pages come on top of the default,
    because there is at most one of each. ``max_pages`` counts them.
    """
    configured = int(cfg.get("max_pages", 0) or 0)
    if configured > 0:
        return configured
    lines = sum(
        file_lines(path, scan.file_line_counts)
        for path in scan.file_summaries
        if scan.source_kind_by_file.get(path, classify_source_kind(path))
        not in LOW_TRUST_KINDS
    )
    return min(MAX_PAGES, MIN_PAGES + ceil(lines / _LINES_PER_PAGE))


def is_reference(bucket: DocBucket) -> bool:
    """API, database and runtime pages follow the code's own structure."""
    hints = bucket.generation_hints or {}
    return any(
        hints.get(name)
        for name in (
            "is_endpoint_ref",
            "is_endpoint_family",
            "is_database_overview",
            "is_database_group",
            "is_runtime_overview",
            "runtime_group_kind",
        )
    )


def _is_fixed(bucket: DocBucket) -> bool:
    return is_introduction(bucket) or is_reference(bucket)


def _is_onboarding(bucket: DocBucket) -> bool:
    return bool((bucket.generation_hints or {}).get("always_generate"))


def extra_kind(bucket: DocBucket) -> str:
    """Name the kind of a page that a repository needs once, or "" for the product.

    These pages are only ever joined with their own kind. A setup guide inside a
    glossary, or a feature inside a testing page, would be lost to readers.
    """
    if "glossary" in bucket.slug:
        return "glossary"
    if bucket.bucket_type in {"setup", "start_here_setup"} or bucket.slug in {
        "getting-started",
        "local-development-setup",
    }:
        return "setup"
    if bucket.bucket_type in {"debug_runbook", "debugging"}:
        return "debugging"
    if _is_onboarding(bucket):
        return bucket.slug
    return "supporting" if bucket.publication_tier == "supporting" else ""


def _is_extra(bucket: DocBucket) -> bool:
    return bool(extra_kind(bucket))


def fit_page_budget(
    plan: DocPlan, scan: RepoScan, cfg: dict, units: dict[str, set[str]] | None = None
) -> DocPlan:
    """Fold small, repeated and supporting pages until the plan fits its budget."""

    def size(bucket: DocBucket) -> int:
        return sum(file_lines(f, scan.file_line_counts) for f in bucket.owned_files)

    _drop_readme_copies(plan)
    _keep_one_of_a_kind(plan, "glossary")
    _collapse_supporting_pages(
        plan, scan, keep=cfg.get("include_supporting_pages", True)
    )
    cover_product_code(plan, scan, units)
    if units:
        _share_page_between_small_services(plan, units, size)
    unit_slugs = sorted(units or {}, key=len, reverse=True)
    budget = page_budget(scan, cfg)
    capped = int(cfg.get("max_pages", 0) or 0) > 0

    while True:
        movable = [b for b in plan.buckets if not _is_fixed(b)]
        guides = sum(
            not is_reference(b) and (capped or not _is_extra(b)) for b in plan.buckets
        )
        # Prefer to give up small feature pages over setup, glossary and debugging.
        for bucket in sorted(movable, key=lambda b: (_is_onboarding(b), size(b))):
            thin = (
                size(bucket) < _MIN_PAGE_LINES
                and bucket.publication_tier != "supporting"
                and not _is_onboarding(bucket)
            )
            if (guides <= budget or (_is_extra(bucket) and not capped)) and not thin:
                continue
            target = _nearest(bucket, movable, unit_slugs, size)
            if target is not None:
                fold_bucket(plan, bucket, target)
                break
        else:
            if capped and guides > budget:
                console.print(
                    f"[yellow]⚠ max_pages={budget} is too low for this repository: "
                    f"{guides} pages are the minimum. Setup, glossary, debugging and tests "
                    "each keep a page of their own.[/yellow]"
                )
            return plan


def unit_of(bucket: DocBucket, unit_slugs: list[str]) -> str:
    return next((u for u in unit_slugs if bucket.slug.startswith(f"{u}/")), "")


def _nearest(bucket, candidates, unit_slugs, size) -> DocBucket | None:
    """The page a reader would look at next: parent, then sibling, then section."""
    unit = unit_of(bucket, unit_slugs)
    options = [
        other
        for other in candidates
        if other is not bucket
        # Files of one service stay with the pages of that service.
        and unit_of(other, unit_slugs) == unit
        and extra_kind(other) == extra_kind(bucket)
    ]
    if not options:
        return None
    words = _words(bucket)

    def distance(other: DocBucket) -> tuple:
        return (
            other.slug != bucket.parent_slug,
            not bucket.parent_slug or other.parent_slug != bucket.parent_slug,
            other.section != bucket.section,
            other.section.split(" > ")[0] != bucket.section.split(" > ")[0],
            -len(words & _words(other)),
            size(other),
            other.slug,
        )

    return min(options, key=distance)


def _words(bucket: DocBucket) -> set[str]:
    folders = {part for path in bucket.owned_files for part in path.split("/")[:-1]}
    return {w for w in bucket.title.lower().split() if len(w) > 3} | folders


def cover_product_code(
    plan: DocPlan, scan: RepoScan, units: dict[str, set[str]] | None = None
) -> None:
    """Give every substantial product file a page about it.

    Models leave files out, or list them as skipped, without any sign that a central
    part of the product is missing. Being cited on the home page, in the glossary or on
    a testing page does not count as documentation.
    """
    topics = [b for b in plan.buckets if not is_introduction(b) and not _is_extra(b)]
    covered = {path for bucket in topics for path in bucket.owned_files}
    missing: dict[tuple[str, str, bool], list[str]] = defaultdict(list)
    product: Counter[bool] = Counter()
    for path in scan.file_summaries:
        kind = scan.source_kind_by_file.get(path, classify_source_kind(path))
        if kind == SOURCE_KIND_CORE:
            is_markup = path.lower().endswith(_MARKUP_SUFFIXES)
            product[is_markup] += file_lines(path, scan.file_line_counts)
    # In a style or template library they are the product.
    left_out = () if product[True] > product[False] else _MARKUP_SUFFIXES
    for path in sorted(scan.file_summaries):
        kind = scan.source_kind_by_file.get(path, classify_source_kind(path))
        if (
            path in covered
            or kind != SOURCE_KIND_CORE
            or path.lower().endswith(left_out)
            or file_lines(path, scan.file_line_counts) < _SUBSTANTIAL_LINES
        ):
            continue
        unit = next((u for u, files in (units or {}).items() if path in files), "")
        is_command = PurePosixPath(path).stem.lower() in _COMMAND_FILES
        folder = "" if is_command else str(PurePosixPath(path).parent)
        missing[(unit, folder, is_command)].append(path)

    for (unit, folder, commands), files in missing.items():
        plan.skipped_files = [f for f in plan.skipped_files if f not in files]
        plan.orphaned_files = [f for f in plan.orphaned_files if f not in files]
        lines = sum(file_lines(f, scan.file_line_counts) for f in files)
        neighbors = [
            (sum(str(PurePosixPath(f).parent) == folder for f in b.owned_files), b)
            for b in topics
            if not is_reference(b)
            and unit_of(b, sorted(units or {}, key=len, reverse=True)) == unit
        ]
        shared, nearest = max(neighbors, key=lambda item: item[0], default=(0, None))
        if nearest is not None and shared and lines < _OWN_PAGE_LINES:
            nearest.owned_files = [*nearest.owned_files, *files]
            continue
        topics.append(_page_for(plan, unit, folder, files, scan, commands))


def _page_for(plan, unit, folder, files, scan, commands) -> DocBucket:
    files = sorted(files, key=lambda f: (-file_lines(f, scan.file_line_counts), f))
    if commands:
        title = "Command Line"
    else:
        parent = PurePosixPath(folder).name
        if len(files) > 2 and "/" in folder and parent not in GENERIC_FOLDER_NAMES:
            title = humanize(parent)
        else:
            # Named after its largest files. "pipeline_v2.py" is about the pipeline.
            stems = [
                re.sub(r"[_-]?v\d+$", "", PurePosixPath(f).stem) for f in files[:2]
            ]
            names = [
                humanize(parent if stem in {"index", "main", "__init__"} else stem)
                for stem in stems
            ]
            title = " and ".join(dict.fromkeys(filter(None, names)))
            # "Runner" alone says little when the file is `vscode-extension/src/runner.ts`.
            above = [
                part
                for part in PurePosixPath(folder).parts[:-1]
                if part not in GENERIC_FOLDER_NAMES
            ]
            if parent in GENERIC_FOLDER_NAMES and above:
                package = humanize(above[-1])
                title = package if title in package else f"{package} {title}"
        title = title or "Core Functionality"
        titles = {bucket.title for bucket in plan.buckets}
        folders = [humanize(part) for part in reversed(PurePosixPath(folder).parts)]
        for name in folders:
            if title not in titles:
                break
            if name and name not in title:
                title = f"{name} {title}"
    taken = {"index", *(bucket.slug for bucket in plan.buckets)}
    slug = base = f"{unit}/{page_slug(title)}" if unit else page_slug(title)
    count = 2
    while slug in taken:
        slug = f"{base}-{count}"
        count += 1
    section = "Command Line" if commands else _section_near(plan, folder)
    page = DocBucket(
        bucket_type="cli-commands" if commands else "feature",
        title=title,
        slug=slug,
        section=section,
        description=(
            "The commands, their options, and what each one does"
            if commands
            else f"What {title} does and how it is used"
        ),
        owned_files=list(files),
        generation_hints=(
            {"prompt_style": "command_line"}
            if commands
            else {"prompt_style": "feature", "named_after_files": True}
        ),
        priority=5 if commands else 12,
    )
    plan.buckets.append(page)
    return page


def _section_near(plan: DocPlan, folder: str) -> str:
    """Section of the pages that cover the same folder, or the closest one above it."""
    pages = [
        b
        for b in plan.buckets
        if b.publication_tier == "core"
        and not is_introduction(b)
        and not _is_extra(b)
        and not is_reference(b)
    ]
    while folder not in {"", "."}:
        counts: Counter[str] = Counter()
        for b in pages:
            counts[b.section] += sum(f.startswith(f"{folder}/") for f in b.owned_files)
        if counts and counts.most_common(1)[0][1]:
            return counts.most_common(1)[0][0].split(" > ")[0]
        folder = str(PurePosixPath(folder).parent)
    tops = Counter(b.section.split(" > ")[0] for b in pages)
    return tops.most_common(1)[0][0] if tops else "Architecture"


def _drop_readme_copies(plan: DocPlan) -> None:
    """Notes pages made only from the README or changelog repeat the home page."""
    copies = {
        bucket.slug
        for bucket in plan.buckets
        if bucket.bucket_type == "research-context"
        and not bucket.owned_files
        and all(
            path.rsplit("/", 1)[-1].lower().startswith(("readme", "changelog"))
            for path in bucket.artifact_refs
        )
    }
    if len(copies) < len(plan.buckets):
        plan.buckets = [b for b in plan.buckets if b.slug not in copies]
        remove_from_nav(plan, copies)


def _keep_one_of_a_kind(plan: DocPlan, kind: str) -> None:
    matches = [
        b
        for b in plan.buckets
        if not _is_fixed(b) and (kind in b.slug or kind in b.title.lower())
    ]
    # The page that later runs look up by slug wins.
    matches.sort(key=lambda b: (b.slug != f"domain-{kind}", b.priority))
    for extra in matches[1:]:
        fold_bucket(plan, extra, matches[0])


def _collapse_supporting_pages(plan: DocPlan, scan: RepoScan, *, keep: bool) -> None:
    """Tests, examples, CI and notes get one short page per area, or none."""
    areas: dict[str, list[DocBucket]] = defaultdict(list)
    for bucket in plan.buckets:
        if (
            # A glossary or setup guide is not a testing page, whatever files it lists.
            extra_kind(bucket) == "supporting" and not _is_fixed(bucket)
        ):
            areas[bucket.section].append(bucket)
    if not keep:
        # Files no page mentions would otherwise get a page of their own later on.
        assigned = {f for b in plan.buckets for f in b.owned_files}
        left_out = {
            path
            for path in scan.file_summaries
            if path not in assigned
            and scan.source_kind_by_file.get(path, classify_source_kind(path))
            in SOURCE_KIND_SUPPORTING
        }
        plan.skipped_files = sorted({*plan.skipped_files, *left_out})
        dropped = [b for group in areas.values() for b in group]
        remaining = [b for b in plan.buckets if b not in dropped]
        if remaining:
            owned = {f for b in remaining for f in b.owned_files}
            files = {f for b in dropped for f in b.owned_files} - owned
            for bucket in dropped:
                drop_bucket(plan, bucket)
            plan.skipped_files = sorted({*plan.skipped_files, *files})
        return
    for section, group in areas.items():
        page = group[0]
        for extra in group[1:]:
            fold_bucket(plan, extra, page)
        if len(group) > 1:
            page.title = SUPPORTING_TITLES.get(section, page.title)
        page.required_sections = []
        page.required_diagrams = []
        page.parent_slug = None
        page.generation_hints = {
            **(page.generation_hints or {}),
            "prompt_style": "supporting",
        }


def _share_page_between_small_services(plan, units, size) -> None:
    """Services too small for a page of their own are described together."""
    small: list[DocBucket] = []
    has_large_service = False
    for unit in sorted(units):
        pages = [
            b
            for b in plan.buckets
            if b.slug.startswith(f"{unit}/") and b.publication_tier != "supporting"
        ]
        movable = [b for b in pages if not _is_fixed(b)]
        if (
            movable
            and len(movable) == len(pages)
            and 0 < sum(map(size, movable)) < SMALL_GROUP_LINES
        ):
            small.extend(movable)
        elif pages:
            has_large_service = True
    if not has_large_service or len({b.slug.split("/", 1)[0] for b in small}) < 2:
        return
    page = small[0]
    for extra in small[1:]:
        fold_bucket(plan, extra, page)
    # Outside any service's namespace, because it owns files of several.
    rename_slug(plan, page, _SHARED_SERVICES_SLUG)
    page.title = "Supporting Services"
    page.parent_slug = None
    page.bucket_type = "feature"
    page.generation_hints = {**(page.generation_hints or {}), "prompt_style": "feature"}


__all__ = [
    "MAX_PAGES",
    "MIN_PAGES",
    "cover_product_code",
    "fit_page_budget",
    "page_budget",
]
