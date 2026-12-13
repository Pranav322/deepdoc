"""The hosted runner publishes live build progress, not one update per stage."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hosted-runner"))

import pipeline  # noqa: E402


def test_current_step_uses_latest_meaningful_line() -> None:
    log = ["$ deepdoc generate", "\x1b[32mScanning repository\x1b[0m\nPlanning 12 pages\n\n"]
    assert pipeline.current_step(log) == "Planning 12 pages"


def test_current_step_ignores_commands_and_noise() -> None:
    assert pipeline.current_step(["$ git clone x"]) is None
    assert pipeline.current_step(["  \n ..\n"]) is None
    assert pipeline.current_step([]) is None
    assert pipeline.current_step(None) is None


def test_current_step_takes_last_redraw_of_a_progress_bar() -> None:
    log = ["Generating pages 10%\rGenerating pages 55%\rGenerating pages 90%"]
    assert pipeline.current_step(log) == "Generating pages 90%"


def test_run_streams_progress_before_the_command_exits(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(pipeline, "PROGRESS_INTERVAL", 0.0)
    seen: list[str] = []
    pipeline._run(
        [sys.executable, "-c", "print('one'); print('two'); print('three')"],
        cwd=tmp_path,
        log=[],
        on_progress=lambda lines: seen.append("".join(lines)),
    )
    assert seen, "progress callback was never called while the process ran"
    assert any("one" in chunk for chunk in seen)
    assert not any("three" in chunk for chunk in seen[:1])


def test_progress_callback_failure_does_not_fail_the_build(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(pipeline, "PROGRESS_INTERVAL", 0.0)

    def boom(_lines):
        raise RuntimeError("r2 down")

    pipeline._run([sys.executable, "-c", "print('ok')"], cwd=tmp_path, log=[], on_progress=boom)
