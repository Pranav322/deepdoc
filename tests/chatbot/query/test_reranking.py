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
    _FakeEmbedClient,
)


def test_rerank_reorders_chunks_by_llm_score(tmp_path: Path) -> None:
    """Reranking should reorder chunks based on LLM relevance scores."""
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )

    plan = make_plan([make_bucket("Auth", "auth", ["src/auth.py"])])
    save_plan(plan, repo_root)

    index_dir = repo_root / ".deepdoc" / "chatbot"
    records = [
        ChunkRecord(
            chunk_id=f"c{i}",
            kind="code",
            source_key=f"src/f{i}.py",
            text=f"def func{i}(): ...",
            chunk_hash=f"h{i}",
            file_path=f"src/f{i}.py",
            start_line=1,
            end_line=5,
            symbol_names=[f"func{i}"],
            related_bucket_slugs=["auth"],
        )
        for i in range(3)
    ]
    save_corpus(index_dir, "code", records, [[1.0, 0.0]] * 3)
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])

    # Reranker returns descending scores so order reverses
    class _RerankingChatClient:
        def complete(self, system: str, user: str) -> str:
            if "alternative search queries" in system:
                return "func0 implementation"
            if "relevance scorer" in system.lower() or "Rate each chunk" in user:
                return "3\n9\n6"  # middle chunk scores highest
            return "Grounded answer [E1]"

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {"rerank": True, "query_expansion": False},
        }
    }

    with (
        patch(
            "deepdoc.chatbot.service.build_embedding_client",
            return_value=_FakeEmbedClient(),
        ),
        patch(
            "deepdoc.chatbot.service.build_chat_client",
            return_value=_RerankingChatClient(),
        ),
    ):
        service = ChatbotQueryService(repo_root, cfg)
        reranked_code, _, _, _ = service._rerank(
            "Which function?",
            [RetrievedChunk(record=record, score=1.0) for record in records],
            [],
            [],
            [],
            service.chat_cfg["retrieval"],
        )

    # After reranking, c1 (score 9) should be first
    assert reranked_code[0].record.file_path == "src/f1.py"


def test_rerank_balances_code_doc_and_relationship_candidates(tmp_path: Path) -> None:
    """Reranking should keep non-code evidence in play even when code dominates."""
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )

    plan = make_plan([make_bucket("Auth", "auth", ["src/auth.py", "auth.mdx"])])
    save_plan(plan, repo_root)

    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_corpus(index_dir, "code", [], [])
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])

    class _BalancedRerankChatClient:
        def __init__(self) -> None:
            self.prompts: list[str] = []

        def complete(self, system: str, user: str) -> str:
            if "alternative search queries" in system:
                return ""
            if "relevance scorer" in system.lower() or "Rate each chunk" in user:
                self.prompts.append(user)
                return "4\n8\n9"
            return "Grounded answer [E1]"

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {
                "rerank": True,
                "query_expansion": False,
                "rerank_candidate_limit": 3,
                "rerank_candidate_limit_per_kind": 1,
            },
        }
    }
    chat_client = _BalancedRerankChatClient()

    code_hits = [
        RetrievedChunk(
            record=ChunkRecord(
                chunk_id=f"c{i}",
                kind="code",
                source_key=f"src/file{i}.py",
                text=f"def code_{i}(): ...",
                chunk_hash=f"hc{i}",
                file_path=f"src/file{i}.py",
                start_line=1,
                end_line=5,
                symbol_names=[f"code_{i}"],
            ),
            score=1.0 - (i * 0.01),
        )
        for i in range(4)
    ]
    doc_hits = [
        RetrievedChunk(
            record=ChunkRecord(
                chunk_id="d1",
                kind="doc_full",
                source_key="auth.mdx",
                text="Auth architecture explains the login flow and its dependencies.",
                chunk_hash="hd1",
                doc_path="auth.mdx",
                doc_url="/auth",
                title="Auth",
            ),
            score=0.75,
        )
    ]
    relationship_hits = [
        RetrievedChunk(
            record=ChunkRecord(
                chunk_id="r1",
                kind="relationship",
                source_key="src/auth.py",
                text="# Call graph for `login`\n- `authenticate`\n- `audit_login`",
                chunk_hash="hr1",
                file_path="src/auth.py",
                metadata={"chunk_subtype": "call_graph"},
            ),
            score=0.72,
        )
    ]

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
        reranked_code, _, reranked_doc, reranked_relationship = service._rerank(
            "Explain auth in detail",
            code_hits,
            [],
            doc_hits,
            relationship_hits,
            service.chat_cfg["retrieval"],
        )

    assert reranked_code
    assert reranked_doc[0].record.doc_path == "auth.mdx"
    assert reranked_relationship[0].record.file_path == "src/auth.py"
    assert chat_client.prompts
    rerank_prompt = chat_client.prompts[-1]
    assert "[doc_full]" in rerank_prompt
    assert "[relationship]" in rerank_prompt
