"""Compatibility helpers for LiteLLM integration."""

from __future__ import annotations

from typing import Any

_PATCH_ATTR = "_deepdoc_none_safe_api_base_patch"


def patch_litellm_logging(litellm_logging: Any) -> None:
    """Make LiteLLM logging tolerant of api_base=None."""
    logging_cls = getattr(litellm_logging, "Logging", None)
    if logging_cls is None or getattr(logging_cls, _PATCH_ATTR, False):
        return

    original = logging_cls._get_masked_api_base

    def _get_masked_api_base(self, api_base: Any) -> str:
        return original(self, api_base or "")

    logging_cls._get_masked_api_base = _get_masked_api_base
    setattr(logging_cls, _PATCH_ATTR, True)


def is_ollama_model(model: str) -> bool:
    """Return True for models LiteLLM sends to an Ollama server."""
    return model.startswith(("ollama/", "ollama_chat/"))


# LiteLLM waits 100 minutes by default, so a stalled request looked like a hang.
DEFAULT_REQUEST_TIMEOUT_SECONDS = 180.0
# A local server may first load the model and then read a long prompt slowly.
OLLAMA_REQUEST_TIMEOUT_SECONDS = 600.0


def request_timeout(cfg: dict[str, Any]) -> float:
    """Seconds to wait for a reply, or between streamed parts of one."""
    value = cfg.get("request_timeout_seconds")
    try:
        seconds = float(value) if value is not None else 0.0
    except (TypeError, ValueError):
        seconds = 0.0
    if seconds > 0:
        return seconds
    if is_ollama_model(str(cfg.get("model") or "")):
        return OLLAMA_REQUEST_TIMEOUT_SECONDS
    return DEFAULT_REQUEST_TIMEOUT_SECONDS


def completion_request_options(
    model: str,
    context_window_tokens: int,
    timeout: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
    max_retries: int = 0,
) -> dict[str, Any]:
    """Return the provider-specific arguments every completion call must send."""
    options: dict[str, Any] = {
        "model": model,
        # Reasoning models accept only their default temperature, and LiteLLM
        # raises before sending unless unsupported parameters are dropped.
        "drop_params": True,
        "timeout": timeout,
        # Planning and page generation retry on their own and say so. Retries inside
        # the provider SDK are silent and multiply the waiting time.
        "max_retries": max_retries,
    }
    if is_ollama_model(model):
        # LiteLLM's `ollama/` route reports truncated output as a normal stop;
        # `ollama_chat/` talks to the same server and streams the real reason.
        options["model"] = "ollama_chat/" + model.split("/", 1)[1]
        # Ollama silently cuts prompts to its own default window without this.
        options["num_ctx"] = context_window_tokens
    return options


def request_completion(litellm: Any, kwargs: dict[str, Any]) -> Any:
    """Run one non-streaming completion and return the full response."""
    if not is_ollama_model(kwargs["model"]):
        return litellm.completion(**kwargs)
    # Some LiteLLM releases (1.82.6 for one) lose Ollama's `done_reason` unless
    # the reply is streamed, which would hide truncated output.
    chunks = list(litellm.completion(**kwargs, stream=True))
    return litellm.stream_chunk_builder(chunks, messages=kwargs["messages"])


def prepare_litellm():
    """Import LiteLLM and apply local compatibility guards."""
    import litellm
    from litellm.litellm_core_utils import litellm_logging

    litellm.suppress_debug_info = True
    patch_litellm_logging(litellm_logging)
    return litellm
