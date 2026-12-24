"""CLI workflow helpers isolated from Click command registration.

Accept command inputs explicitly so helpers can run without importing cli.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
from typing import Any, Callable

import click

from .config import CONFIG_FILE
from .persistence_v2 import (
    load_generation_ledger,
    load_plan,
    load_sync_state,
    pending_pages,
    unfinished_commit,
)
from .plan_contract import bucket_output_path, page_status
from .output_safety import (
    clean_owned_outputs,
    inspect_output_root,
    record_output_ownership,
    resolve_output_paths,
)


def prepare_generate_config(
    cfg: dict[str, Any],
    *,
    docs_path: str | None,
    site_path: str | None,
    deploy: bool,
    include: tuple[str, ...],
    exclude: tuple[str, ...],
    include_api: bool | None,
    batch_size: int,
    max_parallel_workers: int | None,
    rate_limit_pause: float | None,
    strict_quality: bool,
) -> dict[str, Any]:
    """Apply generate CLI overrides and validate incompatible flag combinations."""
    if docs_path is not None:
        cfg["output_dir"] = docs_path
    if site_path is not None:
        cfg["site_dir"] = site_path
    if docs_path is not None or site_path is not None:
        cfg["_deepdoc_explicit_output_paths"] = True
    if deploy and (docs_path is not None or site_path is not None):
        raise click.ClickException(
            "--deploy cannot be combined with one-run --docs/--site overrides. "
            "Persist the paths with `deepdoc config set` before deploying."
        )
    if include:
        cfg["include"] = list(include)
    if exclude:
        cfg["exclude"] = cfg.get("exclude", []) + list(exclude)
    if include_api is not None:
        cfg["include_endpoint_pages"] = include_api
    cfg["batch_size"] = batch_size
    if max_parallel_workers is not None:
        cfg["max_parallel_workers"] = max_parallel_workers
    if rate_limit_pause is not None:
        cfg["rate_limit_pause"] = rate_limit_pause
    if strict_quality:
        cfg.setdefault("quality", {})["strict"] = True
    return cfg


def resolve_update_baseline(
    repo_root: Path,
    since: str | None,
    *,
    load_sync_state_fn: Callable[[Path], dict[str, Any] | None],
) -> tuple[str, str]:
    """Resolve the git ref for `deepdoc update` and return (since_ref, status_line)."""
    if since is not None:
        return since, f"[dim]Using explicit --since: {since}[/dim]"

    sync_state = load_sync_state_fn(repo_root)
    if sync_state and sync_state.get("last_synced_commit"):
        resolved = sync_state["last_synced_commit"]
        synced_at = sync_state.get("synced_at", "unknown")[:19]
        return (
            resolved,
            f"[dim]Diffing from last sync: {resolved[:10]}... "
            f"(synced at {synced_at})[/dim]",
        )
    if sync_state and sync_state.get("last_attempted_commit"):
        raise click.ClickException(
            "The last `deepdoc generate` finished with status "
            f"'{sync_state.get('status', 'partial')}', so there is no synced "
            "baseline to update from yet.\n"
            "Run `deepdoc generate` to finish the remaining pages, then use "
            "`deepdoc update` for later changes."
        )
    raise click.ClickException(
        "No sync baseline found. Run `deepdoc generate` first, or pass `--since <git-ref>`."
    )


def inspect_output_state(repo_root: Path, output_dir: Path) -> dict[str, bool]:
    """Summarize whether an output directory contains files or is DeepDoc-managed."""
    inspection = inspect_output_root(repo_root, output_dir, kind="output")
    return {
        "has_files": output_dir.exists() and any(output_dir.iterdir()),
        "deepdoc_managed": bool(inspection.owned_files),
    }


def unfinished_pages(repo_root: Path, output_dir: Path) -> list[str] | None:
    """Pages still owed by an unfinished full run, or None when there is no such run.

    The list is empty when every page is written but a later step, such as the
    chatbot index, failed.
    """
    if not unfinished_commit(load_sync_state(repo_root)):
        return None
    plan = load_plan(repo_root)
    if plan is None or not getattr(plan, "buckets", None):
        return None
    return pending_pages(plan, repo_root, output_dir)


def fail_on_failed_pages(stats: dict[str, Any], *, retry_command: str) -> None:
    """Exit with an error that names the pages that could not be written."""
    failed = list(stats.get("failed_slugs") or [])
    count = max(len(failed), int(stats.get("pages_failed", 0) or 0))
    if not count:
        return
    names = ", ".join(failed[:10]) + (" and more" if len(failed) > 10 else "")
    raise click.ClickException(
        f"{count} page(s) failed" + (f": {names}" if names else "") + ".\n"
        f"Finished pages are saved. Run `{retry_command}` to retry only what is missing."
    )


def cleanup_targets(repo_root: Path, include_config: bool = False) -> list[Path]:
    """List existing DeepDoc state paths eligible for cleanup."""
    targets: list[Path] = []
    for path in (
        repo_root / ".deepdoc",
        repo_root / ".deepdoc_plan.json",
        repo_root / ".deepdoc_file_map.json",
    ):
        if path.exists():
            targets.append(path)

    if include_config:
        cfg_path = repo_root / CONFIG_FILE
        if cfg_path.exists():
            targets.append(cfg_path)

    return targets


def confirm_clean(
    repo_root: Path,
    cfg: dict[str, Any],
    yes: bool,
    include_config: bool = False,
) -> None:
    """Confirm destructive removal of DeepDoc-owned outputs and state."""
    if yes:
        return

    paths = resolve_output_paths(repo_root, cfg)
    output_inspection = inspect_output_root(repo_root, paths.output_dir, kind="output")
    site_inspection = inspect_output_root(repo_root, paths.site_dir, kind="site")
    owned = output_inspection.owned_files | site_inspection.owned_files
    preserved = (
        output_inspection.unmanaged_files
        | output_inspection.tracked_files
        | site_inspection.unmanaged_files
        | site_inspection.tracked_files
    )
    targets = [
        str(path) for path in cleanup_targets(repo_root, include_config=include_config)
    ]
    target_text = ", ".join(targets) if targets else "DeepDoc state"
    summary = (
        f"This will remove {len(owned)} DeepDoc-owned output file(s) and "
        f"state in {target_text}. "
        f"It will preserve {len(preserved)} unowned/tracked file(s)."
    )
    if not click.confirm(summary + " Continue?", default=False):
        raise click.Abort()


def wipe_deepdoc_output(
    repo_root: Path,
    cfg: dict[str, Any],
    include_config: bool = False,
) -> None:
    """Remove only DeepDoc-owned outputs and state paths."""
    paths = resolve_output_paths(repo_root, cfg)
    clean_owned_outputs(repo_root, cfg)
    for path in cleanup_targets(repo_root, include_config=include_config):
        if path.is_dir():
            shutil.rmtree(path)
            continue
        path.unlink()
    if not include_config and (paths.output_dir.exists() or paths.site_dir.exists()):
        # The directories stay DeepDoc's own. Without this, files left in them
        # would make the rebuild refuse to start.
        record_output_ownership(repo_root, paths, output_files=set(), site_files=set())


def _is_stub(page: Path) -> bool:
    return page_status(page.read_text(encoding="utf-8", errors="replace")) == "stub"


def deployment_quality_issues(
    repo_root: Path, output_dir: Path
) -> tuple[list[str], list[str]]:
    """Return (hard, soft) deploy issues. Soft = invalid/stub pages."""
    hard: list[str] = []
    soft: list[str] = []

    quality_path = repo_root / ".deepdoc" / "generation_quality.json"
    plan = load_plan(repo_root)
    if plan is not None and getattr(plan, "buckets", None):
        # The quality file describes the last full run. An update may have repaired
        # its pages since, so look at the pages themselves.
        ledger = load_generation_ledger(repo_root)
        for slug in pending_pages(plan, repo_root, output_dir):
            bucket = next(b for b in plan.buckets if b.slug == slug)
            page = output_dir / bucket_output_path(bucket)
            record = ledger.get(slug) or {}
            if not page.is_file() and record.get("success"):
                # Deleted by hand after it was written. The sidebar leaves it out.
                message = f"{slug} was deleted; `deepdoc update` restores it"
                (hard if bucket_output_path(bucket) == "index.md" else soft).append(
                    message
                )
            elif page.is_file() and not _is_stub(page):
                soft.append(f"{slug} could not be refreshed and shows an older version")
            else:
                hard.append(f"page failed to generate: {slug}")
    elif quality_path.exists():
        try:
            payload = json.loads(quality_path.read_text(encoding="utf-8"))
        except Exception:
            payload = {}
        pages_failed = int(payload.get("pages_failed", 0) or 0)
        pages_invalid = int(payload.get("pages_invalid", 0) or 0)
        if pages_failed:
            hard.append(f"generation has {pages_failed} failed page(s)")
        if pages_invalid:
            soft.append(f"generation has {pages_invalid} invalid page(s)")

    if output_dir.exists():
        invalid_pages: list[str] = []
        stub_pages: list[str] = []
        for doc_path in sorted(output_dir.rglob("*.md")):
            try:
                content = doc_path.read_text(encoding="utf-8")
            except Exception:
                continue
            status = page_status(content)
            if status == "invalid":
                invalid_pages.append(doc_path.stem)
            if status == "stub":
                stub_pages.append(doc_path.stem)
        if invalid_pages:
            soft.append("invalid docs present: " + ", ".join(invalid_pages[:8]))
        if stub_pages:
            soft.append("stub docs present: " + ", ".join(stub_pages[:8]))

    return hard, soft


def deployment_quality_blockers(
    repo_root: Path, output_dir: Path, *, allow_invalid: bool = False
) -> list[str]:
    """Return blocking quality issues for deployment or strict checks."""
    hard, soft = deployment_quality_issues(repo_root, output_dir)
    return hard if allow_invalid else hard + soft


def deployment_quality_soft_issues(repo_root: Path, output_dir: Path) -> list[str]:
    """Return non-blocking (soft) quality warnings for deployment."""
    return deployment_quality_issues(repo_root, output_dir)[1]


def quality_stats_blockers(stats: dict[str, Any]) -> list[str]:
    """Return strict-quality blockers derived from pipeline/update stats."""
    blockers: list[str] = []
    pages_failed = int(stats.get("pages_failed", 0) or 0)
    pages_invalid = int(stats.get("pages_invalid", 0) or 0)
    pages_degraded = int(stats.get("pages_degraded", 0) or 0)
    if pages_failed:
        blockers.append(f"{pages_failed} page(s) failed")
    if pages_invalid:
        blockers.append(f"{pages_invalid} page(s) invalid")
    if pages_degraded:
        blockers.append(f"{pages_degraded} page(s) degraded")
    if stats.get("chatbot_failed") or stats.get("chatbot_error"):
        blockers.append("chatbot index refresh failed")
    return blockers
