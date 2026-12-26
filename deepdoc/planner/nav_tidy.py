"""Last touches on the sidebar: few sections, each with several pages and one name.

Sections come from clusters, the model and fixed rules, so the same topic can appear
under two names, as a path such as "Orders > Refunds", or alone in its section.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
import re

from ..v2_models import DocBucket, DocPlan
from .page_budget import extra_kind, is_reference
from .plan_edits import is_introduction

# Below this many pages every arrangement is easy to read.
_MIN_PAGES = 8
# A section of this size stays readable without folders in it.
_MAX_FLAT = 10
_MAX_ROUNDS = 8
_START = "Start Here"
_DEVELOPMENT = "Development"
_PLATFORM = "Platform"
# Names that say what kind of code it is and not what a reader looks for.
_VAGUE = {
    "api",
    "api layer",
    "architecture",
    "codebase",
    "data layer",
    "data model",
    "features",
    "other",
    "interfaces",
    "runtime and frameworks",
    "supporting infrastructure",
    "supporting material",
}
_PLATFORM_WORDS = {"platform", "infrastructure", "operation", "architecture", "system"}
_TECHNICAL_WORDS = _PLATFORM_WORDS | {
    *(
        "api",
        "background",
        "bootstrap",
        "cache",
        "caching",
        "config",
        "configuration",
        "data",
    ),
    *("database", "debugging", "integration", "job", "logging", "monitoring"),
    *("observability", "queue", "redi", "runtime", "schema", "security", "storage"),
    *("utilitie", "utility", "worker"),
}
_FILLER = {"and", "the", "of", "for", "with", "overview", "management", "page"}


# Different words for the one place where data is kept.
_DATA = {
    *("data", "data access", "data and storage", "data layer", "data model"),
    *("data model and persistence", "database", "database and storage", "persistence"),
    *("storage", "data acces"),
}


def section_key(name: str) -> str:
    """The same for "Shipping & Returns" and "Shipping and Returns Overview"."""
    words = re.findall(r"[a-z0-9]+", name.lower().replace("&", " and "))
    key = " ".join(w.rstrip("s") if len(w) > 3 else w for w in words if w != "overview")
    return "data storage" if key in _DATA else key


def _words(*texts: str) -> set[str]:
    return set(section_key(" ".join(texts)).split()) - _FILLER


def tidy_sections(
    buckets: list[DocBucket], standard_name: Callable[[str], str] = str
) -> None:
    """Rename and join sections in place. Pages, titles and addresses stay.

    ``standard_name`` gives the usual name of a section, "Background Jobs" for "Jobs".
    """
    pages = [
        b
        for b in buckets
        if not is_introduction(b)
        and not (b.generation_hints or {}).get("is_endpoint_ref")
        and b.section != _START
        and extra_kind(b) not in {"glossary", "setup"}
    ]
    if len(pages) < _MIN_PAGES:
        return
    # A section that one round creates can take in a page in the next. Repeat, so that
    # the next update finds nothing left to move.
    for _ in range(_MAX_ROUNDS):
        before = [bucket.section for bucket in pages]
        _flatten_paths(pages)
        for bucket in pages:
            bucket.section = standard_name(bucket.section)
        _join_same_names(pages)
        _gather_supporting(pages)
        _place_single_pages(pages)
        if [bucket.section for bucket in pages] == before:
            break


def _flatten_paths(pages: list[DocBucket]) -> None:
    size = Counter(b.section.split(" > ")[0] for b in pages)
    for bucket in pages:
        top, *rest = (part.strip() for part in bucket.section.split(" > "))
        if rest and top != "API Reference":
            vague = section_key(top) in {section_key(name) for name in _VAGUE}
            bucket.section = rest[-1] if vague or size[top] > _MAX_FLAT else top


def _join_same_names(pages: list[DocBucket]) -> None:
    names: dict[str, Counter[str]] = {}
    for bucket in pages:
        names.setdefault(section_key(bucket.section), Counter())[bucket.section] += 1
    for bucket in pages:
        same = names[section_key(bucket.section)]
        bucket.section = min(same, key=lambda name: (-same[name], len(name), name))


def _gather_supporting(pages: list[DocBucket]) -> None:
    """Tests, tools and releases have one page each, so they share a section."""
    supporting = [b for b in pages if b.publication_tier == "supporting"]
    if len(supporting) > 1 and len({b.section for b in supporting}) > 1:
        for bucket in supporting:
            bucket.section = _DEVELOPMENT


def _place_single_pages(pages: list[DocBucket]) -> None:
    topics = [b for b in pages if b.publication_tier != "supporting"]
    size = Counter(b.section for b in topics)
    alone = [b for b in topics if size[b.section] == 1]
    settled = [b for b in topics if size[b.section] > 1]
    left = []
    for bucket in alone:
        target = _closest_section(bucket, settled)
        if target:
            bucket.section = target
        elif _is_technical(bucket):
            left.append(bucket)
        # A topic of the product keeps its section, because "Platform" would hide it.
    if not left:
        return
    platform = next(
        (b.section for b in settled if _words(b.section) & _PLATFORM_WORDS), ""
    )
    if platform or len(left) > 1:
        for bucket in left:
            bucket.section = platform or _PLATFORM


def _is_technical(bucket: DocBucket) -> bool:
    """Judged by the section, because "Job Board" and "Data Export" can be features."""
    hints = bucket.generation_hints or {}
    return (
        section_key(bucket.section) in {section_key(name) for name in _VAGUE}
        or bool(_words(bucket.section) & _TECHNICAL_WORDS)
        or (is_reference(bucket) and not hints.get("is_endpoint_family"))
    )


def _closest_section(bucket: DocBucket, settled: list[DocBucket]) -> str:
    """Section of the parent page, or the one that is clearly about the same topic."""
    for other in settled:
        if other.slug == bucket.parent_slug:
            return other.section
    if is_reference(bucket) and section_key(bucket.section) in map(section_key, _VAGUE):
        return ""  # "API Layer" and the database belong to no single topic.
    about = _words(bucket.title, bucket.section)
    scores: Counter[str] = Counter()
    for section in {b.section for b in settled}:
        scores[section] = 2 * len(about & _words(section))
    for other in settled:
        scores[other.section] += bool(about & _words(other.title))
    best = max(sorted(scores), key=scores.__getitem__, default="")
    return best if scores[best] >= 2 else ""


def flatten_groups(plan: DocPlan) -> None:
    """List the pages of a small section directly.

    A folder "Orders Overview" in a section "Orders", with a page of the same name in
    it, makes a reader open three levels for one page.
    """
    for section, entries in plan.nav_structure.items():
        count = sum(
            1 + len(e.get("children", [])) if isinstance(e, dict) else 1
            for e in entries
        )
        if count <= _MAX_FLAT:
            plan.nav_structure[section] = [
                slug
                for entry in entries
                for slug in (
                    [entry["parent_slug"], *entry.get("children", [])]
                    if isinstance(entry, dict)
                    else [entry]
                )
            ]


__all__ = ["flatten_groups", "section_key", "tidy_sections"]
