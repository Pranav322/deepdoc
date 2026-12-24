from __future__ import annotations

import shutil
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from deepdoc.chatbot.indexer import ChatbotIndexer
from deepdoc.chatbot.persistence import (
    save_corpus,
)
from deepdoc.chatbot.service import ChatbotQueryService
from deepdoc.chatbot.types import ChunkRecord, RetrievedChunk
from deepdoc.config import DEFAULT_CONFIG
from deepdoc.persistence_v2 import save_plan
from deepdoc.planner import scan_repo
from tests.conftest import make_bucket, make_plan

from .clients import (
    _FakeChatClient,
    _FakeEmbedClient,
)


def test_query_service_uses_lexical_retrieval_when_vector_search_misses(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )

    plan = make_plan([make_bucket("Payments", "payments", ["src/payments.py"])])
    save_plan(plan, repo_root)

    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_corpus(
        index_dir,
        "code",
        [
            ChunkRecord(
                chunk_id="c1",
                kind="code",
                source_key="src/payments.py",
                text=(
                    "File: src/payments.py\nLines: 1-3\n\n"
                    'PAYMENTS_HOST = os.getenv("PAYMENTS_HOST")\n'
                ),
                chunk_hash="hc1",
                file_path="src/payments.py",
                start_line=1,
                end_line=3,
                symbol_names=["PAYMENTS_HOST"],
                related_bucket_slugs=["payments"],
            )
        ],
        [[0.0, 0.0]],
    )
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])

    monkeypatch.setattr(
        "deepdoc.chatbot.service.similarity_search",
        lambda records, vectors, query_vector, top_k, *, vector_index=None: [],
    )

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {
                "query_expansion": False,
                "iterative_retrieval": False,
                "rerank": False,
                "lexical_retrieval": True,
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
        result = service.query("Where is `PAYMENTS_HOST` configured?")

    assert result["answer"] == "Grounded answer [E1]"
    assert result["code_citations"][0]["file_path"] == "src/payments.py"


def test_query_service_stitches_adjacent_code_chunks_for_exact_match(
    tmp_path: Path, monkeypatch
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
                text="File: src/auth.py\nLines: 1-20\n\ndef login(user):\n    token = issue(user)\n",
                chunk_hash="hc1",
                file_path="src/auth.py",
                start_line=1,
                end_line=20,
                symbol_names=["login"],
            ),
            ChunkRecord(
                chunk_id="c2",
                kind="code",
                source_key="src/auth.py",
                text="File: src/auth.py\nLines: 21-40\n\n    audit(token)\n    return token\n",
                chunk_hash="hc2",
                file_path="src/auth.py",
                start_line=21,
                end_line=40,
                symbol_names=["login"],
            ),
        ],
        [[1.0, 0.0], [0.9, 0.0]],
    )
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])
    save_corpus(index_dir, "doc_full", [], [])
    save_corpus(index_dir, "repo_doc", [], [])
    save_corpus(index_dir, "relationship", [], [])

    def _first_only(records, vectors, query_vector, top_k, *, vector_index=None):
        del vectors, query_vector, top_k, vector_index
        return [RetrievedChunk(record=records[0], score=1.0)] if records else []

    monkeypatch.setattr("deepdoc.chatbot.service.similarity_search", _first_only)

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {
                "query_expansion": False,
                "iterative_retrieval": False,
                "rerank": False,
                "graph_neighbor_expansion": False,
                "stitch_adjacent_code_chunks": True,
                "stitch_max_adjacent_chunks": 1,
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
        result = service.query("Show the full `login` implementation")

    line_ranges = {
        (item["start_line"], item["end_line"]) for item in result["code_citations"]
    }
    assert (1, 20) in line_ranges
    assert (21, 40) in line_ranges


def test_scan_index_query_end_to_end_on_falcon_fixture(tmp_path: Path) -> None:
    fixture_root = Path(__file__).parents[2] / "fixtures" / "frameworks" / "falcon_app"
    repo_root = tmp_path / "falcon-app"
    shutil.copytree(fixture_root, repo_root)
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )
    output_dir = repo_root / "docs"
    output_dir.mkdir()

    cfg = deepcopy(DEFAULT_CONFIG)
    cfg["chatbot"]["enabled"] = True
    cfg["chatbot"]["retrieval"].update(
        {
            "query_expansion": False,
            "iterative_retrieval": False,
            "rerank": False,
            "graph_neighbor_expansion": False,
        }
    )
    scan = scan_repo(repo_root, cfg)
    plan = make_plan(
        [make_bucket("Falcon Auth", "falcon-auth", sorted(scan.file_summaries.keys()))]
    )
    save_plan(plan, repo_root)

    with (
        patch(
            "deepdoc.chatbot.indexer.build_embedding_client",
            return_value=_FakeEmbedClient(),
        ),
        patch(
            "deepdoc.chatbot.service.build_embedding_client",
            return_value=_FakeEmbedClient(),
        ),
        patch(
            "deepdoc.chatbot.service.build_chat_client", return_value=_FakeChatClient()
        ),
    ):
        ChatbotIndexer(repo_root, cfg).sync_full(
            plan=plan,
            scan=scan,
            output_dir=output_dir,
            has_openapi=False,
        )
        service = ChatbotQueryService(repo_root, cfg)
        result = service.query("Which falcon login route is handled here?")

    cited_files = {citation["file_path"] for citation in result["code_citations"]}
    assert "falcon" in scan.frameworks_detected
    assert "main.py" in cited_files or "controllers/auth.py" in cited_files


