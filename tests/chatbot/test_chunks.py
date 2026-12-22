from __future__ import annotations

from pathlib import Path

from .index_builders import _scan_for
from deepdoc.chatbot.chunker import build_artifact_chunks, build_code_chunks
from deepdoc.chatbot.docs_summary import (
    build_doc_full_chunks,
    build_doc_summary_chunks,
    build_repo_doc_chunks,
)
from deepdoc.chatbot.symbol_index import build_symbol_chunks
from deepdoc.parser.base import ParsedFile, Symbol
from deepdoc.planner import RepoScan
from deepdoc.scanner import GiantFileAnalysis, SymbolCluster
from tests.conftest import make_bucket, make_plan


def test_code_chunks_use_symbol_line_ranges(tmp_path: Path) -> None:
    scan = _scan_for(tmp_path)
    plan = make_plan([make_bucket("Auth", "auth", ["src/auth.py"])])

    chunks = build_code_chunks(scan, plan, {"chatbot": {"enabled": True}})

    assert len(chunks) == 1
    chunk = chunks[0]
    assert chunk.kind == "code"
    assert chunk.file_path == "src/auth.py"
    assert chunk.start_line == 1
    assert chunk.end_line == 4
    assert chunk.symbol_names == ["login"]
    assert chunk.related_doc_urls == ["/auth"]
    assert chunk.related_doc_paths == ["auth.md"]
    assert "def login(user):" in chunk.text


def test_symbol_chunks_create_precise_symbol_definition_records(tmp_path: Path) -> None:
    scan = _scan_for(tmp_path)
    plan = make_plan([make_bucket("Auth", "auth", ["src/auth.py"])])

    chunks = build_symbol_chunks(scan, plan, {"chatbot": {"enabled": True}})

    assert len(chunks) == 1
    chunk = chunks[0]
    assert chunk.kind == "code"
    assert chunk.file_path == "src/auth.py"
    assert chunk.start_line == 1
    assert chunk.end_line == 4
    assert chunk.symbol_names == ["login"]
    assert chunk.metadata["chunk_subtype"] == "symbol_definition"
    assert "def login(user):" in chunk.text


def test_code_chunks_fallback_to_single_line_when_symbol_end_missing(
    tmp_path: Path,
) -> None:
    scan = RepoScan(
        file_tree={},
        file_summaries={},
        api_endpoints=[],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=1,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={"src/auth.py": 4},
        parsed_files={
            "src/auth.py": ParsedFile(
                path=Path("src/auth.py"),
                language="python",
                symbols=[
                    Symbol(
                        name="login",
                        kind="function",
                        signature="def login(user):",
                        start_line=1,
                        end_line=0,
                    )
                ],
                imports=[],
            )
        },
        file_contents={
            "src/auth.py": "def login(user):\n    token = issue(user)\n    return token\n",
        },
    )
    plan = make_plan([make_bucket("Auth", "auth", ["src/auth.py"])])

    chunks = build_code_chunks(scan, plan, {"chatbot": {"enabled": True}})

    assert len(chunks) == 1
    assert chunks[0].start_line == 1
    assert chunks[0].end_line == 1


def test_giant_file_chunks_normalize_missing_cluster_end_lines(tmp_path: Path) -> None:
    scan = RepoScan(
        file_tree={},
        file_summaries={},
        api_endpoints=[],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=1,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={"src/giant.py": 3000},
        parsed_files={
            "src/giant.py": ParsedFile(
                path=Path("src/giant.py"),
                language="python",
                symbols=[
                    Symbol(
                        name="LOGIN_HANDLER",
                        kind="constant",
                        signature="LOGIN_HANDLER = build_handler()",
                        start_line=120,
                        end_line=0,
                    )
                ],
                imports=[],
            )
        },
        file_contents={
            "src/giant.py": "\n" * 119
            + "LOGIN_HANDLER = build_handler()\n"
            + "\n" * 20,
        },
        giant_file_clusters={
            "src/giant.py": GiantFileAnalysis(
                file_path="src/giant.py",
                line_count=3000,
                total_symbols=1,
                clusters=[
                    SymbolCluster(
                        cluster_name="handlers",
                        description="Handler constants",
                        symbols=["LOGIN_HANDLER"],
                        line_ranges=[(120, 0)],
                    )
                ],
            )
        },
    )
    plan = make_plan([make_bucket("Auth", "auth", ["src/giant.py"])])

    chunks = build_code_chunks(scan, plan, {"chatbot": {"enabled": True}})

    assert len(chunks) == 1
    assert chunks[0].start_line == 120
    assert chunks[0].end_line == 120
    assert chunks[0].symbol_names == ["LOGIN_HANDLER"]


