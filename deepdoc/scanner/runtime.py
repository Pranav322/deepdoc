"""Coordinate runtime discovery, cross-file linking and publication."""

from __future__ import annotations

from bisect import bisect_left
from pathlib import Path
from typing import Any

from ..parser.base import ParsedFile
from ..parser.registry import language_for_extension
from ..source_metadata import classify_source_kind, is_low_trust_source_kind
from .common import (
    DispatchEvidence,
    RuntimeScan,
    RuntimeScheduler,
    RuntimeTask,
)
from .runtime_detectors.go import _discover_go_runtime
from .runtime_detectors.javascript import _discover_js_runtime, _js_dispatch_evidence
from .runtime_detectors.javascript import (
    _discover_nestjs_runtime as _discover_nestjs_runtime,
)
from .runtime_detectors.php import (
    _discover_laravel_runtime,
    _php_dispatch_evidence,
    _php_runtime_target_identities,
)
from .runtime_detectors.python import (
    _discover_celery_tasks,
    _discover_django_runtime,
    _discover_python_realtime_consumers,
    _discover_python_sqs_consumers,
    _discover_schedulers,
    _python_dispatch_evidence,
)
from .runtime_detectors.python_bindings import _python_ast_trees
from .runtime_detectors.shared import (
    _dedupe_consumers,
    _dedupe_runtime_tasks,
    _dedupe_schedulers,
    _target_aliases,
)
from .utils import endpoint_owned_files

# Runtime detectors are framework-specific, so each one only sees files whose
# real language can host that framework. Without this, Python runtime code
# quoted inside a TypeScript prompt/example string became a Celery/Django
# surface, and ordinary TS idioms (`.delay(`, `.connect(`) became tasks.
PYTHON_LANGUAGES = frozenset({"python"})
JS_LANGUAGES = frozenset({"javascript", "typescript", "vue"})
PHP_LANGUAGES = frozenset({"php"})
GO_LANGUAGES = frozenset({"go"})
RUNTIME_EXCLUDED_DOC_ROLES = frozenset(
    {
        "authored_docs",
        "docs_config",
        "generated_ref",
        "ai_derived_export",
        "built_docs_site",
        "unknown_generated",
    }
)


