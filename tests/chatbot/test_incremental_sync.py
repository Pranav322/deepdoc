from __future__ import annotations

from pathlib import Path

from .index_builders import _scan_for, _seed_healthy_corpora
from deepdoc.chatbot.indexer import ChatbotIndexer
from deepdoc.chatbot.persistence import (
    CORPUS_FILES,
    corpus_paths,
    load_corpus,
    load_index_manifest,
    save_corpus,
)
from deepdoc.chatbot.types import ChunkRecord
from tests.conftest import make_bucket, make_plan


def test_incremental_sync_recovers_missing_doc_corpus(
    tmp_path: Path, monkeypatch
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
        "# Demo\n\nWelcome aboard.\n\n## Architecture\n\nAuth flows through middleware.\n",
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
    }

    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_corpus(
        index_dir,
        "code",
        [
            ChunkRecord(
                chunk_id="c1",
                kind="code",
                source_key="src/auth.py",
                text="demo code",
                chunk_hash="hashc1",
                file_path="src/auth.py",
            )
        ],
        [[1.0]],
    )

    class _FakeEmbedClient:
        def embed(self, texts):
            return [[float(len(text))] for text in texts]

    monkeypatch.setattr(
        "deepdoc.chatbot.indexer.build_embedding_client", lambda cfg: _FakeEmbedClient()
    )

    indexer = ChatbotIndexer(repo_root, {"chatbot": {"enabled": True}})
    stats = indexer.sync_incremental(plan=plan, scan=scan, output_dir=output_dir)

    assert stats["doc_chunks"] >= 1
    assert stats["doc_full_chunks"] >= 1
    assert stats["repo_doc_chunks"] >= 1
    doc_records, doc_vectors = load_corpus(index_dir, "doc_summary")
    assert len(doc_records) == stats["doc_chunks"]
    assert len(doc_vectors) == len(doc_records)
    doc_full_records, doc_full_vectors = load_corpus(index_dir, "doc_full")
    assert len(doc_full_records) == stats["doc_full_chunks"]
    assert len(doc_full_vectors) == len(doc_full_records)
    repo_doc_records, repo_doc_vectors = load_corpus(index_dir, "repo_doc")
    assert len(repo_doc_records) == stats["repo_doc_chunks"]
    assert len(repo_doc_vectors) == len(repo_doc_records)


