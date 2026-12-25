from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from deepdoc.chatbot.persistence import (
    save_corpus,
)
from deepdoc.chatbot.service import ChatbotQueryService
from deepdoc.chatbot.types import ChunkRecord
from deepdoc.persistence_v2 import save_plan
from tests.conftest import make_bucket, make_plan

from .clients import (
    _FakeChatClient,
    _FakeEmbedClient,
)


class _FastModeNoLlmRetrievalChatClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        if "alternative search queries" in system:
            raise AssertionError("fast mode should not run query expansion")
        if "relevance scorer" in system.lower() or "Rate each chunk" in user:
            raise AssertionError("fast mode should not run reranking")
        return "Grounded answer [E1]"


def test_query_expansion_generates_multiple_queries(tmp_path: Path) -> None:
    """When query_expansion is enabled, the service embeds multiple queries."""
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )

    plan = make_plan([make_bucket("Auth", "auth", ["src/auth.py"])])
    save_plan(plan, repo_root)

    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_corpus(
        index_dir,
        "code",
        [
            ChunkRecord(
                chunk_id="c1",
                kind="code",
                source_key="src/auth.py",
                text="def login(user): ...",
                chunk_hash="h1",
                file_path="src/auth.py",
                start_line=1,
                end_line=5,
                symbol_names=["login"],
                related_bucket_slugs=["auth"],
            )
        ],
        [[1.0, 0.0]],
    )
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {"query_expansion": True, "iterative_retrieval": False},
        }
    }

    embed_client = _FakeEmbedClient()
    embed_calls: list[list[str]] = []
    original_embed = embed_client.embed

    def tracking_embed(texts):
        embed_calls.append(texts)
        return original_embed(texts)

    embed_client.embed = tracking_embed

    with (
        patch(
            "deepdoc.chatbot.service.build_embedding_client", return_value=embed_client
        ),
        patch(
            "deepdoc.chatbot.service.build_chat_client", return_value=_FakeChatClient()
        ),
    ):
        service = ChatbotQueryService(repo_root, cfg)
        result = service.query("Where is auth handled?")

    assert result["answer"] == "Grounded answer [E1]"
    # Expansion should have embedded more than just the original query
    assert len(embed_calls) == 1  # single batch call
    assert len(embed_calls[0]) > 1  # original + expanded queries


def test_query_expansion_disabled_uses_single_query(tmp_path: Path) -> None:
    """When query_expansion is False, only the original query is embedded."""
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )

    plan = make_plan([make_bucket("Auth", "auth", ["src/auth.py"])])
    save_plan(plan, repo_root)

    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_corpus(index_dir, "code", [], [])
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])

    cfg = {"chatbot": {"enabled": True, "retrieval": {"query_expansion": False}}}

    embed_client = _FakeEmbedClient()
    embed_calls: list[list[str]] = []
    original_embed = embed_client.embed

    def tracking_embed(texts):
        embed_calls.append(texts)
        return original_embed(texts)

    embed_client.embed = tracking_embed

    with (
        patch(
            "deepdoc.chatbot.service.build_embedding_client", return_value=embed_client
        ),
        patch(
            "deepdoc.chatbot.service.build_chat_client", return_value=_FakeChatClient()
        ),
    ):
        service = ChatbotQueryService(repo_root, cfg)
        service.query("Where is auth handled?")

    assert len(embed_calls) == 1
    assert len(embed_calls[0]) == 1  # only original query


def test_fast_mode_skips_llm_retrieval_steps_and_uses_single_embedding_call(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )

    plan = make_plan([make_bucket("Auth", "auth", ["src/auth.py"])])
    save_plan(plan, repo_root)

    index_dir = repo_root / ".deepdoc" / "chatbot"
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
                start_line=1,
                end_line=1,
                symbol_names=["login"],
                related_bucket_slugs=["auth"],
            )
        ],
        [[1.0, 0.0]],
    )
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])

    class _TrackingEmbedClient:
        def __init__(self) -> None:
            self.calls: list[list[str]] = []

        def embed(self, texts):
            self.calls.append(list(texts))
            return [[1.0, 0.0] for _ in texts]

    embed_client = _TrackingEmbedClient()
    chat_client = _FastModeNoLlmRetrievalChatClient()
    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {
                "query_expansion": True,
                "rerank": True,
                "iterative_retrieval": True,
                "fast_mode_use_llm_retrieval_steps": False,
                "fast_mode_iterative_retrieval": False,
            },
        }
    }

    with (
        patch(
            "deepdoc.chatbot.service.build_embedding_client",
            return_value=embed_client,
        ),
        patch(
            "deepdoc.chatbot.service.build_chat_client",
            return_value=chat_client,
        ),
    ):
        service = ChatbotQueryService(repo_root, cfg)
        result = service.query("Where is auth handled?", mode="fast")

    assert result["answer"] == "Grounded answer [E1]"
    assert result["response_mode"] == "fast"
    assert len(chat_client.calls) == 1
    assert len(embed_client.calls) == 1
    assert len(embed_client.calls[0]) == 1


def test_default_query_mode_keeps_query_expansion_and_rerank(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )

    plan = make_plan([make_bucket("Auth", "auth", ["src/auth.py"])])
    save_plan(plan, repo_root)

    index_dir = repo_root / ".deepdoc" / "chatbot"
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
                start_line=1,
                end_line=1,
                symbol_names=["login"],
                related_bucket_slugs=["auth"],
            )
        ],
        [[1.0, 0.0]],
    )
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])

    class _TrackingRetrievalStepChatClient:
        def __init__(self) -> None:
            self.saw_expansion = False
            self.saw_rerank = False

        def complete(self, system: str, user: str) -> str:
            if "alternative search queries" in system:
                self.saw_expansion = True
                return "auth login flow"
            if "relevance scorer" in system.lower() or "Rate each chunk" in user:
                self.saw_rerank = True
                lines = [
                    line
                    for line in user.splitlines()
                    if line.strip() and line.strip()[0].isdigit()
                ]
                return "\n".join("8" for _ in lines) if lines else "8"
            return "Grounded answer [E1]"

    chat_client = _TrackingRetrievalStepChatClient()
    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {
                "query_expansion": True,
                "rerank": True,
                "iterative_retrieval": False,
            },
        }
    }

    with (
        patch(
            "deepdoc.chatbot.service.build_embedding_client",
            return_value=_FakeEmbedClient(),
        ),
        patch(
            "deepdoc.chatbot.service.build_chat_client",
            return_value=chat_client,
        ),
    ):
        service = ChatbotQueryService(repo_root, cfg)
        result = service.query("Where is auth handled?")

    assert result["answer"] == "Grounded answer [E1]"
    assert result["response_mode"] == "default"
    assert chat_client.saw_expansion
    assert chat_client.saw_rerank
