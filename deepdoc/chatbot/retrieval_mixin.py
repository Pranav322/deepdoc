"""Retrieval mixin for ChatbotQueryService."""

from __future__ import annotations

from functools import cached_property
import re
from pathlib import Path
from typing import Any

from . import ranking
from .constants import STOPWORD_TOKENS
from .persistence import (
    query_lexical_index,
)
from .types import (
    RetrievedChunk,
)


# Order of code in the prompt: this many matches, then the functions they call and the
# chunks next to them, then the other matches.
_MATCHES_FIRST = 8
_CALLED_CHUNKS = 4
_CHUNKS_PER_FILE = 3
_LATER_CHUNKS = 2
_ABOUT_TESTS = re.compile(
    r"\b(?:tests?|tested|testing|fixtures?|examples?|generated|mocks?|mocked|specs?|"
    r"playwright|cypress)\b|(?:^|[\W_])test_"
)
_REFERS_BACK = {
    "it",
    "its",
    "that",
    "this",
    "these",
    "those",
    "they",
    "them",
    "their",
    "there",
    "he",
    "she",
    "same",
    "instead",
    "else",
    "also",
    "then",
}

_GENERAL_WORDS = set(
    "about again another any anything are call called calls change changed code configured "
    "defined did different do does done else ever example exactly explain file files find "
    "function functions give happen happened happens has have how long many mean means "
    "more much next not now other please run runs say see should show something tell "
    "test tested tests thing things used uses using was were what when where which who "
    "why will work works would you your".split()
)
_SELF = {"self", "cls", "this", "static"}
_CALL = re.compile(r"(?<![\w$])(\w+)\s*\(")
_OWNER = re.compile(r"(?:(\w+)\s*|[)\]\"'`?]\s*)(?:\.|->|::)\s*$")
_WEB = {"javascript", "typescript", "tsx", "jsx", "vue"}


def _calls_in(text: str) -> list[tuple[str, str]]:
    """Calls as (owner, name). Calls on the result of an expression are left out."""
    calls: dict[tuple[str, str], None] = {}
    for match in _CALL.finditer(text):
        before = text[max(0, match.start() - 80) : match.start()]
        if re.search(r"\b(?:def|function|func|class|new)\s+$", before):
            if not before.rstrip().endswith("new"):
                continue
        owner = _OWNER.search(before)
        if owner and not owner[1]:
            continue
        calls[(owner[1] if owner else "", match[1])] = None
    return list(calls)


_PYTHON_IMPORT = re.compile(
    r"^[ \t]*from[ \t]+([\w.]+)[ \t]+import[ \t]+(\([^)]*\)|[^\n#]+)"
    r"|^[ \t]*import[ \t]+([\w., \t]+)",
    re.MULTILINE,
)
_WEB_IMPORT = re.compile(
    r"\bimport\s+([^;'\"]+?)\s+from\s+['\"]([^'\"]+)['\"]"
    r"|\b(?:const|let|var)\s+([^=;]+?)\s*=\s*(?:await\s+)?(?:require|import)\(['\"]([^'\"]+)"
)


def _imported_names(text: str) -> dict[str, str]:
    """Names a Python or web file imports, with where each one comes from."""
    names: dict[str, str] = {}
    for match in _PYTHON_IMPORT.finditer(text):
        for item in re.split(r",", (match[2] or match[3] or "").strip("() \n")):
            original, _, alias = item.partition(" as ")
            original, alias = original.strip(), alias.strip()
            if match[1]:
                names[alias or original] = match[1]
            elif original:
                names[alias or original.split(".")[-1]] = original
    for match in _WEB_IMPORT.finditer(text):
        source = re.sub(r"(?:/index)?\.\w{2,3}$", "", match[2] or match[4])
        for item in re.findall(
            r"[\w$]+(?:\s*(?::|\bas\b)\s*[\w$]+)?", match[1] or match[3]
        ):
            names[re.split(r"\s*(?::|\bas\b)\s*", item)[-1]] = source
    return names


def _symbol_kind(record: Any) -> str:
    return str((record.metadata or {}).get("symbol_kind", ""))


def _module_names(path: str) -> set[str]:
    """``tax`` for "shop/tax.py", and ``shop`` for "shop/__init__.py"."""
    file = Path(path)
    names = {file.stem}
    if file.stem in {"__init__", "index", "mod"}:
        names.add(file.parent.name)
    return names


def _same_language(left: Any, right: Any) -> bool:
    if not left.language or not right.language:
        return Path(left.file_path).suffix == Path(right.file_path).suffix
    return left.language == right.language or {left.language, right.language} <= _WEB


