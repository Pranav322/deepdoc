"""DeepDoc CLI — deepdoc init | generate | update | serve | deploy"""

from __future__ import annotations

import warnings

from copy import deepcopy
import json
import os
from pathlib import Path
import re
from typing import Any
import shlex
import shutil
import socket
import subprocess
import sys
import time

import click
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from . import __version__
from .config import CONFIG_FILE, DEFAULT_CONFIG, find_config, load_config, save_config
from .llm import resolve_completion_capabilities
from .output_safety import (
    assert_safe_for_generation,
    clean_owned_outputs,
    inspect_output_root,
    resolve_output_paths,
)

console = Console()
CONTEXT_SETTINGS = {
    "help_option_names": ["-h", "--help"],
    "max_content_width": 100,
}
_DEPRECATED_VERSION_WARNING_REPOS: set[Path] = set()


# ─────────────────────────────────────────────────────────────────────────────
# CLI group
# ─────────────────────────────────────────────────────────────────────────────


@click.group(context_settings=CONTEXT_SETTINGS, invoke_without_command=True)
@click.version_option(__version__, prog_name="deepdoc")
@click.pass_context
def main(ctx: click.Context) -> None:
    """
    Generate, update, preview, and deploy documentation for a repository.

    \b
    Typical workflow:
      1. deepdoc init
      2. deepdoc generate
      3. deepdoc serve
      4. deepdoc update

    Use `deepdoc <command> --help` for examples and next-step guidance.
    """
    _autoload_repo_env(Path.cwd())
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


def _find_repo_env_file(start: Path) -> Path | None:
    """Walk upward to find the nearest .env file."""
    for directory in [start, *start.parents]:
        candidate = directory / ".env"
        if candidate.exists() and candidate.is_file():
            return candidate
    return None


def _parse_env_assignment(line: str) -> tuple[str, str] | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    if stripped.startswith("export "):
        stripped = stripped[7:].strip()
    if "=" not in stripped:
        return None

    key, raw_value = stripped.split("=", 1)
    key = key.strip()
    if not key:
        return None

    raw_value = raw_value.strip()
    if not raw_value:
        return key, ""

    try:
        parts = shlex.split(raw_value, posix=True)
        if parts:
            return key, parts[0]
    except ValueError:
        pass

    if (
        len(raw_value) >= 2
        and raw_value[0] == raw_value[-1]
        and raw_value[0] in {"'", '"'}
    ):
        return key, raw_value[1:-1]
    return key, raw_value


def _autoload_repo_env(start: Path) -> Path | None:
    """Load the nearest repo .env file into process env without overriding exports."""
    env_path = _find_repo_env_file(start)
    if env_path is None:
        return None

    try:
        for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            parsed = _parse_env_assignment(line)
            if not parsed:
                continue
            key, value = parsed
            os.environ.setdefault(key, value)
    except OSError:
        return None
    return env_path


# ─────────────────────────────────────────────────────────────────────────────
# init
# ─────────────────────────────────────────────────────────────────────────────


@main.command(short_help="Create .deepdoc.yaml for the current repository.")
@click.option(
    "--name",
    default="",
    show_default=False,
    help="Project name shown in the generated docs. Defaults to the current directory name.",
)
@click.option(
    "--description",
    default="",
    show_default=False,
    help="Short project description used in config and site metadata.",
)
@click.option(
    "--provider",
    default="",
    show_default=False,
    help="LLM provider (openai, anthropic, azure, ollama, or any LiteLLM alias). Required.",
)
@click.option(
    "--model",
    default="",
    show_default=False,
    help="Model name to store in config. If omitted, DeepDoc picks a provider-specific default.",
)
@click.option(
    "--output-dir",
    default="deepdoc-docs",
    show_default=True,
    help="Directory where generated Markdown docs will be written.",
)
@click.option(
    "--site-dir",
    default="deepdoc-site",
    show_default=True,
    help="Directory where the generated Next.js site scaffold will be written.",
)
@click.option(
    "--with-chatbot",
    is_flag=True,
    help="Enable code-and-artifact chatbot scaffolding and indexing in generated repos.",
)
@click.option("--llm-max-concurrency", type=click.IntRange(1), default=None)
@click.option("--llm-rpm", type=click.IntRange(1), default=None)
@click.option("--llm-tpm", type=click.IntRange(1), default=None)
@click.option("--context-window-tokens", type=click.IntRange(1024), default=None)
def init(
    name,
    description,
    provider,
    model,
    output_dir,
    site_dir,
    with_chatbot,
    llm_max_concurrency,
    llm_rpm,
    llm_tpm,
    context_window_tokens,
):
    """Initialize DeepDoc in the current repository.

    This command creates `.deepdoc.yaml` and fills in sensible defaults for the chosen provider.

    \b
    Examples:
      deepdoc init
      deepdoc init --provider openai --model gpt-4o
      deepdoc init --provider ollama --model ollama/llama3.2
      deepdoc init --output-dir documentation
    """
    cwd = Path.cwd()

    if not provider:
        raise click.UsageError(
            "\n\n"
            "  --provider is required. Choose the LLM provider you want to use:\n\n"
            "    deepdoc init --provider openai\n"
            "    deepdoc init --provider anthropic\n"
            "    deepdoc init --provider azure\n"
            "    deepdoc init --provider ollama\n\n"
            "  Any LiteLLM-compatible provider works. See:\n"
            "    https://docs.litellm.ai/docs/providers"
        )

    if (cwd / CONFIG_FILE).exists():
        console.print(
            f"[yellow]⚠ {CONFIG_FILE} already exists. Overwrite?[/yellow] (y/N) ",
            end="",
        )
        if input().strip().lower() != "y":
            console.print("[dim]Aborted.[/dim]")
            return

    # Provider defaults
    provider_defaults = {
        "anthropic": ("claude-sonnet-4-20250514", "ANTHROPIC_API_KEY"),
        "openai": ("gpt-4o", "OPENAI_API_KEY"),
        "ollama": ("ollama/llama3.2", None),
        "azure": ("azure/gpt-4o", "AZURE_API_KEY"),
        "google": ("gemini/gemini-2.0-flash", "GEMINI_API_KEY"),
        "gemini": ("gemini/gemini-2.0-flash", "GEMINI_API_KEY"),
    }
    default_model, default_key_env = provider_defaults.get(
        provider, ("", "DEEPDOC_LLM_API_KEY")
    )
    resolved_model = model or default_model

    interactive = bool(sys.stdin.isatty())

    def _limit(value, prompt: str, default: int) -> int:
        if value is not None:
            return int(value)
        if interactive:
            return int(
                click.prompt(prompt, type=int, default=default, show_default=True)
            )
        return default

    llm_max_concurrency = _limit(
        llm_max_concurrency,
        "Maximum concurrent documentation LLM requests",
        6,
    )
    llm_rpm = _limit(llm_rpm, "Documentation LLM requests per minute", 60)
    llm_tpm = _limit(llm_tpm, "Documentation LLM tokens per minute", 250000)
    if context_window_tokens is None and interactive:
        raw_context = click.prompt(
            "Model context window in tokens (blank = auto-detect)",
            default="",
            show_default=False,
        ).strip()
        context_window_tokens = int(raw_context) if raw_context else None

    if context_window_tokens is None:
        # resolve_completion_capabilities no longer hard-fails on an unknown
        # model — it assumes a conservative default (fail-loud-but-continue).
        # For init we want that default written EXPLICITLY into the config so
        # it's visible and editable, and so generation never re-warns.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            caps = resolve_completion_capabilities(resolved_model, {})
        if caps.source == "fallback_default":
            if interactive:
                context_window_tokens = click.prompt(
                    "LiteLLM could not resolve this model. Context window in tokens",
                    type=click.IntRange(1024),
                    default=caps.context_window_tokens,
                )
            else:
                context_window_tokens = caps.context_window_tokens
                click.echo(
                    f"Note: '{resolved_model}' is unknown to LiteLLM — wrote a default "
                    f"context window of {caps.context_window_tokens} tokens to your config. "
                    "Edit llm.context_window_tokens if your model's window differs."
                )

    cfg = deepcopy(DEFAULT_CONFIG)
    cfg["project_name"] = name or cwd.name
    cfg["description"] = description
    cfg["output_dir"] = output_dir
    cfg["site_dir"] = site_dir
    cfg["llm"]["provider"] = provider
    cfg["llm"]["model"] = resolved_model
    cfg["llm"]["context_window_tokens"] = context_window_tokens
    cfg["llm"]["rate_limits"] = {
        "max_concurrency": llm_max_concurrency,
        "requests_per_minute": llm_rpm,
        "tokens_per_minute": llm_tpm,
        "adaptive_backoff": True,
    }
    if default_key_env:
        cfg["llm"]["api_key_env"] = default_key_env
    if provider == "ollama":
        cfg["llm"]["base_url"] = "http://localhost:11434"
        cfg["llm"]["api_key_env"] = ""
    if provider == "azure":
        cfg["llm"]["base_url"] = "https://<your-resource>.openai.azure.com"
        cfg["llm"]["api_version"] = "2024-02-01"
    if with_chatbot:
        from .chatbot.settings import DEFAULT_CHATBOT_CONFIG

        cfg["chatbot"] = {**DEFAULT_CHATBOT_CONFIG, "enabled": True}

    save_config(cfg, cwd / CONFIG_FILE)

    # Create .gitignore entries for generated build artifacts only. Generated
    # Markdown may be intentionally committed, so don't ignore output_dir.
    _add_gitignore_entries(
        cwd,
        [
            f"{site_dir.rstrip('/')}/out/",
            ".deepdoc/chatbot/",
            "chatbot_backend/.venv/",
            "chatbot_backend/__pycache__/",
            ".deepdoc_manifest.json",
        ],
    )

    next_steps = [
        "  1. Review config:     [bold]deepdoc config show[/bold]",
    ]
    if provider == "azure":
        next_steps.append(
            "  2. Edit [cyan].deepdoc.yaml[/cyan] and fill in Azure-specific fields:"
        )
        next_steps.append(
            "       [bold]llm.base_url[/bold]    → your Azure OpenAI endpoint URL"
        )
        next_steps.append(
            "       [bold]llm.api_version[/bold] → Azure API version (e.g. 2024-02-01)"
        )
        next_steps.append(
            "       [bold]llm.model[/bold]       → your deployment name (e.g. azure/my-gpt4o)"
        )
        next_steps.append(
            f"  3. Set your API key:  [bold]export {cfg['llm']['api_key_env']}=...[/bold]"
        )
        next_steps.append("  4. Generate docs:     [bold]deepdoc generate[/bold]")
        next_steps.append("  5. Preview locally:   [bold]deepdoc serve[/bold]")
    elif provider == "ollama":
        next_steps.append("  2. Make sure Ollama is running locally")
        next_steps.append("  3. Generate docs:     [bold]deepdoc generate[/bold]")
        next_steps.append("  4. Preview locally:   [bold]deepdoc serve[/bold]")
    else:
        key_env = cfg["llm"].get("api_key_env") or "DEEPDOC_LLM_API_KEY"
        next_steps.append(f"  2. Set your API key:  [bold]export {key_env}=...[/bold]")
        next_steps.append("  3. Generate docs:     [bold]deepdoc generate[/bold]")
        next_steps.append("  4. Preview locally:   [bold]deepdoc serve[/bold]")
    if with_chatbot:
        next_steps.append(
            "  [dim]Chatbot reuses the key above; embeddings run locally via "
            "fastembed. See the README for advanced configs.[/dim]"
        )

    console.print(
        Panel.fit(
            f"[bold green]✓ DeepDoc initialized![/bold green]\n\n"
            f"Config saved to [cyan]{CONFIG_FILE}[/cyan]\n"
            f"Docs will be generated to [cyan]{output_dir}/[/cyan]\n"
            f"Site will be generated to [cyan]{site_dir}/[/cyan]\n\n"
            f"[dim]Next steps:[/dim]\n" + "\n".join(next_steps),
            title="DeepDoc",
            border_style="green",
        )
    )


