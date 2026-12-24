"""Keep the number of pages in proportion to the code they describe."""

from __future__ import annotations

from collections import defaultdict
from math import ceil

from ..source_metadata import LOW_TRUST_KINDS, classify_source_kind
from ..v2_models import DocBucket, DocPlan, RepoScan
from .page_groups import SMALL_GROUP_LINES, file_lines
from .plan_edits import (
    fold_bucket,
    is_introduction,
    remove_from_nav,
    rename_slug,
)

MIN_PAGES = 7
MAX_PAGES = 40
_LINES_PER_PAGE = 2000
# Fewer lines of code than this cannot fill a page of their own.
_MIN_PAGE_LINES = 60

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


def _is_reference(bucket: DocBucket) -> bool:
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
    return is_introduction(bucket) or _is_reference(bucket)


def _is_onboarding(bucket: DocBucket) -> bool:
    return bool((bucket.generation_hints or {}).get("always_generate"))


def _is_extra(bucket: DocBucket) -> bool:
    """Pages a repository has at most one of, whatever its size."""
    return (
        bucket.publication_tier == "supporting"
        or _is_onboarding(bucket)
        or bucket.bucket_type in {"setup", "debug_runbook", "debugging"}
        or "glossary" in bucket.slug
        or bucket.slug in {"getting-started", "local-development-setup"}
    )


def fit_page_budget(
    plan: DocPlan, scan: RepoScan, cfg: dict, units: dict[str, set[str]] | None = None
) -> DocPlan:
    """Fold small, repeated and supporting pages until the plan fits its budget."""

    def size(bucket: DocBucket) -> int:
        return sum(file_lines(f, scan.file_line_counts) for f in bucket.owned_files)

    _drop_readme_copies(plan)
    _keep_one_of_a_kind(plan, "glossary")
    _collapse_supporting_pages(plan, keep=cfg.get("include_supporting_pages", True))
    if units:
        _share_page_between_small_services(plan, units, size)
    unit_slugs = sorted(units or {}, key=len, reverse=True)
    budget = page_budget(scan, cfg)
    capped = int(cfg.get("max_pages", 0) or 0) > 0

    while True:
        movable = [b for b in plan.buckets if not _is_fixed(b)]
        guides = sum(
            not _is_reference(b) and (capped or not _is_extra(b)) for b in plan.buckets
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
            return plan


def _unit_of(bucket: DocBucket, unit_slugs: list[str]) -> str:
    return next((u for u in unit_slugs if bucket.slug.startswith(f"{u}/")), "")


def _nearest(bucket, candidates, unit_slugs, size) -> DocBucket | None:
    """The page a reader would look at next: parent, then sibling, then section."""
    unit = _unit_of(bucket, unit_slugs)
    options = [
        other
        for other in candidates
        if other is not bucket
        # Files of one service stay with the pages of that service.
        and _unit_of(other, unit_slugs) == unit
        and _is_onboarding(other) == _is_onboarding(bucket)
        and (other.publication_tier == "supporting")
        == (bucket.publication_tier == "supporting")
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


def _collapse_supporting_pages(plan: DocPlan, *, keep: bool) -> None:
    """Tests, examples, CI and notes get one short page per area, or none."""
    areas: dict[str, list[DocBucket]] = defaultdict(list)
    for bucket in plan.buckets:
        if (
            bucket.publication_tier == "supporting"
            and not _is_fixed(bucket)
            and not _is_onboarding(bucket)
        ):
            areas[bucket.section].append(bucket)
    if not keep:
        dropped = [b for group in areas.values() for b in group]
        remaining = [b for b in plan.buckets if b not in dropped]
        if remaining:
            owned = {f for b in remaining for f in b.owned_files}
            files = {f for b in dropped for f in b.owned_files} - owned
            for bucket in dropped:
                # Keeps references valid before the page goes away.
                fold_bucket(plan, bucket, remaining[0])
            remaining[0].owned_files = [
                f for f in remaining[0].owned_files if f not in files
            ]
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
        pages = [b for b in plan.buckets if b.slug.startswith(f"{unit}/")]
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


__all__ = ["MAX_PAGES", "MIN_PAGES", "fit_page_budget", "page_budget"]
