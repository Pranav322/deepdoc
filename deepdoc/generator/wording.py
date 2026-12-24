"""Remove sentences about how a page was written instead of what it documents."""

from __future__ import annotations

import re

from .route_text import blocks

# Products have evidence, snippets and exact values of their own, so only a sentence
# that says what was missing from the input the writer was given counts.
_TALK = re.compile(
    r"(?:\b(?:not|no|only|never)|n't)\b[^.!?]*"
    r"\b(?:shown|visible|included|present|implemented|defined|evidenced)\b"
    r"[^.!?]* (?:in|from|by) the (?:available|provided|supplied|given) "
    r"(?:source(?: code)?|code|snippets?|excerpts?|evidence)\b",
    re.IGNORECASE,
)
# A full stop ends a sentence only before a new one, not in "e.g. x" or `a.b`.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z`*\[\"“])")
_PREFIX = re.compile(r"^(\s*(?:>\s?)?(?:(?:[-*+]|\d+\.)\s+)?)(.*)$")
_CALLOUT = re.compile(r"^\s*>\s*\[!\w+\]\s*$")
_UNKNOWN_LINE = re.compile(r"(\.[A-Za-z]\w{0,5}):\?+(?=`|\)|\s|$)")


def drop_evidence_talk(content: str) -> str:
    """Drop whole sentences that talk about the prompt's evidence.

    Headings, tables and code stay as they are. A list item or callout that consisted
    of nothing else goes away with its marker.
    """
    result: list[str] = []
    for language, lines in blocks(content):
        if language is not None:
            result.extend(lines)
            continue
        # A location without a line number is still useful, "file.py:??" is not.
        line = _UNKNOWN_LINE.sub(r"\1", lines[0])
        if line.lstrip().startswith(("|", "#")) or not _TALK.search(line):
            result.append(line)
            continue
        prefix, text = _PREFIX.match(line).groups()
        kept = [s for s in _SENTENCE_END.split(text) if not _TALK.search(s)]
        if kept:
            result.append(prefix + " ".join(kept))
        elif result and _CALLOUT.match(result[-1]):
            result.pop()
    return "\n".join(result)


__all__ = ["drop_evidence_talk"]