def test_query_service_passes_loaded_indexes_into_similarity_search(
    tmp_path: Path, monkeypatch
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

    loaded_indexes = {
        "code": object(),
        "artifact": object(),
        "doc_summary": object(),
        "doc_full": object(),
        "repo_doc": object(),
        "relationship": object(),
    }
    seen_indexes: list[object | None] = []

    def fake_load_vector_index(index_dir, corpus):
        del index_dir
        return loaded_indexes[corpus]

    def fake_similarity_search(
        records, vectors, query_vector, top_k, *, vector_index=None
    ):
        del vectors, query_vector, top_k
        seen_indexes.append(vector_index)
        return [RetrievedChunk(record=records[0], score=1.0)] if records else []

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {"query_expansion": False, "rerank": False},
        }
    }

    monkeypatch.setattr(
        "deepdoc.chatbot.service.load_vector_index", fake_load_vector_index
    )
    monkeypatch.setattr(
        "deepdoc.chatbot.service.similarity_search", fake_similarity_search
    )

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
    # code corpus has records, so its index is used; others have no records so
    # similarity_search is short-circuited. Relationship corpus is also empty.
    assert loaded_indexes["code"] in seen_indexes


def test_query_service_uses_candidate_retrieval_limits(
    tmp_path: Path, monkeypatch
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
    save_corpus(
        index_dir,
        "artifact",
        [
            ChunkRecord(
                chunk_id="a1",
                kind="artifact",
                source_key="settings.py",
                text="AUTH_MODE=oauth",
                chunk_hash="ha1",
                file_path="settings.py",
                artifact_type="env",
                start_line=1,
                end_line=1,
            )
        ],
        [[0.8, 0.2]],
    )
    save_corpus(
        index_dir,
        "doc_summary",
        [
            ChunkRecord(
                chunk_id="d1",
                kind="doc_summary",
                source_key="auth.mdx",
                text="Authentication docs summary",
                chunk_hash="hd1",
                doc_path="auth.mdx",
                doc_url="/auth",
                title="Auth",
            )
        ],
        [[0.7, 0.3]],
    )
    save_corpus(
        index_dir,
        "doc_full",
        [
            ChunkRecord(
                chunk_id="df1",
                kind="doc_full",
                source_key="auth.mdx",
                text="## Login Flow\nDetailed authentication docs body.",
                chunk_hash="hdf1",
                doc_path="auth.mdx",
                doc_url="/auth",
                title="Auth",
            )
        ],
        [[0.6, 0.4]],
    )
    save_corpus(
        index_dir,
        "relationship",
        [
            ChunkRecord(
                chunk_id="r1",
                kind="relationship",
                source_key="src/auth.py",
                text="# Imports for `src/auth.py`\n- oauth_client",
                chunk_hash="hr1",
                file_path="src/auth.py",
                metadata={"chunk_subtype": "imports"},
            )
        ],
        [[0.9, 0.1]],
    )

    seen_limits: dict[str, list[int]] = {}

    def fake_similarity_search(
        records, vectors, query_vector, top_k, *, vector_index=None
    ):
        del vectors, query_vector, vector_index
        if records:
            seen_limits.setdefault(records[0].kind, []).append(top_k)
            return [RetrievedChunk(record=records[0], score=1.0)]
        return []

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {
                "query_expansion": False,
                "rerank": False,
                "iterative_retrieval": False,
                "top_k_code": 2,
                "top_k_artifact": 1,
                "top_k_docs": 1,
                "top_k_relationship": 1,
                "candidate_top_k_code": 9,
                "candidate_top_k_artifact": 7,
                "candidate_top_k_docs": 5,
                "candidate_top_k_relationship": 4,
            },
        }
    }

    monkeypatch.setattr(
        "deepdoc.chatbot.service.similarity_search", fake_similarity_search
    )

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
    assert seen_limits["code"] == [9]
    assert seen_limits["artifact"] == [7]
    assert seen_limits["doc_summary"] == [5]
    assert seen_limits["doc_full"] == [5]
    assert seen_limits["relationship"] == [4]