def discover_runtime_surfaces(
    parsed_files: dict[str, ParsedFile],
    file_contents: dict[str, str],
    api_endpoints: list[dict[str, Any]] | None = None,
    source_kind_by_file: dict[str, str] | None = None,
    doc_role_by_file: dict[str, str] | None = None,
) -> RuntimeScan:
    """Detect first-class background job, scheduler, and realtime surfaces.

    Only product-trust source participates: low-trust kinds (test/fixture/
    example/generated) describe how a runtime *could* look, not what this
    product actually runs. Documentation roles are also excluded: authored
    tutorials, docs configuration, generated references, AI exports, and built
    sites can provide secondary prose context but never establish runtime facts.
    `source_kind_by_file` is the scan-wide classification
    (`RepoScan.source_kind_by_file`); when absent each path is classified with
    the same shared `classify_source_kind()` so there is no second path
    classifier.
    """
    runtime = RuntimeScan()
    kinds = source_kind_by_file or {}
    doc_roles = _runtime_doc_roles(file_contents, source_kind_by_file, doc_role_by_file)
    eligible = _eligible_contents(file_contents, source_kind_by_file, doc_roles)
    runtime.scan_stats = {
        "input_files": len(file_contents),
        "eligible_files": len(eligible),
        "low_trust_files_skipped": sum(
            bool(content)
            and is_low_trust_source_kind(kinds.get(path) or classify_source_kind(path))
            for path, content in file_contents.items()
        ),
        "empty_files_skipped": sum(not content for content in file_contents.values()),
        "document_role_files_skipped": sum(
            bool(content) and doc_roles.get(path) in RUNTIME_EXCLUDED_DOC_ROLES
            for path, content in file_contents.items()
        ),
    }
    languages = _language_index(eligible, parsed_files)
    python_files = _by_language(eligible, languages, PYTHON_LANGUAGES)
    js_files = _by_language(eligible, languages, JS_LANGUAGES)
    php_files = _by_language(eligible, languages, PHP_LANGUAGES)
    go_files = _by_language(eligible, languages, GO_LANGUAGES)

    # Python runtime facts all share one strict AST parse per source file. A
    # parse error therefore produces no Celery/Django/scheduler fact instead of
    # leaving a regex to reinterpret broken or quoted source as executable.
    python_trees = _python_ast_trees(python_files)
    (
        celery_tasks,
        celery_schedulers,
        celery_task_exports,
        celery_task_definitions,
    ) = _discover_celery_tasks(python_files, python_trees)
    runtime.tasks.extend(celery_tasks)
    runtime.schedulers.extend(celery_schedulers)
    runtime.tasks.extend(_discover_django_runtime(python_files, python_trees))
    laravel_tasks, laravel_schedulers = _discover_laravel_runtime(php_files)
    runtime.tasks.extend(laravel_tasks)
    runtime.schedulers.extend(laravel_schedulers)
    js_tasks, js_schedulers, js_consumers = _discover_js_runtime(js_files)
    runtime.tasks.extend(js_tasks)
    runtime.schedulers.extend(js_schedulers)
    runtime.realtime_consumers.extend(js_consumers)
    go_tasks, go_schedulers = _discover_go_runtime(go_files)
    runtime.tasks.extend(go_tasks)
    runtime.schedulers.extend(go_schedulers)
    runtime.schedulers.extend(_discover_schedulers(python_files, python_trees))
    runtime.realtime_consumers.extend(
        _discover_python_realtime_consumers(python_files, python_trees)
    )
    runtime.tasks.extend(_discover_python_sqs_consumers(python_files, python_trees))
    runtime.dispatch_evidence = _collect_dispatch_evidence(
        eligible,
        languages,
        celery_task_definitions,
        _php_runtime_target_identities(runtime.tasks),
        python_exported_task_names_by_path=celery_task_exports,
    )
    runtime.dispatch_evidence.extend(_scheduler_owner_evidence(runtime.schedulers))
    _link_runtime_evidence(runtime, runtime.dispatch_evidence, api_endpoints or [])
    runtime.scan_stats["link_candidate_files"] = len(
        {
            item.file_path
            for item in runtime.dispatch_evidence
            if item.relation != "scheduler_owner"
        }
    )
    runtime.tasks = _dedupe_runtime_tasks(runtime.tasks)
    runtime.schedulers = _dedupe_schedulers(runtime.schedulers)
    runtime.realtime_consumers = _dedupe_consumers(runtime.realtime_consumers)
    return runtime


def _eligible_contents(
    file_contents: dict[str, str],
    source_kind_by_file: dict[str, str] | None,
    doc_role_by_file: dict[str, str] | None = None,
) -> dict[str, str]:
    """Drop empty and low-trust files, preserving the caller's key order."""
    kinds = source_kind_by_file or {}
    doc_roles = doc_role_by_file or {}
    return {
        path: content
        for path, content in file_contents.items()
        if content
        and not is_low_trust_source_kind(kinds.get(path) or classify_source_kind(path))
        and doc_roles.get(path) not in RUNTIME_EXCLUDED_DOC_ROLES
    }


def _runtime_doc_roles(
    file_contents: dict[str, str],
    source_kind_by_file: dict[str, str] | None,
    doc_role_by_file: dict[str, str] | None,
) -> dict[str, str]:
    """Use supplied scan roles or derive the same safe roles for public callers."""
    if doc_role_by_file is not None:
        return doc_role_by_file

    from ..docs_system import classify_doc_role

    kinds = source_kind_by_file or {}
    return {
        path: role
        for path, content in file_contents.items()
        if (
            role := classify_doc_role(
                path,
                content=content,
                source_kind=kinds.get(path) or classify_source_kind(path),
            )
        )
    }


def _language_index(
    paths: dict[str, str], parsed_files: dict[str, ParsedFile]
) -> dict[str, str]:
    """Real language per file: parser verdict first, extension as fallback."""
    index: dict[str, str] = {}
    for path in paths:
        parsed = parsed_files.get(path)
        language = (getattr(parsed, "language", "") or "").lower()
        index[path] = language or language_for_extension(Path(path).suffix)
    return index


