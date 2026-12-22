from __future__ import annotations
from deepdoc.parser.base import Symbol
from deepdoc.scanner.clustering import _build_clusters_from_llm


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
