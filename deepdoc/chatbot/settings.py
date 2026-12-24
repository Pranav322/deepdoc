"""Chatbot configuration helpers."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
import zlib

from ..config import _deep_merge
from .local_models import ACCURATE_MODEL, FAST_BACKEND, FAST_MODEL

DEFAULT_CHATBOT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "index_dir": ".deepdoc/chatbot",
    "backend": {
        "base_url": "",
        "allowed_origins": [
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ],
    },
    "answer": {
        "provider": "",  # must be set in .deepdoc.yaml — run: deepdoc init --with-chatbot
        "model": "",
        "api_key_env": "DEEPDOC_CHAT_API_KEY",
        "base_url": "",
        "api_version": "",
        "temperature": 0.1,
        "max_tokens": 24000,
        "base_model": None,
        "context_window_tokens": None,
        "output_reserve_tokens": None,
        "continuation_retries": 2,
        "continuation_context_chars": 12000,
    },
    "embeddings": {
        # Local, no API key: "model2vec" is fast, "fastembed" is more accurate but can
        # take hours on a large repository. "litellm" uses a hosted model.
        "backend": FAST_BACKEND,
        "model2vec_model": FAST_MODEL,
        # https://qdrant.github.io/fastembed/examples/Supported_Models/
        "fastembed_model": ACCURATE_MODEL,
        "fastembed_batch_size": 4,
        "base_model": None,
        "max_input_tokens": None,
        "provider": "",  # only required when backend="litellm"
        "model": "",
        "api_key_env": "DEEPDOC_EMBED_API_KEY",
        "base_url": "",
        "api_version": "",
        "batch_size": 24,
    },
    "indexing": {
        "include_repo_docs": True,
        "include_tests": False,
        "repo_doc_globs": [],
        "exclude_globs": [],
        "max_file_bytes": 250000,
        "max_repo_doc_chars": 12000,
    },
    "retrieval": {
        "top_k_code": 15,
        "top_k_artifact": 8,
        "top_k_docs": 6,
        "top_k_relationship": 8,
        "candidate_top_k_code": 30,
        "candidate_top_k_artifact": 16,
        "candidate_top_k_docs": 12,
        "candidate_top_k_relationship": 12,
        "max_prompt_code_chunks": 12,
        "max_prompt_artifact_chunks": 6,
        "max_prompt_doc_chunks": 6,
        "max_prompt_relationship_chunks": 6,
        "max_prompt_chars": 120000,
        "fast_mode_use_llm_retrieval_steps": False,
        "fast_mode_iterative_retrieval": False,
        "fast_mode_max_prompt_chars": 90000,
        "deep_mode_max_prompt_chars": 180000,
        "deep_top_k_code": 16,
        "deep_top_k_relationship": 12,
        "deep_top_k_docs": 4,
        "deep_file_inventory_limit": 18,
        "lexical_retrieval": True,
        "lexical_candidate_limit": 24,
        "query_expansion": True,
        "expansion_max_queries": 3,
        "iterative_retrieval": True,
        "iterative_max_followup_queries": 2,
        "graph_neighbor_expansion": True,
        "graph_neighbor_max_files": 6,
        "graph_neighbor_code_chunks_per_file": 2,
        "graph_neighbor_artifact_chunks_per_file": 1,
        "graph_neighbor_relationship_chunks_per_file": 2,
        "graph_neighbor_max_docs": 4,
        "rerank": True,
        "rerank_candidate_limit": 32,
        "rerank_candidate_limit_per_kind": 8,
        "rerank_preview_chars": 450,
        # Order of code in the prompt: this many matches, then the functions they call
        # and the neighbouring chunks, then the other matches.
        "direct_matches_first": 8,
        "max_called_chunks": 4,
        "max_chunks_per_file": 3,
        "stitch_adjacent_code_chunks": True,
        "stitch_max_adjacent_chunks": 2,
        "deep_research_live_fallback": True,
        "live_fallback_max_files": 6,
        "live_fallback_max_per_file": 2,
        "live_fallback_context_lines": 12,
    },
    "chunking": {
        "code_chunk_lines": 120,
        "code_chunk_overlap": 20,
        "artifact_chunk_lines": 140,
        "artifact_chunk_overlap": 20,
        "max_doc_summary_chunks_per_page": 4,
        "max_doc_summary_chars": 4000,
    },
}


def get_chatbot_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    return _deep_merge(DEFAULT_CHATBOT_CONFIG, cfg.get("chatbot", {}))


def chatbot_enabled(cfg: dict[str, Any]) -> bool:
    return bool(get_chatbot_cfg(cfg).get("enabled"))


def chatbot_index_dir(repo_root: Path, cfg: dict[str, Any]) -> Path:
    chatbot_cfg = get_chatbot_cfg(cfg)
    return repo_root / chatbot_cfg.get("index_dir", DEFAULT_CHATBOT_CONFIG["index_dir"])


def configured_chatbot_backend_base_url(cfg: dict[str, Any]) -> str:
    chatbot_cfg = get_chatbot_cfg(cfg)
    backend_cfg = chatbot_cfg.get("backend", {})
    configured = backend_cfg.get("base_url", "")
    return configured.strip() if isinstance(configured, str) else ""


def chatbot_site_api_base_url(cfg: dict[str, Any]) -> str:
    """Return only explicitly configured backend URLs for generated frontend files."""
    return configured_chatbot_backend_base_url(cfg)


def chatbot_backend_base_url(cfg: dict[str, Any], repo_root: Path | None = None) -> str:
    configured = configured_chatbot_backend_base_url(cfg)
    if configured:
        return configured
    if repo_root is None:
        return f"http://127.0.0.1:{chatbot_backend_port(cfg, repo_root)}"
    return f"http://127.0.0.1:{chatbot_backend_port(cfg, repo_root)}"


def chatbot_should_start_local_backend(cfg: dict[str, Any]) -> bool:
    configured = configured_chatbot_backend_base_url(cfg)
    return not configured or _is_loopback_url(configured)


def chatbot_backend_port(cfg: dict[str, Any], repo_root: Path | None = None) -> int:
    configured = configured_chatbot_backend_base_url(cfg)
    if configured and _is_loopback_url(configured):
        parsed = urlparse(configured)
        return parsed.port or 8001
    if repo_root is None:
        return 8001
    return _default_chatbot_port(repo_root)


def chatbot_allowed_origins(cfg: dict[str, Any]) -> list[str]:
    chatbot_cfg = get_chatbot_cfg(cfg)
    backend_cfg = chatbot_cfg.get("backend", {})
    origins = backend_cfg.get("allowed_origins", [])
    resolved = list(origins) if isinstance(origins, list) else []
    preview_port = os.environ.get("DEEPDOC_CHATBOT_PREVIEW_PORT", "").strip()
    if preview_port:
        for host in ("localhost", "127.0.0.1"):
            origin = f"http://{host}:{preview_port}"
            if origin not in resolved:
                resolved.append(origin)
    return resolved


def resolve_service_api_key(service_cfg: dict[str, Any]) -> str | None:
    env_var = service_cfg.get("api_key_env", "")
    return os.environ.get(env_var) if env_var else None


def service_model_identity(service_cfg: dict[str, Any]) -> str:
    backend = service_cfg.get("backend", "")
    model = service_cfg.get("model", "")
    if backend == "fastembed":
        model = service_cfg.get("fastembed_model", model)
    elif backend == FAST_BACKEND:
        model = service_cfg.get("model2vec_model") or FAST_MODEL
    return "|".join(
        [
            backend,
            service_cfg.get("provider", ""),
            model,
            service_cfg.get("base_url", ""),
            service_cfg.get("api_version", ""),
        ]
    )


def _default_chatbot_port(repo_root: Path) -> int:
    checksum = zlib.crc32(str(repo_root.resolve()).encode("utf-8"))
    return 8100 + (checksum % 700)


def _is_loopback_url(url: str) -> bool:
    parsed = urlparse(url)
    hostname = (parsed.hostname or "").lower()
    return hostname in {"localhost", "127.0.0.1", "::1"}
