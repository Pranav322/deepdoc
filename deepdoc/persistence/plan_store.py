"""Plan and file-map serialization (v2 bucket plans and legacy v1 plans)."""

from __future__ import annotations

from dataclasses import dataclass as _dataclass, field as _field
import json
from pathlib import Path
from typing import Any

from ..v2_models import (
    DocBucket,
    DocPlan,
    build_bucket_semantic_id,
    tracked_bucket_files,
)
from .io import (
    FILE_MAP_FILE,
    LEGACY_FILE_MAP_FILE,
    LEGACY_PLAN_FILE,
    PLAN_FILE,
    _now_iso,
    _state_dir,
    atomic_write_text,
)


@_dataclass
class DocPage:
    """Single page in the planned documentation (v1 format)."""

    title: str
    slug: str
    page_type: str
    description: str
    source_files: list[str]
    section: str = ""
    priority: int = 0
    depends_on: list[str] = _field(default_factory=list)


@_dataclass
class LegacyDocPlan:
    """Complete doc plan (v1 format)."""

    pages: list[DocPage]
    nav_structure: dict[str, list[str]]
    skipped_files: list[str]
    orphaned_files: list[str] = _field(default_factory=list)


def save_plan(plan: DocPlan | LegacyDocPlan, repo_root: Path) -> None:
    """Serialise the doc plan to .deepdoc/plan.json.

    Handles both bucket-based DocPlan and legacy DocPlan.
    Also writes the legacy .deepdoc_plan.json for updater_v2 compatibility.
    """
    state = _state_dir(repo_root)

    if hasattr(plan, "buckets"):
        data: dict[str, Any] = {
            "version": "v2_buckets",
            "generated_at": _now_iso(),
            "buckets": [_bucket_to_dict(b) for b in plan.buckets],
            "nav_structure": plan.nav_structure,
            "skipped_files": plan.skipped_files,
            "orphaned_files": plan.orphaned_files,
            "integration_candidates": plan.integration_candidates,
            "classification": plan.classification,
        }
    else:
        data = {
            "version": "v1_legacy",
            "generated_at": _now_iso(),
            "pages": [
                {
                    "title": p.title,
                    "slug": p.slug,
                    "page_type": p.page_type,
                    "description": p.description,
                    "source_files": p.source_files,
                    "section": p.section,
                    "priority": p.priority,
                    "depends_on": getattr(p, "depends_on", []),
                }
                for p in plan.pages
            ],
            "nav_structure": plan.nav_structure,
            "skipped_files": plan.skipped_files,
        }

    json_str = json.dumps(data, indent=2)
    atomic_write_text(state / PLAN_FILE, json_str)
    atomic_write_text(repo_root / LEGACY_PLAN_FILE, json_str)


def load_plan(repo_root: Path) -> DocPlan | LegacyDocPlan | None:
    """Load the saved plan. Returns DocPlan (v2) or LegacyDocPlan, or None."""
    state_file = _state_dir(repo_root) / PLAN_FILE
    legacy_file = repo_root / LEGACY_PLAN_FILE

    plan_path = (
        state_file
        if state_file.exists()
        else (legacy_file if legacy_file.exists() else None)
    )
    if not plan_path:
        return None

    try:
        data = json.loads(plan_path.read_text(encoding="utf-8"))
    except Exception:
        return None

    version = data.get("version", "v1_legacy")
    if version == "v2_buckets":
        return _load_bucket_plan(data)
    return _load_legacy_plan(data)


def _load_bucket_plan(data: dict) -> DocPlan:
    """Deserialise a v2 bucket plan."""
    buckets = [_dict_to_bucket(b) for b in data.get("buckets", [])]
    return DocPlan(
        buckets=buckets,
        nav_structure=data.get("nav_structure", {}),
        skipped_files=data.get("skipped_files", []),
        orphaned_files=data.get("orphaned_files", []),
        classification=data.get("classification", {}),
        integration_candidates=data.get("integration_candidates", []),
    )


def _load_legacy_plan(data: dict) -> LegacyDocPlan:
    """Deserialise a v1 legacy plan."""
    pages = [
        DocPage(
            title=p["title"],
            slug=p["slug"],
            page_type=p.get("page_type", "guide"),
            description=p.get("description", ""),
            source_files=p.get("source_files", []),
            section=p.get("section", ""),
            priority=p.get("priority", 0),
            depends_on=p.get("depends_on", []),
        )
        for p in data.get("pages", [])
    ]
    return LegacyDocPlan(
        pages=pages,
        nav_structure=data.get("nav_structure", {}),
        skipped_files=data.get("skipped_files", []),
    )