def _by_language(
    eligible: dict[str, str], languages: dict[str, str], wanted: frozenset[str]
) -> dict[str, str]:
    return {
        path: content
        for path, content in eligible.items()
        if languages.get(path) in wanted
    }


def _collect_dispatch_evidence(
    file_contents: dict[str, str],
    languages: dict[str, str],
    python_task_definitions_by_path: dict[str, set[Any]] | None = None,
    php_runtime_targets: frozenset[str] | None = None,
    *,
    python_exported_task_names_by_path: dict[str, set[str]] | None = None,
) -> list[DispatchEvidence]:
    """Collect language-structural evidence only from eligible source files."""
    evidence: list[DispatchEvidence] = []
    task_definitions = python_task_definitions_by_path or {}
    exported_task_names = python_exported_task_names_by_path or task_definitions
    for file_path, content in file_contents.items():
        language = languages.get(file_path)
        if language == "python":
            evidence.extend(
                _python_dispatch_evidence(
                    file_path, content, task_definitions, exported_task_names
                )
            )
        elif language == "php":
            evidence.extend(
                _php_dispatch_evidence(file_path, content, php_runtime_targets)
            )
        elif language in JS_LANGUAGES:
            evidence.extend(_js_dispatch_evidence(file_path, content))
    return evidence


def _ensure_scheduler_owner_keys(schedulers: list[RuntimeScheduler]) -> None:
    """Assign deterministic declaration identities before source-owner linking."""
    ordinals: dict[tuple[str, str, str, str, tuple[str, ...]], int] = {}
    for scheduler in schedulers:
        if scheduler.owner_key:
            continue
        base = (
            scheduler.file_path,
            scheduler.scheduler_type,
            scheduler.name,
            scheduler.cron,
            tuple(scheduler.invoked_targets),
        )
        ordinal = ordinals.get(base, 0) + 1
        ordinals[base] = ordinal
        scheduler.owner_key = "owner:" + "|".join(
            (
                scheduler.scheduler_type,
                scheduler.name,
                scheduler.cron,
                ",".join(scheduler.invoked_targets),
                str(ordinal),
            )
        )


def _scheduler_owner_evidence(
    schedulers: list[RuntimeScheduler],
) -> list[DispatchEvidence]:
    """Declarations themselves are bounded evidence of scheduler ownership."""
    _ensure_scheduler_owner_keys(schedulers)
    return [
        DispatchEvidence(
            file_path=scheduler.file_path,
            language="runtime",
            relation="scheduler_owner",
            target_aliases=(scheduler.owner_key,),
        )
        for scheduler in schedulers
        if scheduler.owner_key and scheduler.file_path
    ]


def _invoked_target_aliases(target: str) -> tuple[str, ...]:
    """Canonical scheduler target aliases, including dotted Celery paths."""
    aliases = list(_target_aliases(target))
    terminal = target.rsplit(".", 1)[-1]
    if terminal and terminal not in aliases:
        aliases.append(terminal)
    return tuple(aliases)


