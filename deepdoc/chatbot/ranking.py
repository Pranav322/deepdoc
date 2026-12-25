"""Stable relevance ordering, candidate selection and optional model reranking."""

from __future__ import annotations

from itertools import zip_longest
from typing import Any, Callable

from ..llm import ModelCapabilityError
from ..source_metadata import LOW_TRUST_KINDS, classify_source_kind
from .types import RetrievedChunk


def evidence_priority(record: Any, profile: dict[str, Any]) -> float:
    priority = 0.0
    supporting_requested = profile.get("supporting_requested")
    if record.publication_tier == "core":
        priority += 1.5 if supporting_requested else 3.0
    elif record.publication_tier == "supporting":
        priority += 2.5 if supporting_requested else 1.5
    else:
        priority += 0.5

    source_kind = record.source_kind or ""
    if source_kind == "product":
        priority += 0.8 if supporting_requested else 2.5
    elif source_kind in {"config", "ops", "tooling"}:
        priority += 1.2
    elif source_kind == "docs":
        priority += 0.2
    elif source_kind in {"test", "fixture", "example", "generated"}:
        priority += 4.5 if supporting_requested else -1.0

    framework = (record.framework or "").lower()
    if framework and framework in profile.get("framework_mentions", set()):
        priority += 1.0
    chunk_subtype = str((record.metadata or {}).get("chunk_subtype", "")).lower()
    if chunk_subtype == "framework_context" and (
        profile.get("framework_focus")
        or framework in profile.get("framework_mentions", set())
    ):
        priority += 2.0

    priority += float(getattr(record, "trust_score", 0.0))
    return priority


def sort_hits(
    hits: list[RetrievedChunk],
    profile: dict[str, Any],
    *,
    priority: Callable[[Any, dict[str, Any]], float],
) -> list[RetrievedChunk]:
    return sorted(
        hits,
        key=lambda hit: (priority(hit.record, profile), hit.score),
        reverse=True,
    )


def merge_hits(
    *hit_groups: list[RetrievedChunk],
    limit: int,
) -> list[RetrievedChunk]:
    best: dict[str, RetrievedChunk] = {}
    for hits in hit_groups:
        for hit in hits:
            chunk_id = hit.record.chunk_id
            if chunk_id not in best or hit.score > best[chunk_id].score:
                best[chunk_id] = hit
    return sorted(best.values(), key=lambda hit: hit.score, reverse=True)[:limit]


# Usual constant of reciprocal rank fusion. It keeps one first place from deciding all.
_RANK_CONSTANT = 60
# A test or example has to be this many places better than product code to come first.
_LOW_TRUST_PLACES = 10


def is_low_trust(record: Any) -> bool:
    """True for tests, examples and generated code. Symbol chunks only have a path."""
    kind = record.source_kind or classify_source_kind(record.file_path or "")
    return kind in LOW_TRUST_KINDS


def fuse_hits(
    *hit_groups: list[RetrievedChunk],
    limit: int | None = None,
    weights: tuple[float, ...] = (),
) -> list[RetrievedChunk]:
    """Combine ranked lists by position.

    Similarities and keyword scores are on different scales, so comparing them would
    let one kind of search win every time. Hits keep their own score.
    """
    places: dict[str, float] = {}
    best: dict[str, RetrievedChunk] = {}
    for group, hits in enumerate(hit_groups):
        weight = weights[group] if weights else 1.0
        for place, hit in enumerate(hits, 1):
            chunk_id = hit.record.chunk_id
            places[chunk_id] = places.get(chunk_id, 0.0) + weight / (
                _RANK_CONSTANT + place
            )
            if chunk_id not in best or hit.score > best[chunk_id].score:
                best[chunk_id] = hit
    # Stable, so equal places keep the order of the lists.
    return [best[i] for i in sorted(best, key=lambda i: -places[i])][:limit]


def fuse_documents(
    kinds: list[tuple[list[RetrievedChunk], list[RetrievedChunk]]], limit: int
) -> list[RetrievedChunk]:
    """Combine similarity and keyword results of page summaries, pages and other docs.

    Kinds take turns, so that one does not fill the list. An exact command is often in
    one document only and similar to nothing, so the two best keyword matches are kept.
    """
    keyword = [hit for _, lexical in kinds for hit in lexical]
    best = sorted(keyword, key=lambda hit: hit.score, reverse=True)[:2]
    fused = [fuse_hits(semantic, lexical) for semantic, lexical in kinds]
    turns = [hit for row in zip_longest(*fused) for hit in row if hit is not None]
    return append_hits(append_hits([], best), turns, limit)


def append_hits(
    hits: list[RetrievedChunk], more: list[RetrievedChunk], limit: int | None = None
) -> list[RetrievedChunk]:
    """Add hits that were found through others. They never come before a match."""
    unique: dict[str, RetrievedChunk] = {}
    for hit in [*hits, *more]:
        unique.setdefault(hit.record.chunk_id, hit)
    return list(unique.values())[:limit]


