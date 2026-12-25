from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from deepdoc.chatbot.persistence import (
    save_corpus,
    save_source_archive,
    save_source_catalog,
)
from deepdoc.chatbot.service import ChatbotQueryService
from deepdoc.chatbot.types import ChunkRecord, SourceCatalogEntry
from deepdoc.persistence_v2 import save_plan
from tests.conftest import make_bucket, make_plan

from .clients import (
    _CodeDeepChatClient,
    _FakeEmbedClient,
)


class _SymbolResearchChatClient:
    def complete(self, system: str, user: str) -> str:
        if "alternative search queries" in system:
            return ""
        if "relevance scorer" in system.lower() or "Rate each chunk" in user:
            return "8"
        if "Break the given question into 2–4 focused sub-questions" in system:
            return '["Where is PAYMENTS_HOST defined?"]'
        if "agent answering a specific sub-question" in system:
            return "PAYMENTS_HOST is defined in `src/payments.py`."
        if "synthesising research findings" in system:
            return "PAYMENTS_HOST is defined in `src/payments.py`."
        return "Grounded answer [E1]"


def test_code_deep_ood_gate_respects_symbol_context(tmp_path: Path) -> None:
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
                source_key="src/other.py",
                text="def unrelated(): return None",
                chunk_hash="hc1",
                file_path="src/other.py",
                start_line=1,
                end_line=1,
            )
        ],
        [[0.0, 1.0]],
    )
    save_corpus(
        index_dir,
        "symbol",
        [
            ChunkRecord(
                chunk_id="s1",
                kind="code",
                source_key="src/payments.py",
                text=(
                    "File: src/payments.py\n"
                    "Symbol: PAYMENTS_HOST\n"
                    "Kind: constant\n"
                    "Lines: 1-1\n"
                    "Signature: PAYMENTS_HOST\n\n"
                    "const PAYMENTS_HOST = process.env.PAYMENTS_HOST;"
                ),
                chunk_hash="hs1",
                file_path="src/payments.py",
                start_line=1,
                end_line=1,
                symbol_names=["PAYMENTS_HOST"],
                metadata={"chunk_subtype": "symbol_definition"},
            )
        ],
        [[1.0, 0.0]],
    )
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])
    save_corpus(index_dir, "doc_full", [], [])
    save_corpus(index_dir, "repo_doc", [], [])
    save_corpus(index_dir, "relationship", [], [])
    save_source_archive(
        index_dir,
        {"src/payments.py": "const PAYMENTS_HOST = process.env.PAYMENTS_HOST;\n"},
    )
    save_source_catalog(
        index_dir,
        [
            SourceCatalogEntry(
                file_path="src/payments.py",
                content_hash="h-payments",
                source_kind="product",
                language="typescript",
                total_lines=1,
                size_bytes=48,
            )
        ],
    )

    with (
        patch(
            "deepdoc.chatbot.service.build_embedding_client",
            return_value=_FakeEmbedClient(),
        ),
        patch(
            "deepdoc.chatbot.service.build_chat_client",
            return_value=_SymbolResearchChatClient(),
        ),
    ):
        service = ChatbotQueryService(repo_root, {"chatbot": {"enabled": True}})
        result = service.deep("Where is `PAYMENTS_HOST` defined?", max_rounds=1)

    assert result["confidence"] != "out_of_scope_confidence"
    assert result["research_mode"] == "deep"
    assert result["used_chunks"] > 0
    assert result["evidence"]
    assert result["evidence"][0]["file_path"] == "src/payments.py"
    assert "PAYMENTS_HOST is defined" in result["answer"]


