"""Structural contract for planned documentation output."""

from __future__ import annotations

from collections import defaultdict
import re
from pathlib import Path

from .v2_models import DocBucket, DocPlan


class PlanContractError(ValueError):
    """Raised when a documentation plan cannot be emitted safely."""


def page_status(text: str) -> str:
    """Return ``stub``, ``invalid`` or "" from a page's frontmatter only.

    The body can show the same words, for example in a YAML sample.
    """
    header = re.match(r"\A\s*---\n(.*?)\n---\s*(?:\n|\Z)", text, re.DOTALL)
    fields = header.group(1) if header else ""
    if re.search(r'^(?:deepdoc_)?stub: true$|^deepdoc_status: "?stub"?$', fields, re.M):
        return "stub"
    if re.search(r'^deepdoc_status: "?invalid"?$', fields, re.M):
        return "invalid"
    return ""


def bucket_output_path(bucket: DocBucket) -> str:
    """Return the Markdown path owned by a bucket."""
    if (bucket.generation_hints or {}).get("is_introduction_page"):
        return "index.md"
    return f"{bucket.slug}.md"


def bucket_site_path(bucket: DocBucket) -> str:
    """Return the public site path owned by a bucket."""
    if (bucket.generation_hints or {}).get("is_introduction_page"):
        return "/"
    return f"/{bucket.slug}"


def site_url_for(relative_path: str) -> str:
    slug = relative_path.removesuffix(".md")
    return "/" if slug == "index" else f"/{slug}"


def published_urls(output_dir: Path) -> set[str]:
    """Return the URLs the site exports, following ``getAllSlugs`` in the template."""
    if not output_dir.is_dir():
        return set()
    return {
        site_url_for(relative.as_posix())
        for relative in (p.relative_to(output_dir) for p in output_dir.rglob("*.md"))
        if not any(
            part.startswith(".") or part == "node_modules" for part in relative.parts
        )
    }


def validate_plan_contract(plan: DocPlan) -> None:
    """Raise one deterministic error containing every structural violation."""
    violations: list[str] = []
    introductions = sorted(
        bucket.slug
        for bucket in plan.buckets
        if (bucket.generation_hints or {}).get("is_introduction_page")
    )
    if len(introductions) != 1:
        found = ", ".join(introductions) if introductions else "none"
        violations.append(
            f"expected exactly one introduction bucket; found {len(introductions)}: {found}"
        )

    slug_owners: dict[str, list[str]] = defaultdict(list)
    output_owners: dict[str, list[str]] = defaultdict(list)
    for bucket in plan.buckets:
        slug_owners[bucket.slug].append(bucket.title)
        output_owners[bucket_output_path(bucket)].append(bucket.slug)

    for slug, owners in sorted(slug_owners.items()):
        if len(owners) > 1:
            violations.append(
                f"duplicate bucket slug: {slug} <- {', '.join(sorted(owners))}"
            )
    for output_path, owners in sorted(output_owners.items()):
        if len(owners) > 1:
            violations.append(
                f"duplicate output writer: {output_path} <- {', '.join(sorted(owners))}"
            )

    known_slugs = set(slug_owners)
    system_nav_slugs = {"whats-changed"}
    nav_locations: dict[str, list[str]] = defaultdict(list)
    for section, entries in sorted(plan.nav_structure.items()):
        for entry in entries:
            slugs_to_check: list[str] = []
            if isinstance(entry, dict):
                parent_slug = entry["parent_slug"]
                nav_locations[parent_slug].append(section)
                slugs_to_check.append(parent_slug)
                for child in entry.get("children", []):
                    nav_locations[child].append(section)
                    slugs_to_check.append(child)
            else:
                nav_locations[entry].append(section)
                slugs_to_check.append(entry)
            for slug in slugs_to_check:
                if slug not in known_slugs and slug not in system_nav_slugs:
                    violations.append(f"unresolved nav slug: {section} -> {slug}")

    for slug, sections in sorted(nav_locations.items()):
        if len(sections) > 1:
            violations.append(
                f"duplicate nav reference: {slug} <- {', '.join(sorted(sections))}"
            )

    if violations:
        details = "\n".join(f"- {item}" for item in sorted(violations))
        raise PlanContractError(f"Invalid documentation plan:\n{details}")
