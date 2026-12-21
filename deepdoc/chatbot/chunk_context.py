"""Shared chunk identity, publication metadata and framework context."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from typing import Any

from ..parser.base import ParsedFile
from ..source_metadata import (
    classify_source_kind,
    infer_publication_tier,
    is_low_trust_source_kind,
)
from ..v2_models import DocPlan, RepoScan
from .linking import LinkInfo

EMPTY_LINK_INFO = LinkInfo()


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _bucket_map(plan: DocPlan) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = defaultdict(list)
    for bucket in plan.buckets:
        for rel_path in set(bucket.owned_files + bucket.artifact_refs):
            mapping[rel_path].append(bucket.slug)
    return mapping


def _bucket_tier_map(plan: DocPlan) -> dict[str, str]:
    return {bucket.slug: bucket.publication_tier for bucket in plan.buckets}


def _related_publication_tier(
    related_bucket_slugs: list[str], bucket_tiers: dict[str, str], rel_path: str
) -> str:
    if any(bucket_tiers.get(slug) == "core" for slug in related_bucket_slugs):
        return "core"
    if any(bucket_tiers.get(slug) == "supporting" for slug in related_bucket_slugs):
        return "supporting"
    return infer_publication_tier(
        [rel_path], {rel_path: classify_source_kind(rel_path)}
    )


def _trust_score(source_kind: str, publication_tier: str) -> float:
    score = 1.0
    if publication_tier == "supporting":
        score -= 0.2
    elif publication_tier == "retrieval_only":
        score -= 0.35
    if is_low_trust_source_kind(source_kind):
        score -= 0.35
    return max(0.1, score)


def _endpoint_index(scan: RepoScan) -> dict[str, list[dict[str, Any]]]:
    mapping: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for endpoint in scan.published_api_endpoints:
        for key in ("file", "handler_file", "route_file"):
            rel_path = str(endpoint.get(key, "") or "").strip()
            if rel_path and endpoint not in mapping[rel_path]:
                mapping[rel_path].append(endpoint)
    return mapping


def _framework_context_lines(
    scan: RepoScan,
    rel_path: str,
    parsed: ParsedFile | None,
    *,
    framework: str,
    endpoint_index: dict[str, list[dict[str, Any]]],
) -> list[str]:
    lines: list[str] = []
    if framework in {"django", "express", "fastify", "laravel", "falcon", "go"}:
        endpoints = endpoint_index.get(rel_path, [])
        if endpoints:
            lines.extend(_backend_framework_lines(framework, endpoints))
    if framework == "vue" and parsed:
        lines.extend(_vue_framework_lines(parsed))
    return lines[:10]


def _backend_framework_lines(
    framework: str, endpoints: list[dict[str, Any]]
) -> list[str]:
    unique_routes: list[str] = []
    middleware: list[str] = []
    request_hints: list[str] = []
    response_hints: list[str] = []
    for endpoint in endpoints[:8]:
        route = (
            f"{endpoint.get('method', '').upper()} {endpoint.get('path', '')}".strip()
        )
        handler = str(endpoint.get("handler", "") or "").strip()
        route_summary = f"{route} -> {handler}" if handler else route
        if route_summary and route_summary not in unique_routes:
            unique_routes.append(route_summary)
        for name in endpoint.get("middleware", []) or []:
            name = str(name).strip()
            if name and name not in middleware:
                middleware.append(name)
        request_body = str(endpoint.get("request_body", "") or "").strip()
        if request_body and request_body not in request_hints:
            request_hints.append(request_body)
        response_type = str(endpoint.get("response_type", "") or "").strip()
        if response_type and response_type not in response_hints:
            response_hints.append(response_type)

    lines = (
        [f"{framework} routes: " + "; ".join(unique_routes[:4])]
        if unique_routes
        else []
    )
    if middleware:
        lines.append("middleware: " + ", ".join(middleware[:6]))
    if request_hints:
        lines.append("request bodies: " + ", ".join(request_hints[:3]))
    if response_hints:
        lines.append("response types: " + ", ".join(response_hints[:3]))
    return lines


def _vue_framework_lines(parsed: ParsedFile) -> list[str]:
    names = {symbol.name for symbol in parsed.symbols}
    props: list[str] = []
    emits: list[str] = []
    runtime_signals: list[str] = []
    for symbol in parsed.symbols:
        if symbol.name == "props" and symbol.props:
            props.extend(name for name in symbol.props if name not in props)
        if symbol.name == "emit" and symbol.fields:
            emits.extend(name for name in symbol.fields if name not in emits)
        if symbol.name in {
            "router",
            "route",
            "pinia",
            "store",
            "storeRefs",
            "composables",
            "model",
            "slots",
        }:
            runtime_signals.append(symbol.name)
    if "components" in names:
        runtime_signals.append("components")
    ordered_signals = []
    for signal in runtime_signals:
        if signal not in ordered_signals:
            ordered_signals.append(signal)

    lines: list[str] = []
    if ordered_signals:
        lines.append("vue signals: " + ", ".join(ordered_signals[:8]))
    if props:
        lines.append("component props: " + ", ".join(props[:8]))
    if emits:
        lines.append("emits: " + ", ".join(emits[:8]))
    return lines
