"""Validate flow, runtime, config and integration claims against evidence."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..planner import DocBucket, RepoScan
from .evidence import AssembledEvidence

if TYPE_CHECKING:
    from .validation import ValidationResult


def check_flow_grounding(
    content: str,
    bucket: DocBucket,
    evidence: AssembledEvidence | None,
    result: ValidationResult,
) -> None:
    if not evidence or not evidence.flow_context:
        return
    if not (bucket.generation_hints or {}).get("flow_id"):
        return

    content_lower = content.lower()
    _flow_terms = (
        "call flow",
        "execution flow",
        "request flow",
        "flow diagram",
        "sequence diagram",
    )
    _effect_terms = (
        "side effect",
        "downstream effect",
        "triggers",
        "emits",
        "dispatches",
        "publishes",
    )
    if not any(t in content_lower for t in _flow_terms):
        result.missing_flow_edges.append("call_flow")
    if not any(t in content_lower for t in _effect_terms):
        result.missing_flow_entrypoints.append("side_effects")

    if result.missing_flow_edges or result.missing_flow_entrypoints:
        result.warnings.append("Missing flow sections grounded by flow context")
        # Warning-only: keyword-based flow detection misses paraphrases
        # like "kicks off" / "fans out to". See docs/validator_demotions.md.


def check_runtime_grounding(
    scan: RepoScan,
    content: str,
    bucket: DocBucket,
    evidence: AssembledEvidence | None,
    result: ValidationResult,
) -> None:
    hints = bucket.generation_hints or {}
    if (
        evidence is None
        or not evidence.runtime_context
        or not hints.get("include_runtime_context")
    ):
        return

    owned_files = set(bucket.owned_files)
    runtime_scan = getattr(scan, "runtime_scan", None)
    if runtime_scan is None:
        return

    group_kind = hints.get("runtime_group_kind", "")
    expected: list[str] = []
    for task in getattr(runtime_scan, "tasks", []) or []:
        if hints.get("is_runtime_overview"):
            expected.append(task.name)
        elif (
            group_kind == "celery"
            and getattr(task, "runtime_kind", "") == "celery"
            and task.file_path in owned_files
        ):
            expected.append(task.name)
        elif (
            group_kind == "django"
            and getattr(task, "runtime_kind", "") in {"django_command", "django_signal"}
            and task.file_path in owned_files
        ):
            expected.append(task.name)
        elif (
            group_kind == "laravel"
            and getattr(task, "runtime_kind", "").startswith("laravel_")
            and task.file_path in owned_files
        ):
            expected.append(task.name)
        elif (
            group_kind == "schedulers"
            and task.file_path in owned_files
            and getattr(task, "schedule_sources", [])
        ):
            expected.append(task.name)
        elif (
            group_kind == "workers"
            and task.file_path in owned_files
            and getattr(task, "runtime_kind", "")
            not in {"celery", "django_command", "django_signal"}
            and not getattr(task, "runtime_kind", "").startswith("laravel_")
        ):
            expected.append(task.name)

    for scheduler in getattr(runtime_scan, "schedulers", []) or []:
        if hints.get("is_runtime_overview"):
            expected.append(scheduler.name)
        elif (
            group_kind == "laravel"
            and getattr(scheduler, "scheduler_type", "") == "laravel_schedule"
            and scheduler.file_path in owned_files
        ):
            expected.append(scheduler.name)
        elif group_kind == "schedulers" and scheduler.file_path in owned_files:
            expected.append(scheduler.name)
        elif group_kind == "celery" and scheduler.file_path in owned_files:
            expected.append(scheduler.name)
        elif group_kind == "workers" and scheduler.file_path in owned_files:
            expected.append(scheduler.name)

    for consumer in getattr(runtime_scan, "realtime_consumers", []) or []:
        if hints.get("is_runtime_overview") or (
            group_kind == "realtime" and consumer.file_path in owned_files
        ):
            expected.append(consumer.name)

    expected = [item for item in dict.fromkeys(expected) if item]
    if not expected:
        return

    content_lower = content.lower()
    missing = [name for name in expected if name.lower() not in content_lower]
    if not missing:
        return

    result.missing_runtime_entities = missing[:8]
    result.warnings.append(
        f"Runtime context missing named entities: {', '.join(result.missing_runtime_entities[:4])}"
    )
    # Warning-only: runtime-entity expectations are inferred from
    # owned files, so bucket over-merge inflates this set with
    # unrelated entities. See docs/validator_demotions.md.
    _ = (missing, expected)


def check_config_grounding(
    scan: RepoScan,
    content: str,
    bucket: DocBucket,
    evidence: AssembledEvidence | None,
    result: ValidationResult,
) -> None:
    expected: list[str] = []
    if evidence and evidence.config_env_context:
        expected.extend(re.findall(r"`([A-Z][A-Z0-9_]+)`", evidence.config_env_context))

    tracked_files = set(bucket.owned_files) | set(bucket.artifact_refs)
    hints = bucket.generation_hints or {}
    for impact in getattr(scan, "config_impacts", []) or []:
        if isinstance(impact, dict):
            related_files = set(impact.get("related_files", []))
            file_path = impact.get("file_path", "")
            key = impact.get("key", "")
        else:
            related_files = set(getattr(impact, "related_files", []) or [])
            file_path = getattr(impact, "file_path", "")
            key = getattr(impact, "key", "")
        if not key:
            continue
        if (
            hints.get("is_introduction_page")
            or file_path in tracked_files
            or related_files & tracked_files
        ):
            expected.append(key)

    expected = [item for item in dict.fromkeys(expected) if item]
    if not expected:
        return

    content_lower = content.lower()
    mentioned = [key for key in expected if key.lower() in content_lower]
    if mentioned:
        return

    result.missing_config_keys = expected[:8]
    result.warnings.append(
        f"Config grounding missing key references: {', '.join(result.missing_config_keys[:4])}"
    )
    # Warning-only: config-key grounding is too coarse — Getting Started
    # pages legitimately summarise rather than enumerate every env var.
    # See docs/validator_demotions.md.
    _ = bucket


def check_integration_grounding(
    scan: RepoScan,
    content: str,
    bucket: DocBucket,
    evidence: AssembledEvidence | None,
    result: ValidationResult,
) -> None:
    if evidence is None or not evidence.integration_context:
        return

    hints = bucket.generation_hints or {}
    owned_files = set(bucket.owned_files)
    bucket_text = " ".join([bucket.title, bucket.slug, bucket.description]).lower()

    expected: list[str] = []
    all_identities: list[str] = []
    for identity in getattr(scan, "integration_identities", []) or []:
        display_name = getattr(identity, "display_name", "")
        name = getattr(identity, "name", "")
        files = set(getattr(identity, "files", []) or [])
        label = display_name or name
        if not label:
            continue
        all_identities.append(label)

        tokens = _integration_name_tokens(label)
        bucket_mentions_identity = bool(tokens) and any(
            token in bucket_text for token in tokens
        )

        if files & owned_files:
            expected.append(label)
            continue

        if not hints.get("include_integration_detail"):
            continue

        if bucket.bucket_type == "integration":
            if bucket_mentions_identity:
                expected.append(label)
        elif not hints.get("is_introduction_page") and bucket_mentions_identity:
            expected.append(label)

    if (
        not expected
        and bucket.bucket_type == "integration"
        and hints.get("include_integration_detail")
    ):
        if len(all_identities) == 1:
            expected = all_identities[:]
        else:
            expected = [
                label
                for label in all_identities
                if any(
                    token in bucket_text for token in _integration_name_tokens(label)
                )
            ]

    expected = [item for item in dict.fromkeys(expected) if item]
    if not expected:
        return

    content_lower = content.lower()

    # Use token-based partial matching: an integration name is "covered" if any
    # of its meaningful tokens appear in the content. This handles paraphrasing
    # like "Amazon Web Services" vs "AWS" or "Gupshup WhatsApp" vs "WhatsApp".
    def _is_covered(name: str) -> bool:
        if name.lower() in content_lower:
            return True
        tokens = _integration_name_tokens(name)
        return bool(tokens) and any(token in content_lower for token in tokens)

    missing = [name for name in expected if not _is_covered(name)]
    if not missing:
        return

    result.missing_integrations = missing[:8]
    result.warnings.append(
        f"Integration context missing named references: {', '.join(result.missing_integrations[:4])}"
    )
    # Warning-only: "expected integrations" are inferred from token
    # overlap between integration names and bucket text, so unrelated
    # pages get phantom requirements (e.g. a DB page expected to
    # mention Haptik Chatbot). See docs/validator_demotions.md.
    _ = (hints, expected, missing)


def _integration_name_tokens(value: str) -> list[str]:
    return [
        token for token in re.findall(r"[a-z0-9]+", value.lower()) if len(token) >= 3
    ]
