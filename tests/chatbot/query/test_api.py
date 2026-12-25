from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from deepdoc.chatbot.persistence import (
    save_corpus,
    save_source_archive,
)
from deepdoc.chatbot.service import create_fastapi_app
from deepdoc.chatbot.types import ChunkRecord
from deepdoc.persistence_v2 import save_plan
from tests.conftest import make_bucket, make_plan

from .clients import (
    _CodeDeepChatClient,
    _FakeChatClient,
    _FakeEmbedClient,
    _UnexpectedChatClient,
)


class _FailingEmbedClient:
    def embed(self, texts):
        raise RuntimeError("Embedding request failed: missing API key")


def test_fastapi_query_endpoint_accepts_json_body(tmp_path: Path) -> None:
    testclient = pytest.importorskip("fastapi.testclient")
    TestClient = testclient.TestClient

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
        app = create_fastapi_app(repo_root, cfg)
        client = TestClient(app)
        response = client.post("/query", json={"question": "Where is auth handled?"})

    assert response.status_code == 200
    assert "couldn't find any indexed code" in response.json()["answer"]
    assert response.json()["used_chunks"] == 0


def test_fastapi_query_endpoint_returns_json_error_payload(tmp_path: Path) -> None:
    testclient = pytest.importorskip("fastapi.testclient")
    TestClient = testclient.TestClient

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

    cfg = {
        "chatbot": {
            "enabled": True,
            "backend": {"base_url": "http://127.0.0.1:8001"},
        }
    }

    with (
        patch(
            "deepdoc.chatbot.service.build_embedding_client",
            return_value=_FailingEmbedClient(),
        ),
        patch(
            "deepdoc.chatbot.service.build_chat_client", return_value=_FakeChatClient()
        ),
    ):
        app = create_fastapi_app(repo_root, cfg)
        client = TestClient(app)
        response = client.post("/query", json={"question": "Where is auth handled?"})

    assert response.status_code == 500
    assert response.json()["error"] == "chatbot_query_failed"
    assert "missing API key" in response.json()["detail"]


def test_fastapi_query_context_endpoint_returns_selected_citations(
    tmp_path: Path,
) -> None:
    testclient = pytest.importorskip("fastapi.testclient")
    TestClient = testclient.TestClient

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
            return_value=_UnexpectedChatClient(),
        ),
    ):
        app = create_fastapi_app(repo_root, {"chatbot": {"enabled": True}})
        client = TestClient(app)
        response = client.post(
            "/query-context", json={"question": "Where is login handled?"}
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["response_mode"] == "fast"
    assert payload["selected_chunks"] > 0
    assert payload["code_citations"][0]["file_path"] == "src/auth.py"
    assert "answer" not in payload


def test_fastapi_deep_research_endpoint_uses_shared_history(tmp_path: Path) -> None:
    testclient = pytest.importorskip("fastapi.testclient")
    TestClient = testclient.TestClient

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
                text="def login(user):\n    return authenticate(user)\n",
                chunk_hash="h1",
                file_path="src/auth.py",
                start_line=1,
                end_line=2,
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
                text="AUTH_MODE=oauth\n",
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
        "relationship",
        [
            ChunkRecord(
                chunk_id="r1",
                kind="relationship",
                source_key="src/auth.py",
                text="# Call graph for `login` in `src/auth.py`\n\n## Local calls:\n- `authenticate` (in `src/auth.py`)",
                chunk_hash="hr1",
                file_path="src/auth.py",
                metadata={"chunk_subtype": "call_graph"},
            )
        ],
        [[0.9, 0.1]],
    )

    class _DeepResearchChatClient:
        def __init__(self) -> None:
            self.messages: list[tuple[str, str]] = []

        def complete(self, system: str, user: str) -> str:
            self.messages.append((system, user))
            if "alternative search queries" in system:
                return ""
            if "relevance scorer" in system.lower() or "Rate each chunk" in user:
                lines = [
                    line
                    for line in user.splitlines()
                    if line.strip() and line.strip()[0].isdigit()
                ]
                return "\n".join("8" for _ in lines) if lines else "8"
            if "Break the given question into 2–4 focused sub-questions" in system:
                return '["Where is auth handled?", "Which config affects auth?"]'
            if "agent answering a specific sub-question" in system:
                return "Auth is handled in `src/auth.py`."
            if "synthesising research findings" in system:
                return "Deep answer grounded in `src/auth.py` and `auth.mdx`."
            return "Grounded answer [E1]"

    cfg = {
        "chatbot": {
            "enabled": True,
            "retrieval": {"query_expansion": False, "rerank": False},
        }
    }
    chat_client = _DeepResearchChatClient()

    with (
        patch(
            "deepdoc.chatbot.service.build_embedding_client",
            return_value=_FakeEmbedClient(),
        ),
        patch("deepdoc.chatbot.service.build_chat_client", return_value=chat_client),
    ):
        app = create_fastapi_app(repo_root, cfg)
        client = TestClient(app)
        response = client.post(
            "/deep",
            json={
                "question": "How does auth work?",
                "history": [
                    {"role": "user", "content": "We were looking at login earlier."},
                    {
                        "role": "assistant",
                        "content": "The login flow starts in the auth module.",
                    },
                ],
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["answer"].startswith(
        "Deep answer grounded in `src/auth.py` and `auth.mdx`."
    )
    assert payload["research_mode"] == "deep"
    assert payload["confidence"] in {"high", "medium", "low"}
    assert any(
        "We were looking at login earlier." in user for _, user in chat_client.messages
    )


def test_fastapi_code_deep_endpoint_returns_trace_and_inventory(tmp_path: Path) -> None:
    testclient = pytest.importorskip("fastapi.testclient")
    TestClient = testclient.TestClient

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
        app = create_fastapi_app(repo_root, {"chatbot": {"enabled": True}})
        client = TestClient(app)
        response = client.post(
            "/deep",
            json={"question": "Where is auth defined?", "history": []},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["research_mode"] == "deep"
    assert payload["trace"]
    assert payload["file_inventory"]


def test_fastapi_code_deep_stream_emits_trace_result_and_done(tmp_path: Path) -> None:
    testclient = pytest.importorskip("fastapi.testclient")
    TestClient = testclient.TestClient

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
                text="def authenticate(user):\n    return issue_token(user)\n",
                chunk_hash="hc1",
                file_path="src/auth.py",
                start_line=1,
                end_line=2,
                symbol_names=["authenticate"],
            )
        ],
        [[1.0, 0.0]],
    )
    save_corpus(index_dir, "artifact", [], [])
    save_corpus(index_dir, "doc_summary", [], [])
    save_source_archive(
        index_dir,
        {"src/auth.py": "def authenticate(user):\n    return issue_token(user)\n"},
    )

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
        app = create_fastapi_app(repo_root, {"chatbot": {"enabled": True}})
        client = TestClient(app)
        with client.stream(
            "POST",
            "/deep/stream",
            json={"question": "Where is auth defined?", "history": []},
        ) as response:
            body = "".join(chunk for chunk in response.iter_text())

    assert response.status_code == 200
    assert "event: trace" in body
    assert "event: result" in body
    assert "event: done" in body
    assert '"research_mode": "deep"' in body
