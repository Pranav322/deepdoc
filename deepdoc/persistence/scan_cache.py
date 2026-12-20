"""Lightweight scan cache persistence (.deepdoc/scan_cache.json)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .io import SCAN_CACHE_FILE, _now_iso, _state_dir, atomic_write_json


def _config_impact_to_dict(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        return {
            "key": item.get("key", ""),
            "kind": item.get("kind", ""),
            "file_path": item.get("file_path", ""),
            "default_value": item.get("default_value", ""),
            "related_files": list(item.get("related_files", []))[:20],
            "related_endpoints": list(item.get("related_endpoints", []))[:20],
        }
    return {
        "key": getattr(item, "key", ""),
        "kind": getattr(item, "kind", ""),
        "file_path": getattr(item, "file_path", ""),
        "default_value": getattr(item, "default_value", ""),
        "related_files": list(getattr(item, "related_files", []))[:20],
        "related_endpoints": list(getattr(item, "related_endpoints", []))[:20],
    }


def save_scan_cache(scan: Any, repo_root: Path) -> None:
    """Save a lightweight scan snapshot to .deepdoc/scan_cache.json.

    We deliberately omit: parsed_files (AST objects), file_contents (raw strings),
    and giant_file_clusters (large nested objects). Those are rebuilt cheaply on demand.
    """
    runtime_scan = getattr(scan, "runtime_scan", None)
    database_scan = getattr(getattr(scan, "artifact_scan", None), "database_scan", None)
    data = {
        "version": "v2",
        "scan_complete": True,
        "generated_at": _now_iso(),
        "total_files": scan.total_files,
        "languages": scan.languages,
        "frameworks_detected": scan.frameworks_detected,
        "entry_points": scan.entry_points,
        "config_files": scan.config_files,
        "has_openapi": scan.has_openapi,
        "openapi_paths": scan.openapi_paths,
        "file_line_counts": scan.file_line_counts,
        "api_endpoints": scan.api_endpoints,
        "source_kind_by_file": scan.source_kind_by_file,
        "file_frameworks": scan.file_frameworks,
        "service_boundaries": getattr(scan, "service_boundaries", []),
        "file_services": getattr(scan, "file_services", {}),
        "integration_summary": [
            {
                "name": i.name,
                "display_name": i.display_name,
                "description": i.description,
                "files": i.files[:20],
                "is_substantial": i.is_substantial,
                "party": getattr(i, "party", "third_party"),
            }
            for i in (scan.integration_identities or [])
        ],
        "endpoint_bundle_summary": [
            {
                "endpoint_family": b.endpoint_family,
                "methods_paths": b.methods_paths,
                "handler_file": b.handler_file,
                "handler_symbols": b.handler_symbols,
                "integration_edges": b.integration_edges,
            }
            for b in (scan.endpoint_bundles or [])
        ],
        "runtime_summary": {
            "tasks": [
                {
                    "name": t.name,
                    "file_path": t.file_path,
                    "runtime_kind": t.runtime_kind,
                    "queue": getattr(t, "queue", ""),
                    "schedule_sources": getattr(t, "schedule_sources", []),
                    "triggers": getattr(t, "triggers", []),
                    "producer_files": getattr(t, "producer_files", []),
                    "linked_endpoints": getattr(t, "linked_endpoints", []),
                }
                for t in getattr(runtime_scan, "tasks", [])[:100]
            ],
            "schedulers": [
                {
                    "name": s.name,
                    "file_path": s.file_path,
                    "scheduler_type": s.scheduler_type,
                    "cron": getattr(s, "cron", ""),
                    "invoked_targets": getattr(s, "invoked_targets", []),
                    "linked_endpoints": getattr(s, "linked_endpoints", []),
                }
                for s in getattr(runtime_scan, "schedulers", [])[:100]
            ],
            "realtime_consumers": [
                {
                    "name": c.name,
                    "file_path": c.file_path,
                    "consumer_type": c.consumer_type,
                    "routes": getattr(c, "routes", []),
                }
                for c in getattr(runtime_scan, "realtime_consumers", [])[:100]
            ],
        },
        "database_groups": [
            {
                "key": g.key,
                "label": g.label,
                "file_paths": g.file_paths,
                "model_names": g.model_names,
                "orm_frameworks": g.orm_frameworks,
                "external_refs": g.external_refs,
            }
            for g in database_scan.groups[:100]
        ]
        if database_scan
        else [],
        "config_impacts": [
            _config_impact_to_dict(item)
            for item in (getattr(scan, "config_impacts", []) or [])[:200]
        ],
        "graphql_interfaces": [
            {
                "name": g.name,
                "file_path": g.file_path,
                "kind": g.kind,
                "fields": g.fields,
                "related_types": g.related_types,
            }
            for g in (getattr(scan, "graphql_interfaces", None) or [])[:100]
        ],
        "knex_artifacts": [
            {
                "file_path": k.file_path,
                "artifact_type": k.artifact_type,
                "table_name": k.table_name,
                "columns": k.columns,
                "foreign_keys": k.foreign_keys,
                "query_patterns": k.query_patterns,
            }
            for k in (getattr(scan, "knex_artifacts", None) or [])[:100]
        ],
    }
    scan_scope = set(getattr(scan, "scan_scope", []) or [])
    if scan_scope:
        previous = load_scan_cache(repo_root)
        if not previous:
            return
        merged = dict(previous)
        merged.update(
            {
                "version": "v2",
                "scan_complete": True,
                "generated_at": data["generated_at"],
                "api_endpoints": data["api_endpoints"],
            }
        )
        for field_name in (
            "file_line_counts",
            "source_kind_by_file",
            "file_frameworks",
            "file_services",
        ):
            values = dict(previous.get(field_name) or {})
            current = data.get(field_name) or {}
            for path in scan_scope:
                if path in current:
                    values[path] = current[path]
                else:
                    values.pop(path, None)
            merged[field_name] = values
        data = merged
    atomic_write_json(_state_dir(repo_root) / SCAN_CACHE_FILE, data)


def load_scan_cache(repo_root: Path) -> dict | None:
    """Load the saved scan cache. Returns raw dict or None."""
    path = _state_dir(repo_root) / SCAN_CACHE_FILE
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