def _link_runtime_evidence(
    runtime: RuntimeScan,
    evidence: list[DispatchEvidence],
    api_endpoints: list[dict[str, Any]],
) -> None:
    """Link syntax-proven direct dispatches through bounded target indexes.

    Collection is deliberately separate: evidence must exist before a file can
    affect a runtime surface. A direct target resolving to multiple task records
    is ambiguous—not a reason to enumerate every record in that bucket.
    """
    endpoint_keys_by_file, endpoint_source_cap_rejections = (
        _published_endpoint_keys_by_file(api_endpoints)
    )
    _ensure_scheduler_owner_keys(runtime.schedulers)
    # Direct, queue, and scheduler relations are one-to-one claims. Store only
    # a unique object or an ambiguity sentinel, never a candidate bucket that a
    # producer site could enumerate. Signals intentionally retain a list because
    # their dispatch grammar explicitly means a broadcast to matching handlers.
    tasks_by_alias: dict[str, Any] = {}
    php_tasks_by_identity: dict[str, Any] = {}
    queues_by_alias: dict[str, Any] = {}
    signals_by_alias: dict[str, list[RuntimeTask] | object] = {}
    schedulers_by_target: dict[str, Any] = {}
    schedulers_by_terminal_target: dict[str, Any] = {}
    schedulers_by_generated_owner: dict[tuple[str, str], Any] = {}
    schedulers_by_legacy_owner: dict[tuple[str, str], Any] = {}
    for task in runtime.tasks:
        if task.runtime_kind.startswith("laravel_"):
            for identity in task.target_identities:
                normalized = identity.strip().lstrip("\\").lower()
                if normalized:
                    _add_exact_candidate(php_tasks_by_identity, normalized, task)
        else:
            _add_exact_candidate(tasks_by_alias, f"{task.file_path}::{task.name}", task)
            for alias in _target_aliases(task.name):
                _add_exact_candidate(tasks_by_alias, alias, task)
        for trigger in task.triggers:
            for alias in _target_aliases(trigger):
                _add_bounded_signal_candidate(signals_by_alias, alias, task)
        # Queue evidence may resolve only against an explicitly declared queue;
        # task display names are not a cross-runtime queue identity.
        if task.queue:
            _add_exact_candidate(queues_by_alias, task.queue, task)
    for scheduler in runtime.schedulers:
        _add_exact_candidate(
            schedulers_by_generated_owner,
            (scheduler.file_path, scheduler.owner_key),
            scheduler,
        )
        # Legacy hand-authored evidence resolves by display name only in its own
        # namespace. Generated owner keys can never collide with this index.
        for alias in _target_aliases(scheduler.name):
            _add_exact_candidate(
                schedulers_by_legacy_owner, (scheduler.file_path, alias), scheduler
            )
        for target in scheduler.invoked_targets:
            aliases = _invoked_target_aliases(target)
            if not aliases:
                continue
            _add_exact_candidate(schedulers_by_target, aliases[0], scheduler)
            if len(aliases) > 1:
                _add_exact_candidate(
                    schedulers_by_terminal_target, aliases[-1], scheduler
                )

    producer_sets = {id(task): set(task.producer_files) for task in runtime.tasks}
    producer_orders = {
        id(task): list(dict.fromkeys(task.producer_files)) for task in runtime.tasks
    }
    linked_endpoint_sets = {
        id(item): set(item.linked_endpoints)
        for item in [*runtime.tasks, *runtime.schedulers]
    }
    endpoint_batches_attached: set[tuple[int, str]] = set()
    producer_cap_rejections = 0
    endpoint_cap_rejections = endpoint_source_cap_rejections

    def attach_producer(task: RuntimeTask, file_path: str) -> None:
        nonlocal producer_cap_rejections
        values = producer_sets.setdefault(id(task), set())
        if file_path in values:
            return
        if len(values) >= MAX_RUNTIME_PRODUCER_FILES:
            producer_cap_rejections += 1
            return
        values.add(file_path)
        producer_orders.setdefault(id(task), []).append(file_path)

    def attach_endpoints(
        item: RuntimeTask | RuntimeScheduler,
        source_file: str,
        endpoint_keys: tuple[str, ...],
    ) -> None:
        nonlocal endpoint_cap_rejections
        if not endpoint_keys:
            return
        batch = (id(item), source_file)
        if batch in endpoint_batches_attached:
            return
        endpoint_batches_attached.add(batch)
        values = linked_endpoint_sets.setdefault(id(item), set())
        for key in endpoint_keys:
            if key in values:
                continue
            if len(values) >= MAX_RUNTIME_LINKED_ENDPOINTS:
                endpoint_cap_rejections += 1
                continue
            values.add(key)

    task_checks = 0
    scheduler_checks = 0
    signal_broadcast_edges = 0
    signal_fanout_rejections = 0
    ambiguous_task_targets = 0
    index_probes = 0
    for item in evidence:
        if item.relation == "scheduler_owner":
            endpoint_keys = endpoint_keys_by_file.get(item.file_path, ())
            if endpoint_keys:
                index_probes += 1
                owner_index = (
                    schedulers_by_generated_owner
                    if item.language == "runtime"
                    else schedulers_by_legacy_owner
                )
                scheduler = _resolve_owner_candidate(
                    owner_index, item.file_path, item.target_aliases
                )
                if scheduler is not None and scheduler is not _AMBIGUOUS:
                    scheduler_checks += 1
                    attach_endpoints(scheduler, item.file_path, endpoint_keys)
            continue
        if item.relation == "signal":
            index_probes += 1
            signal_candidates = _indexed_candidates(
                signals_by_alias, item.target_aliases
            )
            if signal_candidates is None:
                signal_fanout_rejections += 1
                continue
            endpoint_keys = endpoint_keys_by_file.get(item.file_path, ())
            for task in signal_candidates:
                task_checks += 1
                signal_broadcast_edges += 1
                attach_producer(task, item.file_path)
                if endpoint_keys:
                    attach_endpoints(task, item.file_path, endpoint_keys)
            continue
        if item.relation == "direct":
            task = (
                _resolve_php_task_candidate(php_tasks_by_identity, item.target_aliases)
                if item.language == "php"
                else _resolve_exact_candidate(tasks_by_alias, item.target_aliases)
            )
        elif item.relation == "queue":
            task = _resolve_queue_candidate(queues_by_alias, item.target_aliases)
        else:
            continue
        index_probes += 1
        if task is _AMBIGUOUS:
            ambiguous_task_targets += 1
        elif task is not None:
            task_checks += 1
            attach_producer(task, item.file_path)
            endpoint_keys = endpoint_keys_by_file.get(item.file_path, ())
            if endpoint_keys:
                attach_endpoints(task, item.file_path, endpoint_keys)

        # Schedulers are invoked by direct task targets, never by a queue name.
        if item.relation != "direct":
            continue
        endpoint_keys = endpoint_keys_by_file.get(item.file_path, ())
        if not endpoint_keys:
            continue
        index_probes += 1
        scheduler = _resolve_scheduler_candidate(
            schedulers_by_target, schedulers_by_terminal_target, item.target_aliases
        )
        if scheduler is not None and scheduler is not _AMBIGUOUS:
            scheduler_checks += 1
            attach_endpoints(scheduler, item.file_path, endpoint_keys)

    for task in runtime.tasks:
        task.producer_files = producer_orders.get(id(task), [])
        task.linked_endpoints = sorted(linked_endpoint_sets.get(id(task), set()))
    for scheduler in runtime.schedulers:
        scheduler.linked_endpoints = sorted(
            linked_endpoint_sets.get(id(scheduler), set())
        )

    runtime.scan_stats.update(
        {
            "link_evidence_count": len(evidence),
            "link_task_checks": task_checks,
            "link_scheduler_checks": scheduler_checks,
            "link_signal_broadcast_edges": signal_broadcast_edges,
            "link_signal_fanout_rejections": signal_fanout_rejections,
            "link_producer_cap_rejections": producer_cap_rejections,
            "link_endpoint_cap_rejections": endpoint_cap_rejections,
            "link_ambiguous_task_targets": ambiguous_task_targets,
            "link_index_probes": index_probes,
        }
    )