def order_code(
    hits: list[RetrievedChunk], profile: dict[str, Any]
) -> list[RetrievedChunk]:
    """Keep the order by relevance, and move tests and examples back a little.

    They stay in the list, because some behaviour is only visible in a test.
    """
    if profile.get("supporting_requested"):
        return list(hits)
    placed = sorted(
        enumerate(hits),
        key=lambda item: item[0] + is_low_trust(item[1].record) * _LOW_TRUST_PLACES,
    )
    return [hit for _, hit in placed]


def spread_over_files(
    hits: list[RetrievedChunk], per_file: int
) -> list[RetrievedChunk]:
    """Drop repeated lines, and move the fourth and later part of a file to the end."""
    first, later = [], []
    shown: dict[str, list[tuple[int, int]]] = {}
    for hit in hits:
        start, end = hit.record.start_line, hit.record.end_line
        ranges = shown.setdefault(hit.record.file_path, [])
        if start > 0 and any(a <= start and end <= b for a, b in ranges):
            continue
        ranges.append((start, end))
        (first if len(ranges) <= per_file else later).append(hit)
    return first + later


def balanced_rerank_candidates(
    candidate_limit: int,
    per_kind_limit: int,
    code_hits: list[RetrievedChunk],
    artifact_hits: list[RetrievedChunk],
    doc_hits: list[RetrievedChunk],
    relationship_hits: list[RetrievedChunk],
) -> list[RetrievedChunk]:
    groups = [
        code_hits,
        artifact_hits,
        doc_hits,
        relationship_hits,
    ]
    candidates: list[RetrievedChunk] = []
    seen_ids: set[str] = set()

    def append_hit(hit: RetrievedChunk) -> None:
        if hit.record.chunk_id in seen_ids or len(candidates) >= candidate_limit:
            return
        candidates.append(hit)
        seen_ids.add(hit.record.chunk_id)

    for hits in groups:
        for hit in hits[:per_kind_limit]:
            append_hit(hit)

    if len(candidates) >= candidate_limit:
        return candidates[:candidate_limit]

    max_group_len = max((len(group) for group in groups), default=0)
    for offset in range(per_kind_limit, max_group_len):
        for hits in groups:
            if offset < len(hits):
                append_hit(hits[offset])
            if len(candidates) >= candidate_limit:
                return candidates[:candidate_limit]
    return candidates[:candidate_limit]


def prompt_budgets(
    profile: dict[str, Any],
    retrieval_cfg: dict[str, Any],
) -> dict[str, int]:
    budgets = {
        "code": retrieval_cfg["max_prompt_code_chunks"],
        "artifact": retrieval_cfg["max_prompt_artifact_chunks"],
        "docs": retrieval_cfg["max_prompt_doc_chunks"],
        "relationship": retrieval_cfg.get("max_prompt_relationship_chunks", 4),
    }
    mode = profile.get("query_mode", "general")
    if mode == "identifier":
        budgets["code"] = max(budgets["code"], 14)
        budgets["artifact"] = max(budgets["artifact"], 6)
        budgets["docs"] = max(4, budgets["docs"])
        budgets["relationship"] = max(budgets["relationship"], 7)
    elif mode == "runtime":
        budgets["code"] = max(budgets["code"], 14)
        budgets["relationship"] = max(budgets["relationship"], 8)
        budgets["artifact"] = max(budgets["artifact"], 6)
        budgets["docs"] = max(budgets["docs"], 6)
    elif mode == "architecture":
        budgets["docs"] = max(budgets["docs"], 8)
        budgets["relationship"] = max(budgets["relationship"], 8)
        budgets["code"] = max(10, budgets["code"] - 1)
    elif mode == "config":
        budgets["artifact"] = max(budgets["artifact"], 8)
        budgets["docs"] = max(budgets["docs"], 6)
        budgets["relationship"] = max(budgets["relationship"], 6)
    elif mode == "flow":
        budgets["code"] = max(budgets["code"], 16)
        budgets["artifact"] = max(budgets["artifact"], 6)
        budgets["docs"] = max(budgets["docs"], 6)
        budgets["relationship"] = max(budgets["relationship"], 8)
    return budgets


