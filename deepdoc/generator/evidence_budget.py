"""Character limits and ordered fitting for evidence before prompt token fitting."""

from __future__ import annotations

from typing import Any

from ..llm import PromptBudget


def evidence_limits(
    cfg: dict[str, Any], prompt_budget: PromptBudget | None = None
) -> tuple[int, int]:
    """Return the total evidence and raw-source character limits.

    ``prompt_budget`` carries the limits resolved for the configured model.
    Without it only explicit config values are known.
    """
    if prompt_budget is not None:
        overhead = max(2048, int(prompt_budget.context_window_tokens * 0.15))
        return _character_limits(
            cfg, max(1024, prompt_budget.maximum_input_tokens - overhead)
        )
    llm_cfg = cfg.get("llm", {}) or {}

    def _token_value(value: Any, default: int) -> int:
        if value is None or (
            isinstance(value, str)
            and value.strip().lower() in {"", "auto", "none", "null"}
        ):
            return default
        return int(value)

    context_tokens = max(
        4096,
        _token_value(llm_cfg.get("context_window_tokens"), 128000),
    )
    output_reserve = min(
        max(
            1024,
            _token_value(llm_cfg.get("output_reserve_tokens"), 16000),
        ),
        context_tokens // 2,
    )
    safety_tokens = max(1024, context_tokens // 20)
    prompt_overhead_tokens = max(2048, int(context_tokens * 0.15))
    evidence_tokens = max(
        1024,
        context_tokens - output_reserve - safety_tokens - prompt_overhead_tokens,
    )
    return _character_limits(cfg, evidence_tokens)


def _character_limits(cfg: dict[str, Any], evidence_tokens: int) -> tuple[int, int]:
    evidence_budget_chars = evidence_tokens * 4
    configured_source_budget = cfg.get("source_context_budget")
    source_budget = min(
        int(configured_source_budget)
        if configured_source_budget is not None
        else evidence_budget_chars,
        int(evidence_budget_chars * 0.60),
    )
    return evidence_budget_chars, source_budget


def fit_contexts(
    contexts: dict[str, str], budget: int
) -> tuple[dict[str, str], list[str]]:
    """Fit all evidence categories into one deterministic character budget."""
    fitted: dict[str, str] = {}
    trimmed: list[str] = []
    remaining = budget
    for name, value in contexts.items():
        if not value:
            fitted[name] = ""
            continue
        if len(value) <= remaining:
            fitted[name] = value
            remaining -= len(value)
            continue
        fitted[name] = _truncate_at_line(value, remaining)
        trimmed.append(name)
        remaining = max(0, remaining - len(fitted[name]))
    return fitted, trimmed


def _truncate_at_line(value: str, max_chars: int) -> str:
    marker = "\n... [trimmed to model context budget]"
    if max_chars <= len(marker):
        return ""
    prefix = value[: max_chars - len(marker)]
    if "\n" in prefix:
        prefix = prefix.rsplit("\n", 1)[0]
    return prefix.rstrip() + marker
