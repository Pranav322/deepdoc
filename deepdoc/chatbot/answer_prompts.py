"""Answer prompt rendering and budget fitting for grounded responses."""

from __future__ import annotations

import re
from typing import Any, Callable

from .grounding import explain
from .types import EvidenceItem, RetrievedChunk


# These always have to fit. The others are added while there is room.
_REQUIRED_EVIDENCE = 8


# Models that write the result first guess it, and then explain another one.
_STEPS_FIRST = (
    "How to answer: the question gives input values, so work the result out. Start with a "
    "heading `## Steps` and go through the code in order. In each step write the "
    "expression with the actual values and what it gives. After the last step write "
    "`## Result`. Do not state or hint at a result before that heading."
)


def asks_for_result(question: str) -> bool:
    """True for "what does total(3, 20) return", not for "how does total work"."""
    values = re.findall(r"(?<![\w.:/-])\d+(?:\.\d+)?(?![\w:/-])", question)
    asked = re.search(
        r"\b(?:returns?|results?|outputs?|gives?|get|values?|prices?|total|calculate|"
        r"compute|how (?:much|many))\b",
        question,
        re.IGNORECASE,
    )
    return bool(asked) and (len(values) > 1 or bool(values) and "return" in question)


def evidence_header(item: EvidenceItem) -> str:
    return (
        f"[{item.id}] {item.file_path}:{item.start_line}-{item.end_line}\n"
        f"kind={item.kind} role={item.role}"
    )


def document_path(hit: RetrievedChunk) -> str:
    return hit.record.doc_path or hit.record.file_path


def document_ids(doc_hits: list[RetrievedChunk]) -> dict[str, str]:
    """An ID for each document, so that an answer can say what it took from one."""
    paths = dict.fromkeys(filter(None, map(document_path, doc_hits)))
    return {path: f"D{number}" for number, path in enumerate(paths, 1)}


def build_prompt(
    question: str,
    history: list[dict[str, str]],
    code_hits: list[RetrievedChunk],
    artifact_hits: list[RetrievedChunk],
    doc_hits: list[RetrievedChunk],
    relationship_hits: list[RetrievedChunk] | None,
    *,
    evidence: list[EvidenceItem],
    profile: dict[str, Any],
    max_chars: int,
    fit_prompt: Callable[..., Any] | None,
    system_prompt: Callable[[], str],
) -> str:
    history_lines = []
    for item in history[-4:]:
        role = item.get("role", "user")
        content = item.get("content", "")
        if content:
            history_lines.append(f"{role.title()}: {content}")

    required_sections = [f"Question: {question}"]
    if asks_for_result(question):
        required_sections.append(_STEPS_FIRST)
    if history_lines:
        required_sections.append("Conversation:\n" + "\n".join(history_lines))

    used = sum(len(section) for section in required_sections)
    more_evidence: list[str] = []
    if evidence:
        blocks = [f"{evidence_header(item)}\n{item.snippet}" for item in evidence]
        evidence_blocks = blocks[:_REQUIRED_EVIDENCE]
        room = max_chars - used - sum(map(len, evidence_blocks))
        for block in blocks[_REQUIRED_EVIDENCE:]:
            if len(block) <= room:
                more_evidence.append(block)
                room -= len(block)
        used += sum(map(len, more_evidence))
        evidence_text = (
            "Source/config evidence blocks. Use these IDs for implementation claims; "
            "do not cite docs as source proof:\n" + "\n\n".join(evidence_blocks)
        )
        required_sections.append(evidence_text)
        used += len(evidence_text)

    # A passage in the evidence is not repeated below, which leaves room for documents.
    shown = {(item.file_path, item.start_line, item.end_line) for item in evidence}
    code_hits, artifact_hits = (
        [
            hit
            for hit in hits
            if (hit.record.file_path, hit.record.start_line, hit.record.end_line)
            not in shown
        ]
        for hits in (code_hits, artifact_hits)
    )
    sections_by_mode = {
        "identifier": [
            ("Code context", code_hits),
            ("Artifact context", artifact_hits),
            ("File relationships (imports & symbols)", relationship_hits or []),
            ("Docs context", doc_hits),
        ],
        "config": [
            ("Artifact context", artifact_hits),
            ("Code context", code_hits),
            ("Docs context", doc_hits),
            ("File relationships (imports & symbols)", relationship_hits or []),
        ],
        "architecture": [
            ("Docs context", doc_hits),
            ("File relationships (imports & symbols)", relationship_hits or []),
            ("Code context", code_hits),
            ("Artifact context", artifact_hits),
        ],
        "runtime": [
            ("Code context", code_hits),
            ("File relationships (imports & symbols)", relationship_hits or []),
            ("Artifact context", artifact_hits),
            ("Docs context", doc_hits),
        ],
    }
    optional_sections: list[tuple[str, list[str]]] = []
    if more_evidence:
        optional_sections.append(("More evidence", more_evidence))
    labels = document_ids(doc_hits)
    for label, hits in sections_by_mode.get(
        profile.get("query_mode", "general"),
        [
            ("File relationships (imports & symbols)", relationship_hits or []),
            ("Code context", code_hits),
            ("Artifact context", artifact_hits),
            ("Docs context", doc_hits),
        ],
    ):
        if not hits:
            continue
        parts = [f"{label}:"]
        for hit in hits:
            chunk_text = hit.record.text
            name = document_path(hit)
            if hits is doc_hits and name in labels:
                chunk_text = f"[{labels[name]}] document {name}\n{chunk_text}"
            if used + len(chunk_text) + 10 > max_chars:
                break
            parts.append(chunk_text)
            used += len(chunk_text) + 2  # account for join separator
        if len(parts) > 1:
            optional_sections.append((label, parts))

    required_text = "\n\n".join(required_sections)
    if not callable(fit_prompt):
        return "\n\n".join(
            [required_text, *("\n\n".join(parts) for _, parts in optional_sections)]
        )

    def _render(sections: dict[str, str]) -> str:
        return "\n\n".join(
            [
                sections["required"],
                *(
                    sections.get(f"optional_{index}", "")
                    for index, _ in enumerate(optional_sections)
                ),
            ]
        ).strip()

    fitted = fit_prompt(
        system=system_prompt(),
        render_prompt=_render,
        required_sections={"required": required_text},
        optional_sections=[
            (f"optional_{index}", [f"{part}\n" for part in parts])
            for index, (_, parts) in enumerate(optional_sections)
        ],
        step_name="chatbot answer",
    )
    return fitted.prompt


