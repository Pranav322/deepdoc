"""Answer prompt rendering and budget fitting for grounded responses."""

from __future__ import annotations

from typing import Any, Callable

from .types import EvidenceItem, RetrievedChunk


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
    if history_lines:
        required_sections.append("Conversation:\n" + "\n".join(history_lines))

    used = sum(len(section) for section in required_sections)
    if evidence:
        evidence_blocks = [
            "\n".join(
                [
                    f"[{item.id}] {item.file_path}:{item.start_line}-{item.end_line}",
                    f"kind={item.kind} role={item.role}",
                    item.snippet,
                ]
            )
            for item in evidence[:12]
        ]
        evidence_text = (
            "Source/config evidence blocks. Use these IDs for implementation claims; "
            "do not cite docs as source proof:\n" + "\n\n".join(evidence_blocks)
        )
        required_sections.append(evidence_text)
        used += len(evidence_text)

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
    optional_sections: list[tuple[str, str]] = []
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
            if used + len(chunk_text) + 10 > max_chars:
                break
            parts.append(chunk_text)
            used += len(chunk_text) + 2  # account for join separator
        if len(parts) > 1:
            optional_sections.append((label, "\n\n".join(parts)))

    required_text = "\n\n".join(required_sections)
    if not callable(fit_prompt):
        return "\n\n".join([required_text, *(text for _, text in optional_sections)])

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
            (f"optional_{index}", [text])
            for index, (_, text) in enumerate(optional_sections)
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
        "- Cite evidence IDs inline: `path/to/file.py:10-20 [E1]`.\n"
        "- Use headers (##) and bullets to organise complex answers.\n\n"
        "## Evidence hierarchy\n"
        "1. Source/config evidence blocks with IDs like [E1] are the only implementation proof. Cite these for code claims.\n"
        "2. Relationship chunks show import graphs — use to explain connections, but ground claims in source IDs.\n"
        "3. Generated docs and repo docs are reference context only — never cite as proof of code behaviour.\n"
        "4. If no source evidence supports a claim, say so rather than guessing.\n\n"
        "## Grounding rules\n"
        "- Never write `line unknown` or invent a file path or evidence ID.\n"
        "- If context is insufficient, say what's missing and suggest a more specific question.\n"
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
    evidence_blocks = []
    for item in response.get("evidence", []) or []:
        evidence_blocks.append(
            "\n".join(
                [
                    f"[{item.get('id')}] {item.get('file_path')}:{item.get('start_line')}-{item.get('end_line')}",
                    f"kind={item.get('kind')} role={item.get('role')}",
                    str(item.get("snippet", "") or ""),
                ]
            )
        )
    references = [
        f"- {item.get('kind')}: {item.get('path')} ({item.get('title') or item.get('url') or ''})"
        for item in response.get("references", []) or []
    ]
    required_prompt = (
        "Your previous answer failed evidence validation.\n\n"
        f"Question: {question}\n\n"
        "Validation errors:\n"
        + "\n".join(f"- {error}" for error in errors)
        + "\n\nRules:\n"
        "- Use only evidence blocks for source/config claims.\n"
        "- Cite implementation claims with IDs like [E1].\n"
        "- Do not mention source files missing from evidence.\n"
        "- Docs are references only, never proof.\n"
        "- Never write line unknown.\n\n"
        "Evidence blocks:\n"
        + ("\n\n".join(evidence_blocks) if evidence_blocks else "(none)")
        + "\n\nReference-only docs:\n"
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
