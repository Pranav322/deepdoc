"""Work out the model settings for `deepdoc init`.

LiteLLM knows which provider serves a model, which API key that provider needs and how
large the model's context window is. The model name is therefore the only thing that
has to be asked for, plus the address of an Azure resource.
"""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from dataclasses import dataclass, field
import io
import os
from typing import Any
import warnings

import click

from .llm.litellm_compat import is_ollama_model, prepare_litellm
from .llm.token_budget import resolve_completion_capabilities

# Suggested models, best first. The first one that the installed LiteLLM knows is used,
# so that an older LiteLLM does not suggest a model it has no limits for.
_SUGGESTED_MODELS = {
    "anthropic": ("claude-sonnet-5-6", "claude-sonnet-5-5"),
    "openai": ("gpt-5.4-mini",),
    "gemini": ("gemini/gemini-3.8-flash", "gemini/gemini-2.5-flash"),
    "ollama": ("ollama/llama3.2",),
}
_KEY_VARIABLES = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "azure": "AZURE_API_KEY",
}
_ALIASES = {"google": "gemini", "claude": "anthropic"}
_AZURE_API_VERSION = "2024-02-01"
_AZURE_PLACEHOLDER = "https://<your-resource>.openai.azure.com"
_OLLAMA_URL = "http://localhost:11434"

MODEL_EXAMPLES = (
    "claude-sonnet-5-5, gpt-5.4-mini, gemini/gemini-3.8-flash, "
    "azure/<your-deployment>, ollama/llama3.2"
)


@dataclass
class ModelSettings:
    """Values for the `llm` section of the config."""

    provider: str
    model: str
    api_key_env: str = ""
    base_url: str | None = None
    api_version: str = ""
    base_model: str | None = None
    context_window_tokens: int | None = None
    # Limits as they will be used, for the summary.
    known_window: int = 0
    temperature_supported: bool = True
    missing: list[str] = field(default_factory=list)


def _provider_of(model: str) -> str:
    """Return the provider that LiteLLM would call, or "" when it cannot tell."""
    litellm = prepare_litellm()
    # LiteLLM prints a help text of its own for names it does not know.
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            return str(litellm.get_llm_provider(model)[1] or "")
        except Exception:
            return ""


def suggested_model(provider: str) -> str:
    """A good default for a provider, or "" when there is none."""
    models = _SUGGESTED_MODELS.get(provider, ())
    known = prepare_litellm().model_cost
    return next((m for m in models if m in known), models[-1] if models else "")


def provider_with_key() -> str:
    """The first common provider whose API key is already set."""
    return next(
        (name for name, variable in _KEY_VARIABLES.items() if os.environ.get(variable)),
        "",
    )


def qualify_model(model: str, provider: str = "") -> tuple[str, str]:
    """Return (provider, model name as LiteLLM expects it)."""
    model = model.strip()
    provider = _ALIASES.get(provider.strip().lower(), provider.strip().lower())
    detected = _provider_of(model)
    if provider and detected != provider:
        # A bare name, such as an Azure deployment. LiteLLM needs the prefix, unless
        # the name already says which provider it belongs to.
        if not model.startswith(f"{provider}/") and not (detected and "/" in model):
            model = f"{provider}/{model}"
            detected = _provider_of(model)
        return provider, model
    if not detected:
        raise click.UsageError(
            f"Cannot tell which provider serves {model!r}. Write it as provider/model, "
            "for example groq/llama-3.3-70b-versatile. "
            "Providers: https://docs.litellm.ai/docs/providers"
        )
    if detected == "gemini" and not model.startswith("gemini/"):
        model = f"gemini/{model}"
    return detected, model