def build_system_prompt(project_name: str) -> str:
    return (
        f"You are a codebase assistant for the **{project_name}** project. "
        "You answer developer questions using ONLY the retrieved context provided in each query. "
        "Never fabricate file paths, function names, class names, or code that does not appear in the context. "
        "Never generate illustrative example code, stubs, or pseudocode unless that exact code appears in the retrieved context.\n\n"
        "## Tone and length\n"
        "Match your response length to the question:\n"
        "- **Greetings, small-talk, or vague messages** (e.g. 'hey', 'hello', 'what can you do') → reply in 1-3 sentences max. "
        "Introduce yourself briefly and invite a real question. Do NOT dump code or run through evidence blocks.\n"
        "- **Specific technical questions** → be thorough: show actual code from the evidence, walk through logic, cite evidence IDs.\n"
        "- **Broad 'explain X' questions** → give a focused overview with the most important methods/flows, not every single line.\n\n"
        "## For technical questions\n"
        "- Show the actual code from evidence blocks — prefer full implementations over paraphrasing.\n"
        "- Walk through logic step-by-step for non-obvious decisions.\n"
        "- Cite evidence IDs inline: `path/to/file.py:10-20` [E1]. The ID, file and lines must be those of one block.\n"
        "- Put an ID in every paragraph and bullet that states a fact, next to the fact it proves.\n"
        "- Use headers (##) and bullets to organise complex answers.\n\n"
        "## Evidence hierarchy\n"
        "1. Source/config evidence blocks with IDs like [E1] are the only implementation proof. Cite these for code claims.\n"
        "2. Relationship chunks show import graphs — use to explain connections, but ground claims in source IDs.\n"
        "3. Documents have IDs like [D1]. Cite them for setup steps, commands and background, never as proof of code behaviour. "
        "If a document and the code disagree, say so and follow the code.\n"
        "4. If no source evidence supports a claim, say so rather than guessing.\n\n"
        "## Grounding rules\n"
        "- Never write `line unknown` or invent a file path or evidence ID.\n"
        "- If context is insufficient, say what's missing and suggest a more specific question.\n"
        "- Before you give an exact result, check that you can see every function it passes through. If the code of one is missing "
        "and could change the result, name it, say what stays unknown, and do not give an exact value. Never assume it changes nothing.\n"
        "- Mention related doc pages naturally when they exist (e.g. 'See the Auth docs for the full flow').\n\n"
        "## Answer structure (technical questions only)\n"
        "1. One-paragraph overview of the component.\n"
        "2. Implementation details with code and evidence IDs.\n"
        "3. Key dependencies and connections.\n"
        "4. Brief summary (1-3 sentences).\n"
        "For non-technical messages skip this structure entirely — just reply naturally."
    )


def build_evidence_correction_prompt(
    question: str,
    original_prompt: str,
    response: dict[str, Any],
    errors: list[str],
    *,
    system_prompt: str,
    fit_prompt: Callable[..., Any] | None,
    default_system: Callable[[], str],
) -> str:
    evidence_blocks = [
        f"[{item.get('id')}] {item.get('file_path')}:"
        f"{item.get('start_line')}-{item.get('end_line')}\n"
        f"kind={item.get('kind')} role={item.get('role')}\n"
        f"{item.get('snippet', '') or ''}"
        for item in response.get("evidence", []) or []
    ]
    references = [
        f"- [{item['id']}] {item.get('path')}"
        for item in response.get("references", []) or []
        if item.get("id")
    ]
    required_prompt = (
        "Your previous answer failed evidence validation.\n\n"
        f"Question: {question}\n\n"
        f"Previous answer:\n{response.get('answer', '')}\n\n"
        "Problems:\n"
        + "\n".join(f"- {explain(error)}" for error in errors)
        + "\n\nRules:\n"
        "- Keep what the evidence proves, and correct or remove the rest.\n"
        "- Cite implementation claims with IDs like [E1], next to the claim. The IDs did "
        "not change.\n"
        "- Documents like [D1] prove setup steps and commands, not what code does.\n"
        "- If the evidence does not answer the question, say that instead.\n\n"
        "Evidence blocks:\n"
        + ("\n\n".join(evidence_blocks) if evidence_blocks else "(none)")
        + "\n\nDocuments you were shown:\n"
        + ("\n".join(references) if references else "(none)")
    )
    if not callable(fit_prompt):
        return (
            required_prompt
            + "\n\nOriginal retrieval prompt:\n"
            + original_prompt
            + "\n\nReturn only the corrected answer."
        )

    def _render(sections: dict[str, str]) -> str:
        return (
            sections["required"]
            + "\n\nOriginal retrieval prompt:\n"
            + sections.get("original", "")
            + "\n\nReturn only the corrected answer."
        )

    return fit_prompt(
        system=system_prompt or default_system(),
        render_prompt=_render,
        required_sections={"required": required_prompt},
        optional_sections=[("original", [original_prompt])],
        step_name="chatbot evidence correction",
    ).prompt