# ─────────────────────────────────────────────────────────────────────────────
# generate
# ─────────────────────────────────────────────────────────────────────────────


@main.command(short_help="Create docs for the current repository.")
@click.option(
    "--force",
    is_flag=True,
    help="Fully refresh existing DeepDoc-managed docs instead of refusing to overwrite them.",
)
@click.option(
    "--clean",
    is_flag=True,
    help="Delete exact DeepDoc-owned docs/site files and saved state, then rebuild.",
)
@click.option(
    "--yes",
    is_flag=True,
    help="Skip the confirmation prompt used by destructive actions such as --clean.",
)
@click.option(
    "--include",
    multiple=True,
    help="Restrict scanning to these glob patterns. Repeat the flag to include multiple roots.",
)
@click.option(
    "--exclude",
    multiple=True,
    help="Add extra glob patterns to exclude for this run. Repeat the flag as needed.",
)
@click.option(
    "--api/--skip-api",
    "include_api",
    default=None,
    help="Include detected API endpoint pages for this run. Use --skip-api to omit grouped API buckets and endpoint details.",
)
@click.option(
    "--deploy",
    is_flag=True,
    help="Run `deepdoc deploy` automatically after a successful generation.",
)
@click.option(
    "--strict-quality",
    is_flag=True,
    help="Fail the command when generated docs contain invalid, degraded, fallback, or stub pages.",
)
@click.option(
    "--batch-size",
    default=10,
    show_default=True,
    help="How many pages to generate per batch before pausing briefly for rate limits.",
)
@click.option(
    "--max-parallel-workers",
    default=None,
    type=int,
    help="Max concurrent LLM calls for generation, clustering, and decompose. Default: 6.",
)
@click.option(
    "--rate-limit-pause",
    default=None,
    type=float,
    help="Seconds to pause between generation batches. 0 = no pause. Default: 0.5.",
)
@click.option(
    "--docs",
    "docs_path",
    type=str,
    help="Use this repository-relative docs output directory for this run only.",
)
@click.option(
    "--site",
    "site_path",
    type=str,
    help="Use this repository-relative site output directory for this run only.",
)
def generate(
    force,
    clean,
    yes,
    include,
    exclude,
    include_api,
    deploy,
    strict_quality,
    batch_size,
    max_parallel_workers,
    rate_limit_pause,
    docs_path,
    site_path,
):
    """Generate documentation for the entire codebase.

    \b
    When to use which mode:
      deepdoc generate              First run in a repo
      deepdoc generate --force      Full refresh of existing DeepDoc docs
      deepdoc generate --clean      Remove DeepDoc-owned output + saved state, then rebuild

    \b
    Pipeline overview:
      1. Scan       Collect files, symbols, endpoints, and OpenAPI specs
      2. Plan       Build a bucket-based docs plan with the LLM
      3. Generate   Write pages batch-by-batch
      4. API Ref     Stage OpenAPI assets for the API reference page
      5. Build      Write the Next.js + Fumadocs site scaffold
    """
    cfg = deepcopy(_load_or_exit())
    repo_root = _find_repo_root()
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
    effective_force = force or clean

    if clean:
        _confirm_clean(repo_root, cfg, yes)
        _wipe_deepdoc_output(repo_root, cfg)

    paths = assert_safe_for_generation(repo_root, cfg)
    output_dir = paths.output_dir
    output_state = _inspect_output_state(repo_root, output_dir)

    if output_state["deepdoc_managed"] and not effective_force:
        raise click.ClickException(
            f"DeepDoc docs already exist in {output_dir}. "
            "Use `deepdoc update` for incremental refresh, "
            "`deepdoc generate --force` for a full refresh, "
            "or `deepdoc generate --clean --yes` to rebuild from scratch."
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

    console.print(
        Panel.fit(
            f"[bold]Generating docs for [cyan]{cfg.get('project_name') or repo_root.name}[/cyan][/bold]\n"
            f"Provider: [dim]{cfg['llm']['provider']}[/dim]  Model: [dim]{cfg['llm']['model']}[/dim]",
            border_style="blue",
        )
    )

    from .pipeline_v2 import PipelineV2

    pipeline = PipelineV2(repo_root, cfg)
    stats = pipeline.run(force=effective_force, reconcile=force and not clean)
    if cfg.get("quality", {}).get("strict"):
        blockers = _quality_stats_blockers(stats) + _deployment_quality_blockers(
            repo_root, output_dir
        )
        if blockers:
            raise click.ClickException(
                "Strict quality failed:\n- " + "\n- ".join(dict.fromkeys(blockers))
            )

    if deploy:
        ctx = click.get_current_context()
        ctx.invoke(_deploy)


# ─────────────────────────────────────────────────────────────────────────────
# clean
# ─────────────────────────────────────────────────────────────────────────────


@main.command(short_help="Remove DeepDoc config, generated output, and saved state.")
@click.option(
    "--yes",
    is_flag=True,
    help="Skip the confirmation prompt before deleting DeepDoc artifacts.",
)
def clean(yes):
    """Reset the current repository to a pre-DeepDoc state.

    This removes `.deepdoc.yaml`, exact DeepDoc-owned docs/site output, and
    saved DeepDoc state files/directories. Chatbot backend scaffolding is
    preserved because it may contain user changes.

    \b
    Examples:
      deepdoc clean
      deepdoc clean --yes
    """
    cfg_path = find_config()
    repo_root = cfg_path.parent if cfg_path else Path.cwd()
    cfg = load_config(cfg_path)
    paths = resolve_output_paths(repo_root, cfg)
    targets = _cleanup_targets(repo_root, include_config=True)
    owned_outputs = (
        inspect_output_root(repo_root, paths.output_dir, kind="output").owned_files
        | inspect_output_root(repo_root, paths.site_dir, kind="site").owned_files
    )

    if not targets and not owned_outputs:
        console.print(
            "[dim]No DeepDoc config, output, or saved state found to remove.[/dim]"
        )
        return

    _confirm_clean(repo_root, cfg, yes, include_config=True)
    _wipe_deepdoc_output(repo_root, cfg, include_config=True)

    console.print(
        "[green]✓ Removed DeepDoc config, generated output, and saved state.[/green]"
    )


# ─────────────────────────────────────────────────────────────────────────────
# update
# ─────────────────────────────────────────────────────────────────────────────


@main.command(short_help="Refresh docs after source code changes.")
@click.option(
    "--since",
    default=None,
    help="Git ref to diff against (e.g. HEAD~3, main). "
    "Defaults to the last synced commit.",
)
@click.option(
    "--deploy",
    is_flag=True,
    help="Run `deepdoc deploy` automatically after a successful update.",
)
@click.option(
    "--replan",
    is_flag=True,
    help="Force a full replan even if DeepDoc thinks an incremental update would be enough.",
)
@click.option(
    "--strict-quality",
    is_flag=True,
    help="Fail the command when docs contain invalid, degraded, fallback, or stub pages after update.",
)
def update(since, deploy, replan, strict_quality):
    """Incrementally update docs for commits newer than the last sync.

    Run `deepdoc generate` once before using this command.

    \b
    Smart update strategy:
      incremental   Regenerate only buckets affected by changed files
      targeted      Replan when new integrations or structures appear
      full replan   Used for large structural changes or when --replan is set

    The strategy is chosen automatically based on the commit diff.
    If no --since is provided, DeepDoc diffs from the commit where docs
    were last fully synced (stored in .deepdoc/state.json).
    """
    cfg = _load_or_exit()
    repo_root = _find_repo_root()
    if strict_quality:
        cfg.setdefault("quality", {})["strict"] = True

    # Resolve --since: explicit override > saved baseline
    if since is not None:
        console.print(f"[dim]Using explicit --since: {since}[/dim]")
    else:
        from .persistence_v2 import load_sync_state

        sync_state = load_sync_state(repo_root)
        if sync_state and sync_state.get("last_synced_commit"):
            since = sync_state["last_synced_commit"]
            synced_at = sync_state.get("synced_at", "unknown")[:19]
            console.print(
                f"[dim]Diffing from last sync: {since[:10]}... "
                f"(synced at {synced_at})[/dim]"
            )
        elif sync_state and sync_state.get("last_attempted_commit"):
            # A first generate that ended partial (an invalid page, a failed
            # chatbot sync) records no synced baseline, and `generate` refuses to
            # run over existing docs, so name the command that actually recovers.
            raise click.ClickException(
                "The last `deepdoc generate` finished with status "
                f"'{sync_state.get('status', 'partial')}', so there is no synced "
                "baseline to update from yet.\n"
                "Run `deepdoc generate --force` to regenerate everything, then use "
                "`deepdoc update` for later changes."
            )
        else:
            raise click.ClickException(
                "No sync baseline found. Run `deepdoc generate` first, or pass `--since <git-ref>`."
            )

    mode = cfg.get("generation_mode", "feature_buckets")
    if mode == "feature_buckets":
        from .smart_update_v2 import SmartUpdater

        updater = SmartUpdater(repo_root, cfg)
        stats = updater.update(since=since, force_replan=replan)
        pages_failed = int(stats.get("pages_failed", 0) or 0)
        chatbot_failed = bool(stats.get("chatbot_failed"))
        count = stats.get("pages_updated", 0)
        if chatbot_failed:
            raise click.ClickException(
                "Chatbot index refresh failed during update. "
                "Fix the issue reported above and re-run `deepdoc update`."
            )
        if deploy and pages_failed > 0:
            raise click.ClickException(
                "Refusing to deploy after an update with failed page work. "
                "Run `deepdoc update` again after fixing the reported issue."
            )
        if cfg.get("quality", {}).get("strict"):
            output_dir = resolve_output_paths(repo_root, cfg).output_dir
            blockers = _quality_stats_blockers(stats) + _deployment_quality_blockers(
                repo_root, output_dir
            )
            if blockers:
                raise click.ClickException(
                    "Strict quality failed:\n- " + "\n- ".join(dict.fromkeys(blockers))
                )
    else:
        console.print(
            Panel.fit(
                f"[bold]Updating docs[/bold] since [cyan]{since}[/cyan]",
                border_style="blue",
            )
        )
        from .updater_v2 import UpdaterV2

        updater = UpdaterV2(repo_root, cfg)
        count = updater.update(since=since)
        if count > 0:
            console.print(f"\n[bold green]✓ Updated {count} page(s)[/bold green]")
        else:
            console.print("[dim]Nothing to update.[/dim]")

    if deploy and count > 0:
        ctx = click.get_current_context()
        ctx.invoke(_deploy)


# ─────────────────────────────────────────────────────────────────────────────
# status
# ─────────────────────────────────────────────────────────────────────────────


@main.command(short_help="Show what DeepDoc has generated and what is stale.")
def status():
    """Show documentation generation status and stale buckets.

    \b
    Use this after `generate` or `update` to see how many pages were produced and
    whether any buckets now look out of date.
    """
    from rich.table import Table

    cfg = _load_or_exit()
    repo_root = _find_repo_root()

    from .persistence_v2 import (
        find_stale_buckets,
        ledger_summary,
        load_generation_ledger,
        load_plan,
    )

    plan = load_plan(repo_root)
    if plan is None or not hasattr(plan, "buckets"):
        console.print(
            "[yellow]No v2 bucket plan found. Run [bold]deepdoc generate[/bold] first.[/yellow]"
        )
        return

    summary = ledger_summary(repo_root)
    console.print(
        Panel.fit(
            f"[bold]Documentation Status[/bold]\n\n"
            f"  Buckets planned:   [cyan]{len(plan.buckets)}[/cyan]\n"
            f"  Pages generated:   [cyan]{summary.get('successful', 0)}[/cyan]\n"
            f"  Pages failed:      [cyan]{summary.get('failed', 0)}[/cyan]\n"
            f"  Total words:       [cyan]{summary.get('total_words', 0):,}[/cyan]\n"
            f"  Total diagrams:    [cyan]{summary.get('total_diagrams', 0)}[/cyan]\n"
            f"  By type:           [cyan]{summary.get('by_bucket_type', {})}[/cyan]",
            border_style="blue",
        )
    )

    output_dir = resolve_output_paths(repo_root, cfg).output_dir
    stale = find_stale_buckets(plan, repo_root, output_dir=output_dir)
    if stale:
        console.print(f"\n[yellow]⚠ {len(stale)} stale bucket(s):[/yellow]")
        ledger = load_generation_ledger(repo_root)
        t = Table(show_header=True, header_style="bold", box=None)
        t.add_column("Bucket", style="cyan")
        t.add_column("Type")
        t.add_column("Last generated")
        t.add_column("Words", justify="right")
        for slug in stale[:20]:
            b = next((b for b in plan.buckets if b.slug == slug), None)
            rec = ledger.get(slug, {})
            t.add_row(
                b.title if b else slug,
                b.bucket_type if b else "?",
                rec.get("generated_at", "never")[:19] if rec else "never",
                str(rec.get("word_count", 0)) if rec else "0",
            )
        console.print(t)
        console.print(
            "\n[dim]Run [bold]deepdoc update[/bold] to refresh stale pages.[/dim]"
        )
    else:
        console.print("[green]✓ All pages are up-to-date.[/green]")


# ─────────────────────────────────────────────────────────────────────────────
# benchmark
# ─────────────────────────────────────────────────────────────────────────────


@main.command(short_help="Benchmark planner quality against a gold manifest catalog.")
@click.option(
    "--catalog",
    type=click.Path(path_type=Path),
    default=None,
    help="JSON catalog containing benchmark cases with repo paths and gold expectations.",
)
@click.option(
    "--repo",
    "repo_path",
    type=click.Path(path_type=Path),
    default=None,
    help="Run a single benchmark case against this local repository path.",
)
@click.option(
    "--gold",
    type=click.Path(path_type=Path),
    default=None,
    help="Gold expectation JSON for --repo mode.",
)
@click.option(
    "--chatbot-eval",
    type=click.Path(path_type=Path),
    default=None,
    help="Optional chatbot evaluation JSON used for combined quality scorecards.",
)
@click.option(
    "--scorecard-out",
    type=click.Path(path_type=Path),
    default=None,
    help="Optional path to write a combined docs/chatbot scorecard JSON.",
)
@click.option(
    "--scorecard-label",
    default="baseline",
    show_default=True,
    help="Label stored in the generated scorecard metadata.",
)
@click.option(
    "--strict-scorecard",
    is_flag=True,
    help="Fail the command if scorecard quality gates do not pass.",
)
@click.option(
    "--generated-root",
    type=click.Path(path_type=Path),
    default=None,
    help="Evaluate generated repo outputs under this directory using `.deepdoc/` artifacts.",
)
@click.option(
    "--artifact-repo",
    "artifact_repos",
    multiple=True,
    type=click.Path(path_type=Path),
    help="Specific generated repo output path(s) to evaluate in artifact mode.",
)
@click.option(
    "--endpoint-sample-limit",
    default=80,
    show_default=True,
    type=click.IntRange(1, 2000),
    help="Maximum endpoint-derived bootstrap chatbot eval cases per repo in artifact mode.",
)
def benchmark(
    catalog: Path | None,
    repo_path: Path | None,
    gold: Path | None,
    chatbot_eval: Path | None,
    scorecard_out: Path | None,
    scorecard_label: str,
    strict_scorecard: bool,
    generated_root: Path | None,
    artifact_repos: tuple[Path, ...],
    endpoint_sample_limit: int,
) -> None:
    """Run benchmark scoring for planner/nav quality."""
    from rich.table import Table

    from .benchmark_v2 import (
        build_artifact_scorecard,
        build_quality_scorecard,
        discover_generated_repo_roots,
        load_catalog,
        load_chatbot_eval_rows,
        run_case,
        save_quality_scorecard,
    )

    artifact_mode = generated_root is not None or bool(artifact_repos)
    cfg = {} if artifact_mode else _load_or_exit()
    if artifact_mode and (catalog or repo_path or gold or chatbot_eval):
        raise click.ClickException(
            "Artifact mode cannot be combined with --catalog/--repo/--gold/--chatbot-eval."
        )

    if artifact_mode:
        targets = [path.expanduser().resolve() for path in artifact_repos]
        if generated_root is not None:
            targets.extend(
                discover_generated_repo_roots(generated_root.expanduser().resolve())
            )
        dedup_targets: list[Path] = []
        seen: set[Path] = set()
        for path in targets:
            if path not in seen:
                seen.add(path)
                dedup_targets.append(path)
        if not dedup_targets:
            raise click.ClickException(
                "No generated repos found for artifact mode. Provide --generated-root or --artifact-repo."
            )

        scorecard = build_artifact_scorecard(
            dedup_targets,
            label=scorecard_label,
            endpoint_sample_limit=endpoint_sample_limit,
        )
        out_path = scorecard_out or (
            _find_repo_root() / ".deepdoc" / "quality_scorecard_artifact.json"
        )
        save_quality_scorecard(out_path, scorecard)

        table = Table(
            title="DeepDoc Artifact Scorecard", show_header=True, header_style="bold"
        )
        table.add_column("Repo", style="cyan")
        table.add_column("Docs", justify="right")
        table.add_column("Chatbot", justify="right")
        table.add_column("Invalid", justify="right")
        table.add_column("Failed", justify="right")
        table.add_column("Eval cases", justify="right")

        for repo_snapshot in scorecard.get("repos", []):
            docs_payload = repo_snapshot.get("docs", {})
            chat_payload = repo_snapshot.get("chatbot", {})
            table.add_row(
                repo_snapshot.get("repo", "unknown"),
                f"{docs_payload.get('completeness_score', 0.0):.2f}",
                f"{chat_payload.get('bootstrap_completeness_score', 0.0):.2f}",
                str(docs_payload.get("pages_invalid", 0)),
                str(docs_payload.get("pages_failed", 0)),
                str(chat_payload.get("bootstrap_eval_cases", 0)),
            )
        console.print(table)

        gates = scorecard["overall"]["gates"]
        gate_status = "pass" if scorecard["overall"]["all_gates_pass"] else "fail"
        failing = [name for name, passed in gates.items() if not passed]
        console.print(
            Panel.fit(
                "[bold]Quality Scorecard[/bold]\n\n"
                f"  Mode:               [cyan]{scorecard.get('mode', 'artifact_proxy')}[/cyan]\n"
                f"  Label:              [cyan]{scorecard['label']}[/cyan]\n"
                f"  Docs completeness:  [cyan]{scorecard['docs']['completeness_score']:.2f}[/cyan]\n"
                f"  Chatbot completeness:[cyan]{scorecard['chatbot']['completeness_score']:.2f}[/cyan]\n"
                f"  Overall score:      [cyan]{scorecard['overall']['completeness_score']:.2f}[/cyan]\n"
                f"  Gates:              [cyan]{gate_status}[/cyan]\n"
                f"  Output:             [cyan]{out_path}[/cyan]"
                + (
                    "\n  Failing gates:      [red]" + ", ".join(failing) + "[/red]"
                    if failing
                    else ""
                ),
                border_style="magenta",
            )
        )

        if strict_scorecard and not scorecard["overall"]["all_gates_pass"]:
            raise click.ClickException(
                "Quality scorecard gates failed. Re-run after improving docs/chatbot metrics."
            )
        return

    if repo_path:
        if gold is None:
            raise click.ClickException("--gold is required when using --repo.")
        cases = [
            {
                "name": repo_path.name,
                "family": "ad_hoc",
                "repo_path": str(repo_path),
                "holdout": False,
                "gold": json.loads(gold.read_text(encoding="utf-8")),
            }
        ]
    else:
        if catalog is None:
            raise click.ClickException("Provide --catalog or use --repo with --gold.")
        cases = load_catalog(catalog)

    table = Table(title="DeepDoc Benchmarks", show_header=True, header_style="bold")
    table.add_column("Case", style="cyan")
    table.add_column("Family")
    table.add_column("Holdout")
    table.add_column("Score", justify="right")
    table.add_column("Notes")

    planner_results = []

    for case in cases:
        repo = Path(case["repo_path"]).expanduser()
        if not repo.exists():
            table.add_row(
                case["name"],
                case.get("family", "other"),
                "yes" if case.get("holdout") else "no",
                "SKIP",
                "repo missing",
            )
            continue
        result = run_case(case, cfg)
        planner_results.append(result)
        table.add_row(
            result.name,
            result.family,
            "yes" if result.holdout else "no",
            f"{result.score:.1f}",
            "; ".join(result.notes[:3]) or "ok",
        )

    console.print(table)

    if chatbot_eval is None and scorecard_out is None and not strict_scorecard:
        return

    chatbot_rows = []
    if chatbot_eval is not None:
        chatbot_rows = load_chatbot_eval_rows(chatbot_eval)
        console.print(
            f"[dim]Loaded {len(chatbot_rows)} chatbot eval case(s) from {chatbot_eval}[/dim]"
        )

    scorecard = build_quality_scorecard(
        planner_results=planner_results,
        chatbot_results=chatbot_rows,
        label=scorecard_label,
    )
    out_path = scorecard_out or (
        _find_repo_root() / ".deepdoc" / "quality_scorecard.json"
    )
    save_quality_scorecard(out_path, scorecard)

    gates = scorecard["overall"]["gates"]
    docs_score = scorecard["docs"]["completeness_score"]
    chatbot_score = scorecard["chatbot"]["completeness_score"]
    overall_score = scorecard["overall"]["completeness_score"]
    gate_status = "pass" if scorecard["overall"]["all_gates_pass"] else "fail"
    failing = [name for name, passed in gates.items() if not passed]

    console.print(
        Panel.fit(
            "[bold]Quality Scorecard[/bold]\n\n"
            f"  Label:              [cyan]{scorecard['label']}[/cyan]\n"
            f"  Docs completeness:  [cyan]{docs_score:.2f}[/cyan]\n"
            f"  Chatbot completeness:[cyan]{chatbot_score:.2f}[/cyan]\n"
            f"  Overall score:      [cyan]{overall_score:.2f}[/cyan]\n"
            f"  Gates:              [cyan]{gate_status}[/cyan]\n"
            f"  Output:             [cyan]{out_path}[/cyan]"
            + (
                "\n  Failing gates:      [red]" + ", ".join(failing) + "[/red]"
                if failing
                else ""
            ),
            border_style="magenta",
        )
    )

    if strict_scorecard and not scorecard["overall"]["all_gates_pass"]:
        raise click.ClickException(
            "Quality scorecard gates failed. Re-run after improving docs/chatbot metrics."
        )


# ─────────────────────────────────────────────────────────────────────────────
# performance
# ─────────────────────────────────────────────────────────────────────────────


@main.command(short_help="Show timing, token, retry, and I/O metrics for recent runs.")
def performance() -> None:
    """Show the latest local DeepDoc performance record."""
    from .telemetry import load_performance_runs

    repo_root = _find_repo_root()
    runs = load_performance_runs(repo_root)
    if not runs:
        console.print(
            "[dim]No performance history found. Run [bold]deepdoc generate[/bold] "
            "or [bold]deepdoc update[/bold] first.[/dim]"
        )
        return

    latest = runs[-1]
    previous = runs[-2] if len(runs) > 1 else None
    total_seconds = float(latest.get("total_seconds", 0.0) or 0.0)
    comparison = ""
    if previous:
        previous_seconds = float(previous.get("total_seconds", 0.0) or 0.0)
        if previous_seconds > 0:
            delta = ((total_seconds - previous_seconds) / previous_seconds) * 100.0
            comparison = f" ({delta:+.1f}% vs previous)"

    console.print(
        Panel.fit(
            "[bold]DeepDoc Performance[/bold]\n\n"
            f"  Command:  [cyan]{latest.get('command', 'unknown')}[/cyan]\n"
            f"  Status:   [cyan]{latest.get('status', 'unknown')}[/cyan]\n"
            f"  Started:  [cyan]{latest.get('started_at', 'unknown')}[/cyan]\n"
            f"  Duration: [cyan]{total_seconds:.2f}s{comparison}[/cyan]",
            border_style="blue",
        )
    )

    spans = latest.get("spans", {}) or {}
    if spans:
        table = Table(title="Phase Timings", show_header=True, header_style="bold")
        table.add_column("Phase", style="cyan")
        table.add_column("Seconds", justify="right")
        table.add_column("Share", justify="right")
        table.add_column("Calls", justify="right")
        for name, payload in sorted(
            spans.items(),
            key=lambda item: -float(item[1].get("duration_seconds", 0.0)),
        ):
            duration = float(payload.get("duration_seconds", 0.0) or 0.0)
            share = (duration / total_seconds * 100.0) if total_seconds else 0.0
            table.add_row(
                name,
                f"{duration:.2f}",
                f"{share:.1f}%",
                str(payload.get("count", 0)),
            )
        console.print(table)

    llm_calls = latest.get("llm_calls", []) or []
    if llm_calls:
        prompt_tokens = sum(
            int(call.get("prompt_tokens", 0) or 0) for call in llm_calls
        )
        completion_tokens = sum(
            int(call.get("completion_tokens", 0) or 0) for call in llm_calls
        )
        model_seconds = sum(
            float(call.get("duration_seconds", 0.0) or 0.0) for call in llm_calls
        )
        failed = sum(call.get("status") == "failed" for call in llm_calls)
        console.print(
            Panel.fit(
                "[bold]LLM Usage[/bold]\n\n"
                f"  Calls:             [cyan]{len(llm_calls)}[/cyan]\n"
                f"  Model wait:        [cyan]{model_seconds:.2f}s[/cyan]\n"
                f"  Prompt tokens:     [cyan]{prompt_tokens:,}[/cyan]\n"
                f"  Completion tokens: [cyan]{completion_tokens:,}[/cyan]\n"
                f"  Failed calls:      [cyan]{failed}[/cyan]",
                border_style="magenta",
            )
        )

    counters = latest.get("counters", {}) or {}
    if counters:
        table = Table(title="Counters", show_header=True, header_style="bold")
        table.add_column("Metric", style="cyan")
        table.add_column("Value", justify="right")
        for name, value in sorted(counters.items()):
            rendered = f"{value:,.2f}" if isinstance(value, float) else f"{value:,}"
            table.add_row(name, rendered)
        console.print(table)


# ─────────────────────────────────────────────────────────────────────────────
# serve
# ─────────────────────────────────────────────────────────────────────────────


@main.command(short_help="Serve the generated docs locally with live reload.")
@click.option(
    "--port",
    default=3000,
    show_default=True,
    help="Port to bind the Next.js development server to.",
)
def serve(port):
    """Preview the generated docs locally with live reload.

    \b
    Run `deepdoc generate` first so the Next.js site scaffold and docs exist.
    Requires Node.js >=18: https://nodejs.org
    """
    cfg = _load_or_exit()
    repo_root = _find_repo_root()
    paths = resolve_output_paths(repo_root, cfg)
    site_dir = paths.site_dir

    # Re-apply .deepdoc.yaml before starting Next, so config edits show up on
    # the next `serve` without regenerating any docs. This also rebuilds the
    # scaffold from the saved plan when site_dir is missing entirely — site
    # directories are usually gitignored, so a fresh clone has the docs and the
    # plan but no site, and that is recoverable without any LLM call. Must run
    # before _ensure_node_modules, which decides whether to reinstall from the
    # package.json this rewrites.
    _resync_site_from_config(repo_root, paths.output_dir, site_dir, cfg)

    pkg_json = site_dir / "package.json"
    if not pkg_json.exists():
        console.print(
            f"[red]{site_dir.name}/package.json not found and no saved plan to rebuild it from. "
            f"Run [bold]deepdoc generate[/bold] first.[/red]"
        )
        sys.exit(1)

    _ensure_node_installed()
    _ensure_node_modules(site_dir)

    preview_url = f"http://localhost:{port}"
    console.print(
        f"[bold]Serving docs at [link={preview_url}]{preview_url}[/link][/bold]"
    )
    console.print("[dim]Press Ctrl+C to stop.[/dim]\n")

    try:
        backend_proc = None
        if cfg.get("chatbot", {}).get("enabled"):
            backend_proc, _ = _start_chatbot_backend(repo_root, cfg, port)

        import threading
        import webbrowser

        def _open_browser():
            import time

            time.sleep(3)
            webbrowser.open(preview_url)

        threading.Thread(target=_open_browser, daemon=True).start()

        subprocess.run(
            ["npx", "next", "dev", "--port", str(port)],
            cwd=str(site_dir),
        )
    except KeyboardInterrupt:
        pass
    except FileNotFoundError:
        console.print(
            "[red]npx not found. Install Node.js >=18 from [bold]https://nodejs.org[/bold][/red]"
        )
        sys.exit(1)
    finally:
        if "backend_proc" in locals() and backend_proc is not None:
            backend_proc.terminate()
            try:
                backend_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                backend_proc.kill()


# ─────────────────────────────────────────────────────────────────────────────
# deploy
# ─────────────────────────────────────────────────────────────────────────────


@main.command("deploy", short_help="Deploy the generated docs.")
@click.option(
    "--allow-invalid",
    is_flag=True,
    help=(
        "Build the site even when some pages are marked invalid or stub (the default "
        "unless `quality.strict: true` is set). Overrides `quality.strict`. Failed pages "
        "still block."
    ),
)
def _deploy(allow_invalid):
    """Deploy the generated documentation.

    \b
    Next.js builds a static HTML site:
      1. Run `deepdoc deploy`
      2. Publish `<site_dir>/out/` to any static host
    Requires Node.js >=18: https://nodejs.org
    """
    cfg = _load_or_exit()
    repo_root = _find_repo_root()
    paths = resolve_output_paths(repo_root, cfg)
    site_dir = paths.site_dir
    output_dir = paths.output_dir

    # Rebuild the scaffold from the saved plan first, so a missing site_dir
    # (they are usually gitignored) does not force a full regeneration.
    _resync_site_from_config(repo_root, output_dir, site_dir, cfg)

    pkg_json = site_dir / "package.json"
    if not pkg_json.exists():
        console.print(
            f"[red]{site_dir.name}/package.json not found and no saved plan to rebuild it from. "
            f"Run [bold]deepdoc generate[/bold] first.[/red]"
        )
        sys.exit(1)

    # Flagged (invalid/stub) pages only block when the repo opted in with
    # `quality.strict: true`. By default they are published with a warning, so a
    # false positive from the claim validator never costs someone their whole site.
    strict = bool(cfg.get("quality", {}).get("strict")) and not allow_invalid
    blockers = _deployment_quality_blockers(
        repo_root, output_dir, allow_invalid=not strict
    )
    if blockers:
        raise click.ClickException(
            "Refusing to deploy docs with unresolved quality issues:\n- "
            + "\n- ".join(blockers)
            + "\nRegenerate with `deepdoc generate --force` (docs already exist, so plain "
            "`deepdoc generate` refuses), then deploy again."
            + (
                " Or pass `--allow-invalid` to publish pages marked invalid or stub anyway."
                if strict
                else ""
            )
        )
    if not strict:
        for warning in _deployment_quality_soft_issues(repo_root, output_dir):
            console.print(f"[yellow]Publishing anyway: {warning}[/yellow]")

    _ensure_node_installed()
    _ensure_node_modules(site_dir)

    console.print(
        Panel.fit(
            "[bold]Next.js Deployment:[/bold]\n\n"
            "1. [bold cyan]Static build:[/bold cyan]\n"
            "   Run: [bold]deepdoc deploy[/bold]\n"
            f"   Publish [bold]{site_dir.name}/out/[/bold] to any static host\n\n"
            "2. [bold cyan]Suggested hosts:[/bold cyan]\n"
            "   Vercel, Netlify, GitHub Pages, Cloudflare Pages, or any CDN/static server",
            title="Deploy",
            border_style="green",
        )
    )
    if cfg.get("chatbot", {}).get("enabled"):
        console.print(
            "[yellow]Chatbot mode is enabled.[/yellow] Deploy [bold]chatbot_backend/[/bold] "
            "separately on an internal Python host and point [bold]chatbot.backend.base_url[/bold] at it."
        )

    # Run the static build
    console.print("\n[dim]Running static build...[/dim]")
    try:
        build_result = subprocess.run(
            ["npx", "next", "build"],
            cwd=str(site_dir),
            capture_output=False,
        )
        if build_result.returncode == 0:
            console.print(
                f"[bold green]✓ Build complete! Static files are in {site_dir.name}/out/[/bold green]"
            )
        else:
            # Must actually fail the process — a caller (CI, the hosted
            # runner) relies on the exit code to detect a broken build, and
            # silently returning 0 here hid the real `next build` error
            # behind a much less useful "generated site output was not produced" message.
            raise click.ClickException(
                "next build failed — see the output above for the real error."
            )
    except FileNotFoundError:
        console.print(
            "[red]npx not found. Install Node.js >=18 from [bold]https://nodejs.org[/bold][/red]"
        )
        sys.exit(1)


def _ensure_node_installed() -> None:
    """Verify Node.js >=18 is available."""
    try:
        result = subprocess.run(
            ["node", "--version"], capture_output=True, text=True, timeout=5
        )
        version = result.stdout.strip().lstrip("v")
        major = int(version.split(".")[0]) if version else 0
        if major < 18:
            raise click.ClickException(
                f"Node.js >=18 is required (found {version}). "
                "Download it from https://nodejs.org"
            )
    except FileNotFoundError:
        raise click.ClickException(
            "Node.js not found. Install Node.js >=18 from https://nodejs.org"
        )


# Written fresh on every build; comparing them would report a change every run.
_VOLATILE_SITE_CONFIG_KEYS = frozenset({"generated_at", "commit_sha"})


def _read_site_config(site_dir) -> dict:
    from pathlib import Path

    path = Path(site_dir) / "deepdoc.config.json"
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _resync_site_from_config(repo_root, output_dir, site_dir, cfg) -> None:
    """Rebuild the site's config and scaffold from .deepdoc.yaml + the saved plan.

    Reads ``.deepdoc/plan.json`` rather than re-planning, so this makes no LLM
    calls and performs no repository scan. That is what lets a user edit
    ``.deepdoc.yaml`` and see the change on the next ``deepdoc serve`` without
    regenerating any Markdown.
    """
    from .persistence_v2 import load_plan
    from .site.builder import build_next_from_plan

    plan = load_plan(repo_root)
    if plan is None:
        console.print(
            "[yellow]No saved plan in .deepdoc/ — serving the site as it was generated. "
            "Run [bold]deepdoc generate[/bold] to enable config-only updates.[/yellow]"
        )
        return
    if not hasattr(plan, "nav_structure"):
        # A v1 LegacyDocPlan carries no nav structure, so the site builder
        # cannot rebuild from it. Serve what is on disk rather than fail.
        console.print(
            "[yellow]Saved plan predates the current format — serving the site as generated. "
            "Run [bold]deepdoc generate[/bold] to enable config-only updates.[/yellow]"
        )
        return

    before = _read_site_config(site_dir)
    try:
        build_next_from_plan(
            repo_root,
            output_dir,
            cfg,
            plan,
            has_openapi=(output_dir / "api.md").exists(),
        )
    except Exception as exc:
        # Never block a preview because the config could not be re-applied.
        console.print(
            f"[yellow]Could not re-apply .deepdoc.yaml ({exc}). Serving the existing site.[/yellow]"
        )
        return

    _report_site_config_changes(before, _read_site_config(site_dir))


def _report_site_config_changes(before: dict, after: dict) -> None:
    """Print the settings that changed since the site was last written."""
    if not before:
        return
    changed = [
        key
        for key in sorted(set(before) | set(after))
        if key not in _VOLATILE_SITE_CONFIG_KEYS and before.get(key) != after.get(key)
    ]
    if not changed:
        return
    console.print(
        "[green]Applied .deepdoc.yaml changes[/green] "
        "[dim](no regeneration, no LLM calls):[/dim] " + ", ".join(changed)
    )


def _ensure_node_modules(site_dir) -> None:
    """Run npm install when node_modules is missing or package.json changed.

    The builder rewrites every template file (package.json included) on each
    run, so a dependency bump must trigger a reinstall. ``shutil.copy2``
    preserves the source mtime, which makes timestamp comparison unreliable —
    compare a content hash instead.
    """
    import hashlib
    from pathlib import Path

    site_dir = Path(site_dir)
    pkg = site_dir / "package.json"
    stamp = site_dir / "node_modules" / ".deepdoc-pkg-sha"
    want = hashlib.sha256(pkg.read_bytes()).hexdigest() if pkg.exists() else ""

    try:
        if stamp.exists() and stamp.read_text().strip() == want:
            return
    except OSError:
        pass

    console.print("[dim]Installing npm dependencies…[/dim]")
    result = subprocess.run(["npm", "install"], cwd=str(site_dir))
    if result.returncode != 0:
        raise click.ClickException(
            "npm install failed. Check your Node.js installation."
        )
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(want)
    except OSError:
        # A missing stamp only costs a redundant reinstall next run.
        pass


# ─────────────────────────────────────────────────────────────────────────────
# config show
# ─────────────────────────────────────────────────────────────────────────────


@main.group(
    "config",
    context_settings=CONTEXT_SETTINGS,
    invoke_without_command=True,
    short_help="Show or edit `.deepdoc.yaml` values.",
)
@click.pass_context
def config_cmd(ctx: click.Context) -> None:
    """Inspect or update `.deepdoc.yaml` without opening the file manually.

    \b
    Examples:
      deepdoc config show
      deepdoc config set llm.model claude-3-5-sonnet-20241022
      deepdoc config set llm.provider openai
      deepdoc config set output_dir documentation
    """
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@config_cmd.command("show", short_help="Print the current merged config.")
def config_show() -> None:
    """Print the current DeepDoc config in a readable table."""
    cfg_path = find_config()
    if cfg_path is None:
        console.print(
            "[red]No .deepdoc.yaml found. Run [bold]deepdoc init[/bold] first.[/red]"
        )
        sys.exit(1)

    cfg = load_config(cfg_path)
    table = Table(title="DeepDoc Config", show_header=True, header_style="bold")
    table.add_column("Key", style="cyan")
    table.add_column("Value")
    _flatten_config(cfg, "", table)
    console.print(table)


@config_cmd.command("set", short_help="Update one config value by key path.")
@click.argument("key_path", metavar="KEY.PATH")
@click.argument("value", nargs=-1, metavar="VALUE")
def config_set(key_path: str, value: tuple[str, ...]) -> None:
    """Update one config value.

    \b
    Examples:
      deepdoc config set llm.provider openai
      deepdoc config set llm.model gpt-4o
      deepdoc config set output_dir documentation
      deepdoc config set exclude tests/**,dist/**,build/**
    """
    if not value:
        raise click.UsageError(
            "Please provide a value. Example: deepdoc config set llm.model gpt-4o"
        )

    cfg_path = find_config()
    if cfg_path is None:
        console.print(
            "[red]No .deepdoc.yaml found. Run [bold]deepdoc init[/bold] first.[/red]"
        )
        sys.exit(1)

    cfg = load_config(cfg_path)
    resolved_value = " ".join(value)
    _set_nested(cfg, key_path.split("."), resolved_value)
    save_config(cfg, cfg_path)
    console.print(f"[green]✓ Set [cyan]{key_path}[/cyan] = {resolved_value}[/green]")


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _load_or_exit() -> dict:
    cfg_path = find_config()
    if cfg_path is None:
        console.print(
            "[red]No .deepdoc.yaml found. Run [bold]deepdoc init[/bold] first.[/red]"
        )
        sys.exit(1)
    cfg = load_config(cfg_path)
    _warn_if_deprecated_generated_version(cfg, cfg_path.parent)
    return cfg


def _warn_if_deprecated_generated_version(cfg: dict, repo_root: Path) -> None:
    warning_cfg = (
        cfg.get("compatibility", {}).get("deprecated_version_warning", {})
        if isinstance(cfg.get("compatibility"), dict)
        else {}
    )
    if not warning_cfg.get("enabled", True):
        return

    generated_version = _detect_generated_deepdoc_version(
        repo_root, resolve_output_paths(repo_root, cfg).output_dir
    )
    if generated_version is None:
        return

    # Warn when the docs were generated by a different major version of the CLI.
    # Minor/patch bumps are backwards-compatible — no need to nag.
    gen_major = _version_tuple(generated_version)[0]
    cli_major = _version_tuple(__version__)[0]
    if gen_major >= cli_major:
        return

    resolved_root = repo_root.resolve()
    if resolved_root in _DEPRECATED_VERSION_WARNING_REPOS:
        return
    _DEPRECATED_VERSION_WARNING_REPOS.add(resolved_root)

    console.print(
        Panel.fit(
            "[bold yellow]Docs need regeneration[/bold yellow]\n\n"
            f"Your docs were generated with DeepDoc [bold]{generated_version}[/bold] "
            f"but the current CLI is [bold]{__version__}[/bold] (different major version).\n"
            "Run the following to bring them up to date:\n\n"
            "[bold]deepdoc generate[/bold]\n\n"
            "To disable this warning: set "
            "`compatibility.deprecated_version_warning.enabled: false` in `.deepdoc.yaml`.",
            border_style="yellow",
        )
    )


def _detect_generated_deepdoc_version(repo_root: Path, output_dir: Path) -> str | None:
    candidates = [output_dir]
    docs_dir = repo_root / "docs"
    if docs_dir != output_dir:
        candidates.append(docs_dir)

    for directory in candidates:
        if not directory.exists():
            continue
        for doc_path in sorted(directory.rglob("*.md")):
            try:
                content = doc_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            match = re.search(
                r"^deepdoc_generated_version:\s*[\"']?([^\"'\n]+)[\"']?\s*$",
                content,
                flags=re.MULTILINE,
            )
            if match:
                return match.group(1).strip()
    return None


def _version_tuple(value: str) -> tuple[int, int, int]:
    parts = [int(part) for part in re.findall(r"\d+", value)[:3]]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def _find_repo_root() -> Path:
    """Find the directory containing .deepdoc.yaml."""
    cfg_path = find_config()
    return cfg_path.parent if cfg_path else Path.cwd()


def _inspect_output_state(repo_root: Path, output_dir: Path) -> dict[str, bool]:
    inspection = inspect_output_root(repo_root, output_dir, kind="output")
    return {
        "has_files": output_dir.exists() and any(output_dir.iterdir()),
        "deepdoc_managed": inspection.state == "deepdoc_only",
    }


def _cleanup_targets(repo_root: Path, include_config: bool = False) -> list[Path]:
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


def _confirm_clean(
    repo_root: Path,
    cfg: dict[str, Any],
    yes: bool,
    include_config: bool = False,
) -> None:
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
        str(path) for path in _cleanup_targets(repo_root, include_config=include_config)
    ]
    target_text = ", ".join(targets) if targets else "DeepDoc state"
    summary = (
        f"This will remove {len(owned)} DeepDoc-owned output file(s) and "
        f"state in {target_text}. "
        f"It will preserve {len(preserved)} unowned/tracked file(s)."
    )
    if not click.confirm(
        summary + " Continue?",
        default=False,
    ):
        raise click.Abort()


