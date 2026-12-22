from __future__ import annotations

from pathlib import Path

from deepdoc.parser.registry import parse_file


def test_parse_file_uses_provided_content_and_skips_disk_read(tmp_path: Path) -> None:
    """Providing content= should skip path.read_text entirely."""
    src = tmp_path / "lib.py"
    src.write_text("def hello():\n    return 'world'\n", encoding="utf-8")

    # Delete the file first so any disk read would fail
    src.unlink()
    parsed = parse_file(src, content="def hello():\n    return 'world'\n")

    assert parsed is not None
    assert parsed.language == "python"
    assert len(parsed.symbols) == 1
    assert parsed.symbols[0].name == "hello"


def test_parse_file_backward_compat_without_content(tmp_path: Path) -> None:
    """Calling without content= still reads from disk (backward-compat)."""
    src = tmp_path / "mod.py"
    src.write_text("CONFIG = 42\n", encoding="utf-8")

    parsed = parse_file(src)

    assert parsed is not None
    assert parsed.language == "python"
    assert len(parsed.symbols) == 1
    assert parsed.symbols[0].name == "CONFIG"


def test_parse_file_content_param_none_default() -> None:
    """content parameter defaults to None — existing callers unaffected."""
    import inspect

    sig = inspect.signature(parse_file)
    assert "content" in sig.parameters
    assert sig.parameters["content"].default is None


def test_parse_file_returns_none_for_unsupported_extension(tmp_path: Path) -> None:
    """Unsupported extension still returns None with or without content."""
    src = tmp_path / "data.txt"
    src.write_text("hello\n", encoding="utf-8")

    assert parse_file(src) is None
    assert parse_file(src, content="hello\n") is None
