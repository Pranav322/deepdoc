from .common import (
    Any,
    DocBucket,
    DocPlan,
    defaultdict,
)
from .bucket_injection import _canonical_section_for_bucket
from .page_budget import extra_kind
from .nav_tidy import _MIN_PAGES, flatten_groups, section_key, tidy_sections

_PATH_SECTION_PREFIXES = (
    "new-src-",
    "src-",
    "app-",
    "lib-",
    "packages-",
    "services-",
    "controllers-",
    "middlewares-",
    "utils-",
)


def _shape_plan_nav(
    plan: DocPlan,
    classification: dict[str, Any],
    scan: Any = None,
) -> DocPlan:
    """Normalize sections and build a topology-driven, reader-first nav flow."""
    primary = classification.get("repo_profile", {}).get("primary_type", "other")
    merged_utilities: list[DocBucket] = []
    new_buckets: list[DocBucket] = []

    for bucket in plan.buckets:
        title_lower = bucket.title.lower()
        if (
            primary == "research_training"
            and len(bucket.owned_files) <= 2
            and any(token in title_lower for token in ("utilities", "utility"))
        ):
            merged_utilities.append(bucket)
            continue

        hints = bucket.generation_hints or {}
        if not hints.get("preserve_section") or _is_path_slug_section(bucket.section):
            bucket.section = _canonical_section_for_bucket(bucket, primary)

        bucket.section = _normalize_nav_section(bucket.section, primary)
        new_buckets.append(bucket)

    if merged_utilities:
        merged = DocBucket(
            bucket_type="utility-group",
            title="Common Utilities & Configuration",
            slug="common-utilities-configuration",
            section=_normalize_nav_section(
                "Operations"
                if primary == "research_training"
                else "Supporting Infrastructure",
                primary,
            ),
            description="Shared low-level helpers and configuration utilities referenced across the repository",
            owned_files=sorted(
                {f for bucket in merged_utilities for f in bucket.owned_files}
            ),
            required_sections=[
                "overview",
                "shared_helpers",
                "configuration",
                "usage_patterns",
            ],
            generation_hints={"prompt_style": "general", "icon": "cube"},
            priority=min(bucket.priority for bucket in merged_utilities),
        )
        new_buckets.append(merged)

    tidy_sections(new_buckets, lambda name: _normalize_nav_section(name, primary))
    plan.buckets = sorted(new_buckets, key=lambda bucket: bucket.priority)
    plan.buckets = _merge_duplicate_setup_bucket(plan.buckets)

    # Build section → min topology depth map for ordering
    section_depth: dict[str, int] = _build_section_depth_map(
        plan.buckets, scan, classification
    )

    nav: dict[str, list[str]] = defaultdict(list)
    slug_to_bucket = {bucket.slug: bucket for bucket in plan.buckets}

    # First what a new reader does, then what they look up.
    # With several services their addresses start with the name of one, so go by kind.
    setup = [b.slug for b in plan.buckets if extra_kind(b) == "setup"]
    glossary = [
        b.slug
        for b in plan.buckets
        if b.bucket_type == "glossary" or b.slug.endswith("/domain-glossary")
    ]
    fixed_start_here = list(
        dict.fromkeys(
            [
                "start-here",
                "local-development-setup",
                *setup,
                "domain-glossary",
                *glossary,
            ]
        )
    )
    for slug in fixed_start_here:
        if slug in slug_to_bucket:
            _append_nav_slug(nav, "Start Here", slug)

    endpoint_grouped: set[str] = set()
    # These get a section of their own below, so they are not listed by topic as well.
    endpoint_nav = _build_endpoint_reference_nav(plan.buckets)
    with_references = {slug for slugs in endpoint_nav.values() for slug in slugs}

    for bucket in plan.buckets:
        if bucket.slug in fixed_start_here or bucket.slug in with_references:
            continue
        hints = bucket.generation_hints or {}
        # Pure endpoint-ref pages are handled by _build_endpoint_reference_nav below.
        if hints.get("is_endpoint_ref"):
            continue
        # is_endpoint_family gets stamped on any bucket that owns matched endpoints,
        # including full domain-feature pages (e.g. "Order Lifecycle & Processing"
        # in section "Order Management"). Those should stay in their real domain
        # section. Only skip endpoint-family buckets that have no meaningful domain
        # section assigned (they were created purely as API-reference families).
        if hints.get("is_endpoint_family") and _is_api_reference_only_section(
            bucket.section
        ):
            continue
        # Overview/intro page is placed at the root level by the site builder —
        # adding it to a section too creates a duplicate entry in the sidebar.
        if hints.get("is_introduction_page"):
            continue
        section = bucket.section or "Architecture"
        _append_nav_slug(nav, section, bucket.slug)

    for section_name, slugs in endpoint_nav.items():
        for slug in slugs:
            _append_nav_slug(nav, section_name, slug)
            endpoint_grouped.add(slug)

    for bucket in plan.buckets:
        hints = bucket.generation_hints or {}
        if not (hints.get("is_endpoint_family") or hints.get("is_endpoint_ref")):
            continue
        if bucket.slug in endpoint_grouped:
            continue
        # Only place in API Reference if the bucket has no real domain section.
        # Feature buckets with a proper section were already placed above.
        if not _is_api_reference_only_section(bucket.section):
            continue
        _append_nav_slug(nav, "API Reference", bucket.slug)

    section_order = {section: idx for idx, section in enumerate(nav.keys())}
    reading_order = {
        section_key(name): place
        for place, name in enumerate(
            (plan.classification or {}).get("section_order") or []
        )
    }
    ordered_sections = sorted(
        nav.keys(),
        key=lambda section: _in_reading_order(
            _section_sort_key(section, primary, section_depth, section_order),
            reading_order.get(section_key(section), len(reading_order)),
        ),
    )

    plan.nav_structure = {
        section: _build_nav_items(
            nav[section], slug_to_bucket, section_depth, section_order, section
        )
        for section in ordered_sections
        if nav.get(section)
    }
    if len(plan.buckets) >= _MIN_PAGES:
        flatten_groups(plan)
    return plan


