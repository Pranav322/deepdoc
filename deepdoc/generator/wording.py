"""Remove sentences about how a page was written instead of what it documents."""

from __future__ import annotations

import re

# Each pattern needs a sign that the sentence is about missing input. "The button is not
# visible to guests" and "the type is inferred" are facts about a product.
_SOURCE = (
    r"(?:in|from|by) (?:the|this|these) (?:available |visible |provided |route )?"
    r"(?:snippets?|excerpts?|evidence|stubs?|visible code|visible source|available source)"
)
_MISSING = (
    r"(?:not|n't|cannot|no|only|unclear|uncertain|inferred|partial(?:ly)?|grounded)"
)
_UNSEEN = (
    r"(?:not|n't|only)(?: fully| directly| partially)? (?:shown|visible|evidenced)"
)
_TALK = re.compile(
    rf"\b{_MISSING}\b.*\b{_SOURCE}\b"
    rf"|\b{_SOURCE}\b.*\b{_MISSING}\b"
    r"|\b(?:directly|fully|partially|explicitly) grounded\b"
    r"|\b(?:is|are) grounded (?:in|by|for)\b"
    r"|\bthe visible (?:code|source|evidence)\b"
    r"|\bthe (?:excerpt|evidence) (?:only )?(?:shows|does not|doesn't)\b"
    r"|\bexact\b.*\b(?:is|are) (?:inferred|uncertain)\b"
    rf"|\bexact\b.*\b{_UNSEEN}\b"
    rf"|\b{_UNSEEN} (?:here|in (?:this|these|the) (?:files?|code|module))\b"
    r"|\bis not fully shown\b"
    r"|\bpage contract\b",
    re.IGNORECASE,
)
_FENCE = re.compile(r"^\s*(?:```|~~~)")
# A full stop ends a sentence only before a new one, not in "e.g. x" or `a.b`.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z`*\[\"“])")
_PREFIX = re.compile(r"^(\s*(?:>\s?)?(?:(?:[-*+]|\d+\.)\s+)?)(.*)$")
_CALLOUT = re.compile(r"^\s*>\s*\[!\w+\]\s*$")


def drop_evidence_talk(content: str) -> str:
    """Drop whole sentences that talk about the prompt's evidence.

    Headings, tables and code stay as they are. A list item or callout that consisted
    of nothing else goes away with its marker.
    """
    result: list[str] = []
    fenced = False
    for line in content.split("\n"):
        if _FENCE.match(line):
            fenced = not fenced
        if fenced or line.lstrip().startswith(("|", "#")) or not _TALK.search(line):
            result.append(line)
            continue
        prefix, text = _PREFIX.match(line).groups()
        kept = [s for s in _SENTENCE_END.split(text) if not _TALK.search(s)]
        if kept:
            result.append(prefix + " ".join(kept))
        elif result and _CALLOUT.match(result[-1]):
            result.pop()
    # A location without a line number is still useful, "file.py:??" is not.
    cleaned = re.sub(r":\?+(?=`|\)|\s|$)", "", "\n".join(result))
    return re.sub(r"\n{3,}", "\n\n", cleaned)


__all__ = ["drop_evidence_talk"]