def test_deep_research_uses_live_repo_fallback_when_index_is_empty(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )
    (repo_root / "src").mkdir()
    (repo_root / "src" / "payments.py").write_text(
        'PAYMENTS_HOST = os.getenv("PAYMENTS_HOST")\n',
        encoding="utf-8",
    )
    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_source_archive(
        index_dir, {"src/payments.py": 'PAYMENTS_HOST = os.getenv("PAYMENTS_HOST")\n'}
    )

    class _DeepFallbackChatClient:
        def complete(self, system: str, user: str) -> str:
            if "alternative search queries" in system:
                return ""
            if "Break the given question into 2–4 focused sub-questions" in system:
                return '["Where is PAYMENTS_HOST used?"]'
            if "agent answering a specific sub-question" in system:
                assert "src/payments.py" in user
                return "PAYMENTS_HOST is used in `src/payments.py`."
            if "synthesising research findings" in system:
                assert "src/payments.py" in user
                return "Deep answer grounded in `src/payments.py`."
            return "Grounded answer [E1]"

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {
                "query_expansion": False,
                "iterative_retrieval": False,
                "rerank": False,
                "deep_research_live_fallback": True,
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
            return_value=_DeepFallbackChatClient(),
        ),
    ):
        service = ChatbotQueryService(repo_root, cfg)
        result = service.deep("How does `PAYMENTS_HOST` work?", max_rounds=1)

    assert result["answer"].startswith("Deep answer grounded in `src/payments.py`.")
    assert "`src/payments.py:1-1` [E1]" in result["answer"]
    assert result["research_mode"] == "deep"
    assert "src/payments.py" in result["research_sources"]
    assert result["used_chunks"] > 0


def test_deep_research_handles_invalid_read_file_arguments(tmp_path: Path) -> None:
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
                text='PAYMENTS_HOST = os.getenv("PAYMENTS_HOST")\n',
                chunk_hash="h1",
                file_path="src/payments.py",
                start_line=1,
                end_line=1,
            )
        ],
        [[1.0, 0.0]],
    )
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])
    save_corpus(index_dir, "doc_full", [], [])
    save_corpus(index_dir, "repo_doc", [], [])
    save_corpus(index_dir, "relationship", [], [])
    save_source_archive(
        index_dir,
        {"src/payments.py": 'PAYMENTS_HOST = os.getenv("PAYMENTS_HOST")\n'},
    )

    class _DeepResearchToolChatClient:
        def __init__(self) -> None:
            self.sub_question_calls = 0
            self.sub_question_prompts: list[str] = []

        def complete(self, system: str, user: str) -> str:
            if "alternative search queries" in system:
                return ""
            if "Break the given question into 2–4 focused sub-questions" in system:
                return '["Where is PAYMENTS_HOST used?"]'
            if "agent answering a specific sub-question" in system:
                self.sub_question_calls += 1
                self.sub_question_prompts.append(user)
                if self.sub_question_calls == 1:
                    return (
                        '{"action": "read_file", "path": "src/payments.py", '
                        '"start": "ten", "end": 20}'
                    )
                assert "Error: read_file 'start' and 'end' must be integers." in user
                return "PAYMENTS_HOST is used in `src/payments.py`."
            if "synthesising research findings" in system:
                return "Deep answer grounded in `src/payments.py`."
            return "Grounded answer [E1]"

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {
                "query_expansion": False,
                "iterative_retrieval": False,
                "rerank": False,
            },
        }
    }
    chat_client = _DeepResearchToolChatClient()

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
        result = service.deep("Explain PAYMENTS_HOST", max_rounds=1)

    assert result["answer"].startswith("Deep answer grounded in `src/payments.py`.")
    assert "`src/payments.py:1-1` [E1]" in result["answer"]
    assert "src/payments.py" in result["research_sources"]
    assert chat_client.sub_question_calls >= 2
    assert all("\\n\\n" not in prompt for prompt in chat_client.sub_question_prompts)


