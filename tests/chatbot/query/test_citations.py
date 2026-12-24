from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from deepdoc.chatbot.persistence import (
    save_corpus,
)
from deepdoc.chatbot.service import ChatbotQueryService
from deepdoc.chatbot.types import ChunkRecord, RetrievedChunk
from deepdoc.persistence_v2 import save_plan
from tests.conftest import make_bucket, make_plan

from .clients import (
    _FakeChatClient,
    _FakeEmbedClient,
    _UnexpectedChatClient,
)


class _AbstentionChatClient:
    def complete(self, system: str, user: str) -> str:
        return (
            "This question is not answerable from the provided codebase context. "
            "No relevant sources; the context does not contain information about it."
        )


def test_query_service_returns_code_and_artifact_citations(tmp_path: Path) -> None:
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
                text="File: src/auth.py\nLines: 10-20\n\ndef login(user): ...",
                chunk_hash="hashc1",
                file_path="src/auth.py",
                start_line=10,
                end_line=20,
                symbol_names=["login"],
                related_bucket_slugs=["auth"],
                related_doc_paths=["auth.mdx"],
                related_doc_urls=["/auth"],
                related_doc_titles=["Auth"],
            )
        ],
        [[1.0, 0.0]],
    )
    save_corpus(
        index_dir,
        "artifact",
        [
            ChunkRecord(
                chunk_id="a1",
                kind="artifact",
                source_key="package.json",
                text="Artifact: package.json\nType: json\n\nscripts: dev",
                chunk_hash="hasha1",
                file_path="package.json",
                artifact_type="json",
                start_line=1,
                end_line=5,
            )
        ],
        [[1.0, 0.0]],
    )
    save_corpus(index_dir, "doc_summary", [], [])

    cfg = {
        "chatbot": {
            "enabled": True,
            "backend": {"base_url": "http://127.0.0.1:8001"},
        }
    }

    with (
        patch(
            "deepdoc.chatbot.service.build_embedding_client",
            return_value=_FakeEmbedClient(),
        ),
        patch(
            "deepdoc.chatbot.service.build_chat_client", return_value=_FakeChatClient()
        ),
    ):
        service = ChatbotQueryService(repo_root, cfg)
        result = service.query("Where is auth handled?")

    assert result["answer"] == "Grounded answer [E1]"
    assert result["code_citations"][0]["file_path"] == "src/auth.py"
    assert result["artifact_citations"][0]["file_path"] == "package.json"
    assert result["doc_links"][0]["url"] == "/auth"


def test_query_service_abstains_out_of_scope_without_llm_or_citations(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )
    save_plan(make_plan([make_bucket("Auth", "auth", ["src/auth.py"])]), repo_root)
    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_corpus(
        index_dir,
        "code",
        [
            ChunkRecord(
                chunk_id="c1",
                kind="code",
                source_key="src/auth.py",
                text="def login(user): return user",
                chunk_hash="hashc1",
                file_path="src/auth.py",
                start_line=1,
                end_line=1,
            )
        ],
        [[0.0, 1.0]],
    )
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])

    with (
        patch(
            "deepdoc.chatbot.service.build_embedding_client",
            return_value=_FakeEmbedClient(),
        ),
        patch(
            "deepdoc.chatbot.service.build_chat_client",
            return_value=_UnexpectedChatClient(),
        ),
    ):
        service = ChatbotQueryService(repo_root, {"chatbot": {"enabled": True}})
        result = service.query("how can i go to moon and come back")

    assert result["confidence"] == "out_of_scope_confidence"
    assert result["used_chunks"] == 0
    assert result["code_citations"] == []
    assert result["artifact_citations"] == []
    assert result["doc_citations"] == []


def test_query_service_filters_low_score_citations_but_keeps_high_score(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )
    save_plan(make_plan([make_bucket("Auth", "auth", ["src/auth.py"])]), repo_root)
    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_corpus(index_dir, "code", [], [])
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])

    with (
        patch(
            "deepdoc.chatbot.service.build_embedding_client",
            return_value=_FakeEmbedClient(),
        ),
        patch(
            "deepdoc.chatbot.service.build_chat_client",
            return_value=_FakeChatClient(),
        ),
    ):
        service = ChatbotQueryService(repo_root, {"chatbot": {"enabled": True}})

    low = RetrievedChunk(
        record=ChunkRecord(
            chunk_id="low",
            kind="code",
            source_key="src/low.py",
            text="low",
            chunk_hash="low",
            file_path="src/low.py",
            start_line=1,
            end_line=1,
        ),
        score=0.21,
    )
    high = RetrievedChunk(
        record=ChunkRecord(
            chunk_id="high",
            kind="code",
            source_key="src/high.py",
            text="high",
            chunk_hash="high",
            file_path="src/high.py",
            start_line=1,
            end_line=1,
        ),
        score=0.23,
    )
    service.retrieve_context = lambda *args, **kwargs: {
        "code_hits": [low, high],
        "artifact_hits": [],
        "doc_hits": [],
        "relationship_hits": [],
        "max_raw_semantic_score": 0.9,
    }
    service._select_prompt_hits = lambda *args, **kwargs: {
        "code_hits": [low, high],
        "artifact_hits": [],
        "doc_hits": [],
        "relationship_hits": [],
    }

    result = service.query("Where is auth handled?")

    assert [item["file_path"] for item in result["code_citations"]] == ["src/high.py"]


