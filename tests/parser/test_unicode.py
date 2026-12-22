from __future__ import annotations

from pathlib import Path

from deepdoc.parser.python_parser import parse_python


def test_python_unicode_method_name_is_not_truncated_by_byte_offsets():
    src = "class A:\n    def café(self):\n        return 1\n\n    def naïve_ünï(self):\n        pass\n"
    parsed = parse_python(Path("a.py"), src, "python")
    names = {s.name for s in parsed.symbols}
    assert "café" in names
    assert "naïve_ünï" in names
    assert not any(n.endswith("(") for n in names)


def test_python_unicode_before_node_on_same_line_and_in_decorator():
    src = '@deco("é")\ndef f():\n    x = "ü"; y = 1\n    return x\n\nclass Ünï:\n    """Dóc."""\n'
    parsed = parse_python(Path("b.py"), src, "python")
    by = {s.name: s for s in parsed.symbols}
    assert "f" in by and "Ünï" in by
    assert "é" in " ".join(by["f"].decorators)