def test_deep_research_does_not_cite_missing_read_file_target(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )
    plan = make_plan([make_bucket("Schemas", "schemas", ["src/schema.py"])])
    save_plan(plan, repo_root)

    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_corpus(index_dir, "code", [], [])
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])
    save_corpus(index_dir, "doc_full", [], [])
    save_corpus(index_dir, "repo_doc", [], [])
    save_corpus(index_dir, "relationship", [], [])

    class _DeepResearchMissingFileChatClient:
        def __init__(self) -> None:
            self.sub_question_calls = 0

        def complete(self, system: str, user: str) -> str:
            if "alternative search queries" in system:
                return ""
            if "Break the given question into 2–4 focused sub-questions" in system:
                return '["List every schema"]'
            if "agent answering a specific sub-question" in system:
                self.sub_question_calls += 1
                if self.sub_question_calls == 1:
                    return (
                        '{"action": "read_file", "path": "src/missing_schema.py", '
                        '"start": 1, "end": 30}'
                    )
                return "No evidence found in retrieved context."
            if "synthesising research findings" in system:
                return "Could not find schema definitions from current evidence."
            return "Grounded answer [E1]"

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {
                "query_expansion": False,
                "iterative_retrieval": False,
                "rerank": False,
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
            return_value=_DeepResearchMissingFileChatClient(),
        ),
    ):
        service = ChatbotQueryService(repo_root, cfg)
        result = service.deep("Tell me all schemas", max_rounds=1)

    assert (
        result["answer"] == "Could not find schema definitions from current evidence."
    )
    assert "src/missing_schema.py" not in result["research_sources"]


def test_deep_research_grep_adds_matched_files_to_sources(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )
    plan = make_plan([make_bucket("Payments", "payments", ["src/payments.py"])])
    save_plan(plan, repo_root)

    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_corpus(index_dir, "code", [], [])
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])
    save_corpus(index_dir, "doc_full", [], [])
    save_corpus(index_dir, "repo_doc", [], [])
    save_corpus(index_dir, "relationship", [], [])
    save_source_archive(
        index_dir,
        {"src/payments.py": 'PAYMENTS_HOST = os.getenv("PAYMENTS_HOST")\n'},
    )

    class _DeepResearchGrepSourcesChatClient:
        def __init__(self) -> None:
            self.sub_question_calls = 0

        def complete(self, system: str, user: str) -> str:
            if "alternative search queries" in system:
                return ""
            if "Break the given question into 2–4 focused sub-questions" in system:
                return '["Where is PAYMENTS_HOST defined?"]'
            if "agent answering a specific sub-question" in system:
                self.sub_question_calls += 1
                if self.sub_question_calls == 1:
                    return '{"action": "grep", "pattern": "PAYMENTS_HOST"}'
                assert "src/payments.py:1-1" in user
                return "PAYMENTS_HOST is defined in `src/payments.py`."
            if "synthesising research findings" in system:
                return "Deep answer grounded in `src/payments.py`."
            return "Grounded answer [E1]"

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {
                "query_expansion": False,
                "iterative_retrieval": False,
                "rerank": False,
                "deep_research_live_fallback": False,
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
            return_value=_DeepResearchGrepSourcesChatClient(),
        ),
    ):
        service = ChatbotQueryService(repo_root, cfg)
        result = service.deep("Where is PAYMENTS_HOST defined?", max_rounds=1)

    assert result["answer"].startswith("Deep answer grounded in `src/payments.py`.")
    assert "`src/payments.py:1-1` [E1]" in result["answer"]
    assert "src/payments.py" in result["research_sources"]


def test_deep_research_uses_extended_chunk_evidence(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )
    plan = make_plan([make_bucket("Payments", "payments", ["src/payments.py"])])
    save_plan(plan, repo_root)

    long_text = "A" * 2200 + " IMPORTANT_MARKER_AFTER_2200 " + "B" * 200
    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_corpus(
        index_dir,
        "code",
        [
            ChunkRecord(
                chunk_id="c1",
                kind="code",
                source_key="src/payments.py",
                text=long_text,
                chunk_hash="longhash",
                file_path="src/payments.py",
                start_line=1,
                end_line=80,
            )
        ],
        [[1.0, 0.0]],
    )
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])
    save_corpus(index_dir, "doc_full", [], [])
    save_corpus(index_dir, "repo_doc", [], [])
    save_corpus(index_dir, "relationship", [], [])

    class _DeepResearchChatClient:
        def complete(self, system: str, user: str) -> str:
            if "alternative search queries" in system:
                return ""
            if "Break the given question into 2–4 focused sub-questions" in system:
                return '["How does the payment flow work?"]'
            if "agent answering a specific sub-question" in system:
                assert "IMPORTANT_MARKER_AFTER_2200" in user
                return "Step answer"
            if "synthesising research findings" in system:
                return "Final answer [E1]"
            return "Grounded answer [E1]"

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
            "deepdoc.chatbot.service.build_chat_client",
            return_value=_DeepResearchChatClient(),
        ),
    ):
        service = ChatbotQueryService(repo_root, cfg)
        result = service.deep("How does payments work?", max_rounds=1)

    assert result["answer"] == "Final answer [E1]"