def _wipe_deepdoc_output(
    repo_root: Path,
    cfg: dict[str, Any],
    include_config: bool = False,
) -> None:
    clean_owned_outputs(repo_root, cfg)
    for path in _cleanup_targets(repo_root, include_config=include_config):
        if path.is_dir():
            shutil.rmtree(path)
            continue
        path.unlink()


def _add_gitignore_entries(repo_root: Path, entries: list[str]) -> None:
    gitignore = repo_root / ".gitignore"
    if gitignore.exists():
        existing = gitignore.read_text(encoding="utf-8")
    else:
        existing = ""
    new_entries = [e for e in entries if e not in existing]
    if new_entries:
        with open(gitignore, "a") as f:
            f.write("\n# DeepDoc\n")
            for e in new_entries:
                f.write(f"{e}\n")


def _deployment_quality_issues(
    repo_root: Path, output_dir: Path
) -> tuple[list[str], list[str]]:
    """Return (hard, soft) deploy issues. Soft = invalid/stub pages."""
    hard: list[str] = []
    soft: list[str] = []

    quality_path = repo_root / ".deepdoc" / "generation_quality.json"
    if quality_path.exists():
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
            if 'deepdoc_status: "invalid"' in content:
                invalid_pages.append(doc_path.stem)
            if "stub: true" in content:
                stub_pages.append(doc_path.stem)
        if invalid_pages:
            soft.append("invalid docs present: " + ", ".join(invalid_pages[:8]))
        if stub_pages:
            soft.append("stub docs present: " + ", ".join(stub_pages[:8]))

    return hard, soft


