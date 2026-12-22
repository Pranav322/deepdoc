from __future__ import annotations

from pathlib import Path

from deepdoc.parser.base import ParsedFile, Symbol


def test_evidence_reads_from_file_contents_cache(tmp_path: Path) -> None:
    """EvidenceAssembler._build_source_context prefers scan.file_contents over disk.

    The cached content deliberately differs from what's on disk — this is the
    only way to prove the cache was actually used rather than a disk fallback
    that happens to produce the same text.
    """
    from deepdoc.generator.evidence import EvidenceAssembler
    from deepdoc.planner import DocBucket, DocPlan, RepoScan

    repo_root = tmp_path
    src = repo_root / "app.py"
    src.write_text("def run():\n    return 'DISK_VERSION'\n", encoding="utf-8")

    scan = RepoScan(
        file_tree={},
        file_summaries={"app.py": "symbols=[function:run] | lines=2"},
        api_endpoints=[],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=1,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={"app.py": 2},
        parsed_files={
            "app.py": ParsedFile(
                path=Path("app.py"),
                language="python",
                symbols=[
                    Symbol(
                        name="run",
                        kind="function",
                        signature="def run():",
                        start_line=1,
                        end_line=2,
                    )
                ],
                imports=[],
            )
        },
        file_contents={"app.py": "def run():\n    return 'CACHE_VERSION'\n"},
    )

    bucket = DocBucket(
        bucket_type="system",
        title="App",
        slug="app",
        section="core",
        description="App module",
        owned_files=["app.py"],
    )
    plan = DocPlan(buckets=[bucket], nav_structure={}, skipped_files=[])
    cfg = {"source_context_budget": 60_000}

    assembler = EvidenceAssembler(repo_root, scan, plan, cfg)

    evidence = assembler.assemble(bucket)
    assert evidence is not None
    assert "CACHE_VERSION" in evidence.source_context
    assert "DISK_VERSION" not in evidence.source_context


def test_evidence_falls_back_to_disk_when_cache_miss(tmp_path: Path) -> None:
    """When scan.file_contents is missing a file, evidence falls back to disk."""
    from deepdoc.generator.evidence import EvidenceAssembler
    from deepdoc.planner import DocBucket, DocPlan, RepoScan

    repo_root = tmp_path
    src = repo_root / "fallback.py"
    src.write_text("FALLBACK = True\n", encoding="utf-8")

    scan = RepoScan(
        file_tree={},
        file_summaries={"fallback.py": "symbols=[constant:FALLBACK] | lines=1"},
        api_endpoints=[],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=1,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={"fallback.py": 1},
        parsed_files={},
        file_contents={},  # empty cache — forces disk fallback
    )

    bucket = DocBucket(
        bucket_type="system",
        title="Fallback",
        slug="fallback",
        section="core",
        description="Fallback test",
        owned_files=["fallback.py"],
    )
    plan = DocPlan(buckets=[bucket], nav_structure={}, skipped_files=[])
    cfg = {"source_context_budget": 60_000}

    assembler = EvidenceAssembler(repo_root, scan, plan, cfg)

    evidence = assembler.assemble(bucket)
    assert evidence is not None
    assert "FALLBACK" in evidence.source_context