class RetrievalMixin:
    """Mixin providing retrieval and search methods for ChatbotQueryService."""

    # Symbol name to positions in ``symbol_records``, built on first use.
    _definitions: dict[str, list[int]] | None = None

    @cached_property
    def _classes(self) -> dict[str, list[Any]]:
        return {}

    @cached_property
    def _imports(self) -> dict[str, dict[str, str]]:
        return {}

    def retrieve_context(
        self,
        question: str,
        history: list[dict[str, str]] | None = None,
        *,
        original_question: str | None = None,
        mode: str = "default",
    ) -> dict[str, Any]:
        retrieval_cfg = self._retrieval_profile(mode)
        search_question = original_question or question

        queries = self._expand_query(question, retrieval_cfg)
        topic = self._previous_topic(question, history or [])
        (
            code_hits,
            artifact_hits,
            doc_hits,
            relationship_hits,
            max_raw_semantic_score,
        ) = self._search_query_batch(
            queries,
            search_question,
            retrieval_cfg,
        )

        if topic:
            earlier = self._search_query_batch(
                [f"{topic}\n{question}"], f"{topic} {search_question}", retrieval_cfg
            )
            has_topic = bool(self._topic_words(question))
            code_hits, artifact_hits, doc_hits, relationship_hits = (
                # The new question decides, and what fits both moves up.
                ranking.fuse_hits(own, before, limit=len(own) or None, weights=(1, 0.5))
                if has_topic
                # "And what happens then?" finds nothing useful on its own.
                else ranking.append_hits(before, own, limit=len(before) or None)
                for own, before in zip(
                    (code_hits, artifact_hits, doc_hits, relationship_hits), earlier
                )
            )
            max_raw_semantic_score = max(max_raw_semantic_score, earlier[4])

        followup_queries = self._derive_followup_queries(
            question,
            code_hits,
            artifact_hits,
            doc_hits,
            relationship_hits,
            retrieval_cfg,
        )
        found_later: list[RetrievedChunk] = []
        if followup_queries:
            followup_code, followup_artifact, followup_doc, followup_relationship, _ = (
                self._search_query_batch(
                    followup_queries,
                    search_question,
                    retrieval_cfg,
                )
            )
            # The list is full already, so the best new code gets places of its own.
            known = {hit.record.chunk_id for hit in code_hits}
            found_later = [
                hit
                for hit in ranking.order_code(
                    followup_code, self._question_support_profile(search_question)
                )
                if hit.record.chunk_id not in known
            ][:_LATER_CHUNKS]
            artifact_hits = ranking.append_hits(
                artifact_hits,
                followup_artifact,
                limit=self._candidate_top_k("artifact", retrieval_cfg),
            )
            doc_hits = ranking.append_hits(
                doc_hits,
                followup_doc,
                limit=max(
                    self._candidate_top_k("docs", retrieval_cfg) * 2,
                    retrieval_cfg["top_k_docs"],
                ),
            )
            relationship_hits = ranking.append_hits(
                relationship_hits,
                followup_relationship,
                limit=self._candidate_top_k("relationship", retrieval_cfg),
            )

        code_hits, artifact_hits, doc_hits, relationship_hits = (
            self._graph_neighbor_expand(
                code_hits,
                artifact_hits,
                doc_hits,
                relationship_hits,
                retrieval_cfg,
            )
        )
        code_hits = self._chain_retrieve(code_hits, relationship_hits, retrieval_cfg)
        code_hits, artifact_hits, doc_hits, relationship_hits = self._rerank(
            search_question,
            code_hits,
            artifact_hits,
            doc_hits,
            relationship_hits,
            retrieval_cfg,
        )
        code_hits = self._place_code_hits(
            search_question, code_hits, retrieval_cfg, found_later
        )
        return {
            "code_hits": code_hits[: retrieval_cfg["top_k_code"]],
            "artifact_hits": artifact_hits[: retrieval_cfg["top_k_artifact"]],
            "doc_hits": doc_hits[: retrieval_cfg["top_k_docs"]],
            "relationship_hits": relationship_hits[
                : retrieval_cfg.get("top_k_relationship", 6)
            ],
            # Raw cosine similarity from the initial semantic search, used for
            # OOD detection in query().  Graph-expansion hits excluded intentionally.
            "max_raw_semantic_score": max_raw_semantic_score,
        }

    def _previous_topic(self, question: str, history: list[dict[str, str]]) -> str:
        """The last question, when this one cannot be understood without it."""
        words = re.findall(r"[a-z']+", question.lower())
        refers_back = _REFERS_BACK & set(words) or len(words) <= 4
        if not refers_back or self._query_signals([question])["identifier_like"]:
            return ""
        asked = [m.get("content", "") for m in history if m.get("role") == "user"]
        return asked[-1].strip()[:500] if asked else ""

    def _topic_words(self, question: str) -> set[str]:
        """Words that say what a question is about, unlike "how is it done"."""
        tokens = self._query_signals([question])["tokens"]
        return {w for w in tokens if w not in _REFERS_BACK and w not in _GENERAL_WORDS}

    def _multi_query_search(
        self,
        records: list,
        vectors: Any,
        query_vectors: list[list[float]],
        top_k: int,
        *,
        vector_index: Any | None = None,
        question: str = "",
    ) -> list[RetrievedChunk]:
        """Search with multiple query vectors and merge by max score per chunk."""
        if not records:
            return []

        best: dict[str, RetrievedChunk] = {}
        for qv in query_vectors:
            hits = self._similarity_search(
                records, vectors, qv, top_k, vector_index=vector_index
            )
            for hit in hits:
                cid = hit.record.chunk_id
                if cid not in best or hit.score > best[cid].score:
                    best[cid] = hit

        del question
        return sorted(best.values(), key=lambda h: h.score, reverse=True)[:top_k]

    def _lexical_search(
        self,
        corpus: str,
        records: list[Any],
        queries: list[str],
        question: str,
        top_k: int,
    ) -> list[RetrievedChunk]:
        retrieval_cfg = self.chat_cfg["retrieval"]
        if not retrieval_cfg.get("lexical_retrieval", True) or not records:
            return []

        candidate_limit = max(top_k, retrieval_cfg.get("lexical_candidate_limit", 24))
        query_signals = self._query_signals([question, *queries])
        if not query_signals["tokens"] and not query_signals["exact_terms"]:
            return []

        by_chunk_id = {record.chunk_id: record for record in records}
        match_query = self._sqlite_match_query(query_signals)
        if match_query:
            chunk_ids = query_lexical_index(
                self.index_dir,
                corpus,
                match_query,
                candidate_limit,
            )
            hits = [
                RetrievedChunk(
                    record=by_chunk_id[chunk_id],
                    score=self._lexical_score(by_chunk_id[chunk_id], query_signals),
                )
                for chunk_id in chunk_ids
                if chunk_id in by_chunk_id
            ]
            if hits:
                return hits  # Already in the order of the keyword index.

        hits: list[RetrievedChunk] = []
        for record in records:
            score = self._lexical_score(record, query_signals)
            if score <= 0:
                continue
            hits.append(RetrievedChunk(record=record, score=score))

        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:candidate_limit]

    @staticmethod
    def _sqlite_match_query(query_signals: dict[str, Any]) -> str:
        """Every useful word of the question. The index weighs rare ones higher."""
        terms: dict[str, None] = {}
        for term in [
            *query_signals.get("exact_terms", ()),
            # Long words say more, and only so many fit.
            *sorted(query_signals.get("tokens", ()), key=len, reverse=True),
        ]:
            cleaned = re.sub(r"[^A-Za-z0-9_./-]+", " ", str(term)).strip()
            for part in cleaned.replace('"', "").split():
                if len(part) >= 2:
                    terms[part] = None
        return " OR ".join(f'"{term}"' for term in list(terms)[:32])

    def _query_signals(self, questions: list[str]) -> dict[str, Any]:
        token_set: set[str] = set()
        exact_terms: set[str] = set()
        raw_terms: set[str] = set()
        identifier_like = False

        for question in questions:
            if not question:
                continue
            lowered = question.lower()
            for match in re.findall(r"`([^`]+)`|\"([^\"]+)\"|'([^']+)'", question):
                for candidate in match:
                    normalized = candidate.strip().lower()
                    if normalized:
                        exact_terms.add(normalized)
            for raw in re.findall(r"[A-Za-z0-9_./:-]+", question):
                normalized = raw.strip().lower().strip("._:-/")
                if not normalized or len(normalized) < 2:
                    continue
                raw_terms.add(raw.lower())
                identifier_like = (
                    identifier_like
                    or any(ch in raw for ch in "._/-:")
                    or raw.upper() == raw
                    or any(ch.isdigit() for ch in raw)
                )
                if len(normalized) >= 3 and normalized not in STOPWORD_TOKENS:
                    token_set.add(normalized)
                if any(ch in raw for ch in "._/-:") or raw.upper() == raw:
                    exact_terms.add(raw.lower())
            if "/" in lowered:
                for route in re.findall(r"/[A-Za-z0-9{}_<>{}\-./:]+", lowered):
                    exact_terms.add(route.strip())

        return {
            "tokens": sorted(token_set),
            "exact_terms": sorted(exact_terms),
            "raw_terms": sorted(raw_terms),
            "identifier_like": identifier_like,
        }

    def _search_query_batch(
        self,
        queries: list[str],
        question: str,
        retrieval_cfg: dict[str, Any],
    ) -> tuple[
        list[RetrievedChunk],
        list[RetrievedChunk],
        list[RetrievedChunk],
        list[RetrievedChunk],
        float,  # max_pure_semantic_score — embedding similarity before lexical merge
    ]:
        query_vectors = self.embedding_client.embed(queries)
        candidate_top_k_code = self._candidate_top_k("code", retrieval_cfg)
        candidate_top_k_artifact = self._candidate_top_k("artifact", retrieval_cfg)
        candidate_top_k_docs = self._candidate_top_k("docs", retrieval_cfg)
        candidate_top_k_relationship = self._candidate_top_k(
            "relationship", retrieval_cfg
        )

        semantic_code_hits = self._multi_query_search(
            self.code_records,
            self.code_vectors,
            query_vectors,
            candidate_top_k_code,
            vector_index=self.code_index,
            question=question,
        )
        semantic_symbol_hits = self._multi_query_search(
            self.symbol_records,
            self.symbol_vectors,
            query_vectors,
            candidate_top_k_code,
            vector_index=self.symbol_index,
            question=question,
        )
        semantic_artifact_hits = self._multi_query_search(
            self.artifact_records,
            self.artifact_vectors,
            query_vectors,
            candidate_top_k_artifact,
            vector_index=self.artifact_index,
            question=question,
        )
        semantic_doc_summary_hits = self._multi_query_search(
            self.doc_summary_records,
            self.doc_summary_vectors,
            query_vectors,
            candidate_top_k_docs,
            vector_index=self.doc_summary_index,
            question=question,
        )
        semantic_doc_full_hits = self._multi_query_search(
            self.doc_full_records,
            self.doc_full_vectors,
            query_vectors,
            candidate_top_k_docs,
            vector_index=self.doc_full_index,
            question=question,
        )
        semantic_repo_doc_hits = self._multi_query_search(
            self.repo_doc_records,
            self.repo_doc_vectors,
            query_vectors,
            candidate_top_k_docs,
            vector_index=self.repo_doc_index,
            question=question,
        )
        lexical_code_hits = self._lexical_search(
            "code",
            self.code_records,
            queries,
            question,
            candidate_top_k_code,
        )
        lexical_symbol_hits = self._lexical_search(
            "symbol",
            self.symbol_records,
            queries,
            question,
            candidate_top_k_code,
        )
        lexical_artifact_hits = self._lexical_search(
            "artifact",
            self.artifact_records,
            queries,
            question,
            candidate_top_k_artifact,
        )
        lexical_doc_summary_hits = self._lexical_search(
            "doc_summary",
            self.doc_summary_records,
            queries,
            question,
            candidate_top_k_docs,
        )
        lexical_doc_full_hits = self._lexical_search(
            "doc_full",
            self.doc_full_records,
            queries,
            question,
            candidate_top_k_docs,
        )
        lexical_repo_doc_hits = self._lexical_search(
            "repo_doc",
            self.repo_doc_records,
            queries,
            question,
            candidate_top_k_docs,
        )
        lexical_relationship_hits = self._lexical_search(
            "relationship",
            self.relationship_records,
            queries,
            question,
            candidate_top_k_relationship,
        )
        code_hits = ranking.fuse_hits(
            semantic_code_hits,
            semantic_symbol_hits,
            lexical_code_hits,
            lexical_symbol_hits,
            limit=candidate_top_k_code,
        )
        artifact_hits = ranking.fuse_hits(
            semantic_artifact_hits,
            lexical_artifact_hits,
            limit=candidate_top_k_artifact,
        )
        doc_hits = ranking.fuse_documents(
            [
                (semantic_doc_summary_hits, lexical_doc_summary_hits),
                (semantic_doc_full_hits, lexical_doc_full_hits),
                (semantic_repo_doc_hits, lexical_repo_doc_hits),
            ],
            limit=max(candidate_top_k_docs * 2, retrieval_cfg["top_k_docs"]),
        )
        semantic_relationship_hits = self._multi_query_search(
            self.relationship_records,
            self.relationship_vectors,
            query_vectors,
            candidate_top_k_relationship,
            vector_index=self.relationship_index,
            question=question,
        )
        relationship_hits = ranking.fuse_hits(
            semantic_relationship_hits,
            lexical_relationship_hits,
            limit=candidate_top_k_relationship,
        )

        # Max pure-embedding similarity score, captured BEFORE lexical merge.
        # Lexical hits can have inflated scores from token overlap even for
        # out-of-scope questions, so only semantic scores are reliable for OOD.
        pure_semantic_hits = (
            semantic_code_hits
            + semantic_symbol_hits
            + semantic_doc_summary_hits
            + semantic_doc_full_hits
            + semantic_repo_doc_hits
        )
        max_pure_semantic_score: float = (
            max(float(h.score) for h in pure_semantic_hits)
            if pure_semantic_hits
            else 0.0
        )

        return (
            code_hits,
            artifact_hits,
            doc_hits,
            relationship_hits,
            max_pure_semantic_score,
        )

    def _candidate_top_k(self, corpus: str, retrieval_cfg: dict[str, Any]) -> int:
        if corpus == "code":
            return retrieval_cfg.get(
                "candidate_top_k_code", retrieval_cfg["top_k_code"]
            )
        if corpus == "artifact":
            return retrieval_cfg.get(
                "candidate_top_k_artifact", retrieval_cfg["top_k_artifact"]
            )
        if corpus == "docs":
            return retrieval_cfg.get(
                "candidate_top_k_docs", retrieval_cfg["top_k_docs"]
            )
        return retrieval_cfg.get(
            "candidate_top_k_relationship",
            retrieval_cfg.get("top_k_relationship", 6),
        )

    def _sort_hits(
        self, hits: list[RetrievedChunk], profile: dict[str, Any]
    ) -> list[RetrievedChunk]:
        return ranking.sort_hits(hits, profile, priority=self._evidence_priority)

    def _merge_hits(
        self,
        *hit_groups: list[RetrievedChunk],
        limit: int,
    ) -> list[RetrievedChunk]:
        return ranking.merge_hits(*hit_groups, limit=limit)

    def _hit_has_exact_query_overlap(self, question: str, hit: RetrievedChunk) -> bool:
        record = hit.record
        if record.kind == "relationship":
            return True
        haystack = " ".join(
            [
                record.text or "",
                record.file_path or "",
                record.doc_path or "",
                " ".join(record.symbol_names or []),
            ]
        ).lower()
        tokens = [
            token
            for token in re.findall(r"[a-zA-Z_][a-zA-Z0-9_]{2,}", question)
            if (len(token) >= 4 or "_" in token)
            and token.lower() not in STOPWORD_TOKENS
        ]
        return any(token.lower() in haystack for token in tokens)

    @staticmethod
    def _is_graph_expanded_hit(hit: RetrievedChunk) -> bool:
        subtype = (hit.record.metadata or {}).get("chunk_subtype", "")
        return str(subtype).startswith("graph_") or str(subtype) == "live_repo_fallback"

    def _graph_neighbor_expand(
        self,
        code_hits: list[RetrievedChunk],
        artifact_hits: list[RetrievedChunk],
        doc_hits: list[RetrievedChunk],
        relationship_hits: list[RetrievedChunk],
        retrieval_cfg: dict[str, Any],
    ) -> tuple[
        list[RetrievedChunk],
        list[RetrievedChunk],
        list[RetrievedChunk],
        list[RetrievedChunk],
    ]:
        if not retrieval_cfg.get("graph_neighbor_expansion", False):
            return code_hits, artifact_hits, doc_hits, relationship_hits

        candidate_files: list[str] = []
        candidate_doc_paths: list[str] = []
        candidate_doc_urls: list[str] = []
        seen_files: set[str] = set()
        seen_doc_paths: set[str] = set()
        seen_doc_urls: set[str] = set()

        for hit in code_hits + artifact_hits + doc_hits + relationship_hits:
            record = hit.record
            for file_path in [
                record.file_path,
                *record.linked_file_paths,
                *record.owned_files,
            ]:
                normalized = file_path.strip()
                if normalized and normalized not in seen_files:
                    seen_files.add(normalized)
                    candidate_files.append(normalized)
            for doc_path in [record.doc_path, *record.related_doc_paths]:
                normalized = doc_path.strip()
                if normalized and normalized not in seen_doc_paths:
                    seen_doc_paths.add(normalized)
                    candidate_doc_paths.append(normalized)
            for doc_url in [record.doc_url, *record.related_doc_urls]:
                normalized = doc_url.strip()
                if normalized and normalized not in seen_doc_urls:
                    seen_doc_urls.add(normalized)
                    candidate_doc_urls.append(normalized)

        max_files = retrieval_cfg.get("graph_neighbor_max_files", 6)
        code_hits = ranking.append_hits(
            code_hits,
            self._expand_hits_by_file(
                candidate_files[:max_files],
                self._code_by_file,
                self.code_records,
                retrieval_cfg.get("graph_neighbor_code_chunks_per_file", 2),
                score=0.72,
                exclude_ids={hit.record.chunk_id for hit in code_hits},
            ),
            limit=self._candidate_top_k("code", retrieval_cfg),
        )
        artifact_hits = ranking.append_hits(
            artifact_hits,
            self._expand_hits_by_file(
                candidate_files[:max_files],
                self._artifact_by_file,
                self.artifact_records,
                retrieval_cfg.get("graph_neighbor_artifact_chunks_per_file", 1),
                score=0.66,
                exclude_ids={hit.record.chunk_id for hit in artifact_hits},
            ),
            limit=self._candidate_top_k("artifact", retrieval_cfg),
        )
        relationship_hits = ranking.append_hits(
            relationship_hits,
            self._expand_hits_by_file(
                candidate_files[:max_files],
                self._relationship_by_file,
                self.relationship_records,
                retrieval_cfg.get("graph_neighbor_relationship_chunks_per_file", 2),
                score=0.7,
                exclude_ids={hit.record.chunk_id for hit in relationship_hits},
                preferred_subtypes={
                    "graph_neighbors",
                    "call_graph",
                    "framework_context",
                    "import_graph",
                    "symbol_index",
                },
            ),
            limit=self._candidate_top_k("relationship", retrieval_cfg),
        )
        doc_hits = ranking.append_hits(
            doc_hits,
            self._expand_doc_hits(
                candidate_doc_paths,
                candidate_doc_urls,
                max_chunks=retrieval_cfg.get("graph_neighbor_max_docs", 4),
                exclude_ids={hit.record.chunk_id for hit in doc_hits},
            ),
            limit=max(
                self._candidate_top_k("docs", retrieval_cfg) * 2,
                retrieval_cfg["top_k_docs"],
            ),
        )
        return code_hits, artifact_hits, doc_hits, relationship_hits

    def _lexical_score(self, record: Any, query_signals: dict[str, Any]) -> float:
        haystacks = self._record_haystacks(record)
        text_blob = haystacks["text"]
        metadata_blob = haystacks["metadata"]
        score = 0.0

        for term in query_signals["exact_terms"]:
            if len(term) < 2:
                continue
            if term == haystacks["file_name"] or term == haystacks["file_path"]:
                score += 1.5
            elif term in haystacks["file_path"]:
                score += 1.25
            elif term in haystacks["symbols"]:
                score += 1.15
            elif term in haystacks["title"] or term in haystacks["section"]:
                score += 1.0
            elif term in metadata_blob:
                score += 0.9
            elif term in text_blob:
                score += 0.75

        token_matches = 0
        for token in query_signals["tokens"]:
            if token in STOPWORD_TOKENS or len(token) < 3:
                continue
            if token in haystacks["file_path"] or token in haystacks["symbols"]:
                token_matches += 2
            elif token in metadata_blob:
                token_matches += 1
            elif token in text_blob:
                token_matches += 1
        if token_matches:
            score += min(1.2, 0.12 * token_matches)

        if query_signals["identifier_like"] and score > 0:
            score += 0.2
        return score

    def _record_haystacks(self, record: Any) -> dict[str, str]:
        file_path = (
            getattr(record, "file_path", "") or getattr(record, "doc_path", "")
        ).lower()
        return {
            "text": getattr(record, "text", "").lower(),
            "metadata": " ".join(
                filter(
                    None,
                    [
                        getattr(record, "title", ""),
                        getattr(record, "section_name", ""),
                        getattr(record, "doc_path", ""),
                        getattr(record, "doc_url", ""),
                        getattr(record, "framework", ""),
                        " ".join(getattr(record, "symbol_names", []) or []),
                        " ".join(getattr(record, "imports_summary", []) or []),
                        " ".join(getattr(record, "linked_file_paths", []) or []),
                        " ".join(getattr(record, "related_doc_paths", []) or []),
                        " ".join(getattr(record, "related_doc_urls", []) or []),
                    ],
                )
            ).lower(),
            "symbols": " ".join(getattr(record, "symbol_names", []) or []).lower(),
            "file_path": file_path,
            "file_name": Path(file_path).name.lower() if file_path else "",
            "title": getattr(record, "title", "").lower(),
            "section": getattr(record, "section_name", "").lower(),
        }

    def _index_doc_record(self, corpus: str, idx: int, record: Any) -> None:
        if record.doc_path:
            self._docs_by_path.setdefault(record.doc_path, []).append((corpus, idx))
        if record.doc_url:
            self._docs_by_url.setdefault(record.doc_url, []).append((corpus, idx))

    def _question_support_profile(self, question: str) -> dict[str, Any]:
        lower = question.lower()
        # Whole words: "special" is not "spec", and "latest" is not "test".
        supporting_requested = bool(_ABOUT_TESTS.search(lower))
        framework_mentions = re.findall(
            r"\b(falcon|django|express|fastify|laravel|vue|go)\b",
            lower,
        )
        framework_focus = any(
            token in lower
            for token in (
                "route",
                "routes",
                "router",
                "middleware",
                "handler",
                "controller",
                "viewset",
                "store",
                "pinia",
                "props",
                "emit",
                "component",
            )
        )
        query_signals = self._query_signals([question])
        query_mode = "general"
        if query_signals["identifier_like"]:
            query_mode = "identifier"
        elif any(
            token in lower
            for token in ("config", "env", "environment", "setting", "variable")
        ):
            query_mode = "config"
        elif any(
            token in lower
            for token in (
                "runtime",
                "worker",
                "job",
                "queue",
                "scheduler",
                "cron",
                "signal",
                "listener",
            )
        ):
            query_mode = "runtime"
        elif any(
            token in lower
            for token in (
                "flow",
                "lifecycle",
                "request",
                "request flow",
                "end to end",
                "how does",
                "walk through",
                "step by step",
                "trace",
            )
        ):
            query_mode = "flow"
        elif any(
            token in lower
            for token in (
                "architecture",
                "overview",
                "system",
                "why",
                "design",
                "module",
                "explain",
            )
        ):
            query_mode = "architecture"
        return {
            "supporting_requested": supporting_requested,
            "framework_mentions": set(framework_mentions),
            "framework_focus": framework_focus,
            "query_mode": query_mode,
            "exact_terms": query_signals["exact_terms"],
            "identifier_like": query_signals["identifier_like"],
        }

    def _evidence_priority(self, record: Any, profile: dict[str, Any]) -> float:
        return ranking.evidence_priority(record, profile)

    def _chain_retrieve(
        self,
        code_hits: list[RetrievedChunk],
        relationship_hits: list[RetrievedChunk],
        retrieval_cfg: dict[str, Any],
    ) -> list[RetrievedChunk]:
        """Use relationship chunks to pull in code from related files.

        When a relationship chunk (import graph) mentions files that aren't
        already in the code hits, grab their top code chunks too. This lets
        the chatbot see the full picture — e.g., OrderController + the
        OrderService it imports.
        """
        already_seen_files = {hit.record.file_path for hit in code_hits}
        already_seen_ids = {hit.record.chunk_id for hit in code_hits}
        extra_hits: list[RetrievedChunk] = []

        for rel_hit in relationship_hits:
            # Look at files mentioned in the relationship chunk's imports
            for imp in rel_hit.record.imports_summary:
                # Try to extract file paths from import statements
                for file_path, indices in self._code_by_file.items():
                    if file_path in already_seen_files:
                        continue
                    # Match if the import mentions a module/file name that
                    # corresponds to this file path
                    file_stem = Path(file_path).stem
                    file_name = Path(file_path).name
                    if file_stem in imp or file_name in imp or file_path in imp:
                        # Grab the first 2 code chunks from this related file
                        for idx in indices[:2]:
                            record = self.code_records[idx]
                            if record.chunk_id not in already_seen_ids:
                                extra_hits.append(
                                    RetrievedChunk(
                                        record=record,
                                        score=rel_hit.score
                                        * 0.8,  # slightly discount chain-retrieved
                                    )
                                )
                                already_seen_ids.add(record.chunk_id)
                        already_seen_files.add(file_path)

        # Merge: original hits first, then chain-retrieved extras
        return code_hits + extra_hits

    def _rerank(
        self,
        question: str,
        code_hits: list[RetrievedChunk],
        artifact_hits: list[RetrievedChunk],
        doc_hits: list[RetrievedChunk],
        relationship_hits: list[RetrievedChunk],
        retrieval_cfg: dict[str, Any],
    ) -> tuple[
        list[RetrievedChunk],
        list[RetrievedChunk],
        list[RetrievedChunk],
        list[RetrievedChunk],
    ]:
        return ranking.rerank(
            question,
            code_hits,
            artifact_hits,
            doc_hits,
            relationship_hits,
            retrieval_cfg,
            chat_client=self.chat_client,
            question_support_profile=self._question_support_profile,
            sort_group=self._sort_hits,
            balance=self._balanced_rerank_candidates,
            priority=self._evidence_priority,
        )

    def _balanced_rerank_candidates(
        self,
        candidate_limit: int,
        per_kind_limit: int,
        code_hits: list[RetrievedChunk],
        artifact_hits: list[RetrievedChunk],
        doc_hits: list[RetrievedChunk],
        relationship_hits: list[RetrievedChunk],
    ) -> list[RetrievedChunk]:
        return ranking.balanced_rerank_candidates(
            candidate_limit,
            per_kind_limit,
            code_hits,
            artifact_hits,
            doc_hits,
            relationship_hits,
        )

    def _select_prompt_hits(
        self,
        question: str,
        code_hits: list[RetrievedChunk],
        artifact_hits: list[RetrievedChunk],
        doc_hits: list[RetrievedChunk],
        relationship_hits: list[RetrievedChunk],
        retrieval_cfg: dict[str, Any],
    ) -> dict[str, list[RetrievedChunk]]:
        profile = self._question_support_profile(question)
        budgets = self._prompt_budgets(profile, retrieval_cfg)
        exact_terms = set(profile.get("exact_terms", []))

        return {
            "code_hits": self._reserve_and_fill_hits(
                code_hits,
                budgets["code"],
                exact_terms=exact_terms,
            ),
            "artifact_hits": self._reserve_and_fill_hits(
                artifact_hits,
                budgets["artifact"],
                exact_terms=exact_terms,
            ),
            "doc_hits": self._reserve_and_fill_hits(
                doc_hits,
                budgets["docs"],
                exact_terms=exact_terms,
            ),
            "relationship_hits": self._reserve_and_fill_hits(
                relationship_hits,
                budgets["relationship"],
                exact_terms=exact_terms,
            ),
        }

    def _reserve_and_fill_hits(
        self,
        hits: list[RetrievedChunk],
        limit: int,
        *,
        exact_terms: set[str],
    ) -> list[RetrievedChunk]:
        if limit <= 0 or not hits:
            return []

        selected: list[RetrievedChunk] = []
        selected_ids: set[str] = set()
        signals = {"exact_terms": exact_terms, "tokens": []}
        for hit in hits:
            if hit.record.chunk_id in selected_ids:
                continue
            if self._is_exact_match_hit(hit, signals):
                selected.append(hit)
                selected_ids.add(hit.record.chunk_id)
            if len(selected) >= min(2, limit):
                break

        for hit in hits:
            if len(selected) >= limit:
                break
            if hit.record.chunk_id in selected_ids:
                continue
            selected.append(hit)
            selected_ids.add(hit.record.chunk_id)
        return selected[:limit]

    def _prompt_budgets(
        self,
        profile: dict[str, Any],
        retrieval_cfg: dict[str, Any],
    ) -> dict[str, int]:
        return ranking.prompt_budgets(profile, retrieval_cfg)

    def _expand_query(self, question: str, retrieval_cfg: dict[str, Any]) -> list[str]:
        """Generate alternative search queries via LLM for better recall."""
        if not retrieval_cfg.get("query_expansion", False):
            return [question]

        max_extra = retrieval_cfg.get("expansion_max_queries", 3)
        try:
            expansion_system = (
                "Generate alternative search queries for a codebase search. "
                "Return one query per line, no numbering or bullets. "
                f"Return at most {max_extra} queries. Keep each under 20 words. "
                "Focus on different terminology: function names, class names, "
                "file patterns, technical synonyms."
            )
            raw = self.chat_client.complete(expansion_system, question)
            variants = [
                line.strip() for line in raw.strip().splitlines() if line.strip()
            ]
            variants = variants[:max_extra]
        except Exception:
            variants = []

        return [question] + variants

    def _expand_hits_by_file(
        self,
        file_paths: list[str],
        index_by_file: dict[str, list[int]],
        records: list[Any],
        per_file_limit: int,
        *,
        score: float,
        exclude_ids: set[str],
        preferred_subtypes: set[str] | None = None,
    ) -> list[RetrievedChunk]:
        hits: list[RetrievedChunk] = []
        for file_path in file_paths:
            indices = index_by_file.get(file_path, [])
            if not indices:
                continue
            selected = []
            if preferred_subtypes:
                selected.extend(
                    idx
                    for idx in indices
                    if str(
                        (records[idx].metadata or {}).get("chunk_subtype", "")
                    ).lower()
                    in preferred_subtypes
                )
                selected.extend(idx for idx in indices if idx not in selected)
            else:
                selected = list(indices)
            count = 0
            for idx in selected:
                record = records[idx]
                if record.chunk_id in exclude_ids:
                    continue
                hits.append(RetrievedChunk(record=record, score=score))
                exclude_ids.add(record.chunk_id)
                count += 1
                if count >= per_file_limit:
                    break
        return hits

    def _expand_doc_hits(
        self,
        doc_paths: list[str],
        doc_urls: list[str],
        *,
        max_chunks: int,
        exclude_ids: set[str],
    ) -> list[RetrievedChunk]:
        hits: list[RetrievedChunk] = []
        seen_pairs: set[tuple[str, int]] = set()
        for corpus, mapping_keys, lookup in (
            ("doc_path", doc_paths, self._docs_by_path),
            ("doc_url", doc_urls, self._docs_by_url),
        ):
            del corpus
            for key in mapping_keys:
                for kind, idx in lookup.get(key, []):
                    pair = (kind, idx)
                    if pair in seen_pairs:
                        continue
                    seen_pairs.add(pair)
                    if kind == "doc_summary":
                        record = self.doc_summary_records[idx]
                        score = 0.63
                    elif kind == "doc_full":
                        record = self.doc_full_records[idx]
                        score = 0.69
                    else:
                        record = self.repo_doc_records[idx]
                        score = 0.67
                    if record.chunk_id in exclude_ids:
                        continue
                    hits.append(RetrievedChunk(record=record, score=score))
                    exclude_ids.add(record.chunk_id)
                    if len(hits) >= max_chunks:
                        return hits
        return hits

    def _derive_followup_queries(
        self,
        question: str,
        code_hits: list[RetrievedChunk],
        artifact_hits: list[RetrievedChunk],
        doc_hits: list[RetrievedChunk],
        relationship_hits: list[RetrievedChunk],
        retrieval_cfg: dict[str, Any],
    ) -> list[str]:
        if not retrieval_cfg.get("iterative_retrieval", False):
            return []

        max_queries = max(0, retrieval_cfg.get("iterative_max_followup_queries", 2))
        if max_queries == 0:
            return []

        hints: list[str] = []
        seen: set[str] = set()
        for hit in (code_hits + artifact_hits + doc_hits + relationship_hits)[:10]:
            record = hit.record
            candidates = [
                record.file_path,
                Path(record.file_path).name if record.file_path else "",
                *record.owned_files[:3],
                *record.linked_file_paths[:4],
            ]
            candidates.extend(record.symbol_names[:3])
            candidates.extend(
                [
                    record.title,
                    record.section_name,
                    record.doc_path,
                    *record.related_doc_paths[:2],
                    *record.related_doc_urls[:2],
                ]
            )
            candidates.extend(record.related_bucket_slugs[:2])
            for candidate in candidates:
                normalized = candidate.strip()
                if not normalized:
                    continue
                lowered = normalized.lower()
                if lowered in seen or len(normalized) < 3:
                    continue
                seen.add(lowered)
                hints.append(normalized)

        queries: list[str] = []
        for hint in hints:
            queries.append(f"{question}\nRelated focus: {hint}")
            if len(queries) >= max_queries:
                break
        return queries

    def _stitch_code_hits(
        self,
        question: str,
        code_hits: list[RetrievedChunk],
        retrieval_cfg: dict[str, Any],
    ) -> list[RetrievedChunk]:
        """Chunks right before and after the best matches."""
        if not retrieval_cfg.get("stitch_adjacent_code_chunks", True) or not code_hits:
            return []

        query_signals = self._query_signals([question])
        per_hit = max(0, retrieval_cfg.get("stitch_max_adjacent_chunks", 2))
        if per_hit == 0:
            return []

        selected_ids = {hit.record.chunk_id for hit in code_hits}
        stitched: list[RetrievedChunk] = []
        for position, hit in enumerate(code_hits[: min(4, len(code_hits))]):
            if position > 0 and not self._is_exact_match_hit(hit, query_signals):
                continue
            stitched.extend(
                self._adjacent_code_hits(hit, per_hit=per_hit, exclude_ids=selected_ids)
            )
        return stitched

    def _place_code_hits(
        self,
        question: str,
        code_hits: list[RetrievedChunk],
        retrieval_cfg: dict[str, Any],
        found_later: list[RetrievedChunk] | None = None,
    ) -> list[RetrievedChunk]:
        """Best matches first, then the code they depend on, then the other matches."""
        matches = ranking.spread_over_files(code_hits, _CHUNKS_PER_FILE)
        count = _MATCHES_FIRST
        linked = self._called_code_hits(question, matches[:4], _CALLED_CHUNKS)
        linked += found_later or []
        linked += self._stitch_code_hits(question, matches, retrieval_cfg)[:3]
        placed = ranking.append_hits(matches[:count], linked)
        return ranking.append_hits(placed, matches[count:])

    def _called_code_hits(
        self, question: str, hits: list[RetrievedChunk], limit: int
    ) -> list[RetrievedChunk]:
        """Definitions of functions that the best matches call.

        Without them the model guesses what a call does. A name counts only when the
        repository defines it once, or once in the class that is written before it.
        """
        words = set(re.findall(r"[a-z0-9]+", question.lower()))
        shown = [
            (h.record.file_path, h.record.start_line, h.record.end_line) for h in hits
        ]
        found: dict[int, tuple[tuple[bool, int, int], float]] = {}
        for place, hit in enumerate(hits):
            if ranking.is_low_trust(hit.record):
                continue
            for order, (owner, name) in enumerate(_calls_in(hit.record.text)):
                index = self._definition_of(owner, name, hit.record)
                if index is None or index in found:
                    continue
                record = self.symbol_records[index]
                if any(
                    path == record.file_path
                    and start <= record.start_line
                    and record.end_line <= end
                    for path, start, end in shown
                ):
                    continue
                parts = set(re.findall(r"[a-z0-9]+", name.lower()))
                found[index] = ((not parts & words, place, order), hit.score)
        best = sorted(found, key=lambda index: found[index][0])[:limit]
        return [
            RetrievedChunk(
                record=self.symbol_records[index],
                score=max(0.1, found[index][1] - 0.05),
            )
            for index in best
        ]

    def _definition_of(self, owner: str, name: str, caller: Any) -> int | None:
        """The one definition that a call can mean, or None when that is not certain.

        ``owner`` is what stands before the dot. It has to be the class, the module or
        the object itself, because "client.get()" can be any "get".
        """
        if self._definitions is None:
            self._definitions = {}
            for index, record in enumerate(self.symbol_records):
                if record.symbol_names and not ranking.is_low_trust(record):
                    symbol = record.symbol_names[0]
                    self._definitions.setdefault(symbol, []).append(index)
                    if _symbol_kind(record) not in {"method", "function"}:
                        plain = symbol.replace("_", "").lower()
                        self._classes.setdefault(plain, []).append(record)
        records = self.symbol_records
        found = [
            index
            for index in self._definitions.get(name, [])
            if _same_language(records[index], caller)
        ]
        if not found:
            return None
        if owner in _SELF:
            # The method of the class around the call. Inherited ones stay open.
            around = [
                c
                for group in self._classes.values()
                for c in group
                if c.file_path == caller.file_path
                and c.start_line <= caller.start_line
                and caller.end_line <= c.end_line
            ]
            if not around:
                return None
            own = min(around, key=lambda c: c.end_line - c.start_line)
            found = [
                i
                for i in found
                if records[i].file_path == own.file_path
                and own.start_line <= records[i].start_line <= own.end_line
            ]
            return found[0] if len(found) == 1 else None
        # A bare call is never a method.
        plain_functions = [
            i
            for i in found
            if _symbol_kind(records[i]) != "method"
            and (not owner or owner in _module_names(records[i].file_path))
            and self._can_reach(caller, owner or name, records[i])
        ]
        if not owner:
            found = plain_functions
        else:
            classes = self._classes.get(owner.replace("_", "").lower(), [])
            found = [
                i
                for i in found
                if i in plain_functions
                or any(
                    c.file_path == records[i].file_path
                    and c.start_line < records[i].start_line <= c.end_line
                    for c in classes
                )
            ]
        return found[0] if len(found) == 1 else None

    def _can_reach(self, caller: Any, name: str, definition: Any) -> bool:
        """True when a file defines a name itself or imports it from the right place.

        "run()" after "from subprocess import run" is not the "run" of this repository.
        """
        if caller.file_path == definition.file_path:
            return True
        if caller.language not in {"python", *_WEB}:
            return True  # Other languages see their package without an import.
        if caller.file_path not in self._imports:
            text = getattr(self, "source_archive", {}).get(caller.file_path, "")
            self._imports[caller.file_path] = _imported_names(text)
        source = self._imports[caller.file_path].get(name)
        if source is None:
            return False
        target = Path(definition.file_path)
        places = {target.stem, *target.parts[:-1]}
        last = re.split(r"[./]", source.rstrip("./"))[-1]
        # "from . import ranking" names the folder of the file itself.
        return (
            last in places if last else target.parent == Path(caller.file_path).parent
        )

    def _adjacent_code_hits(
        self,
        hit: RetrievedChunk,
        *,
        per_hit: int,
        exclude_ids: set[str],
    ) -> list[RetrievedChunk]:
        file_path = hit.record.file_path
        if not file_path:
            return []
        indices = self._code_by_file_sorted.get(file_path, [])
        if not indices:
            return []

        current_index = None
        for offset, idx in enumerate(indices):
            if self.code_records[idx].chunk_id == hit.record.chunk_id:
                current_index = offset
                break
        if current_index is None:
            return []

        extras: list[RetrievedChunk] = []
        neighbor_offsets: list[int] = []
        for step in range(1, per_hit + 1):
            neighbor_offsets.extend([current_index - step, current_index + step])
        for neighbor_offset in neighbor_offsets:
            if neighbor_offset < 0 or neighbor_offset >= len(indices):
                continue
            record = self.code_records[indices[neighbor_offset]]
            if record.chunk_id in exclude_ids:
                continue
            extras.append(
                RetrievedChunk(record=record, score=max(0.1, hit.score - 0.05))
            )
            exclude_ids.add(record.chunk_id)
        return extras

    def _is_exact_match_hit(
        self,
        hit: RetrievedChunk,
        query_signals: dict[str, Any],
    ) -> bool:
        exact_terms = set(query_signals.get("exact_terms", []))
        if not exact_terms:
            return False
        haystacks = self._record_haystacks(hit.record)
        searchable = {
            haystacks["file_path"],
            haystacks["file_name"],
            haystacks["title"],
            haystacks["section"],
        }
        searchable.update(term for term in haystacks["symbols"].split() if term)
        text_blob = haystacks["text"]
        metadata_blob = haystacks["metadata"]
        return any(
            term in searchable or term in text_blob or term in metadata_blob
            for term in exact_terms
            if term
        )