def test_query_service_iterative_retrieval_adds_followup_code_context(
    tmp_path: Path, monkeypatch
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
                chunk_hash="hc1",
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
    save_corpus(
        index_dir,
        "doc_full",
        [
            ChunkRecord(
                chunk_id="df1",
                kind="doc_full",
                source_key="auth.mdx",
                text="## Auth Overview\nAuthentication is handled in src/auth.py.",
                chunk_hash="hdf1",
                doc_path="auth.mdx",
                doc_url="/auth",
                title="Auth",
                owned_files=["src/auth.py"],
            )
        ],
        [[0.0, 1.0]],
    )
    save_corpus(index_dir, "relationship", [], [])

    class _FollowupEmbedClient:
        def __init__(self) -> None:
            self.calls: list[list[str]] = []

        def embed(self, texts):
            self.calls.append(list(texts))
            vectors = []
            for text in texts:
                if "src/auth.py" in text:
                    vectors.append([1.0, 0.0])
                else:
                    vectors.append([0.0, 1.0])
            return vectors

    def fake_similarity_search(
        records, vectors, query_vector, top_k, *, vector_index=None
    ):
        del vectors, top_k, vector_index
        if not records:
            return []
        kind = records[0].kind
        if kind == "doc_full" and query_vector == [0.0, 1.0]:
            return [RetrievedChunk(record=records[0], score=0.95)]
        if kind == "code" and query_vector == [1.0, 0.0]:
            return [RetrievedChunk(record=records[0], score=0.9)]
        return []

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {
                "query_expansion": False,
                "rerank": False,
                "iterative_retrieval": True,
                "iterative_max_followup_queries": 1,
            },
        }
    }
    embed_client = _FollowupEmbedClient()

    monkeypatch.setattr(
        "deepdoc.chatbot.service.similarity_search", fake_similarity_search
    )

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
    assert result["code_citations"][0]["file_path"] == "src/auth.py"
    assert len(embed_client.calls) == 2
    assert any("src/auth.py" in text for text in embed_client.calls[1])


def test_query_service_graph_neighbor_expansion_pulls_linked_code_context(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )

    plan = make_plan(
        [make_bucket("Orders", "orders", ["src/routes.py", "src/service.py"])]
    )
    save_plan(plan, repo_root)

    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_corpus(
        index_dir,
        "code",
        [
            ChunkRecord(
                chunk_id="c1",
                kind="code",
                source_key="src/routes.py",
                text="def route_handler(): ...",
                chunk_hash="hc1",
                file_path="src/routes.py",
                start_line=1,
                end_line=1,
                symbol_names=["route_handler"],
            ),
            ChunkRecord(
                chunk_id="c2",
                kind="code",
                source_key="src/service.py",
                text="def create_order(): return persist_order()",
                chunk_hash="hc2",
                file_path="src/service.py",
                start_line=1,
                end_line=1,
                symbol_names=["create_order"],
            ),
        ],
        [[1.0, 0.0], [0.0, 1.0]],
    )
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])
    save_corpus(index_dir, "doc_full", [], [])
    save_corpus(
        index_dir,
        "relationship",
        [
            ChunkRecord(
                chunk_id="r1",
                kind="relationship",
                source_key="src/routes.py",
                text="File graph neighbors for `src/routes.py`\n\n## References\n- `create_order`",
                chunk_hash="hr1",
                file_path="src/routes.py",
                linked_file_paths=["src/service.py"],
                metadata={"chunk_subtype": "graph_neighbors"},
            )
        ],
        [[0.8, 0.2]],
    )

    def fake_similarity_search(
        records, vectors, query_vector, top_k, *, vector_index=None
    ):
        del vectors, query_vector, top_k, vector_index
        if records and records[0].kind == "relationship":
            return [RetrievedChunk(record=records[0], score=1.0)]
        return []

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {
                "query_expansion": False,
                "rerank": False,
                "iterative_retrieval": False,
                "graph_neighbor_expansion": True,
            },
        }
    }

    monkeypatch.setattr(
        "deepdoc.chatbot.service.similarity_search", fake_similarity_search
    )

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
        result = service.query("How does order creation work?")

    assert result["answer"] == "Grounded answer [E1]"
    assert any(
        citation["file_path"] == "src/service.py"
        for citation in result["code_citations"]
    )
