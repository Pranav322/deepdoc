from __future__ import annotations

import pytest


def test_generation_max_retries_is_three() -> None:
    from deepdoc.generator.generation import MAX_RETRIES

    assert MAX_RETRIES == 3


def test_generation_backoff_is_capped() -> None:
    """_call_with_retry's *actual* sleep durations are clamped at 20.0s + jitter.

    Drives the real retry loop (not a re-derived formula) against an
    always-failing generator, with MAX_RETRIES bumped high enough that the
    unclamped exponential would blow past 20s if the min() clamp were ever
    removed from the source.
    """
    from unittest.mock import MagicMock, patch

    from deepdoc.generator import page_lifecycle
    from deepdoc.generator.generation import BucketGenerationEngine

    engine = object.__new__(BucketGenerationEngine)
    engine.generator = MagicMock()
    engine.generator.generate.side_effect = RuntimeError(
        "simulated 500 internal server error"
    )

    fake_bucket = MagicMock()
    fake_bucket.title = "Fake Bucket"
    fake_evidence = MagicMock()
    fake_evidence.bucket = fake_bucket

    sleeps: list[float] = []
    with (
        patch.object(page_lifecycle, "MAX_RETRIES", 8),
        patch("time.sleep", side_effect=sleeps.append),
    ):
        with pytest.raises(RuntimeError):
            engine._call_with_retry(fake_evidence, "", "", "")

    assert sleeps, "retry loop never slept — test isn't exercising the backoff path"
    assert max(sleeps) <= 20.0 + 1.5  # jitter adds up to 1.5s
    assert engine.generator.generate.call_count == 8
