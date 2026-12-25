"""Offline characterization of the chatbot service and its persisted relationship corpus."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from deepdoc.chatbot.chunker import build_relationship_chunks
from deepdoc.chatbot.persistence import save_corpus
from deepdoc.chatbot.service import ChatbotQueryService
from deepdoc.chatbot.types import ChunkRecord, RetrievedChunk
from deepdoc.parser import parse_file
from deepdoc.persistence_v2 import save_plan
from deepdoc.v2_models import RepoScan
from tests.conftest import make_bucket, make_plan

BASELINE = Path(__file__).parents[1] / "fixtures" / "chatbot_contract.json"


class OfflineChat:
    def complete(self, system, user):
        assert "relevance scorer" in system.lower()
        return "10\n3\n3"


def _load(root):
    with (
        patch("deepdoc.chatbot.service.build_chat_client", return_value=OfflineChat()),
        patch("deepdoc.chatbot.service.build_embedding_client", return_value=None),
    ):
        return ChatbotQueryService(root, {"chatbot": {"enabled": True}})


def _hit(key, source="product", score=0.5):
    return RetrievedChunk(
        ChunkRecord(
            chunk_id=key,
            kind="code",
            source_key="auth.py",
            file_path="auth.py",
            text="def login(): return token()",
            chunk_hash="hash-" + key,
            source_kind=source,
            start_line=2,
            end_line=2,
            language="python",
        ),
        score,
    )


@pytest.mark.parametrize(
    "rerank,expected",
    [
        (False, ["z", "a", "example"]),
        (True, ["example", "z", "a"]),
    ],
)
def test_ranked_ids_preserve_equal_score_order(tmp_path, rerank, expected):
    service = _load(tmp_path)
    hits = [_hit("example", "example", 0.99), _hit("z"), _hit("a")]
    code, *rest = service._rerank(
        "Where is login?", hits, [], [], [], {"rerank": rerank}
    )
    assert [hit.record.chunk_id for hit in code] == expected
    assert rest == [[], [], []]
    assert service._rerank("Empty", [], [], [], [], {"rerank": rerank}) == (
        [],
        [],
        [],
        [],
    )


def test_empty_prompt(tmp_path):
    assert _load(tmp_path)._build_prompt("Empty", [], [], [], []) == "Question: Empty"


def _relationships(plan):
    source = "from tokens import token\ndef login(): return token()\n"
    scan = RepoScan(
        file_tree={".": ["auth.py"]},
        file_summaries={},
        api_endpoints=[],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=1,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        parsed_files={"auth.py": parse_file(Path("auth.py"), source)},
        file_contents={"auth.py": source},
        source_kind_by_file={"auth.py": "product"},
    )
    return build_relationship_chunks(scan, plan, {})


def test_relationship_index_prompt_and_citations(tmp_path):
    plan = make_plan([make_bucket("Auth", "auth", ["auth.py"])])
    save_plan(plan, tmp_path)
    records = _relationships(plan)
    index = tmp_path / ".deepdoc" / "chatbot"
    save_corpus(index, "relationship", records, [[1.0, 0.0] for _ in records])
    save_corpus(index, "code", [_hit("login").record], [[1.0, 0.0]])
    service = _load(tmp_path)
    assert service.relationship_records == records
    hit = RetrievedChunk(service.code_records[0], 0.5)
    related = [RetrievedChunk(record, 0.6) for record in service.relationship_records]
    history = [{"role": "user", "content": "Explain auth"}]
    actual = {
        "relationships": [r.to_dict() for r in service.relationship_records],
        "citation": service._citation_payload(hit),
        "prompt": service._build_prompt(
            "Where is login?", history, [hit], [], [], related
        ),
        "tight_prompt": service._build_prompt(
            "Where is login?", history, [hit], [], [], related, {"max_prompt_chars": 1}
        ),
    }
    assert actual == json.loads(BASELINE.read_text(encoding="utf-8"))


def test_original_chunker_helper_paths():
    from deepdoc.chatbot import chunker, chunk_context, relationship_chunks

    assert chunker._backend_framework_lines is chunk_context._backend_framework_lines
    assert chunker._vue_framework_lines is chunk_context._vue_framework_lines
    assert chunker._graph_node_label is relationship_chunks._graph_node_label


@pytest.mark.parametrize("enabled", [True, False])
def test_ranking_dispatches_through_service_hooks(tmp_path, enabled):
    service = _load(tmp_path)
    hits = [_hit("first"), _hit("preferred")]
    with (
        patch.object(service, "_sort_hits", wraps=service._sort_hits) as sort,
        patch.object(
            service,
            "_balanced_rerank_candidates",
            wraps=service._balanced_rerank_candidates,
        ) as balance,
        patch.object(
            service,
            "_evidence_priority",
            side_effect=lambda record, profile: (
                100 if record.chunk_id == "preferred" else 0
            ),
        ),
    ):
        code, _, _, related = service._rerank(
            "login", hits, [], [], [] if enabled else hits, {"rerank": enabled}
        )
        # Code keeps the order of the search when no model has scored it.
        assert code == (hits[::-1] if enabled else hits)
        assert related == ([] if enabled else hits[::-1])
        assert balance.call_count == int(enabled)
        assert sort.call_count == (0 if enabled else 1)
