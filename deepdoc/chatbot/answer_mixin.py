"""Answer generation mixin for ChatbotQueryService."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Callable

from ..llm import LLMOutputTruncatedError
from ..parser.registry import language_for_extension
from ..source_metadata import classify_source_kind, is_dockerfile
from . import answer_prompts, grounding
from .constants import (
    CODE_WORKSPACE_CONFIG_NAMES,
    CODE_WORKSPACE_CONFIG_SUFFIXES,
    CODE_WORKSPACE_SUFFIXES,
    REFERENCE_PATH_PATTERN,
)
from .types import (
    EvidenceItem,
    ReferenceItem,
    RetrievalDiagnostics,
    RetrievedChunk,
)


logger = logging.getLogger(__name__)

TRUNCATED_ANSWER_NOTICE = (
    "\n\n_This answer was cut off at the model's output limit and may be incomplete._"
)


class AnswerMixin:
    """Mixin providing answer generation and evidence contract methods."""

    def _complete_or_partial(self, system: str, user: str) -> tuple[str, bool]:
        """Return the answer text and whether the provider cut it off."""
        try:
            return self.chat_client.complete(system, user), False
        except LLMOutputTruncatedError as exc:
            if not exc.partial_text.strip():
                raise
            return exc.partial_text, True

    def _complete_with_continuation(
        self,
        system: str,
        user: str,
        token_callback: "Callable[[str], None] | None" = None,
    ) -> str:
        answer_cfg = self.chat_cfg.get("answer", {})
        max_retries = 0
        try:
            max_retries = max(0, int(answer_cfg.get("continuation_retries", 2)))
        except (TypeError, ValueError):
            max_retries = 2
        try:
            context_chars = max(
                400,
                int(answer_cfg.get("continuation_context_chars", 12000)),
            )
        except (TypeError, ValueError):
            context_chars = 12000

        truncated = False
        if token_callback is not None:
            chunks: list[str] = []
            try:
                for token in self.chat_client.complete_stream(system, user):
                    token_callback(token)
                    chunks.append(token)
            except LLMOutputTruncatedError:
                if not "".join(chunks).strip():
                    raise
                truncated = True
            answer = "".join(chunks)
        else:
            answer, truncated = self._complete_or_partial(system, user)
        if not answer:
            return answer

        current = answer
        retries = 0
        while retries < max_retries and (
            truncated or self._answer_looks_incomplete(current)
        ):
            if truncated:
                instruction = (
                    "The previous answer was cut off, possibly in the middle of a "
                    "word or a code line. Reply with only the text that comes next, "
                    "starting with the very next character. Include any leading "
                    "space, indentation or newline it needs. Do not repeat earlier "
                    "text, add an introduction, or reopen a code block that is "
                    "already open."
                )
            else:
                instruction = (
                    "The previous answer appears incomplete and ended abruptly. "
                    "Continue from the exact point where it stopped. "
                    "Do not repeat earlier sections. Complete any unfinished bullets, "
                    "headings, or sentences, and end with `## Summary`."
                )
            fit_continuation = getattr(
                self.chat_client, "fit_continuation_prompt", None
            )
            try:
                continuation_prompt = (
                    fit_continuation(system, instruction, current, context_chars)
                    if callable(fit_continuation)
                    else instruction
                    + "\n\nPrevious answer tail:\n"
                    + current[-context_chars:]
                )
                continuation, continuation_truncated = self._complete_or_partial(
                    system, continuation_prompt
                )
            except Exception as exc:
                # The user already has a usable partial answer; keep it.
                logger.warning("Chatbot answer continuation failed: %s", exc)
                break
            if not continuation or not continuation.strip():
                break
            merged = (
                self._append_at_cut(current, continuation)
                if truncated
                else self._merge_continuation(current, continuation)
            )
            if merged == current:
                break
            current = merged
            truncated = continuation_truncated
            retries += 1
        return current + TRUNCATED_ANSWER_NOTICE if truncated else current

    def _answer_looks_incomplete(self, answer: str) -> bool:
        if not answer:
            return False
        stripped = answer.strip()
        if len(stripped) < 260:
            return False

        lower = stripped.lower()
        score = 0
        if stripped.count("```") % 2 == 1:
            score += 2
        if re.search(r"(relationships?|dependencies?)\s*:\s*$", lower):
            score += 2
        if stripped.endswith((":", "-", "*", ",", "/", "(")):
            score += 1
        if not re.search(r"[.!?`\)\]]\s*$", stripped) and not stripped.endswith("```"):
            score += 1

        has_structured_sections = any(
            token in lower
            for token in (
                "## overview",
                "## implementation",
                "dependencies & connections",
                "## sources",
            )
        )
        if has_structured_sections and "## summary" not in lower:
            score += 1

        tail_word_match = re.search(r"([a-z0-9_]+)\W*$", lower)
        if tail_word_match and tail_word_match.group(1) in {
            "and",
            "or",
            "with",
            "to",
            "for",
            "of",
            "in",
            "when",
            "if",
            "because",
            "relationships",
            "relationship",
        }:
            score += 1
        return score >= 2

    @staticmethod
    def _append_at_cut(existing: str, continuation: str) -> str:
        """Join text cut at an arbitrary character without changing whitespace."""
        for size in range(min(len(existing), len(continuation), 800), 39, -1):
            if existing.endswith(continuation[:size]):
                return existing + continuation[size:]
        return existing + continuation

    def _merge_continuation(self, existing: str, continuation: str) -> str:
        left = existing.rstrip()
        right = continuation.strip()
        if not right:
            return left
        if right in left:
            return left

        left_lower = left.lower()
        right_lower = right.lower()
        overlap = 0
        max_overlap = min(len(left_lower), len(right_lower), 800)
        for size in range(max_overlap, 39, -1):
            if left_lower.endswith(right_lower[:size]):
                overlap = size
                break

        if overlap:
            right = right[overlap:].lstrip()
            if not right:
                return left
        return f"{left}\n\n{right}"

    @staticmethod
    def _answer_is_abstention(answer: str) -> bool:
        return grounding.abstains(answer)

    def _prompt_evidence(
        self, code_hits: list[RetrievedChunk], artifact_hits: list[RetrievedChunk]
    ) -> list[EvidenceItem]:
        """Number the passages for one answer. These IDs never change afterwards."""
        rows = self._code_workspace_citations(
            {
                "code_citations": [self._citation_payload(hit) for hit in code_hits],
                "artifact_citations": [
                    self._citation_payload(hit) for hit in artifact_hits
                ],
            },
            limit=None,
        )
        return self._evidence_from_workspace_rows(rows, mode="fast")[0]

    def _build_prompt(
        self,
        question: str,
        history: list[dict[str, str]],
        code_hits: list[RetrievedChunk],
        artifact_hits: list[RetrievedChunk],
        doc_hits: list[RetrievedChunk],
        relationship_hits: list[RetrievedChunk] | None = None,
        retrieval_cfg: dict[str, Any] | None = None,
        evidence: list[EvidenceItem] | None = None,
    ) -> str:
        retrieval_settings = retrieval_cfg or self.chat_cfg["retrieval"]
        max_chars = retrieval_settings.get("max_prompt_chars", 120000)
        profile = self._question_support_profile(question)
        if evidence is None:
            evidence = self._prompt_evidence(code_hits, artifact_hits)

        return answer_prompts.build_prompt(
            question,
            history,
            code_hits,
            artifact_hits,
            doc_hits,
            relationship_hits,
            evidence=evidence,
            profile=profile,
            max_chars=max_chars,
            fit_prompt=getattr(self.chat_client, "fit_prompt_sections", None),
            system_prompt=self._system_prompt,
        )

    def _system_prompt(self) -> str:
        return answer_prompts.build_system_prompt(self.project_name)

    def _finalize_answer_response(
        self,
        question: str,
        response: dict[str, Any],
        *,
        mode: str,
        system_prompt: str | None = None,
        original_prompt: str | None = None,
        evidence: list[EvidenceItem] | None = None,
        shown_text: str = "",
    ) -> dict[str, Any]:
        """Check the answer, correct it once, and never return one that still fails.

        ``evidence`` is what the model was shown. Its IDs stay as they are, so [E3]
        means the same passage in the prompt, the answer and the source cards.
        """
        shown_text = f"{question}\n{shown_text or original_prompt or ''}"

        known_ids = {item.id for item in evidence or []}
        known_ids |= set((response.get("document_ids") or {}).values())

        def check(answer: str) -> list[str]:
            answer = grounding.standard_ids(answer, known_ids)
            response["answer"] = answer
            if evidence is not None:
                response["prompt_evidence"] = evidence
                response["shown_text"] = shown_text
            response.update(self._workspace_payload(question, response, mode=mode))
            self._apply_evidence_contract(response, mode=mode)
            items = list(response["evidence"])
            if evidence is not None:
                ids = {item["id"] for item in items}
                items += [e.to_dict() for e in evidence if e.id not in ids]
            answer = grounding.correct_line_numbers(answer, items)
            response["answer"] = self._attach_evidence_sources(answer, response)
            errors, warnings = self._validate_answer_grounding(
                {**response, "evidence": items}
            )
            if evidence is not None:
                errors += self._unsupported_claims(
                    question,
                    answer,
                    response["answer"],
                    items,
                    shown_text,
                    # Setup steps are proven by documents, so those count too.
                    has_sources=bool(items or known_ids),
                )
            if self._answer_is_abstention(answer):
                # It can name what it looked at, but it cannot slip in a value.
                errors = [e for e in errors if "unsupported_values" in e]
            self._merge_validation_diagnostics(
                response, errors=errors, warnings=warnings
            )
            return errors

        errors = check(str(response.get("answer", "") or ""))
        retried = False
        if errors and system_prompt and original_prompt:
            retried = True
            corrected = self._corrected_answer(
                question, response, errors, system_prompt, original_prompt, evidence
            )
            if corrected:
                errors = check(corrected)
        response["diagnostics"]["validation_retried"] = retried
        response["diagnostics"]["validation_errors"] = errors
        only_values = all("unsupported_values" in error for error in errors)
        if errors and only_values and grounding.cited_ids(response["answer"]):
            # The sources are right. A pattern cannot tell a made-up value from an
            # explanation, so say which ones are open instead of dropping the answer.
            values = errors[0].partition(":")[2].split("\n")
            response["answer"] += "\n\n_Not confirmed by the sources: {}._".format(
                ", ".join(f"`{value}`" for value in values)
            )
        elif errors:
            response["diagnostics"]["validation_failed_closed"] = True
            response["answer"] = self._conservative_grounded_answer(
                question, response, errors
            )
        for name in (
            "prompt_evidence",
            "shown_text",
            "document_ids",
            "document_texts",
        ):
            response.pop(name, None)
        return response

    def _corrected_answer(
        self,
        question: str,
        response: dict[str, Any],
        errors: list[str],
        system_prompt: str,
        original_prompt: str,
        evidence: list[EvidenceItem] | None,
    ) -> str:
        """Ask once for a corrected answer. Returns "" when there is none."""
        context = response
        if evidence is not None:
            # The rest is in the original prompt, which is added when it fits.
            cited = grounding.cited_ids(response["answer"])
            first = [e for n, e in enumerate(evidence) if n < 8 or e.id in cited]
            context = {**response, "evidence": [e.to_dict() for e in first]}
        try:
            prompt = self._build_evidence_correction_prompt(
                question, original_prompt, context, errors, system_prompt=system_prompt
            )
            corrected, truncated = self._complete_or_partial(system_prompt, prompt)
        except Exception as exc:
            logger.warning("Chatbot answer correction failed: %s", exc)
            return ""
        corrected = (corrected or "").strip()
        return (
            corrected + TRUNCATED_ANSWER_NOTICE
            if corrected and truncated
            else corrected
        )

    @staticmethod
    def _unsupported_claims(
        question: str,
        answer: str,
        answer_with_sources: str,
        items: list[dict[str, Any]],
        shown_text: str,
        has_sources: bool,
    ) -> list[str]:
        if grounding.is_small_talk(question):
            return []
        errors = []
        if (
            has_sources
            and grounding.needs_sources(question, answer)
            and not grounding.cited_ids(answer_with_sources)
        ):
            errors.append("answer_has_no_sources")
        snippets = "\n".join(str(item.get("snippet", "")) for item in items)
        values = grounding.unsupported_values(answer, f"{shown_text}\n{snippets}")
        if values:
            # One per line, because "total(1, 2)" has a comma of its own.
            errors.append("answer_states_unsupported_values:" + "\n".join(values[:8]))
        return errors

    def _attach_evidence_sources(
        self,
        answer: str,
        response: dict[str, Any],
    ) -> str:
        """Add a compact evidence list when a research answer omitted IDs."""
        if grounding.cited_ids(answer):
            return answer
        evidence = list(response.get("evidence", []) or [])
        if not evidence:
            return answer
        referenced_paths = {
            path.replace("\\", "/")
            for path in self._answer_file_references(answer)
            if self._is_code_workspace_path(path.replace("\\", "/"), allow_config=True)
        }
        if not referenced_paths:
            return answer
        relevant = [
            item
            for item in evidence
            if str(item.get("file_path", "") or "").replace("\\", "/")
            in referenced_paths
        ]
        if not relevant:
            return answer
        source_lines = [
            f"- `{item.get('file_path')}:{item.get('start_line')}-{item.get('end_line')}` [{item.get('id')}]"
            for item in relevant[:8]
            if item.get("id") and item.get("file_path")
        ]
        if not source_lines:
            return answer
        return answer.rstrip() + "\n\n## Sources\n" + "\n".join(source_lines)

    def _workspace_payload(
        self,
        question: str,
        response: dict[str, Any],
        *,
        mode: str,
    ) -> dict[str, Any]:
        del question
        payload = self._workspace_defaults()
        workspace_rows = self._code_workspace_citations(response)
        payload["code_workspace_citations"] = workspace_rows
        payload["snippet_targets"] = [
            {
                "kind": row.get("kind", "code_workspace"),
                "file_path": row.get("file_path", ""),
                "title": row.get("title", ""),
                "start_line": int(row.get("start_line", 0) or 0),
                "end_line": int(row.get("end_line", 0) or 0),
                "score": float(row.get("score", 0.0) or 0.0),
                "symbol_names": list(row.get("symbol_names", []) or []),
            }
            for row in workspace_rows[:6]
        ]
        file_inventory: dict[str, dict[str, Any]] = {}
        for row in workspace_rows:
            path = str(row.get("file_path", "") or "")
            if not path:
                continue
            item = file_inventory.setdefault(
                path,
                {
                    "file_path": path,
                    "title": Path(path).name or path,
                    "score": 0.0,
                    "reasons": set(),
                    "source_kind": str(row.get("source_kind", "") or ""),
                    "publication_tier": "",
                    "symbol_names": set(),
                    "start_line": int(row.get("start_line", 0) or 0),
                    "end_line": int(row.get("end_line", 0) or 0),
                    "has_text": bool(row.get("text")),
                },
            )
            item["score"] = max(
                float(item["score"]), float(row.get("score", 0.0) or 0.0)
            )
            item["reasons"].add(str(row.get("reason", "") or "evidence"))
            for symbol in row.get("symbol_names", []) or []:
                item["symbol_names"].add(str(symbol))
        files = []
        for item in file_inventory.values():
            files.append(
                {
                    **item,
                    "reasons": sorted(item["reasons"]),
                    "symbol_names": sorted(item["symbol_names"])[:8],
                }
            )
        files.sort(
            key=lambda item: (float(item["score"]), item["file_path"]), reverse=True
        )
        payload["primary_files"] = files[:4]
        payload["supporting_files"] = files[4:10]
        payload["tabs"] = [
            {
                "file_path": item["file_path"],
                "title": item["title"],
                "initial_start_line": item.get("start_line", 0),
                "initial_end_line": item.get("end_line", 0),
                "reason": item["reasons"][0] if item.get("reasons") else "evidence",
            }
            for item in files[:4]
        ]
        payload["scan_activity"] = self._workspace_scan_activity(response, mode=mode)
        return payload

    def _workspace_scan_activity(
        self,
        response: dict[str, Any],
        *,
        mode: str,
    ) -> list[dict[str, Any]]:
        rows = []
        for kind, count, label in (
            (
                "code",
                len(response.get("code_citations", [])),
                "Retrieved code evidence",
            ),
            (
                "artifact",
                len(response.get("artifact_citations", [])),
                "Matched config evidence",
            ),
            ("docs", len(response.get("doc_links", [])), "Linked related docs"),
            (
                "relationship",
                len(response.get("relationship_citations", [])),
                "Expanded relationships",
            ),
        ):
            if count:
                rows.append({"kind": kind, "label": label, "count": count})
        return rows or [
            {"kind": mode, "label": "Prepared a grounded answer workspace", "count": 0}
        ]

    def _visible_evidence(self, response: dict[str, Any]) -> list[EvidenceItem]:
        """Passages worth showing: cited, named in the answer, or a good match."""
        answer = str(response.get("answer", "") or "")
        cited = grounding.cited_ids(answer)
        named = self._answer_file_references(answer)
        strong = {
            (row.get("file_path"), row.get("start_line"), row.get("end_line"))
            for key in ("code_citations", "artifact_citations")
            for row in response.get(key, []) or []
        }
        shown, extra = [], 0
        only_cited = grounding.opens_with_refusal(answer)
        for item in response["prompt_evidence"]:
            wanted = item.id in cited or any(
                grounding.same_file(item.file_path, path) for path in named
            )
            if not wanted and not only_cited and extra < 8:
                wanted = (item.file_path, item.start_line, item.end_line) in strong
                extra += wanted
            if wanted:
                shown.append(item)
        return shown

    def _code_workspace_citations(
        self, response: dict[str, Any], limit: int | None = 8
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        seen: set[tuple[str, int, int, str]] = set()

        def add(citation: dict[str, Any], *, reason: str) -> None:
            if not self._citation_is_code_workspace(citation):
                return
            path = str(citation.get("file_path", "") or "").strip()
            start = int(citation.get("start_line", 0) or 0)
            end = int(citation.get("end_line", 0) or 0)
            text = str(citation.get("text", "") or "")
            if not text or start <= 0 or end < start:
                text, start, end = self._snippet_for_workspace_path(
                    path,
                    start_line=start,
                    end_line=end,
                )
            if not text or start <= 0 or end < start:
                return
            key = (path, start, end, reason)
            if key in seen:
                return
            seen.add(key)
            rows.append(
                {
                    "kind": "code_workspace",
                    "file_path": path,
                    "title": citation.get("title") or Path(path).name or path,
                    "start_line": start,
                    "end_line": end,
                    "text": text,
                    "language": citation.get("language", ""),
                    "symbol_names": list(citation.get("symbol_names", []) or []),
                    "reason": reason,
                    "source_kind": citation.get("source_kind", "")
                    or classify_source_kind(path),
                    "metadata": citation.get("metadata", {}) or {},
                    "score": float(citation.get("score", 0.0) or 0.0),
                    "artifact_type": citation.get("artifact_type", ""),
                }
            )

        prompt_evidence = response.get("prompt_evidence")
        if prompt_evidence is not None:
            limit = None
            rows.extend(
                self._legacy_workspace_citation(item)
                for item in self._visible_evidence(response)
            )
        else:
            for key, reason in (
                ("code_citations", "retrieved_code"),
                ("artifact_citations", "retrieved_artifact"),
                ("live_fallback_citations", "live_fallback"),
            ):
                for citation in response.get(key, []) or []:
                    add(citation, reason=reason)

        # An answer cannot bring its own proof: a file that the model only names was
        # never read, so it gets no ID and no card.
        named = (
            self._mentioned_workspace_references(str(response.get("answer", "") or ""))
            if prompt_evidence is None
            else []
        )
        for reference in named:
            add(
                {
                    "kind": "code",
                    "file_path": reference["file_path"],
                    "start_line": reference.get("start_line", 0),
                    "end_line": reference.get("end_line", 0),
                    "source_kind": classify_source_kind(reference["file_path"]),
                },
                reason="mentioned_source",
            )

        seen_ranges: set[tuple[str, int, int]] = set()
        result: list[dict[str, Any]] = []
        for row in rows:
            key = (row["file_path"], row.get("start_line", 0), row.get("end_line", 0))
            if key not in seen_ranges:
                seen_ranges.add(key)
                result.append(row)
        return result[:limit]

    def _apply_evidence_contract(
        self,
        response: dict[str, Any],
        *,
        mode: str,
    ) -> dict[str, Any]:
        evidence, diagnostics = self._evidence_from_workspace_rows(
            list(response.get("code_workspace_citations", []) or []),
            mode=mode,
            first_free_id=1
            + max(
                # Not the count: a passage that did not fit leaves a gap.
                (int(e.id[1:]) for e in response.get("prompt_evidence") or []),
                default=0,
            ),
        )
        references = self._reference_items(response)
        diagnostics.evidence_count = len(evidence)
        diagnostics.reference_count = len(references)
        response["evidence"] = [item.to_dict() for item in evidence]
        response["references"] = [item.to_dict() for item in references]
        response["diagnostics"] = diagnostics.to_dict()
        response["code_workspace_citations"] = [
            self._legacy_workspace_citation(item) for item in evidence
        ]
        if not response.get("doc_links") and references:
            response["doc_links"] = [
                {"title": item.title, "url": item.url, "doc_path": item.path}
                for item in references
            ]
        return response

    def _evidence_from_workspace_rows(
        self,
        rows: list[dict[str, Any]],
        *,
        mode: str,
        first_free_id: int = 1,
    ) -> tuple[list[EvidenceItem], RetrievalDiagnostics]:
        diagnostics = RetrievalDiagnostics()
        evidence: list[EvidenceItem] = []
        seen: set[tuple[str, int, int]] = set()
        source_catalog = list(getattr(self, "source_catalog", []) or [])
        source_catalog_by_path = dict(
            getattr(self, "_source_catalog_by_path", {}) or {}
        )
        source_archive = dict(getattr(self, "source_archive", {}) or {})
        for row in rows:
            path = str(row.get("file_path", "") or "").strip()
            if not path or not self._citation_is_code_workspace(row):
                if path:
                    diagnostics.rejected_paths.append(path)
                continue
            start = int(row.get("start_line", 0) or 0)
            end = int(row.get("end_line", 0) or 0)
            snippet = str(row.get("text", "") or "")
            catalog_entry = source_catalog_by_path.get(path)
            if source_catalog and catalog_entry is None:
                diagnostics.rejected_paths.append(path)
                continue
            if catalog_entry is not None and (
                start <= 0 or end < start or end > catalog_entry.total_lines
            ):
                diagnostics.missing_evidence.append(path)
                continue
            if source_archive:
                archive_text = source_archive.get(path, "")
                archive_lines = archive_text.splitlines()
                if (
                    not archive_text
                    or start <= 0
                    or end < start
                    or start > len(archive_lines)
                    or end > len(archive_lines)
                ):
                    diagnostics.missing_evidence.append(path)
                    continue
                snippet = "\n".join(archive_lines[start - 1 : end])
            if not snippet or start <= 0 or end < start:
                diagnostics.missing_evidence.append(path)
                continue
            key = (path, start, end)
            if key in seen:
                continue
            seen.add(key)
            source_kind = str(row.get("source_kind", "") or "") or classify_source_kind(
                path
            )
            if is_dockerfile(path):
                source_kind = "config"
            role = self._evidence_role(row, source_kind=source_kind, mode=mode)
            evidence.append(
                EvidenceItem(
                    id=row.get("evidence_id") or f"E{first_free_id}",
                    kind="config"
                    if role == "config" or source_kind == "config"
                    else "source",
                    file_path=path,
                    start_line=start,
                    end_line=end,
                    snippet=snippet,
                    role=role,
                    confidence=round(float(row.get("score", 0.0) or 0.0), 3),
                    title=str(row.get("title", "") or Path(path).name or path),
                    language=str(
                        row.get("language", "") or self._language_for_path(path)
                    ),
                    symbol_names=list(row.get("symbol_names", []) or []),
                    source_kind=source_kind,
                    reason=str(row.get("reason", "") or ""),
                )
            )
            first_free_id += not row.get("evidence_id")
        if mode == "deep" and not evidence:
            diagnostics.warnings.append(
                "No source/config evidence was available for deep mode."
            )
        return evidence, diagnostics

    def _evidence_role(
        self, row: dict[str, Any], *, source_kind: str, mode: str
    ) -> str:
        reason = str(row.get("reason", "") or "")
        if source_kind == "config" or row.get("artifact_type"):
            return "config"
        if reason in {"investigation_step", "research_step"} or mode == "deep":
            return "implementation"
        if reason == "mentioned_source":
            return "supporting"
        return "entrypoint"

    @staticmethod
    def _legacy_workspace_citation(item: EvidenceItem) -> dict[str, Any]:
        return {
            "kind": "code_workspace",
            "file_path": item.file_path,
            "title": item.title or Path(item.file_path).name,
            "start_line": item.start_line,
            "end_line": item.end_line,
            "text": item.snippet,
            "language": item.language,
            "symbol_names": item.symbol_names,
            "reason": item.reason or item.role,
            "source_kind": item.source_kind,
            "score": item.confidence,
            "evidence_id": item.id,
        }

    def _reference_items(self, response: dict[str, Any]) -> list[ReferenceItem]:
        references: list[ReferenceItem] = []
        seen: set[tuple[str, str]] = set()

        def add(kind: str, path: str, title: str = "", url: str = "") -> None:
            normalized = str(path or "").strip()
            if not normalized:
                return
            reference_kind = (
                "generated_doc"
                if kind == "generated_doc" or normalized.startswith("docs/")
                else "repo_doc"
            )
            key = (reference_kind, normalized)
            if key in seen:
                return
            seen.add(key)
            references.append(
                ReferenceItem(
                    kind=reference_kind,
                    path=normalized,
                    title=title or Path(normalized).name or normalized,
                    url=url,
                    id=document_ids.get(normalized, ""),
                )
            )

        document_ids = response.get("document_ids") or {}
        for link in response.get("doc_links", []) or []:
            add(
                "generated_doc",
                str(link.get("doc_path", "") or ""),
                str(link.get("title", "") or ""),
                str(link.get("url", "") or ""),
            )
        for citation in response.get("doc_citations", []) or []:
            add(
                "generated_doc",
                str(
                    citation.get("doc_path", "") or citation.get("file_path", "") or ""
                ),
                str(citation.get("title", "") or ""),
                str(citation.get("doc_url", "") or citation.get("url", "") or ""),
            )
        for citation in response.get("repo_doc_citations", []) or []:
            add(
                "repo_doc",
                str(
                    citation.get("doc_path", "") or citation.get("file_path", "") or ""
                ),
                str(citation.get("title", "") or ""),
                str(citation.get("doc_url", "") or citation.get("url", "") or ""),
            )
        # Last, because the links and citations above know the title and URL.
        cited = grounding.cited_ids(str(response.get("answer", "") or ""))
        known = {item.path for item in references}
        for path, label in document_ids.items():
            if label in cited and path not in known:
                add("repo_doc", path)
        return references

    def _snippet_for_workspace_path(
        self,
        file_path: str,
        *,
        start_line: int = 0,
        end_line: int = 0,
    ) -> tuple[str, int, int]:
        content = self.source_archive.get(file_path, "")
        if content:
            lines = content.splitlines()
            start = max(1, int(start_line or 1))
            if start > len(lines):
                return "", start_line, end_line
            end = int(end_line or 0)
            if end < start:
                end = min(len(lines), start + 79)
            end = min(end, len(lines))
            return "\n".join(lines[start - 1 : end]), start, end
        for record in self.code_records + self.symbol_records + self.artifact_records:
            if record.file_path != file_path:
                continue
            if not record.text:
                continue
            return (
                record.text,
                int(start_line or record.start_line or 1),
                int(end_line or record.end_line or record.start_line or 1),
            )
        return "", start_line, end_line

    def _mentioned_workspace_references(self, *texts: str) -> list[dict[str, Any]]:
        references: list[dict[str, Any]] = []
        seen: set[tuple[str, int, int]] = set()
        pattern = re.compile(
            REFERENCE_PATH_PATTERN
            + r"(?:(?:[:#L](\d+)(?:[-:](\d+))?)|(?![:#L]\d))(?![\w/-])",
            re.IGNORECASE,
        )
        for text in texts:
            for raw_path, raw_start, raw_end in pattern.findall(str(text or "")):
                path = raw_path.lstrip("`'\",:;()[]{}").rstrip("`'\".,:;()[]{}")
                path = re.sub(r"^\./", "", path)
                if self._is_reference_doc_path(path):
                    continue
                if not self._is_code_workspace_path(path, allow_config=True):
                    continue
                start = int(raw_start or 0)
                end = int(raw_end or start or 0)
                key = (path, start, end)
                if key in seen:
                    continue
                seen.add(key)
                references.append(
                    {"file_path": path, "start_line": start, "end_line": end}
                )
        return references

    @staticmethod
    def _is_reference_doc_path(path: str) -> bool:
        normalized = str(path or "").replace("\\", "/").strip().lower()
        return (
            normalized.startswith("docs/")
            or normalized.startswith("site/")
            or normalized.startswith(".deepdoc")
            or Path(normalized).name.startswith(".deepdoc")
            or Path(normalized).suffix in {".md", ".mdx", ".rst", ".adoc", ".ipynb"}
            or (
                not Path(normalized).suffix
                and Path(normalized).name.startswith(
                    (
                        "readme",
                        "license",
                        "changelog",
                        "contributing",
                        "authors",
                        "notice",
                    )
                )
            )
        )

    @staticmethod
    def _is_code_workspace_path(
        path: str, *, kind: str = "", allow_config: bool = False
    ) -> bool:
        normalized = str(path or "").replace("\\", "/").strip()
        if not normalized:
            return False
        if AnswerMixin._is_reference_doc_path(normalized):
            return False
        if str(kind or "").startswith(("doc_", "repo_doc")):
            return False
        if classify_source_kind(normalized) == "generated":
            return False
        suffix = Path(normalized).suffix.lower()
        if suffix in CODE_WORKSPACE_SUFFIXES:
            return True
        if not allow_config:
            return False
        name = Path(normalized).name.lower()
        return (
            is_dockerfile(name)
            # "Makefile", "Procfile" and scripts without a suffix
            or (not suffix and bool(kind))
            or name in CODE_WORKSPACE_CONFIG_NAMES
            or suffix in CODE_WORKSPACE_CONFIG_SUFFIXES
        )

    def _citation_is_code_workspace(self, citation: dict[str, Any]) -> bool:
        path = str(citation.get("file_path", "") or "").strip()
        if not path:
            return False
        kind = str(citation.get("kind", "") or "")
        if kind in {"doc_summary", "doc_full", "repo_doc", "relationship"}:
            return False
        source_kind = str(
            citation.get("source_kind", "") or ""
        ) or classify_source_kind(path)
        return self._is_code_workspace_path(
            path,
            kind=kind,
            allow_config=kind in {"artifact", "code", "code_workspace"}
            or bool(citation.get("artifact_type"))
            or source_kind == "config",
        )

    @staticmethod
    def _language_for_path(path: str) -> str:
        suffix = Path(path).suffix.lower()
        return language_for_extension(suffix) or {".rb": "ruby", ".yml": "yaml"}.get(
            suffix, suffix.lstrip(".")
        )

    def _merge_validation_diagnostics(
        self,
        response: dict[str, Any],
        *,
        errors: list[str],
        warnings: list[str],
    ) -> None:
        diagnostics = dict(response.get("diagnostics", {}) or {})
        diagnostics["validation_errors"] = errors
        diagnostics["warnings"] = sorted(
            set(list(diagnostics.get("warnings", []) or []) + warnings)
        )
        response["diagnostics"] = diagnostics

    def _validate_answer_grounding(
        self, response: dict[str, Any]
    ) -> tuple[list[str], list[str]]:
        answer = str(response.get("answer", "") or "")
        evidence = list(response.get("evidence", []) or [])
        references = list(response.get("references", []) or [])
        evidence_ids = {str(item.get("id", "")) for item in evidence if item.get("id")}
        evidence_paths = {
            str(item.get("file_path", "") or "").replace("\\", "/")
            for item in evidence
            if item.get("file_path")
        }
        reference_paths = {
            str(item.get("path", "") or "").replace("\\", "/")
            for item in references
            if item.get("path")
        }
        errors: list[str] = []
        warnings: list[str] = []
        if re.search(r"\bline\s+unknown\b", answer, re.IGNORECASE):
            errors.append("answer_contains_line_unknown")
        all_ids = grounding.cited_ids(answer)
        shown_documents = dict(response.get("document_ids") or {})
        document_ids = set(shown_documents.values())
        reference_paths |= set(shown_documents)
        shown_text = str(response.get("shown_text", "") or "")
        unknown_ids = sorted(all_ids - evidence_ids - document_ids)
        if unknown_ids:
            errors.append("answer_cites_unknown_evidence:" + ",".join(unknown_ids))
        catalog = getattr(self, "_source_catalog_by_path", None) or {}
        archive = getattr(self, "source_archive", None) or {}
        line_counts = {path: entry.total_lines for path, entry in catalog.items()}
        for path in self._answer_file_references(answer):
            if path in archive and path not in line_counts:
                line_counts[path] = len(archive[path].splitlines())
        # Only its own text, because another passage does not prove this ID.
        document_texts = response.get("document_texts") or {}
        documents = [
            {
                "id": label,
                "file_path": path,
                "is_document": True,
                "snippet": document_texts.get(label, ""),
            }
            for path, label in shown_documents.items()
        ]
        errors += grounding.citation_errors(answer, evidence + documents, line_counts)
        source_refs: set[str] = set()
        doc_refs: set[str] = set()
        for path in self._answer_file_references(answer):
            normalized = path.replace("\\", "/")
            if self._is_reference_doc_path(normalized):
                doc_refs.add(normalized)
            elif self._is_code_workspace_path(normalized, allow_config=True):
                source_refs.add(normalized)
        missing_paths = sorted(
            path
            for path in source_refs
            if path not in evidence_paths
            # A passage can name another file, and so can an answer about it.
            and not grounding.names_file(shown_text, path, archive)
            and not any(
                item.endswith(f"/{path}") or path.endswith(f"/{item}")
                for item in evidence_paths
            )
        )
        missing_paths += [
            path
            for path in grounding.scripts_to_run(answer)
            if path not in archive
            and not grounding.names_file(shown_text, path, archive)
        ]
        if missing_paths:
            errors.append(
                "answer_mentions_unbacked_source_path:" + ",".join(missing_paths[:8])
            )
        docs_as_proof = sorted(
            path
            for path in doc_refs
            if not grounding.names_file(shown_text, path, archive)
            and not (
                path in reference_paths
                or any(
                    item.endswith(f"/{path}") or path.endswith(f"/{item}")
                    for item in reference_paths
                )
            )
        )
        if docs_as_proof:
            errors.append("answer_uses_docs_as_evidence:" + ",".join(docs_as_proof[:8]))
        if source_refs and evidence_ids and not all_ids:
            errors.append("answer_mentions_source_paths_without_evidence_ids")
        return errors, warnings

    @staticmethod
    def _answer_file_references(answer: str) -> set[str]:
        pattern = re.compile(
            REFERENCE_PATH_PATTERN + r"(?::\d+(?:-\d+)?)?(?![\w/-])",
            re.IGNORECASE,
        )
        return {
            match.lstrip("`'\",:;()[]{}").rstrip("`'\".,:;()[]{}").removeprefix("./")
            for match in pattern.findall(grounding.without_commands(answer))
        }

    def _build_evidence_correction_prompt(
        self,
        question: str,
        original_prompt: str,
        response: dict[str, Any],
        errors: list[str],
        *,
        system_prompt: str = "",
    ) -> str:

        return answer_prompts.build_evidence_correction_prompt(
            question,
            original_prompt,
            response,
            errors,
            system_prompt=system_prompt,
            fit_prompt=getattr(self.chat_client, "fit_prompt_sections", None),
            default_system=self._system_prompt,
        )

    def _conservative_grounded_answer(
        self,
        question: str,
        response: dict[str, Any],
        errors: list[str],
    ) -> str:
        del question, errors  # In the diagnostics. A reader cannot use them.
        evidence = list(response.get("evidence", []) or [])
        text = (
            "I could not back up an answer to this question with the sources I found, "
            "so I am not giving one."
        )
        if not evidence:
            return text + " Try naming a file, function, route or setting."
        lines = [text + " These sources are the closest matches:", ""]
        lines.extend(
            f"- `{item.get('file_path')}:{item.get('start_line')}-{item.get('end_line')}` "
            f"[{item.get('id')}]"
            for item in evidence[:5]
        )
        return "\n".join(lines)

    def _doc_links(
        self,
        doc_hits: list[RetrievedChunk],
        supporting_hits: list[RetrievedChunk],
    ) -> list[dict[str, str]]:
        links: dict[str, dict[str, str]] = {}
        for hit in doc_hits:
            if hit.record.doc_url:
                links[hit.record.doc_url] = {
                    "title": hit.record.title or hit.record.doc_url,
                    "url": hit.record.doc_url,
                    "doc_path": hit.record.doc_path,
                }
            for idx, url in enumerate(hit.record.related_doc_urls):
                title = (
                    hit.record.related_doc_titles[idx]
                    if idx < len(hit.record.related_doc_titles)
                    else hit.record.title or url
                )
                doc_path = (
                    hit.record.related_doc_paths[idx]
                    if idx < len(hit.record.related_doc_paths)
                    else hit.record.doc_path
                )
                links.setdefault(
                    url,
                    {"title": title or url, "url": url, "doc_path": doc_path},
                )
        if self.plan:
            slug_map = {page.slug: page for page in self.plan.pages}
            for hit in supporting_hits:
                for idx, url in enumerate(hit.record.related_doc_urls):
                    title = (
                        hit.record.related_doc_titles[idx]
                        if idx < len(hit.record.related_doc_titles)
                        else url
                    )
                    doc_path = (
                        hit.record.related_doc_paths[idx]
                        if idx < len(hit.record.related_doc_paths)
                        else ""
                    )
                    links.setdefault(
                        url,
                        {"title": title or url, "url": url, "doc_path": doc_path},
                    )
                for slug in hit.record.related_bucket_slugs:
                    page = slug_map.get(slug)
                    if not page:
                        continue
                    url = "/" if page.page_type == "overview" else f"/{page.slug}"
                    links.setdefault(
                        url,
                        {
                            "title": page.title,
                            "url": url,
                            "doc_path": f"{page.slug}.md",
                        },
                    )
        return list(links.values())[:5]