def _deployment_quality_blockers(
    repo_root: Path, output_dir: Path, *, allow_invalid: bool = False
) -> list[str]:
    hard, soft = _deployment_quality_issues(repo_root, output_dir)
    return hard if allow_invalid else hard + soft


def _deployment_quality_soft_issues(repo_root: Path, output_dir: Path) -> list[str]:
    return _deployment_quality_issues(repo_root, output_dir)[1]


def _quality_stats_blockers(stats: dict[str, Any]) -> list[str]:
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


def _start_chatbot_backend(
    repo_root: Path,
    cfg: dict,
    frontend_port: int,
) -> tuple[subprocess.Popen | None, str]:
    import threading

    from .chatbot.scaffold import scaffold_chatbot_backend
    from .chatbot.settings import (
        chatbot_backend_port,
        chatbot_should_start_local_backend,
        configured_chatbot_backend_base_url,
    )

    configured_url = configured_chatbot_backend_base_url(cfg)
    if configured_url and not chatbot_should_start_local_backend(cfg):
        console.print(
            f"[dim]Using configured chatbot backend at {configured_url}[/dim]"
        )
        return None, configured_url

    scaffold_chatbot_backend(repo_root, cfg)

    backend_dir = repo_root / "chatbot_backend"
    if not (backend_dir / "app.py").exists():
        console.print(
            "[yellow]⚠ Chatbot backend scaffold missing; continuing without chat.[/yellow]"
        )
        return None, configured_url

    preferred_port = chatbot_backend_port(cfg, repo_root)
    port = _find_available_loopback_port(preferred_port)
    if port != preferred_port:
        console.print(
            f"[yellow]⚠ Chatbot backend port {preferred_port} is busy; using {port} instead.[/yellow]"
        )

    backend_url = f"http://127.0.0.1:{port}"
    console.print(f"[dim]Starting chatbot backend on http://127.0.0.1:{port}[/dim]")
    backend_env = os.environ.copy()
    backend_env["DEEPDOC_CHATBOT_PREVIEW_PORT"] = str(frontend_port)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "chatbot_backend.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=str(repo_root),
        env=backend_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )

    def _stream_stderr(process: subprocess.Popen) -> None:
        """Continuously read stderr and print to console."""
        try:
            for line in iter(process.stderr.readline, ""):
                if line.strip():
                    console.print(f"[dim][chatbot] {line.rstrip()}[/dim]")
                if process.poll() is not None:
                    break
        except (ValueError, OSError):
            pass
        if process.poll() is not None and process.returncode != 0:
            console.print("[yellow]⚠ Chatbot backend exited unexpectedly.[/yellow]")

    stderr_thread = threading.Thread(target=_stream_stderr, args=(proc,), daemon=True)
    stderr_thread.start()

    time.sleep(2)
    if proc.poll() is not None:
        console.print(
            "[yellow]⚠ Chatbot backend failed to start; docs will still serve.[/yellow]"
        )
        return None, configured_url
    return proc, backend_url


