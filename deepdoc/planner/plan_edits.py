"""Structural edits to a plan that keep its navigation and references valid."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import click

from ..plan_contract import bucket_output_path
from ..v2_models import DocBucket, DocPlan, build_bucket_semantic_id


def is_introduction(bucket: DocBucket) -> bool:
    return bool((bucket.generation_hints or {}).get("is_introduction_page"))


def _map_nav(plan: DocPlan, change: Callable[[str], str | None]) -> None:
    """Rewrite every nav slug; None drops it and promotes its children."""
    nav: dict[str, list] = {}
    for section, entries in plan.nav_structure.items():
        kept: list = []
        seen: set[str] = set()

        def add(slug: str | None) -> bool:
            if slug is None or slug in seen:
                return False
            seen.add(slug)
            return True

        for entry in entries:
            if not isinstance(entry, dict):
                slug = change(entry)
                if add(slug):
                    kept.append(slug)
                continue
            parent = change(entry["parent_slug"])
            has_parent = add(parent)
            children = [c for c in map(change, entry.get("children", [])) if add(c)]
            if has_parent and children:
                kept.append({**entry, "parent_slug": parent, "children": children})
            else:
                kept.extend([parent] if has_parent else [])
                kept.extend(children)
        if kept:
            nav[section] = kept
    plan.nav_structure = nav


def _refresh_identities(plan: DocPlan) -> None:
    """Owned files and parents are part of the identity later runs match pages by."""
    for bucket in plan.buckets:
        bucket.semantic_id = build_bucket_semantic_id(bucket)


def remove_from_nav(plan: DocPlan, slugs: set[str]) -> None:
    """Drop navigation entries of pages that are not part of the plan."""
    if slugs:
        _map_nav(plan, lambda item: None if item in slugs else item)


def rename_slug(plan: DocPlan, bucket: DocBucket, slug: str) -> None:
    """Change one bucket's slug everywhere the plan refers to it."""
    old = bucket.slug
    bucket.slug = slug
    for other in plan.buckets:
        other.depends_on = [slug if item == old else item for item in other.depends_on]
        if other.parent_slug == old:
            other.parent_slug = slug
    _refresh_identities(plan)
    _map_nav(plan, lambda item: slug if item == old else item)


def drop_bucket(plan: DocPlan, bucket: DocBucket) -> None:
    """Remove a page without passing anything on to another one."""
    plan.buckets = [item for item in plan.buckets if item is not bucket]
    for other in plan.buckets:
        other.depends_on = [d for d in other.depends_on if d != bucket.slug]
        if other.parent_slug == bucket.slug:
            other.parent_slug = None
    _refresh_identities(plan)
    remove_from_nav(plan, {bucket.slug})


def fold_bucket(plan: DocPlan, bucket: DocBucket, target: DocBucket) -> None:
    """Remove a page and give its files and references to another page."""
    for name in (
        "owned_files",
        "owned_symbols",
        "artifact_refs",
        "coverage_targets",
        "depends_on",
    ):
        merged = dict.fromkeys([*getattr(target, name), *getattr(bucket, name)])
        setattr(target, name, list(merged))
    if bucket.description and bucket.description not in target.description:
        target.description = f"{target.description.rstrip('. ')}. {bucket.description}"
    plan.buckets = [item for item in plan.buckets if item is not bucket]
    for other in plan.buckets:
        depends = [target.slug if d == bucket.slug else d for d in other.depends_on]
        other.depends_on = [d for d in dict.fromkeys(depends) if d != other.slug]
        if other.parent_slug == bucket.slug:
            other.parent_slug = None if other is target else target.slug
    _refresh_identities(plan)
    _map_nav(plan, lambda item: None if item == bucket.slug else item)


def keep_single_introduction(plan: DocPlan) -> DocPlan:
    """Fold extra introductions into the first one. Models sometimes propose two."""
    introductions = [bucket for bucket in plan.buckets if is_introduction(bucket)]
    for extra in introductions[1:]:
        fold_bucket(plan, extra, introductions[0])
    return plan


def unique_proposal_slugs(proposal: dict) -> dict:
    """Give repeated slugs a suffix, because later steps look pages up by slug."""
    taken = {bucket.get("slug") for bucket in proposal.get("buckets", [])}
    seen: set[str] = set()
    for bucket in proposal.get("buckets", []):
        slug = bucket.get("slug")
        if slug in seen:
            count = 2
            while f"{slug}-{count}" in taken:
                count += 1
            slug = bucket["slug"] = f"{slug}-{count}"
            taken.add(slug)
            section = bucket.get("section") or "Other"
            proposal.setdefault("nav_structure", {}).setdefault(section, []).append(
                slug
            )
        seen.add(slug)
    return proposal


def avoid_handwritten_pages(
    plan: DocPlan, output_dir: Path, handwritten: set[Path]
) -> DocPlan:
    """Move planned pages off file names that already hold a hand-written page."""
    taken = {bucket.slug for bucket in plan.buckets}
    for bucket in list(plan.buckets):
        if output_dir / bucket_output_path(bucket) not in handwritten:
            continue
        if is_introduction(bucket):
            raise click.ClickException(
                f"{output_dir.name}/index.md is a hand-written page, but DeepDoc "
                "writes the home page there. Rename it and run the command again."
            )
        count = 2
        while (
            f"{bucket.slug}-{count}" in taken
            or output_dir / f"{bucket.slug}-{count}.md" in handwritten
        ):
            count += 1
        taken.add(f"{bucket.slug}-{count}")
        rename_slug(plan, bucket, f"{bucket.slug}-{count}")
    return plan


__all__ = [
    "avoid_handwritten_pages",
    "drop_bucket",
    "fold_bucket",
    "is_introduction",
    "keep_single_introduction",
    "remove_from_nav",
    "rename_slug",
    "unique_proposal_slugs",
]