def test_deep_research_schema_question_uses_original_question_retrieval(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )
    plan = make_plan([make_bucket("Database", "database", ["src/models.py"])])
    save_plan(plan, repo_root)

    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_corpus(
        index_dir,
        "code",
        [
            ChunkRecord(
                chunk_id="schema1",
                kind="code",
                source_key="src/models.py",
                text=(
                    "from django.db import models\n\n"
                    "class User(models.Model):\n"
                    "    email = models.EmailField(unique=True)\n"
                ),
                chunk_hash="schemahash1",
                file_path="src/models.py",
                start_line=1,
                end_line=4,
                symbol_names=["User"],
            )
        ],
        [[1.0, 0.0]],
    )
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])
    save_corpus(index_dir, "doc_full", [], [])
    save_corpus(index_dir, "repo_doc", [], [])
    save_corpus(index_dir, "relationship", [], [])

    class _SchemaDeepResearchChatClient:
        def complete(self, system: str, user: str) -> str:
            if "alternative search queries" in system:
                return ""
            if "Break the given question into 2–4 focused sub-questions" in system:
                return '["What schema files are used?"]'
            if "agent answering a specific sub-question" in system:
                assert "src/models.py" in user
                return "Schemas include `src/models.py` with a `User` model."
            if "synthesising research findings" in system:
                return "Schema is defined in `src/models.py`."
            return "Grounded answer [E1]"

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {
                "query_expansion": False,
                "iterative_retrieval": False,
                "rerank": False,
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
            return_value=_SchemaDeepResearchChatClient(),
        ),
    ):
        service = ChatbotQueryService(repo_root, cfg)
        result = service.deep("tell me all the schemabeing used", max_rounds=1)

    assert result["answer"].startswith("Schema is defined in `src/models.py`.")
    assert "`src/models.py:1-4` [E1]" in result["answer"]
    assert "src/models.py" in result["research_sources"]


def test_code_deep_returns_trace_and_file_inventory(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / ".deepdoc.yaml").write_text(
        "chatbot:\n  enabled: true\n", encoding="utf-8"
    )
    plan = make_plan(
        [make_bucket("Auth", "auth", ["src/auth.py", "src/auth_middleware.py"])]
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
                source_key="src/auth.py",
                text="def authenticate(user):\n    return issue_token(user)\n",
                chunk_hash="hc1",
                file_path="src/auth.py",
                start_line=1,
                end_line=2,
                symbol_names=["authenticate"],
            ),
            ChunkRecord(
                chunk_id="c2",
                kind="code",
                source_key="src/auth_middleware.py",
                text="def auth_middleware(request):\n    return check_auth(request)\n",
                chunk_hash="hc2",
                file_path="src/auth_middleware.py",
                start_line=1,
                end_line=2,
                symbol_names=["auth_middleware"],
            ),
        ],
        [[1.0, 0.0], [0.95, 0.0]],
    )
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])
    save_source_archive(
        index_dir,
        {
            "src/auth.py": "def authenticate(user):\n    return issue_token(user)\n",
            "src/auth_middleware.py": "def auth_middleware(request):\n    return check_auth(request)\n",
        },
    )

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {
                "query_expansion": False,
                "iterative_retrieval": False,
                "rerank": False,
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
            return_value=_CodeDeepChatClient(),
        ),
    ):
        service = ChatbotQueryService(repo_root, cfg)
        result = service.deep(
            "Where is auth defined and which middleware runs?",
            max_rounds=2,
        )

    assert result["research_mode"] == "deep"
    assert result["response_mode"] == "deep"
    phases = {entry["phase"] for entry in result["trace"]}
    assert {"start", "decompose", "step_start", "step_done", "done"}.issubset(phases)
    inventory_paths = {entry["file_path"] for entry in result["file_inventory"]}
    assert "src/auth.py" in inventory_paths
    assert "src/auth_middleware.py" in inventory_paths