def _flatten_nav_entries(entries: list) -> list[str]:
    """Extract all slugs from mixed nav entries (strings + dict groups)."""
    slugs: list[str] = []
    for entry in entries:
        if isinstance(entry, dict):
            slugs.append(entry["parent_slug"])
            slugs.extend(entry.get("children", []))
        else:
            slugs.append(entry)
    return slugs


def _iter_nav_slugs(nav_structure: dict):
    """Yield (section, slug) pairs, flattening dict group entries transparently.

    Use this anywhere you iterate ``nav_structure.items()`` and need plain
    slug strings. Dict group entries are expanded into their parent slug
    plus each child slug, each associated with the same section.
    """
    for section, entries in nav_structure.items():
        for slug in _flatten_nav_entries(entries):
            yield section, slug


def _build_nav_items(
    slugs: list[str],
    slug_to_bucket: dict[str, DocBucket],
    section_depth: dict[str, int],
    section_order: dict[str, int],
    section: str = "",
) -> list:
    """Build hierarchical nav items from a flat slug list.

    Slugs with ``parent_slug`` set become children of their parent.
    Parents become group entries with nested children.
    Orphan slugs stay as flat string entries.
    """
    display_titles: dict[str, str] = {}
    parent_of: dict[str, list[str]] = defaultdict(list)
    is_child: set[str] = set()

    for slug in slugs:
        bucket = slug_to_bucket.get(slug)
        if not bucket:
            continue
        display_titles[slug] = _short_display_title(slug, bucket)
        parent = _top_parent(slug, slug_to_bucket, slugs)
        if parent:
            parent_of.setdefault(parent, []).append(slug)
            is_child.add(slug)

    items: list = []
    seen: set[str] = set()

    for slug in slugs:
        if slug in seen or slug in is_child:
            continue
        children = parent_of.get(slug, [])
        if children and _same_name(display_titles[slug], _section_leaf(section)):
            # The section already says it. Listing the pages directly is enough.
            seen.update([slug, *children])
            items.extend([slug, *children])
        elif children:
            seen.add(slug)
            seen.update(children)
            items.append(
                {
                    "parent_slug": slug,
                    "display_title": display_titles.get(slug, _slug_to_title(slug)),
                    "children": children,
                }
            )
        else:
            seen.add(slug)
            items.append(slug)

    if not any(isinstance(i, dict) for i in items):
        return slugs
    return items


def _top_parent(
    slug: str, slug_to_bucket: dict[str, DocBucket], slugs: list[str]
) -> str | None:
    """The page above all others in the same list. A folder has one level only."""
    top, seen = None, {slug}
    parent = slug_to_bucket[slug].parent_slug
    while parent in slug_to_bucket and parent in slugs and parent not in seen:
        top = parent
        seen.add(parent)
        parent = slug_to_bucket[parent].parent_slug
    return None if parent in seen else top