def _find_available_loopback_port(preferred_port: int) -> int:
    for candidate in range(preferred_port, preferred_port + 20):
        if _is_loopback_port_available(candidate):
            return candidate

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _is_loopback_port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _flatten_config(cfg: dict, prefix: str, table) -> None:
    for k, v in cfg.items():
        key = f"{prefix}{k}" if not prefix else f"{prefix}.{k}"
        if isinstance(v, dict):
            _flatten_config(v, key, table)
        elif isinstance(v, list):
            table.add_row(key, ", ".join(str(i) for i in v) or "[dim](empty)[/dim]")
        else:
            table.add_row(key, str(v) if v is not None else "[dim]null[/dim]")


def _lookup_default(keys: list[str]) -> Any:
    """Return the default value for a key path from DEFAULT_CONFIG, or None if not found."""
    node: Any = DEFAULT_CONFIG
    for key in keys:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


# Config subtrees whose keys are user-defined, so an unknown key there is
# legitimate rather than a typo.
_OPEN_CONFIG_MAPS: tuple[tuple[str, ...], ...] = (
    ("endpoint_groups",),
    ("site", "theme", "tokens", "light"),
    ("site", "theme", "tokens", "dark"),
    ("site", "nav", "rename"),
    ("site", "labels"),
)


def _known_config_key(keys: list[str]) -> bool:
    """True when a dotted config path exists in DEFAULT_CONFIG.

    Guards `config set`, which writes to disk: without this, a misspelled key is
    silently created and persisted, and the user is left wondering why the
    setting does nothing.
    """
    if any(part.startswith("_") for part in keys):
        return True  # internal runtime flags
    if any(tuple(keys[: len(prefix)]) == prefix for prefix in _OPEN_CONFIG_MAPS):
        return True
    node: Any = DEFAULT_CONFIG
    for key in keys:
        if not isinstance(node, dict) or key not in node:
            return False
        node = node[key]
    return True


