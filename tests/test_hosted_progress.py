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


# ── tail slicing and secret redaction ────────────────────────────────────────


def test_tail_never_starts_inside_an_escape_sequence() -> None:
    # A long log whose cut point lands in the middle of a colour code.
    body = ("\x1b[32m" + "x" * 30 + "\x1b[0m\n") * 2000
    for cut in range(0, 12):
        log = ["y" * cut + body]
        tail = pipeline._clean_tail(log, 4000)
        assert "\x1b" not in tail
        assert not tail.startswith(("[32m", "32m", "[0m", "0m", "m"))


def test_clean_tail_strips_control_codes_and_redraws() -> None:
    assert pipeline._clean_tail(["a\x1b[1mB\x1b[0m\rC"], 100) == "aB\nC"
    assert pipeline._clean_tail([], 100) == ""


def test_secrets_are_redacted_from_output_status_and_errors(tmp_path, monkeypatch) -> None:
    token = "ghs_supersecrettoken123"
    pipeline._SECRETS.clear()
    log: list = []
    script = "import sys; print('fatal: unable to access https://x-access-token:%s@github.com/a/b.git'); sys.exit(2)" % token
    try:
        pipeline._run([sys.executable, "-c", script], cwd=tmp_path, log=log, redact=token)
    except RuntimeError as exc:
        assert token not in str(exc)
    else:
        raise AssertionError("expected the command to fail")
    assert token not in "".join(log)
    assert token not in pipeline._clean_tail(log, 4000)
    assert pipeline.redact_text(f"boom {token}") == "boom ***"
    pipeline._SECRETS.clear()


def test_short_values_are_not_registered_as_secrets() -> None:
    pipeline._SECRETS.clear()
    pipeline.register_secret("abc")
    pipeline.register_secret(None)
    assert not pipeline._SECRETS


# ── node_modules seeding ─────────────────────────────────────────────────────


def _make_cache(tmp_path, pkg: bytes = b'{"name":"x"}\n'):
    cache = tmp_path / "cache"
    (cache / "node_modules" / "next").mkdir(parents=True)
    (cache / "node_modules" / "next" / "index.js").write_text("module.exports = 1")
    (cache / "package.json").write_bytes(pkg)
    return cache


def test_seed_node_modules_copies_and_stamps(tmp_path, monkeypatch) -> None:
    import hashlib

    cache = _make_cache(tmp_path)
    monkeypatch.setattr(pipeline, "NODE_CACHE", cache)
    site = tmp_path / "site"
    site.mkdir()
    (site / "package.json").write_bytes(b'{"name":"x"}\n')
    log: list = []

    assert pipeline.seed_node_modules(site, log) is True
    assert (site / "node_modules" / "next" / "index.js").read_text() == "module.exports = 1"
    # The stamp is exactly what `deepdoc deploy` compares against.
    stamp = (site / "node_modules" / ".deepdoc-pkg-sha").read_text()
    assert stamp == hashlib.sha256(b'{"name":"x"}\n').hexdigest()


def test_seed_node_modules_skips_when_package_json_differs(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(pipeline, "NODE_CACHE", _make_cache(tmp_path))
    site = tmp_path / "site"
    site.mkdir()
    (site / "package.json").write_bytes(b'{"name":"different"}\n')
    log: list = []
    assert pipeline.seed_node_modules(site, log) is False
    assert not (site / "node_modules").exists()
    assert any("differs" in line for line in log)


def test_seed_node_modules_is_a_noop_without_a_cache_or_with_existing_modules(tmp_path, monkeypatch) -> None:
    site = tmp_path / "site"
    (site / "node_modules").mkdir(parents=True)
    (site / "package.json").write_bytes(b"{}")
    monkeypatch.setattr(pipeline, "NODE_CACHE", tmp_path / "missing")
    assert pipeline.seed_node_modules(site, []) is False
    monkeypatch.setattr(pipeline, "NODE_CACHE", _make_cache(tmp_path, b"{}"))
    assert pipeline.seed_node_modules(site, []) is False  # already has node_modules