def rerank(
    question: str,
    code_hits: list[RetrievedChunk],
    artifact_hits: list[RetrievedChunk],
    doc_hits: list[RetrievedChunk],
    relationship_hits: list[RetrievedChunk],
    retrieval_cfg: dict[str, Any],
    *,
    chat_client: Any,
    sort_group: Callable[[list[RetrievedChunk], dict[str, Any]], list[RetrievedChunk]],
    balance: Callable[..., list[RetrievedChunk]],
    priority: Callable[[Any, dict[str, Any]], float],
    question_support_profile: Callable[[str], dict[str, Any]],
) -> tuple[
    list[RetrievedChunk],
    list[RetrievedChunk],
    list[RetrievedChunk],
    list[RetrievedChunk],
]:
    """LLM-based reranking of candidate chunks for better precision."""

    def fallback():
        profile = question_support_profile(question)
        return (
            order_code(code_hits, profile),
            order_code(artifact_hits, profile),
            sort_group(doc_hits, profile),
            sort_group(relationship_hits, profile),
        )

    if not retrieval_cfg.get("rerank", False):
        return fallback()

    candidate_limit = retrieval_cfg.get("rerank_candidate_limit", 32)
    per_kind_limit = retrieval_cfg.get(
        "rerank_candidate_limit_per_kind",
        max(1, candidate_limit // 4),
    )
    preview_chars = retrieval_cfg.get("rerank_preview_chars", 450)
    all_hits = code_hits + artifact_hits + doc_hits + relationship_hits
    if not all_hits:
        return code_hits, artifact_hits, doc_hits, relationship_hits

    candidates = balance(
        candidate_limit,
        per_kind_limit,
        code_hits,
        artifact_hits,
        doc_hits,
        relationship_hits,
    )

    system_prompt, rerank_prompt, candidates = _prepare_rerank_prompt(
        question,
        candidates,
        preview_chars,
        getattr(chat_client, "fit_prompt_sections", None),
    )
    if not candidates:
        return fallback()

    try:
        raw = chat_client.complete(
            system_prompt,
            rerank_prompt,
        )
        scores = _parse_scores(raw, len(candidates))
        # Re-sort candidates by LLM relevance score
        profile = question_support_profile(question)
        scored_hits = sorted(
            zip(scores, candidates, strict=False),
            key=lambda item: (
                # The model has read the chunk, so its score counts most. Its kind
                # moves it by up to two of ten points.
                item[0] + 0.3 * priority(item[1].record, profile),
                item[1].score,
            ),
            reverse=True,
        )

        # Split back into kind-based buckets
        reranked_code = [h for _, h in scored_hits if h.record.kind == "code"]
        reranked_artifact = [h for _, h in scored_hits if h.record.kind == "artifact"]
        reranked_doc = [
            h
            for _, h in scored_hits
            if h.record.kind in {"doc_summary", "doc_full", "repo_doc"}
        ]
        reranked_relationship = [
            h for _, h in scored_hits if h.record.kind == "relationship"
        ]

        return (
            reranked_code,
            reranked_artifact,
            reranked_doc,
            reranked_relationship,
        )

    except ModelCapabilityError:
        raise
    except Exception:
        return fallback()


def _prepare_rerank_prompt(
    question: str,
    candidates: list[RetrievedChunk],
    preview_chars: int,
    fit_prompt: Callable[..., Any] | None,
) -> tuple[str, str, list[RetrievedChunk]]:
    """Keep the score positions aligned with the candidates that fit the prompt."""
    # Build numbered list of chunk previews for the LLM
    previews = []
    for i, hit in enumerate(candidates):
        metadata_bits = [
            hit.record.file_path or hit.record.doc_path,
            hit.record.title,
            hit.record.section_name,
            ", ".join(hit.record.symbol_names[:4]),
        ]
        preview = hit.record.text[:preview_chars].replace("\n", " ")
        header = " | ".join(bit for bit in metadata_bits if bit)
        previews.append(f"{i + 1}. [{hit.record.kind}] {header} :: {preview}")

    system_prompt = "You are a relevance scorer. Output only numbers, one per line."
    if callable(fit_prompt):

        def _render(sections: dict[str, str]) -> str:
            return (
                f"Question: {sections['question']}\n\n"
                "Rate each chunk's relevance to the question on a scale of 0 to 10. "
                "Return ONLY the scores, one number per line, in the same order.\n\n"
                + "\n".join(
                    sections.get(f"candidate_{index}", "")
                    for index in range(len(previews))
                )
            )

        fitted = fit_prompt(
            system=system_prompt,
            render_prompt=_render,
            required_sections={"question": question},
            optional_sections=[
                (f"candidate_{index}", [preview])
                for index, preview in enumerate(previews)
            ],
            step_name="chatbot reranker",
        )
        candidates = [
            candidate
            for index, candidate in enumerate(candidates)
            if f"candidate_{index}" not in fitted.omitted_records
        ]
        rerank_prompt = fitted.prompt
    else:
        rerank_prompt = (
            f"Question: {question}\n\n"
            "Rate each chunk's relevance to the question on a scale of 0 to 10. "
            "Return ONLY the scores, one number per line, in the same order.\n\n"
            + "\n".join(previews)
        )
    return system_prompt, rerank_prompt, candidates


def _parse_scores(raw: str, count: int) -> list[float]:
    scores = []
    for line in raw.strip().splitlines():
        cleaned = line.strip().rstrip(".")
        # Strip leading number prefix like "1. " or "1: "
        for sep in (". ", ": ", "- "):
            if sep in cleaned:
                cleaned = cleaned.split(sep, 1)[-1].strip()
        try:
            scores.append(float(cleaned))
        except ValueError:
            scores.append(0.0)

    # Pad or truncate scores to match candidates
    while len(scores) < count:
        scores.append(0.0)
    scores = scores[:count]

    return scores