def test_incremental_sync_writes_symbol_corpus_and_manifest(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()
    (repo_root / "src" / "auth.py").write_text(
        "def login(user):\n    token = issue(user)\n    return token\n",
        encoding="utf-8",
    )
    output_dir = repo_root / "docs"
    output_dir.mkdir()
    plan = make_plan([make_bucket("Auth", "auth", ["src/auth.py"])])
    scan = _scan_for(tmp_path)

    class _FakeEmbedClient:
        def embed(self, texts):
            return [[float(len(text))] for text in texts]

    monkeypatch.setattr(
        "deepdoc.chatbot.indexer.build_embedding_client", lambda cfg: _FakeEmbedClient()
    )

    indexer = ChatbotIndexer(repo_root, {"chatbot": {"enabled": True}})
    stats = indexer.sync_incremental(
        plan=plan,
        scan=scan,
        output_dir=output_dir,
        changed_files=["src/auth.py"],
    )

    index_dir = repo_root / ".deepdoc" / "chatbot"
    symbol_records, symbol_vectors = load_corpus(index_dir, "symbol")
    manifest = load_index_manifest(index_dir)
    assert stats["symbol_chunks"] == 1
    assert "symbol" in stats["corpora_refreshed"]
    assert symbol_records[0].file_path == "src/auth.py"
    assert len(symbol_vectors) == 1
    assert manifest["artifacts"]["symbol"]["record_count"] == 1
    assert manifest["artifacts"]["source_archive"]["record_count"] == 1
    assert manifest["artifacts"]["source_archive"]["file"] == "source_archive.sqlite3"


def test_incremental_sync_skips_healthy_untouched_corpora(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    output_dir = repo_root / "docs"
    output_dir.mkdir()

    class _FakeEmbedClient:
        def embed(self, texts):
            return [[float(len(text))] for text in texts]

    monkeypatch.setattr(
        "deepdoc.chatbot.indexer.build_embedding_client", lambda cfg: _FakeEmbedClient()
    )
    indexer = ChatbotIndexer(repo_root, {"chatbot": {"enabled": True}})
    _seed_healthy_corpora(indexer)
    before = {
        corpus: corpus_paths(indexer.index_dir, corpus)["chunks"].read_bytes()
        for corpus in CORPUS_FILES
    }
    load_calls: list[str] = []
    original_load = load_corpus

    def tracked_load(index_dir, corpus):
        load_calls.append(corpus)
        return original_load(index_dir, corpus)

    monkeypatch.setattr("deepdoc.chatbot.indexer.load_corpus", tracked_load)

    stats = indexer.sync_incremental(
        plan=make_plan([]),
        scan=_scan_for(tmp_path),
        output_dir=output_dir,
    )

    assert stats["corpora_refreshed"] == []
    assert sorted(load_calls) == sorted(CORPUS_FILES)
    assert all(load_calls.count(corpus) == 1 for corpus in CORPUS_FILES)
    assert before == {
        corpus: corpus_paths(indexer.index_dir, corpus)["chunks"].read_bytes()
        for corpus in CORPUS_FILES
    }


def test_incremental_code_change_skips_unrelated_corpora(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()
    (repo_root / "src" / "auth.py").write_text(
        "def login(user):\n    return issue(user)\n", encoding="utf-8"
    )
    output_dir = repo_root / "docs"
    output_dir.mkdir()

    class _FakeEmbedClient:
        def embed(self, texts):
            return [[float(len(text))] for text in texts]

    monkeypatch.setattr(
        "deepdoc.chatbot.indexer.build_embedding_client", lambda cfg: _FakeEmbedClient()
    )
    indexer = ChatbotIndexer(repo_root, {"chatbot": {"enabled": True}})
    _seed_healthy_corpora(indexer)
    scan = _scan_for(tmp_path)
    plan = make_plan([make_bucket("Auth", "auth", ["src/auth.py"])])

    stats = indexer.sync_incremental(
        plan=plan,
        scan=scan,
        output_dir=output_dir,
        changed_files=["src/auth.py"],
    )

    assert stats["corpora_refreshed"] == ["code", "symbol", "relationship"]


def test_incremental_sync_removes_deleted_generated_doc_chunks(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    output_dir = repo_root / "docs"
    output_dir.mkdir()

    plan = make_plan([make_bucket("Overview", "overview", ["README.md"])])
    scan = _scan_for(tmp_path)
    index_dir = repo_root / ".deepdoc" / "chatbot"
    doc_record = ChunkRecord(
        chunk_id="doc-old",
        kind="doc_summary",
        source_key="old-page.md",
        text="# Old Page",
        chunk_hash="oldhash",
        doc_path="old-page.md",
        doc_url="/old-page",
    )
    doc_full_record = ChunkRecord(
        chunk_id="doc-full-old",
        kind="doc_full",
        source_key="old-page.md",
        text="# Old Page\n\nMore details",
        chunk_hash="oldfullhash",
        doc_path="old-page.md",
        doc_url="/old-page",
    )
    save_corpus(index_dir, "doc_summary", [doc_record], [[1.0]])
    save_corpus(index_dir, "doc_full", [doc_full_record], [[1.0]])
    save_corpus(index_dir, "code", [], [])
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "repo_doc", [], [])
    save_corpus(index_dir, "relationship", [], [])

    class _FakeEmbedClient:
        def embed(self, texts):
            return [[float(len(text))] for text in texts]

    monkeypatch.setattr(
        "deepdoc.chatbot.indexer.build_embedding_client", lambda cfg: _FakeEmbedClient()
    )

    indexer = ChatbotIndexer(repo_root, {"chatbot": {"enabled": True}})
    stats = indexer.sync_incremental(
        plan=plan,
        scan=scan,
        output_dir=output_dir,
        deleted_files=["old-page.md"],
    )

    doc_records, _ = load_corpus(index_dir, "doc_summary")
    doc_full_records, _ = load_corpus(index_dir, "doc_full")
    assert doc_records == []
    assert doc_full_records == []
    assert "doc_summary" in stats["corpora_refreshed"]
    assert "doc_full" in stats["corpora_refreshed"]


def test_relationship_merge_replaces_existing_call_graph_chunks(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    index_dir = repo_root / ".deepdoc" / "chatbot"
    existing_records = [
        ChunkRecord(
            chunk_id="cg_old",
            kind="relationship",
            source_key="src/controller.py",
            text="old call graph",
            chunk_hash="old",
            file_path="src/controller.py",
            metadata={"chunk_subtype": "call_graph"},
        ),
        ChunkRecord(
            chunk_id="rel_old",
            kind="relationship",
            source_key="src/controller.py",
            text="import graph",
            chunk_hash="rel",
            file_path="src/controller.py",
            metadata={"chunk_subtype": "import_graph"},
        ),
    ]
    save_corpus(
        index_dir,
        "relationship",
        existing_records,
        [[1.0], [0.5]],
        meta={"embedding_model": "litellm|azure|text-embedding-3-small||"},
    )

    class _FakeEmbedClient:
        def embed(self, texts):
            return [[float(idx + 1)] for idx, _ in enumerate(texts)]

    monkeypatch.setattr(
        "deepdoc.chatbot.indexer.build_embedding_client", lambda cfg: _FakeEmbedClient()
    )
    indexer = ChatbotIndexer(repo_root, {"chatbot": {"enabled": True}})
    fresh_records = [
        ChunkRecord(
            chunk_id="cg_new",
            kind="relationship",
            source_key="src/controller.py",
            text="new call graph",
            chunk_hash="new",
            file_path="src/controller.py",
            metadata={"chunk_subtype": "call_graph"},
        )
    ]

    indexer._merge_records(
        "relationship",
        fresh_records,
        changed_keys=[],
        deleted_keys=[],
        existing_records=existing_records,
        existing_vectors=[[1.0], [0.5]],
    )

    merged_records, _ = load_corpus(index_dir, "relationship")
    call_graph_records = [
        record
        for record in merged_records
        if (record.metadata or {}).get("chunk_subtype") == "call_graph"
    ]
    assert [record.chunk_id for record in call_graph_records] == ["cg_new"]
    assert any(record.chunk_id == "rel_old" for record in merged_records)
