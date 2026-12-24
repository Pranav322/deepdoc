"""Generation ledger, stale-bucket detection, and safe stale-file cleanup."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re as _re
from typing import Any

from ..plan_contract import bucket_output_path, page_status
from ..v2_models import DocPlan, tracked_bucket_files
from .io import LEDGER_FILE, _now_iso, _state_dir, atomic_write_json


def save_generation_ledger(
    results: list[Any],
    repo_root: Path,
    output_dir: Path,
    file_content_hashes: dict[str, str] | None = None,
) -> None:
    """Save a per-page generation record to .deepdoc/ledger.json."""
    ledger: dict[str, Any] = {}
    existing = load_generation_ledger(repo_root)
    ledger.update(existing)

    for result in results:
        bucket = result.bucket
        is_success = result.content is not None and not result.error
        if result.content is None and not result.error and bucket.slug in ledger:
            continue  # Skipped because it is current: the existing record holds.

        # Preserve last known good record on transient failure.
        if not is_success:
            existing_record = ledger.get(bucket.slug)
            if existing_record and existing_record.get("success"):
                existing_record["last_failed_at"] = _now_iso()
                existing_record["last_error"] = result.error
                existing_record["last_failed_retries"] = getattr(result, "retries", 0)
                ledger[bucket.slug] = existing_record
                continue

        record: dict[str, Any] = {
            "slug": bucket.slug,
            "title": bucket.title,
            "bucket_type": bucket.bucket_type,
            "section": bucket.section,
            "publication_tier": getattr(bucket, "publication_tier", "core"),
            "source_kind_summary": getattr(bucket, "source_kind_summary", {}),
            "generation_hints": getattr(bucket, "generation_hints", {}),
            "doc_path": bucket_output_path(bucket),
            "success": is_success,
            "error": result.error,
            "generated_at": _now_iso(),
            "elapsed_seconds": round(result.elapsed_seconds, 2),
            "retries": getattr(result, "retries", 0),
        }

        if result.content:
            record["word_count"] = len(result.content.split())
            record["mermaid_block_count"] = len(
                _re.findall(r"```mermaid", result.content)
            )
        else:
            record["word_count"] = 0
            record["mermaid_block_count"] = 0

        if result.validation:
            record["validation"] = {
                "is_valid": result.validation.is_valid,
                "warnings": result.validation.warnings,
                "missing_sections": result.validation.missing_sections,
            }

        file_hashes: dict[str, str] = {}
        cached_hashes = file_content_hashes or {}
        for src_file in tracked_bucket_files(bucket):
            if cached_hashes.get(src_file):
                file_hashes[src_file] = cached_hashes[src_file]
                continue
            src_path = repo_root / src_file
            if src_path.exists():
                try:
                    content = src_path.read_text(encoding="utf-8", errors="replace")
                    file_hashes[src_file] = hashlib.sha256(
                        content.encode("utf-8")
                    ).hexdigest()[:16]
                except Exception:
                    pass
        record["file_hashes"] = file_hashes

        record.pop("pending", None)
        record.pop("last_failed_at", None)
        record.pop("last_error", None)
        record.pop("last_failed_retries", None)

        ledger[bucket.slug] = record

    atomic_write_json(_state_dir(repo_root) / LEDGER_FILE, ledger)


def load_generation_ledger(repo_root: Path) -> dict[str, Any]:
    """Load the generation ledger. Returns {slug: record} dict."""
    path = _state_dir(repo_root) / LEDGER_FILE
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def begin_generation(repo_root: Path) -> None:
    """Mark every recorded page as not yet written by the run that starts now.

    An interrupted run can then tell its own pages from those of an earlier run.
    """
    ledger = load_generation_ledger(repo_root)
    if ledger:
        pending = {slug: {**record, "pending": True} for slug, record in ledger.items()}
        atomic_write_json(_state_dir(repo_root) / LEDGER_FILE, pending)


def pending_pages(plan: DocPlan, repo_root: Path, output_dir: Path) -> list[str]:
    """Slugs that the last run did not write: interrupted, failed or missing."""
    ledger = load_generation_ledger(repo_root)
    pending: list[str] = []
    for bucket in plan.buckets:
        record = ledger.get(bucket.slug) or {}
        if (
            not record.get("success")
            or record.get("pending")
            or record.get("last_failed_at")
            or not (
                output_dir / (record.get("doc_path") or bucket_output_path(bucket))
            ).is_file()
        ):
            pending.append(bucket.slug)
    return sorted(pending)


def prune_generation_ledger(repo_root: Path, keep_slugs: set[str]) -> None:
    """Remove stale bucket records from the generation ledger."""
    ledger = load_generation_ledger(repo_root)
    if not ledger:
        return

    pruned = {slug: record for slug, record in ledger.items() if slug in keep_slugs}
    atomic_write_json(_state_dir(repo_root) / LEDGER_FILE, pruned)


def cleanup_stale_generated_files(
    repo_root: Path,
    output_dir: Path,
    keep_slugs: set[str],
    previous_ledger: dict[str, Any] | None = None,
    *,
    handwritten: set[Path],
) -> list[str]:
    """Delete previously generated Markdown pages that no longer belong to the plan.

    Only files tracked in the generation ledger are eligible for deletion. The ledger
    remembers paths, not files: someone may have put their own page where a generated
    one used to be, so ``handwritten`` files are never deleted.
    """
    ledger = (
        previous_ledger
        if previous_ledger is not None
        else load_generation_ledger(repo_root)
    )
    deleted: list[str] = []

    for slug, record in ledger.items():
        if slug in keep_slugs:
            continue

        doc_rel = record.get("doc_path") or _fallback_doc_path(record)
        if not doc_rel:
            continue

        doc_path = output_dir / doc_rel
        try:
            resolved = doc_path.resolve()
            output_root = output_dir.resolve()
            if output_root not in resolved.parents and resolved != output_root:
                continue
        except Exception:
            continue

        if doc_path in handwritten or resolved in handwritten:
            continue
        if doc_path.exists() and doc_path.is_file():
            doc_path.unlink()
            deleted.append(doc_rel)
            _prune_empty_parents(doc_path, output_dir)

    return deleted


def _sources_changed(bucket: Any, record: dict[str, Any], repo_root: Path) -> bool:
    """True when the page was written from other contents than its files have now."""
    recorded = record.get("file_hashes", {})
    for src_file in tracked_bucket_files(bucket):
        path = repo_root / src_file
        if not path.exists():
            if src_file in recorded:
                return True
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return True
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
        if recorded.get(src_file) != digest:
            return True
    return False


def finished_pages(plan: DocPlan, repo_root: Path, output_dir: Path) -> set[str]:
    """Pages on disk that were written from the current contents of their files."""
    ledger = load_generation_ledger(repo_root)
    pending = set(pending_pages(plan, repo_root, output_dir))
    return {
        bucket.slug
        for bucket in plan.buckets
        if bucket.slug not in pending
        and not _sources_changed(bucket, ledger[bucket.slug], repo_root)
    }


def find_stale_buckets(
    plan: DocPlan,
    repo_root: Path,
    output_dir: Path | None = None,
) -> list[str]:
    """Compare current file hashes to ledger records. Returns stale bucket slugs."""
    ledger = load_generation_ledger(repo_root)
    stale: list[str] = []

    for bucket in plan.buckets:
        slug = bucket.slug
        record = ledger.get(slug)

        if not record:
            stale.append(slug)
            continue

        if (
            not record.get("success", False)
            or record.get("pending")
            or record.get("last_failed_at")
        ):
            stale.append(slug)
            continue

        if output_dir is not None:
            doc_rel = record.get("doc_path") or _fallback_doc_path(record)
            if doc_rel:
                doc_path = output_dir / doc_rel
                if not doc_path.exists():
                    stale.append(slug)
                    continue
                if _doc_quality_requires_regeneration(doc_path, record):
                    stale.append(slug)
                    continue

        if _sources_changed(bucket, record, repo_root):
            stale.append(slug)

    return stale


def _doc_quality_requires_regeneration(doc_path: Path, record: dict[str, Any]) -> bool:
    """Return True when an existing generated page is known low-trust."""
    validation = record.get("validation") or {}
    if validation and validation.get("is_valid") is False:
        return True
    try:
        content = doc_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return True
    return bool(page_status(content))


def ledger_summary(repo_root: Path) -> dict[str, Any]:
    """Return a high-level summary of the generation ledger."""
    ledger = load_generation_ledger(repo_root)
    if not ledger:
        return {"total": 0}

    total = len(ledger)
    successful = sum(1 for r in ledger.values() if r.get("success"))
    failed = total - successful
    total_words = sum(r.get("word_count", 0) for r in ledger.values())
    total_diagrams = sum(r.get("mermaid_block_count", 0) for r in ledger.values())
    by_type: dict[str, int] = {}
    for r in ledger.values():
        bt = r.get("bucket_type", "unknown")
        by_type[bt] = by_type.get(bt, 0) + 1

    return {
        "total": total,
        "successful": successful,
        "failed": failed,
        "total_words": total_words,
        "total_diagrams": total_diagrams,
        "by_bucket_type": by_type,
    }


def _fallback_doc_path(record: dict[str, Any]) -> str | None:
    slug = record.get("slug")
    if not slug:
        return None
    hints = record.get("generation_hints", {})
    if hints.get("is_introduction_page"):
        return "index.md"
    return f"{slug}.md"


def _prune_empty_parents(path: Path, stop_at: Path) -> None:
    current = path.parent
    stop = stop_at.resolve()
    while True:
        try:
            if current.resolve() == stop:
                break
        except Exception:
            break

        try:
            current.rmdir()
        except OSError:
            break
        current = current.parent