def _short_display_title(slug: str, bucket: DocBucket) -> str:
    """Return a readable display title without altering the stable slug."""
    title = bucket.title or _slug_to_title(slug)
    tokens = title.split()
    if len(tokens) <= 4:
        return title
    title = title.rstrip()
    for suffix in (" Overview", " Automation", " Pipeline", " Operations"):
        if title.endswith(suffix):
            return title[: -len(suffix)].rstrip()
    return title


def _slug_to_title(slug: str) -> str:
    if slug == "whats-changed":
        return "What's Changed"
    return slug.replace("-", " ").title()


def _merge_duplicate_setup_bucket(buckets: list[DocBucket]) -> list[DocBucket]:
    by_slug = {bucket.slug: bucket for bucket in buckets}
    canonical = by_slug.get("local-development-setup")
    legacy = by_slug.get("setup")
    if not canonical or not legacy:
        return buckets

    canonical.owned_files = list(
        dict.fromkeys(canonical.owned_files + legacy.owned_files)
    )
    canonical.owned_symbols = list(
        dict.fromkeys(canonical.owned_symbols + legacy.owned_symbols)
    )
    canonical.artifact_refs = list(
        dict.fromkeys(canonical.artifact_refs + legacy.artifact_refs)
    )
    canonical.required_sections = list(
        dict.fromkeys(canonical.required_sections + legacy.required_sections)
    )
    canonical.required_diagrams = list(
        dict.fromkeys(canonical.required_diagrams + legacy.required_diagrams)
    )
    canonical.coverage_targets = list(
        dict.fromkeys(canonical.coverage_targets + legacy.coverage_targets)
    )
    if not canonical.description.strip() and legacy.description.strip():
        canonical.description = legacy.description

    return [bucket for bucket in buckets if bucket.slug != "setup"]


def _normalize_nav_section(section: str, primary: str) -> str:
    value = (section or "").strip() or _default_section_for_primary(primary)
    top, sep, rest = value.partition(" > ")

    # Universal synonym aliases — collapse variant spellings, don't impose structure
    top = {
        "Getting Started": "Start Here",
        "API Endpoints": "API Reference",
        "API": "API Reference",
        "Database": "Data Model",
        "Data Layer": "Data Model",
        "Background Processing": "Background Jobs",
        "Async Tasks": "Background Jobs",
        "Jobs": "Background Jobs",
    }.get(top, top)

    if sep:
        if rest.strip() == top:
            return top
        return f"{top} > {rest}"
    return top


def _is_path_slug_section(section: str) -> bool:
    """Return True when the section looks like a file path cluster id."""
    value = (section or "").strip()
    if not value:
        return False
    if " > " in value or "/" in value or "\\" in value:
        return False
    lower = value.lower()
    if lower != value or "-" not in lower:
        return False
    if lower.endswith(("-ts", "-js", "-tsx", "-jsx", "-py", "-php", "-go")):
        return True
    return lower.startswith(_PATH_SECTION_PREFIXES) and lower.count("-") >= 2


def _build_endpoint_reference_nav(buckets: list[DocBucket]) -> dict[str, list[str]]:
    families = [
        bucket
        for bucket in buckets
        if (bucket.generation_hints or {}).get("is_endpoint_family")
    ]
    refs = [
        bucket
        for bucket in buckets
        if (bucket.generation_hints or {}).get("is_endpoint_ref")
    ]
    if not families and not refs:
        return {}

    families_by_slug = {bucket.slug: bucket for bucket in families}
    family_refs: dict[str, list[DocBucket]] = defaultdict(list)
    orphan_refs: list[DocBucket] = []

    for bucket in refs:
        parent_slug = bucket.parent_slug or (
            bucket.depends_on[0] if bucket.depends_on else ""
        )
        if parent_slug and parent_slug in families_by_slug:
            family_refs[parent_slug].append(bucket)
        else:
            orphan_refs.append(bucket)

    nav: dict[str, list[str]] = {}
    for family in sorted(
        families, key=lambda item: (item.priority, item.title, item.slug)
    ):
        refs_for_family = sorted(
            family_refs.get(family.slug, []),
            key=lambda item: (item.priority, item.title, item.slug),
        )
        if not refs_for_family:
            continue
        section_name = f"API Reference > {family.title}"
        nav[section_name] = [family.slug] + [bucket.slug for bucket in refs_for_family]

    if orphan_refs:
        nav["API Reference > Other"] = [
            bucket.slug
            for bucket in sorted(
                orphan_refs,
                key=lambda item: (item.priority, item.title, item.slug),
            )
        ]

    return nav


