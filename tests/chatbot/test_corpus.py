from __future__ import annotations

from pathlib import Path

from .index_builders import _seed_healthy_corpora
from deepdoc.chatbot.indexer import ChatbotIndexer, chatbot_index_needs_refresh
from deepdoc.chatbot.persistence import (
    corpus_paths,
    query_lexical_index,
    save_corpus,
    save_index_manifest,
)
from deepdoc.chatbot.types import ChunkRecord


def test_corpus_health_requires_vector_and_lexical_indexes(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    class _FakeEmbedClient:
        def embed(self, texts):
            return []

    monkeypatch.setattr(
        "deepdoc.chatbot.indexer.build_embedding_client", lambda cfg: _FakeEmbedClient()
    )
    indexer = ChatbotIndexer(repo_root, {"chatbot": {"enabled": True}})
    _seed_healthy_corpora(indexer)

    corpus_paths(indexer.index_dir, "code")["index"].unlink()
    assert indexer._corpus_needs_rebuild("code") is True

    _seed_healthy_corpora(indexer)
    import sqlite3

    conn = sqlite3.connect(indexer.index_dir / "lexical_index.sqlite3")
    try:
        conn.execute(
            "INSERT INTO lexical_chunks (corpus, chunk_id) VALUES (?, ?)",
            ("code", "orphan"),
        )
        conn.commit()
    finally:
        conn.close()
    assert indexer._corpus_needs_rebuild("code") is True


def test_save_corpus_updates_sqlite_lexical_index(tmp_path: Path) -> None:
    index_dir = tmp_path / "repo" / ".deepdoc" / "chatbot"
    save_corpus(
        index_dir,
        "code",
        [
            ChunkRecord(
                chunk_id="c1",
                kind="code",
                source_key="src/payments.py",
                text='PAYMENTS_HOST = os.getenv("PAYMENTS_HOST")',
                chunk_hash="h1",
                file_path="src/payments.py",
                start_line=1,
                end_line=1,
            )
        ],
        [[1.0]],
    )

    hits = query_lexical_index(index_dir, "code", "PAYMENTS_HOST", limit=5)

    assert hits == ["c1"]


def test_index_manifest_describes_artifacts_without_timestamps(tmp_path: Path) -> None:
    index_dir = tmp_path / "repo" / ".deepdoc" / "chatbot"
    save_corpus(
        index_dir,
        "code",
        [
            ChunkRecord(
                chunk_id="c1",
                kind="code",
                source_key="src/auth.py",
                text="def login(user): return issue(user)",
                chunk_hash="h1",
                file_path="src/auth.py",
            )
        ],
        [[1.0]],
    )

    first = save_index_manifest(index_dir)
    second = save_index_manifest(index_dir)

    assert first == second
    assert "generated_at" not in first
    assert first["version"] == 2
    assert first["artifacts"]["code"]["record_count"] == 1
    assert first["artifacts"]["lexical_index"]["record_count_by_corpus"]["code"] == 1


def test_chatbot_index_needs_refresh_checks_source_archive(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    class _FakeEmbedClient:
        def embed(self, texts):
            return []

    monkeypatch.setattr(
        "deepdoc.chatbot.indexer.build_embedding_client", lambda cfg: _FakeEmbedClient()
    )
    monkeypatch.setattr(
        ChatbotIndexer,
        "_corpus_needs_rebuild",
        lambda self, corpus: False,
    )

    assert chatbot_index_needs_refresh(repo_root, {"chatbot": {"enabled": True}})
