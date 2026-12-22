from __future__ import annotations

from pathlib import Path

from deepdoc.chatbot.indexer import CHATBOT_CORPUS_SCHEMA_VERSION, ChatbotIndexer
from deepdoc.chatbot.persistence import CORPUS_FILES, save_corpus
from deepdoc.chatbot.settings import service_model_identity
from deepdoc.parser.base import ParsedFile, Symbol
from deepdoc.planner import RepoScan


def _scan_for(tmp_path: Path) -> RepoScan:
    return RepoScan(
        file_tree={},
        file_summaries={},
        api_endpoints=[],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=1,
        frameworks_detected=[],
        entry_points=[],
        config_files=["package.json"],
        file_line_counts={"src/auth.py": 4},
        parsed_files={
            "src/auth.py": ParsedFile(
                path=Path("src/auth.py"),
                language="python",
                symbols=[
                    Symbol(
                        name="login",
                        kind="function",
                        signature="def login(user):",
                        start_line=1,
                        end_line=4,
                    )
                ],
                imports=["from db import users"],
                raw_content="def login(user):\n    token = issue(user)\n    return token\n",
            )
        },
        file_contents={
            "src/auth.py": "def login(user):\n    token = issue(user)\n    return token\n",
        },
    )


def _seed_healthy_corpora(indexer: ChatbotIndexer) -> None:
    meta = {
        "embedding_model": service_model_identity(indexer.chatbot_cfg["embeddings"]),
        "schema_version": CHATBOT_CORPUS_SCHEMA_VERSION,
        "embedding_policy_fingerprint": indexer.embedding_policy_fingerprint,
    }
    for corpus in CORPUS_FILES:
        save_corpus(indexer.index_dir, corpus, [], [], meta=meta)
