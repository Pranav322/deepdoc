from __future__ import annotations

from pathlib import Path

from deepdoc.chatbot.embedding_capabilities import (
    embedding_policy_fingerprint,
    resolve_embedding_capabilities,
)
from deepdoc.chatbot.indexer import CHATBOT_CORPUS_SCHEMA_VERSION, ChatbotIndexer
from deepdoc.chatbot.persistence import save_corpus
from deepdoc.chatbot.settings import service_model_identity
from deepdoc.chatbot.types import ChunkRecord


def test_corpus_needs_rebuild_when_embedding_identity_changes(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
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
        meta={"embedding_model": "litellm|azure|old-model||"},
    )

    class _FakeEmbedClient:
        def embed(self, texts):
            return [[1.0] for _ in texts]

    monkeypatch.setattr(
        "deepdoc.chatbot.indexer.build_embedding_client", lambda cfg: _FakeEmbedClient()
    )

    indexer = ChatbotIndexer(
        repo_root,
        {
            "chatbot": {
                "enabled": True,
                "embeddings": {
                    "backend": "fastembed",
                    "fastembed_model": "nomic-ai/nomic-embed-text-v1.5",
                },
            }
        },
    )

    assert indexer._corpus_needs_rebuild("code") is True


def test_corpus_needs_rebuild_when_schema_version_missing(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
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
        meta={"embedding_model": "fastembed|azure|nomic-ai/nomic-embed-text-v1.5||"},
    )

    class _FakeEmbedClient:
        def embed(self, texts):
            return [[1.0] for _ in texts]

    monkeypatch.setattr(
        "deepdoc.chatbot.indexer.build_embedding_client", lambda cfg: _FakeEmbedClient()
    )
    indexer = ChatbotIndexer(
        repo_root,
        {
            "chatbot": {
                "enabled": True,
                "embeddings": {
                    "backend": "fastembed",
                    "fastembed_model": "nomic-ai/nomic-embed-text-v1.5",
                },
            }
        },
    )

    assert indexer._corpus_needs_rebuild("code") is True


def test_corpus_does_not_rebuild_when_schema_version_matches(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()
    (repo_root / "src" / "auth.py").write_text("demo code\n", encoding="utf-8")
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
        meta={
            "embedding_model": "fastembed||nomic-ai/nomic-embed-text-v1.5||",
            "schema_version": CHATBOT_CORPUS_SCHEMA_VERSION,
            "embedding_policy_fingerprint": embedding_policy_fingerprint(
                resolve_embedding_capabilities(
                    {
                        "backend": "fastembed",
                        "fastembed_model": "nomic-ai/nomic-embed-text-v1.5",
                    }
                )
            ),
        },
    )

    class _FakeEmbedClient:
        def embed(self, texts):
            return [[1.0] for _ in texts]

    monkeypatch.setattr(
        "deepdoc.chatbot.indexer.build_embedding_client", lambda cfg: _FakeEmbedClient()
    )
    indexer = ChatbotIndexer(
        repo_root,
        {
            "chatbot": {
                "enabled": True,
                "embeddings": {
                    "backend": "fastembed",
                    "fastembed_model": "nomic-ai/nomic-embed-text-v1.5",
                },
            }
        },
    )

    assert indexer._corpus_needs_rebuild("code") is False


def test_corpus_needs_rebuild_when_existing_source_is_now_excluded(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()
    (repo_root / "src" / "secret.py").write_text("TOKEN = 'abc'\n", encoding="utf-8")
    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_corpus(
        index_dir,
        "code",
        [
            ChunkRecord(
                chunk_id="c1",
                kind="code",
                source_key="src/secret.py",
                text="TOKEN = 'abc'",
                chunk_hash="hashc1",
                file_path="src/secret.py",
            )
        ],
        [[1.0]],
        meta={
            "embedding_model": "fastembed||nomic-ai/nomic-embed-text-v1.5||",
            "schema_version": CHATBOT_CORPUS_SCHEMA_VERSION,
            "embedding_policy_fingerprint": embedding_policy_fingerprint(
                resolve_embedding_capabilities(
                    {
                        "backend": "fastembed",
                        "fastembed_model": "nomic-ai/nomic-embed-text-v1.5",
                    }
                )
            ),
        },
    )

    class _FakeEmbedClient:
        def embed(self, texts):
            return [[1.0] for _ in texts]

    monkeypatch.setattr(
        "deepdoc.chatbot.indexer.build_embedding_client", lambda cfg: _FakeEmbedClient()
    )
    indexer = ChatbotIndexer(
        repo_root,
        {
            "chatbot": {
                "enabled": True,
                "embeddings": {
                    "backend": "fastembed",
                    "fastembed_model": "nomic-ai/nomic-embed-text-v1.5",
                },
                "indexing": {"exclude_globs": ["src/secret.py"]},
            }
        },
    )

    assert indexer._corpus_needs_rebuild("code") is True


def test_oversized_source_does_not_force_permanent_corpus_rebuild(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "large.py").write_text("x = 1\n" * 20, encoding="utf-8")

    class _FakeEmbedClient:
        def embed(self, texts):
            return [[1.0] for _ in texts]

    monkeypatch.setattr(
        "deepdoc.chatbot.indexer.build_embedding_client", lambda cfg: _FakeEmbedClient()
    )
    indexer = ChatbotIndexer(
        repo_root,
        {
            "chatbot": {
                "enabled": True,
                "indexing": {"max_file_bytes": 10},
            }
        },
    )
    save_corpus(
        indexer.index_dir,
        "code",
        [
            ChunkRecord(
                chunk_id="large",
                kind="code",
                source_key="large.py",
                text="x = 1",
                chunk_hash="large",
                file_path="large.py",
            )
        ],
        [[1.0]],
        meta={
            "embedding_model": service_model_identity(
                indexer.chatbot_cfg["embeddings"]
            ),
            "schema_version": CHATBOT_CORPUS_SCHEMA_VERSION,
            "embedding_policy_fingerprint": indexer.embedding_policy_fingerprint,
        },
    )

    assert indexer._corpus_needs_rebuild("code") is False
