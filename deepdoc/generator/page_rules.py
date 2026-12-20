"""Page structure, required concepts, headings and citation coverage."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..planner import DocBucket

if TYPE_CHECKING:
    from .validation import ValidationResult


def check_placeholder_sections(
    content: str,
    result: ValidationResult,
) -> None:
    placeholders = sorted(
        set(
            re.findall(
                r"\*TODO: This section \(([^)]+)\) needs to be filled in",
                content,
            )
        )
    )
    if not placeholders:
        return

    result.placeholder_sections = placeholders
    result.warnings.append(
        "Unresolved placeholder sections: " + ", ".join(placeholders[:8])
    )
    result.is_valid = False


def check_sections(content: str, bucket: DocBucket, result: ValidationResult):
    """Check that required sections appear as markdown headings."""
    if not bucket.required_sections:
        return

    # Extract all headings from the content
    headings = set()
    for match in re.finditer(r"^#{1,4}\s+(.+)$", content, re.MULTILINE):
        headings.add(match.group(1).strip().lower())

    for section in bucket.required_sections:
        found = any(_section_matches_heading(section, heading) for heading in headings)
        if not found:
            result.missing_sections.append(section)

    if result.missing_sections:
        result.warnings.append(
            f"Missing sections: {', '.join(result.missing_sections)}"
        )
        # Warning-only: heading-synonym mismatches are extremely common
        # (e.g. required "entry_points" vs LLM "Entry Points & Triggers").
        # See docs/validator_demotions.md.


def _section_matches_heading(section: str, heading: str) -> bool:
    section_norm = re.sub(r"[_-]+", " ", section.strip().lower())
    heading_norm = re.sub(r"\s+", " ", heading.strip().lower())
    if section_norm in heading_norm or heading_norm in section_norm:
        return True

    section_tokens = _meaningful_tokens(section_norm)
    heading_tokens = _meaningful_tokens(heading_norm)
    if not section_tokens or not heading_tokens:
        return False

    matched = 0
    for section_token in section_tokens:
        if any(
            heading_token.startswith(section_token)
            or section_token.startswith(heading_token)
            for heading_token in heading_tokens
        ):
            matched += 1

    required_matches = max(1, (len(section_tokens) + 1) // 2)
    return matched >= required_matches


def _meaningful_tokens(text: str) -> list[str]:
    number_words = {
        "0": "zero",
        "1": "one",
        "2": "two",
        "3": "three",
        "4": "four",
        "5": "five",
        "6": "six",
        "7": "seven",
        "8": "eight",
        "9": "nine",
        "10": "ten",
    }
    stopwords = {
        "a",
        "an",
        "and",
        "at",
        "by",
        "for",
        "from",
        "how",
        "in",
        "it",
        "of",
        "on",
        "the",
        "this",
        "to",
        "with",
    }
    return [
        number_words.get(token, token)
        for token in re.findall(r"[a-z0-9]+", text)
        if token and number_words.get(token, token) not in stopwords
    ]


def check_page_contract(
    content: str, bucket: DocBucket, result: ValidationResult
) -> None:
    contract = (bucket.generation_hints or {}).get("page_contract", {})
    if not contract:
        return

    content_lower = content.lower()
    for concept in contract.get("must_cover_concepts", []):
        concept_lower = concept.lower()
        concept_tokens = [
            token for token in re.findall(r"[a-z0-9]+", concept_lower) if len(token) > 2
        ]
        if not concept_tokens:
            continue
        if not all(token in content_lower for token in concept_tokens[:2]):
            result.missing_contract_concepts.append(concept)

    for sibling_slug in contract.get("required_sibling_links", []):
        if f"/{sibling_slug}" not in content and sibling_slug not in content:
            result.missing_sibling_links.append(sibling_slug)

    generic_headings = {
        "details",
        "diagrams",
        "implementation",
        "summary",
    }
    headings = {
        match.group(1).strip().lower()
        for match in re.finditer(r"^#{1,4}\s+(.+)$", content, re.MULTILINE)
    }
    if len(headings & generic_headings) >= 2:
        result.warnings.append("Too many generic section headings")

    if result.missing_contract_concepts:
        result.warnings.append(
            f"Missing contract concepts: {', '.join(result.missing_contract_concepts)}"
        )
        # Warning-only: contract-concept matching is keyword-based and
        # synonym-blind. See docs/validator_demotions.md.
    if result.missing_sibling_links:
        result.warnings.append(
            f"Missing sibling links: {', '.join(result.missing_sibling_links[:4])}"
        )


def check_overview_grounding(
    content: str, bucket: DocBucket, result: ValidationResult
) -> None:
    """Warn if overview/landing pages lack key structural elements."""
    hints = bucket.generation_hints or {}
    if not hints.get("is_introduction_page"):
        return

    content_lower = content.lower()
    headings = {
        match.group(1).strip().lower()
        for match in re.finditer(r"^#{1,4}\s+(.+)$", content, re.MULTILINE)
    }

    # Check for key structural elements
    has_flow = any(
        token in content_lower
        for token in ("runtime flow", "request lifecycle", "end-to-end", "sequence")
    )
    has_subsystem = any(
        token in content_lower
        for token in (
            "subsystem",
            "major component",
            "key component",
            "architecture",
        )
    )
    has_key_files = any("key file" in h or "files to know" in h for h in headings)
    has_mermaid = "```mermaid" in content

    if not has_flow:
        result.warnings.append("Overview page lacks runtime flow explanation")
    if not has_subsystem:
        result.warnings.append("Overview page lacks subsystem or component map")
    if not has_key_files:
        result.warnings.append("Overview page missing Key Files section")
    if not has_mermaid:
        result.warnings.append("Overview page has no Mermaid diagrams")


def check_citation_coverage(
    content: str,
    bucket: DocBucket,
    result: ValidationResult,
) -> None:
    """Warn when many code-entity mentions lack file:line citations."""
    symbol_mentions = [
        m
        for m in re.findall(r"`([A-Za-z_][A-Za-z0-9_]{3,}(?:\(\))?)`", content)
        if "/" not in m and "." not in m
    ]
    if not symbol_mentions:
        return
    uncited = [
        s
        for s in symbol_mentions
        if not re.search(
            re.escape(s) + r".{0,300}[a-zA-Z][a-zA-Z0-9_./-]+\.[a-zA-Z]{1,8}:\d+",
            content,
            re.DOTALL,
        )
    ]
    pct = len(uncited) / len(symbol_mentions)
    if pct > 0.6 and len(uncited) > 5:
        result.warnings.append(
            f"Low citation coverage: {len(uncited)}/{len(symbol_mentions)} "
            f"code-entity mentions have no file:line citation nearby — "
            f"add `filepath:line` after each function/class mention"
        )