def _is_api_reference_only_section(section: str) -> bool:
    """Return True when a bucket has no meaningful domain section and belongs in API Reference.

    Buckets with a real domain section (e.g. "Order Management", "User Accounts & Identity")
    should stay there even when is_endpoint_family is True. Only buckets with no section,
    a generic placeholder, or an explicit API Reference section should fall into API Reference.
    """
    value = (section or "").strip().lower()
    return (
        not value or value in ("architecture", "") or value.startswith("api reference")
    )


def _append_nav_slug(nav: dict[str, list[str]], section: str, slug: str) -> None:
    section_list = nav.setdefault(section, [])
    if slug not in section_list:
        section_list.append(slug)


def _section_leaf(section: str) -> str:
    return section.split(" > ")[-1].strip()


def _same_name(left: str, right: str) -> bool:
    return left.lower().removesuffix(" overview") == right.lower().removesuffix(
        " overview"
    )


def _section_top(section: str) -> str:
    return section.split(" > ", 1)[0].strip()


def _default_section_for_primary(primary: str) -> str:
    if primary == "research_training":
        return "Operations"
    return "Architecture"


def _build_section_depth_map(
    buckets: list[DocBucket],
    scan: Any,
    classification: dict[str, Any],
) -> dict[str, int]:
    """Map each nav section to the minimum topology depth among its buckets.

    This lets _section_sort_key order sections by call-graph proximity to
    entry points: shallow clusters (entry-point-facing) come first, deep /
    foundational clusters come last.
    """
    tmap = getattr(scan, "topology_map", None) if scan else None
    cluster_names: dict[str, dict] = (
        classification.get("cluster_names", {}) if classification else {}
    )

    # Build section → cluster_id from classify output
    section_to_cluster: dict[str, str] = {}
    for cid, info in cluster_names.items():
        if isinstance(info, dict) and info.get("section"):
            section_to_cluster.setdefault(info["section"], cid)

    if not tmap or not tmap.clusters:
        return {}

    cluster_depth: dict[str, int] = {c.cluster_id: c.min_depth for c in tmap.clusters}

    # Build section → min_depth using the classify cluster→section mapping
    section_depth: dict[str, int] = {}
    for section, cid in section_to_cluster.items():
        depth = cluster_depth.get(cid, 999)
        top = _section_top(section)
        if top not in section_depth or depth < section_depth[top]:
            section_depth[top] = depth

    return section_depth


def _in_reading_order(key: tuple, place: int) -> tuple:
    """Put the outline's own order between the sections that are always first or last."""
    band = 0 if key[0] <= 1 else 2 if key[0] >= 990 else 1
    return (band, place if band == 1 else 0, *key)


def _section_sort_key(
    section: str,
    primary: str,
    section_depth: dict[str, int],
    section_order: dict[str, int],
) -> tuple:
    """Sort key for nav sections.

    Pins Start Here / Overview first and tail sections (Testing, CI/CD, Supporting
    Material) last. Everything in between is ordered by topology depth:
    entry-point-facing sections (depth 0-1) first, domain logic (depth 2-3) in
    the middle, foundational sections (depth 4+) at the end.
    """
    top = _section_top(section)

    _FIRST = {"Start Here": 0, "Overview": 1}
    _LAST = {
        "Testing": 997,
        "CI/CD and Release": 998,
        "CI/CD & Release": 998,
        "Development": 996,
        "Supporting Material": 999,
    }

    if top in _FIRST:
        return (_FIRST[top], section_order.get(section, 999), section)
    if top in _LAST:
        return (_LAST[top], section_order.get(section, 999), section)

    depth = section_depth.get(top, 50)
    # Three tiers derived purely from topology depth:
    #   depth 0-1 = entry-point-facing → user-facing (base 10)
    #   depth 2-3 = domain logic (base 20)
    #   depth 4+  = foundational/infrastructure (base 30)
    if depth <= 1:
        tier_base = 10
    elif depth <= 3:
        tier_base = 20
    else:
        tier_base = 30
    child_rank = 0 if section == top else 1
    return (tier_base + depth, child_rank, section_order.get(section, 999), section)