def _flat_config_keys(node: Any = None, prefix: str = "") -> list[str]:
    """Every dotted leaf path in DEFAULT_CONFIG, for suggestions."""
    node = DEFAULT_CONFIG if node is None else node
    paths: list[str] = []
    for key, value in node.items():
        path = f"{prefix}{key}"
        paths.append(path)
        if isinstance(value, dict) and value:
            paths.extend(_flat_config_keys(value, f"{path}."))
    return paths


def _set_nested(d: dict, keys: list[str], value: str) -> None:
    if not _known_config_key(keys):
        import difflib

        dotted = ".".join(keys)
        close = difflib.get_close_matches(dotted, _flat_config_keys(), n=3, cutoff=0.5)
        hint = f"\n\nDid you mean:\n  " + "\n  ".join(close) if close else ""
        raise click.ClickException(
            f"Unknown config key: {dotted}{hint}\n\n"
            "Run `deepdoc config show` to see every available key."
        )
    for key in keys[:-1]:
        d = d.setdefault(key, {})
    last = keys[-1]
    # Type coercion: prefer the existing value's type; fall back to DEFAULT_CONFIG type
    existing = d.get(last)
    if existing is None:
        existing = _lookup_default(keys)
    if isinstance(existing, bool):
        d[last] = value.lower() in ("true", "1", "yes")
    elif isinstance(existing, int):
        d[last] = int(value)
    elif isinstance(existing, list):
        d[last] = [v.strip() for v in value.split(",")]
    else:
        d[last] = value


if __name__ == "__main__":
    main()