def test_query_service_strips_citations_when_answer_abstains(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )
    save_plan(make_plan([make_bucket("Auth", "auth", ["src/auth.py"])]), repo_root)
    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_corpus(
        index_dir,
        "code",
        [
            ChunkRecord(
                chunk_id="c1",
                kind="code",
                source_key="src/auth.py",
                text="def first_login(user): return user",
                chunk_hash="hashc1",
                file_path="src/auth.py",
                start_line=1,
                end_line=1,
            )
        ],
        [[1.0, 0.0]],
    )
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])

    with (
        patch(
            "deepdoc.chatbot.service.build_embedding_client",
            return_value=_FakeEmbedClient(),
        ),
        patch(
            "deepdoc.chatbot.service.build_chat_client",
            return_value=_AbstentionChatClient(),
        ),
    ):
        service = ChatbotQueryService(repo_root, {"chatbot": {"enabled": True}})
        result = service.query("who went the first on moon")

    assert result["confidence"] == "out_of_scope_confidence"
    assert result["code_citations"] == []
    assert result["doc_citations"] == []
    assert result["used_chunks"] == 0


def test_query_service_uses_explicit_chunk_doc_links_without_bucket_slugs(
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
                text="def login(user): ...",
                chunk_hash="hashc1",
                file_path="src/auth.py",
                start_line=1,
                end_line=5,
                symbol_names=["login"],
                related_doc_paths=["custom-auth.mdx"],
                related_doc_urls=["/auth"],
                related_doc_titles=["Auth"],
            )
        ],
        [[1.0, 0.0]],
    )
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])

    cfg = {"chatbot": {"enabled": True, "retrieval": {"query_expansion": False}}}

    with (
        patch(
            "deepdoc.chatbot.service.build_embedding_client",
            return_value=_FakeEmbedClient(),
        ),
        patch(
            "deepdoc.chatbot.service.build_chat_client", return_value=_FakeChatClient()
        ),
    ):
        service = ChatbotQueryService(repo_root, cfg)
        result = service.query("Where is auth handled?")

    assert result["doc_links"] == [
        {"title": "Auth", "url": "/auth", "doc_path": "custom-auth.mdx"}
    ]


def test_query_service_returns_no_context_response_when_retrieval_is_empty(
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
    save_corpus(index_dir, "code", [], [])
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])

    cfg = {"chatbot": {"enabled": True}}

    with (
        patch(
            "deepdoc.chatbot.service.build_embedding_client",
            return_value=_FakeEmbedClient(),
        ),
        patch(
            "deepdoc.chatbot.service.build_chat_client",
            return_value=_UnexpectedChatClient(),
        ),
    ):
        service = ChatbotQueryService(repo_root, cfg)
        result = service.query("how many background syncs are there?")

    assert "couldn't find any indexed code" in result["answer"]
    assert result["used_chunks"] == 0
    assert result["code_citations"] == []
    assert result["artifact_citations"] == []


def test_query_service_returns_repo_doc_and_relationship_citations(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )
    plan = make_plan([make_bucket("Architecture", "architecture", ["README.md"])])
    save_plan(plan, repo_root)

    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_corpus(index_dir, "code", [], [])
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])
    save_corpus(index_dir, "doc_full", [], [])
    save_corpus(
        index_dir,
        "repo_doc",
        [
            ChunkRecord(
                chunk_id="rd1",
                kind="repo_doc",
                source_key="README.md",
                text="Repository Document: Architecture\n\nThe system uses an auth worker.",
                chunk_hash="rdhash",
                doc_path="README.md",
                title="Architecture",
                section_name="Overview",
                related_doc_urls=["/architecture"],
                related_doc_paths=["architecture.mdx"],
                related_doc_titles=["Architecture"],
            )
        ],
        [[1.0, 0.0]],
    )
    save_corpus(
        index_dir,
        "relationship",
        [
            ChunkRecord(
                chunk_id="rel1",
                kind="relationship",
                source_key="src/auth.py",
                text="Relationship graph: src/auth.py imports src/workers/auth_worker.py",
                chunk_hash="relhash",
                file_path="src/auth.py",
                linked_file_paths=["src/workers/auth_worker.py"],
                metadata={"chunk_subtype": "graph_neighbors"},
            )
        ],
        [[1.0, 0.0]],
    )

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {
                "query_expansion": False,
                "iterative_retrieval": False,
                "rerank": False,
                "graph_neighbor_expansion": False,
            },
        }
    }

    with (
        patch(
            "deepdoc.chatbot.service.build_embedding_client",
            return_value=_FakeEmbedClient(),
        ),
        patch(
            "deepdoc.chatbot.service.build_chat_client", return_value=_FakeChatClient()
        ),
    ):
        service = ChatbotQueryService(repo_root, cfg)
        result = service.query("Explain the architecture of the auth worker")

    assert result["repo_doc_citations"][0]["doc_path"] == "README.md"
    assert result["relationship_citations"][0]["file_path"] == "src/auth.py"