def _published_endpoint_keys_by_file(
    api_endpoints: list[dict[str, Any]],
) -> tuple[dict[str, tuple[str, ...]], int]:
    """Bounded, deterministic published endpoint keys for each owning file.

    The scan must inspect every endpoint record once, but never retain or sort an
    unbounded file-local set merely because a runtime link references that file
    repeatedly. The retained tuple matches the old lexical-first behavior.
    """
    selected_by_file: dict[str, list[str]] = {}
    source_cap_rejections = 0
    for ep in api_endpoints:
        if not ep.get("publication_ready", True):
            continue
        key = f"{str(ep.get('method', 'GET')).upper()} {ep.get('path', '')}"
        for owned in endpoint_owned_files(ep):
            selected = selected_by_file.setdefault(owned, [])
            index = bisect_left(selected, key)
            if index < len(selected) and selected[index] == key:
                continue
            if len(selected) < MAX_RUNTIME_LINKED_ENDPOINTS:
                selected.insert(index, key)
                continue
            source_cap_rejections += 1
            if index < len(selected):
                selected.insert(index, key)
                selected.pop()
    return {
        file_path: tuple(keys) for file_path, keys in selected_by_file.items()
    }, source_cap_rejections


_AMBIGUOUS = object()
_SIGNAL_FANOUT_OVERFLOW = object()