def test_artifact_chunks_cover_config_files(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()
    (repo_root / "src" / "auth.py").write_text(
        "def login(user):\n    token = issue(user)\n    return token\n",
        encoding="utf-8",
    )
    (repo_root / "package.json").write_text(
        '{"name":"demo","scripts":{"dev":"next dev"}}', encoding="utf-8"
    )
    scan = _scan_for(tmp_path)
    plan = make_plan(
        [make_bucket("Setup", "setup", ["src/auth.py"], artifact_refs=["package.json"])]
    )

    chunks = build_artifact_chunks(
        repo_root,
        scan,
        plan,
        repo_root / "docs",
        {"chatbot": {"enabled": True}},
        files=["package.json"],
    )

    assert len(chunks) == 1
    assert chunks[0].kind == "artifact"
    assert chunks[0].artifact_type == "json"
    assert chunks[0].related_doc_urls == ["/setup"]
    assert "src/auth.py" in chunks[0].linked_file_paths
    assert "scripts" in chunks[0].text


def test_doc_summary_chunks_are_deterministic(tmp_path: Path) -> None:
    output_dir = tmp_path / "docs"
    output_dir.mkdir()
    (output_dir / "index.md").write_text(
        "---\ntitle: Demo\n---\n\n# Demo\n\nWelcome aboard.\n\n## Architecture\n\nAuth flows through middleware.\n",
        encoding="utf-8",
    )
    overview = make_bucket(
        "Overview",
        "overview",
        ["README.md"],
        generation_hints={"is_introduction_page": True},
    )
    plan = make_plan([overview])

    chunks = build_doc_summary_chunks(output_dir, plan, {"chatbot": {"enabled": True}})

    assert len(chunks) >= 1
    assert chunks[0].kind == "doc_summary"
    assert chunks[0].doc_url == "/"
    assert chunks[0].related_doc_urls == ["/"]
    assert chunks[0].linked_file_paths == ["README.md"]
    assert any("Architecture" in chunk.text for chunk in chunks)


def test_doc_full_chunks_preserve_section_content(tmp_path: Path) -> None:
    output_dir = tmp_path / "docs"
    output_dir.mkdir()
    (output_dir / "auth.md").write_text(
        (
            "---\ntitle: Auth\n---\n\n# Auth\n\nIntro.\n\n"
            "## Login Flow\n\nThe login flow validates credentials.\n\n"
            "```python\n"
            "def login(user):\n"
            "    return issue(user)\n"
            "```\n\n"
            "## Session Handling\n\nSessions are persisted in Redis.\n"
        ),
        encoding="utf-8",
    )
    auth = make_bucket("Auth", "auth", ["src/auth.py"])
    plan = make_plan([auth])

    chunks = build_doc_full_chunks(output_dir, plan, {"chatbot": {"enabled": True}})

    assert len(chunks) >= 2
    assert all(chunk.kind == "doc_full" for chunk in chunks)
    assert any(chunk.section_name == "Login Flow" for chunk in chunks)
    assert all(chunk.related_doc_urls == ["/auth"] for chunk in chunks)
    assert all("src/auth.py" in chunk.linked_file_paths for chunk in chunks)
    assert any("def login(user):" in chunk.text for chunk in chunks)


def test_repo_doc_chunks_index_repo_authored_docs_without_generated_output(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    output_dir = repo_root / "docs"
    output_dir.mkdir()
    (repo_root / "README.md").write_text(
        "# Demo\n\n## Architecture\n\nAuth flows through middleware.\n",
        encoding="utf-8",
    )
    (output_dir / "index.md").write_text(
        "# Generated Docs\n\nThis should stay in the generated-doc corpus only.\n",
        encoding="utf-8",
    )
    overview = make_bucket(
        "Overview",
        "overview",
        ["README.md"],
        generation_hints={"is_introduction_page": True},
    )
    plan = make_plan([overview])
    scan = _scan_for(tmp_path)
    scan.doc_contexts = {
        "README.md": "Headings: Demo, Architecture | Summary: Auth flows through middleware.",
        "docs/index.md": "Generated docs summary",
    }

    chunks = build_repo_doc_chunks(
        repo_root,
        scan,
        plan,
        {"chatbot": {"enabled": True}},
        output_dir=output_dir,
    )

    assert len(chunks) >= 1
    assert all(chunk.kind == "repo_doc" for chunk in chunks)
    assert all(chunk.file_path == "README.md" for chunk in chunks)
    assert all(chunk.doc_path == "README.md" for chunk in chunks)
    assert all(chunk.doc_url == "" for chunk in chunks)
    assert all(chunk.related_doc_urls == ["/"] for chunk in chunks)
    assert any("Architecture" in chunk.text for chunk in chunks)