def credentials(provider: str, model: str) -> tuple[str, list[str]]:
    """Return (API key variable, all variables that are still missing)."""
    if is_ollama_model(model):
        return "", []
    missing = list(
        prepare_litellm().validate_environment(model).get("missing_keys") or []
    )
    variable = _KEY_VARIABLES.get(provider, "")
    if not variable:
        keys = [name for name in missing if name.endswith(("_API_KEY", "_KEY"))]
        guess = f"{provider.upper().replace('-', '_')}_API_KEY"
        if len(missing) == 1 and keys:
            variable = keys[0]
        elif not missing and os.environ.get(guess):
            variable = guess
        else:
            # Several variables, as for AWS. LiteLLM reads those itself.
            return "", missing
    return variable, [] if os.environ.get(variable) else [variable]


def resolve_settings(
    model: str,
    provider: str = "",
    *,
    base_url: str | None = None,
    api_version: str | None = None,
    base_model: str | None = None,
    context_window_tokens: int | None = None,
    ask: Callable[..., Any] | None = None,
) -> ModelSettings:
    """Complete the settings for one model. ``ask`` prompts, or is None in scripts."""
    provider, model = qualify_model(model, provider)
    settings = ModelSettings(provider=provider, model=model)
    settings.api_key_env, settings.missing = credentials(provider, model)
    settings.base_url = base_url
    settings.base_model = base_model

    if provider == "azure":
        settings.base_url = base_url or os.environ.get("AZURE_API_BASE")
        if not settings.base_url and ask:
            settings.base_url = str(
                ask("Azure endpoint (Keys and Endpoint in the Azure portal)")
            ).strip()
        settings.base_url = settings.base_url or _AZURE_PLACEHOLDER
        settings.api_version = (
            api_version or os.environ.get("AZURE_API_VERSION") or _AZURE_API_VERSION
        )
    elif is_ollama_model(model):
        settings.base_url = base_url or os.environ.get("OLLAMA_API_BASE") or _OLLAMA_URL

    known = _capabilities(settings)
    if known.source == "fallback_default" and provider == "azure" and not base_model:
        # A deployment has a name of the user's own, which says nothing about limits.
        if ask:
            settings.base_model = (
                str(
                    ask(
                        "Which model does this deployment run? For example "
                        "gpt-5.4-mini (blank if unsure)",
                        default="",
                        show_default=False,
                    )
                ).strip()
                or None
            )
            known = _capabilities(settings)
    if context_window_tokens is None and known.source == "fallback_default":
        context_window_tokens = known.context_window_tokens
        if ask:
            context_window_tokens = ask(
                "LiteLLM does not know this model. Context window in tokens",
                type=click.IntRange(1024),
                default=known.context_window_tokens,
            )
        settings.known_window = 0
    else:
        settings.known_window = context_window_tokens or known.context_window_tokens
    settings.context_window_tokens = context_window_tokens
    settings.temperature_supported = _supports_temperature(
        settings.base_model or settings.model
    )
    return settings


def _capabilities(settings: ModelSettings):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return resolve_completion_capabilities(
            settings.model, {"base_model": settings.base_model}
        )


def _supports_temperature(model: str) -> bool:
    """DeepDoc cannot see this from a deployment name, and Azure rejects the value."""
    provider = _provider_of(model)
    if not provider:
        return True
    from litellm.utils import get_optional_params

    try:
        get_optional_params(
            model=model.removeprefix(f"{provider}/"),
            custom_llm_provider=provider,
            temperature=0.2,
            drop_params=False,
        )
    except Exception as exc:
        return type(exc).__name__ != "UnsupportedParamsError"
    return True


def check_connection(cfg: dict[str, Any]) -> str:
    """Send one short request. Return "" when it works, else what went wrong."""
    from .llm import LLMClient

    config = {**cfg, "llm": {**cfg["llm"], "request_timeout_seconds": 30}}
    try:
        LLMClient(config).complete("Reply with one word.", "Say ok.")
    except Exception as exc:
        message = str(exc).removeprefix("LLM request failed: ").strip()
        return message.splitlines()[0][:300] if message else type(exc).__name__
    return ""


__all__ = [
    "MODEL_EXAMPLES",
    "ModelSettings",
    "check_connection",
    "credentials",
    "provider_with_key",
    "qualify_model",
    "resolve_settings",
    "suggested_model",
]