# Runtime relationship lists feed planner ownership, so they must remain bounded
# even for generated projects with many handlers or endpoint declarations.
MAX_SIGNAL_BROADCAST_FANOUT = 32
MAX_RUNTIME_PRODUCER_FILES = 64
MAX_RUNTIME_LINKED_ENDPOINTS = 64


def _add_exact_candidate(index: dict[Any, Any], key: Any, candidate: Any) -> None:
    """Record one exact candidate, degrading duplicate identities to ambiguity."""
    current = index.get(key)
    if current is None:
        index[key] = candidate
    elif current is not candidate:
        index[key] = _AMBIGUOUS


def _resolve_exact_candidate(index: dict[Any, Any], aliases: tuple[Any, ...]) -> Any:
    """Resolve primary spelling first, then a bounded unique fallback set.

    A qualified evidence spelling is authoritative when it has a direct index
    hit. Otherwise its explicit aliases may recover short-form task discovery,
    but duplicate buckets remain one sentinel lookup rather than a fan-out.
    """
    if not aliases:
        return None
    primary = index.get(aliases[0])
    if primary is _AMBIGUOUS:
        return _AMBIGUOUS
    if primary is not None:
        return primary
    fallback = None
    for alias in aliases[1:]:
        candidate = index.get(alias)
        if candidate is _AMBIGUOUS:
            return _AMBIGUOUS
        if candidate is None:
            continue
        if fallback is None:
            fallback = candidate
        elif fallback is not candidate:
            return _AMBIGUOUS
    return fallback


def _resolve_php_task_candidate(index: dict[str, Any], aliases: tuple[str, ...]) -> Any:
    """Resolve PHP direct evidence only by its parser-proven canonical FQCN."""
    if not aliases:
        return None
    return index.get(aliases[0].strip().lstrip("\\").lower())


def _resolve_queue_candidate(index: dict[str, Any], aliases: tuple[str, ...]) -> Any:
    """Resolve queue evidence by its exact primary literal only."""
    return index.get(aliases[0]) if aliases else None


def _resolve_scheduler_candidate(
    exact_index: dict[str, Any],
    terminal_index: dict[str, Any],
    aliases: tuple[str, ...],
) -> Any:
    """Resolve scheduler targets without matching qualified suffix collisions."""
    if not aliases:
        return None
    primary = aliases[0]
    candidate = exact_index.get(primary)
    if candidate is _AMBIGUOUS or candidate is not None:
        return candidate
    # A qualified producer must match the same qualified scheduled target. Only
    # an unqualified producer spelling may use a unique terminal fallback.
    if "." in primary or "\\" in primary:
        return None
    return terminal_index.get(primary)


def _add_bounded_signal_candidate(
    index: dict[str, list[RuntimeTask] | object],
    alias: str,
    task: RuntimeTask,
) -> None:
    """Retain at most the explicit broadcast fanout cap per signal alias."""
    bucket = index.get(alias)
    if bucket is _SIGNAL_FANOUT_OVERFLOW:
        return
    if bucket is None:
        index[alias] = [task]
        return
    assert isinstance(bucket, list)
    if any(item is task for item in bucket):
        return
    if len(bucket) >= MAX_SIGNAL_BROADCAST_FANOUT:
        index[alias] = _SIGNAL_FANOUT_OVERFLOW
        return
    bucket.append(task)


def _indexed_candidates(
    index: dict[str, list[Any] | object], aliases: tuple[str, ...]
) -> list[Any] | None:
    """Bounded, identity-deduplicated candidates or overflow for a broadcast."""
    candidates: list[Any] = []
    seen: set[int] = set()
    for alias in aliases:
        bucket = index.get(alias, ())
        if bucket is _SIGNAL_FANOUT_OVERFLOW:
            return None
        assert isinstance(bucket, (tuple, list))
        for item in bucket:
            if id(item) not in seen:
                seen.add(id(item))
                candidates.append(item)
                if len(candidates) > MAX_SIGNAL_BROADCAST_FANOUT:
                    return None
    return candidates


def _resolve_owner_candidate(
    index: dict[tuple[str, str], Any],
    file_path: str,
    aliases: tuple[str, ...],
) -> Any:
    """Resolve one scheduler declaration owned by the evidence source file."""
    return _resolve_exact_candidate(
        index, tuple((file_path, alias) for alias in aliases)
    )
