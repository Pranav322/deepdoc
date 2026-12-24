"""The two local embedding models, their score ranges, and what a run says about them."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

FAST_BACKEND = "model2vec"
FAST_MODEL = "minishlab/blink-code-16M-int8"
ACCURATE_BACKEND = "fastembed"
ACCURATE_MODEL = "nomic-ai/nomic-embed-text-v1.5"

# Measured with the accurate model on an M1 Pro. A rough figure for a warning.
_ACCURATE_CHARS_PER_SECOND = 1100
_SWITCH = "deepdoc config set chatbot.embeddings.backend"


@dataclass(frozen=True)
class ScoreBands:
    """What a cosine similarity means. Every embedding model has its own range."""

    out_of_scope: float = 0.35
    citation: float = 0.40
    medium: tuple[float, float] = (0.50, 0.35)
    high: tuple[float, float] = (0.70, 0.50)


# Static vectors score lower. On DeepDoc's own code, 20 questions about it scored
# 0.26-0.63 and 20 unrelated ones 0.14-0.33.
_STATIC_BANDS = ScoreBands(
    out_of_scope=0.18, citation=0.22, medium=(0.32, 0.20), high=(0.50, 0.30)
)


def score_bands(embeddings_cfg: dict[str, Any]) -> ScoreBands:
    if embeddings_cfg.get("backend") == FAST_BACKEND:
        return _STATIC_BANDS
    return ScoreBands()


def _duration(characters: int) -> str:
    minutes = characters / _ACCURATE_CHARS_PER_SECOND / 60
    if minutes < 2:
        return "a minute or two"
    if minutes < 60:
        return f"about {math.ceil(minutes / 5) * 5} minutes"
    hours = round(minutes / 60)
    return f"about {hours} hour{'s' if hours != 1 else ''}"


def local_model_notice(embeddings_cfg: dict[str, Any], characters: int) -> str:
    """Tell the user which local model indexes the code, and how to use the other one."""
    backend = embeddings_cfg.get("backend")
    if backend == FAST_BACKEND:
        return (
            "Chatbot search uses the fast local model. A more accurate one is available, "
            f"but much slower: {_duration(characters)} to index this repository on a "
            "laptop, plus a 520 MB download. To use it, run "
            f"`{_SWITCH} {ACCURATE_BACKEND}` and then `deepdoc update`."
        )
    if backend == ACCURATE_BACKEND:
        return (
            "⚠ Chatbot search uses the accurate local model, which is slow: "
            f"{_duration(characters)} to index everything on a laptop. The fast model "
            f"takes seconds. To switch, press Ctrl+C, run `{_SWITCH} {FAST_BACKEND}` and "
            "then `deepdoc update`."
        )
    return ""


__all__ = [
    "ACCURATE_BACKEND",
    "ACCURATE_MODEL",
    "FAST_BACKEND",
    "FAST_MODEL",
    "ScoreBands",
    "local_model_notice",
    "score_bands",
]