def _bucket_to_dict(b: DocBucket) -> dict:
    return {
        "bucket_type": b.bucket_type,
        "title": b.title,
        "slug": b.slug,
        "section": b.section,
        "description": b.description,
        "depends_on": b.depends_on,
        "owned_files": b.owned_files,
        "owned_symbols": b.owned_symbols,
        "artifact_refs": b.artifact_refs,
        "required_sections": b.required_sections,
        "required_diagrams": b.required_diagrams,
        "coverage_targets": b.coverage_targets,
        "generation_hints": b.generation_hints,
        "priority": b.priority,
        "parent_slug": b.parent_slug,
        "publication_tier": b.publication_tier,
        "source_kind_summary": b.source_kind_summary,
        "semantic_id": b.semantic_id or build_bucket_semantic_id(b),
        "origin": b.origin,
        "confidence": b.confidence,
        "evidence_anchors": b.evidence_anchors,
        "planner_schema_version": b.planner_schema_version,
    }


# Infer generation_hints from legacy bucket_type for old serialized plans
_LEGACY_TYPE_HINTS: dict[str, dict] = {
    "system": {"prompt_style": "system", "icon": "server"},
    "feature": {"prompt_style": "feature", "icon": "bolt"},
    "endpoint": {
        "is_endpoint_family": True,
        "include_endpoint_detail": True,
        "include_openapi": True,
        "prompt_style": "endpoint",
        "icon": "globe-alt",
    },
    "endpoint_ref": {
        "is_endpoint_ref": True,
        "include_endpoint_detail": True,
        "include_openapi": True,
        "prompt_style": "endpoint_ref",
        "icon": "globe-alt",
    },
    "integration": {
        "include_integration_detail": True,
        "prompt_style": "integration",
        "icon": "puzzle-piece",
    },
    "database": {
        "include_database_context": True,
        "prompt_style": "database",
        "icon": "database",
    },
}


def _dict_to_bucket(d: dict) -> DocBucket:
    hints = d.get("generation_hints", {})
    if not hints:
        legacy_type = d.get("bucket_type", "")
        hints = dict(_LEGACY_TYPE_HINTS.get(legacy_type, {}))
    return DocBucket(
        bucket_type=d.get("bucket_type", "general"),
        title=d["title"],
        slug=d["slug"],
        section=d.get("section", ""),
        description=d.get("description", ""),
        depends_on=d.get("depends_on", []),
        owned_files=d.get("owned_files", []),
        owned_symbols=d.get("owned_symbols", []),
        artifact_refs=d.get("artifact_refs", []),
        required_sections=d.get("required_sections", []),
        required_diagrams=d.get("required_diagrams", []),
        coverage_targets=d.get("coverage_targets", []),
        generation_hints=hints,
        priority=d.get("priority", 0),
        parent_slug=d.get("parent_slug"),
        publication_tier=d.get("publication_tier", "core"),
        source_kind_summary=d.get("source_kind_summary", {}),
        semantic_id=d.get("semantic_id", ""),
        origin=d.get("origin", "planner"),
        confidence=float(d.get("confidence", 1.0) or 1.0),
        evidence_anchors=d.get("evidence_anchors", []),
        planner_schema_version=d.get("planner_schema_version", "v2"),
    )


def save_file_map(plan: DocPlan | LegacyDocPlan, repo_root: Path) -> None:
    """Save file → [slug, ...] mapping for the updater."""
    mapping: dict[str, list[str]] = {}
    for page in plan.pages:
        tracked_files = (
            tracked_bucket_files(page._b)
            if hasattr(page, "_b")
            else list(page.source_files)
        )
        for src_file in tracked_files:
            mapping.setdefault(src_file, []).append(page.slug)

    json_str = json.dumps(mapping, indent=2)
    atomic_write_text(_state_dir(repo_root) / FILE_MAP_FILE, json_str)
    atomic_write_text(repo_root / LEGACY_FILE_MAP_FILE, json_str)


def load_file_map(repo_root: Path) -> dict[str, list[str]]:
    """Load the file → [slug] map. Returns empty dict if missing."""
    state_file = _state_dir(repo_root) / FILE_MAP_FILE
    legacy_file = repo_root / LEGACY_FILE_MAP_FILE
    path = (
        state_file
        if state_file.exists()
        else (legacy_file if legacy_file.exists() else None)
    )
    if not path:
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
