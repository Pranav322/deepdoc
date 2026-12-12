from __future__ import annotations

from pathlib import Path

from deepdoc.parser.base import Symbol
from deepdoc.parser.python_parser import parse_python
from deepdoc.scanner.clustering import _build_clusters_from_llm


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


def test_clustering_keeps_every_range_for_same_named_symbols():
    symbols = [
        Symbol(name="run", kind="method", signature="", start_line=1, end_line=5),
        Symbol(name="run", kind="method", signature="", start_line=10, end_line=20),
        Symbol(name="other", kind="function", signature="", start_line=30, end_line=35),
    ]
    clusters = _build_clusters_from_llm(
        {"clusters": [{"cluster_name": "c", "symbols": ["run"]}]}, symbols
    )
    named = next(c for c in clusters if c.cluster_name == "c")
    assert named.symbols == ["run"]
    assert sorted(named.line_ranges) == [(1, 5), (10, 20)]
    rest = next(c for c in clusters if c.cluster_name == "uncategorized")
    assert rest.symbols == ["other"]
