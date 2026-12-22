from __future__ import annotations


def test_quality_stats_blockers_all_fields():
    """_quality_stats_blockers returns one blocker per failing stat type."""
    from deepdoc.cli import _quality_stats_blockers

    stats = {
        "pages_failed": 2,
        "pages_invalid": 1,
        "pages_degraded": 3,
    }
    blockers = _quality_stats_blockers(stats)
    assert any("failed" in b for b in blockers)
    assert any("invalid" in b for b in blockers)
    assert any("degraded" in b for b in blockers)


def test_quality_stats_blockers_clean():
    """_quality_stats_blockers returns empty list for a clean run."""
    from deepdoc.cli import _quality_stats_blockers

    assert _quality_stats_blockers({}) == []
    assert _quality_stats_blockers({"pages_failed": 0, "pages_invalid": 0}) == []
