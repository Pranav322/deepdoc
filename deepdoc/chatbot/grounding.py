"""Check an answer against the passages the model was shown.

Everything here is text in, findings out. A finding is a short code, optionally followed
by ":" and details. ``explain`` turns it into an instruction for the correction prompt.
"""

from __future__ import annotations

import builtins
from collections.abc import Container
from dataclasses import dataclass
from http import HTTPStatus
from math import prod
import re
from typing import Any

from .constants import REFERENCE_PATH_PATTERN

# "[E1]", "[E1, E2]", "[E1 and E2]", "[E1-E3]" and "[E1: shop/cart.py:1-9]".
_IDS = r"\[[^\[\]\n]*?(?<![\w/.-])[ED]\d+\b[^\[\]\n]*\]"
# On one line: an ID never belongs to a file in the next bullet.
_GROUP = rf"{_IDS}(?:[ \t,;]{{0,2}}{_IDS})*"
_LOCATION = (
    REFERENCE_PATH_PATTERN + r"(?:(?::|#L)(?P<start>\d+)(?:[-–](?:L)?(?P<end>\d+))?)?"
)
# "`a.py:3-9` [E1]" and "[E1] (`a.py:3-9`)".
_CITED_AFTER = re.compile(
    rf"{_LOCATION}(?![\w/])[`*)\] \t,:]{{0,4}}(?P<ids>{_GROUP})", re.IGNORECASE
)
_CITED_BEFORE = re.compile(
    rf"(?P<ids>{_GROUP})[ \t]?[(:][ \t]?[`*]{{0,3}}{_LOCATION}(?![\w/])", re.IGNORECASE
)
_ID_ON_THE_LEFT = re.compile(rf"({_GROUP})[ \t]?[`*]{{0,3}}$", re.IGNORECASE)
_FENCE = re.compile(r"^\s*(?:```|~~~).*?^\s*(?:```|~~~)\s*$", re.MULTILINE | re.DOTALL)
# The whole message, so that "Hey, what is the limit?" is still a question.
_SMALL_TALK = re.compile(
    r"\W*(?:(?:hi|hello|hey|yo|good (?:morning|afternoon|evening)|thanks|thank you|bye|"
    r"ok(?:ay)?|great|cool|there|all|everyone|again|a lot|so much|very much|how are you|"
    r"who are you|what can you do(?: for me)?|(?:can you )?help(?: me)?)\W*)+",
    re.IGNORECASE,
)
# What the model was given. "The codebase does not include discounts" is an answer,
# "the context does not include the closing time" is not.
_INPUT = r"(?:context|evidence|sources?|snippets?|excerpts?|passages?)"
_ANY_SOURCE = rf"(?:{_INPUT}|repository|repo|codebase|project|documentation|docs|documents?|files)"
_NOT = r"(?:\bnot?\b|\bnone\b|n't\b)"
_ABSTAINS = re.compile(
    rf"\b{_INPUT}\b[^.]{{0,80}}{_NOT}[^.]{{0,30}}\b(?:contain|include|mention|document|say|"
    r"specify|state|describe|provide|show|cover|answer|give|have)"
    rf"|\b{_ANY_SOURCE}\b[^.]{{0,80}}{_NOT}[^.]{{0,30}}\b(?:mention|document|say|specify|"
    r"state|describe|information|evidence)"
    rf"|{_NOT}[^.]{{0,40}}\b(?:documented|mentioned|specified|stated|described|shown|"
    rf"covered|found|answerable|evident|clear) (?:anywhere )?(?:in|from|by) [^.]{{0,30}}\b{_ANY_SOURCE}\b"
    rf"|{_NOT} (?:see|find) [^.]{{0,60}}\bin [^.]{{0,30}}\b{_ANY_SOURCE}\b"
    r"|\b(?:I|we) (?:could|can|do|did)(?:not| not|n't|'t) (?:find|answer|determine|confirm|"
    r"tell|know|have|say)\b"
    r"|\bno (?:evidence|information|mention|indication|relevant (?:code|sources))\b"
    r"|n[o']t appear to be related",
    re.IGNORECASE,
)
# Values that a correct answer uses although the code writes them in another way.
_CONSTANTS = {"true", "false", "none", "null", "nil", "undefined", "self", "this"}
_BUILTINS = {name.lower() for name in dir(builtins) if not name.startswith("_")}
_ILLUSTRATES = re.compile(
    r"\b(?:for example|for instance|e\.g\.|imagine|suppose)", re.I
)
_VERSION = re.compile(
    r"\b(?:python|node(?:\.js)?|java|php|go|version)\s+v?\d[\d.]*", re.I
)
_KEYWORDS = {"and", "or", "not", "is", "in", "if", "else", "return", "new", "bool"}
_UNITS = {
    "60": r"minute|second|hour",
    "24": r"day|hour",
    "3600": r"hour",
    "86400": r"day",
    "1000": r"\bms\b|milli|second",
    "1024": r"byte|kb|mb",
}

_EXPLANATIONS = {
    "answer_contains_line_unknown": "Never write `line unknown`.",
    "answer_cites_unknown_evidence": "These IDs do not exist: {}.",
    "answer_citation_mismatch": (
        "These file locations do not belong to the ID next to them: {}. Use the ID, "
        "file and lines of the same block."
    ),
    "answer_cites_missing_lines": "These lines do not exist in the file: {}.",
    "answer_mentions_unbacked_source_path": (
        "These files are not in the evidence, so do not mention them: {}."
    ),
    "answer_uses_docs_as_evidence": "These documents were not shown to you: {}.",
    "answer_mentions_source_paths_without_evidence_ids": (
        "Put the ID of the evidence block next to each file you mention."
    ),
    "answer_has_no_sources": (
        "Nothing in the answer cites a source. Put the ID of the block that proves it "
        "next to each claim, or say that the sources do not answer the question."
    ),
    "answer_states_unsupported_values": (
        "These values are in none of the sources: {}. Remove them, or show with an ID "
        "how they follow from the code."
    ),
}


def explain(error: str) -> str:
    code, _, details = error.partition(":")
    return _EXPLANATIONS.get(code, code.replace("_", " ")).format(
        details.replace("\n", ", ") if "values" in code else details.replace(",", ", ")
    )


def same_file(left: str, right: str) -> bool:
    """True when one path is the other, or the end of it."""
    left, right = (p.replace("\\", "/").removeprefix("./") for p in (left, right))
    return left == right or left.endswith(f"/{right}") or right.endswith(f"/{left}")


def names_file(text: Any, path: str, existing: Container[str] = ()) -> bool:
    """True when a text names this file.

    An answer that gives a folder needs that folder in the text. Where the text only has
    "cart.py", any "payments/cart.py" could be made up, so then the file has to exist, or
    the text has to name the folder on its own, as in ``Path(".state") / "ledger.json"``.
    """
    text = str(text or "")
    path = path.replace("\\", "/").removeprefix("./")
    folder, _, name = path.rpartition("/")
    written = re.findall(
        rf"[\w.@$/-]*(?<![\w.-]){re.escape(name)}(?![\w-])", text, re.IGNORECASE
    )
    if not folder:
        return bool(written)
    if any("/" in w.strip("/") and same_file(w.lower(), path.lower()) for w in written):
        return True
    only_name = any("/" not in w.strip("/") for w in written)
    return only_name and (
        path in existing
        or bool(re.search(rf"[\"']{re.escape(folder)}/?[\"']", text, re.IGNORECASE))
    )


def without_commands(text: str) -> str:
    """Blank out code blocks and inline commands, but keep file names in backticks.

    "`python manage.py migrate`" is something to type, "`shop/cart.py:3`" is a place.
    """

    def blank(span: re.Match[str]) -> str:
        rest = re.sub(_IDS, "", re.sub(_LOCATION, "", span[1], flags=re.I), flags=re.I)
        is_command = re.search(r"\s", span[1].strip()) and re.search(r"\w", rest)
        return " " * len(span[0]) if is_command else span[0]

    return re.sub(r"`([^`\n]*)`", blank, _blank_code(text))


def scripts_to_run(text: str) -> list[str]:
    """Files in a folder that an answer tells the reader to run.

    Other paths in commands can be anything, such as a file that the command creates.
    """
    found = re.findall(
        r"\b(?:python3?|node|bash|sh|ruby|php|go run|deno run)\s+(?:\./)?"
        r"((?:[\w.-]+/)+[\w.-]+\.\w+)",
        text,
    )
    return [path for path in dict.fromkeys(found) if not path.startswith("path/to/")]


def cited_ids(text: str) -> set[str]:
    """IDs in brackets, with whatever else a model writes between them.

    Code is left out, because ``D1`` and ``cells[E1]`` can be names in it.
    """

    def keep(span: re.Match[str]) -> str:
        code = span[1]
        only_ids = re.fullmatch(r"[\s\[\]ED\d,;-]+", code, re.IGNORECASE)
        # "`shop/cart.py:3 [E1]`" is a citation, "`cells[E1]`" is not.
        located = re.search(_LOCATION, code, re.IGNORECASE)
        return code if only_ids or located else " "

    text = re.sub(r"`([^`\n]*)`", keep, _FENCE.sub("\n\n", text))
    found: set[str] = set()
    groups = re.findall(_IDS, text, re.IGNORECASE)
    groups += re.findall(
        r"\((?:[ED]\d+(?:[\s,;&–-]|and)*)+\)", text, flags=re.IGNORECASE
    )
    for group in groups:
        for kind, first, last in re.findall(
            r"(?<![\w/.-])([ED])(\d+)(?:\s*(?:-|–|to)\s*\1(\d+))?\b",
            group,
            re.IGNORECASE,
        ):
            end = min(int(last or first), int(first) + 30)
            found.update(f"{kind.upper()}{n}" for n in range(int(first), end + 1))
    return found


# Only forms that say what they are. "(1)", "[1]" and "E2" alone can be a list, an array
# or an error code, and reading them as an ID would invent a source.
_NAMED_SOURCE = re.compile(
    r"```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)|`[^`\n]*`"
    r"|【\s*(?P<wide>[ED]\d+)[^】\n]{0,40}】"
    r"|[\[(]\s*(?:source|evidence)\s+(?P<number>[ED]?\d+)\s*[\])]"
    r"|\b(?P<name>(?:sources?|evidence)\s*:\s*)"
    r"(?P<listed>[ED]\d+(?:\s*(?:,|;|&|and)\s*[ED]\d+)*)\b",
    re.DOTALL | re.IGNORECASE,
)


def standard_ids(answer: str, known: set[str]) -> str:
    """Write "Sources: E1", "【E1】" or "(source 1)" as "[E1]" when that ID exists."""
    if cited_ids(answer):
        return answer

    def rewrite(match: re.Match[str]) -> str:
        written = match["wide"] or match["number"] or match["listed"]
        if not written:
            return match[0]  # Code.
        labels = [
            label if label[0] in "ED" else f"E{label}"
            for label in re.findall(r"[ED]?\d+", written.upper())
        ]
        if not known.issuperset(labels):
            return match[0]
        return (match["name"] or "") + f"[{', '.join(labels)}]"

    return _NAMED_SOURCE.sub(rewrite, answer)


@dataclass(frozen=True)
class Citation:
    ids: tuple[str, ...]
    path: str
    start: int
    end: int
    # Where the line numbers are in the answer, to correct them.
    lines_at: tuple[int, int]
    span: tuple[int, int]


def _blank_code(text: str) -> str:
    return _FENCE.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)


def citations(answer: str) -> list[Citation]:
    """File locations that stand next to an ID."""
    # Code and commands are not citations. Blanks keep the positions of the rest.
    answer = without_commands(answer)
    found: list[Citation] = []
    for group in re.finditer(_IDS, answer, re.IGNORECASE):
        for match in re.finditer(_LOCATION, group[0], re.IGNORECASE):
            offset = group.start()
            # "[E1: a.py:3; E2: b.py:6]": each file goes with the ID in its own part.
            part = next(
                p[0]
                for p in re.finditer(r"[^;,\[\]]+", group[0])
                if p.start() <= match.start() < p.end()
            )
            own_ids = cited_ids(f"[{part}]") or cited_ids(group[0])
            start = int(match["start"] or 0)
            last = match.end("end") if match["end"] else match.end("start")
            found.append(
                Citation(
                    ids=tuple(sorted(own_ids)),
                    path=match[1],
                    start=start,
                    end=int(match["end"] or start),
                    lines_at=(offset + match.start("start"), offset + last)
                    if start
                    else (-1, -1),
                    span=group.span(),
                )
            )
    for pattern in (_CITED_AFTER, _CITED_BEFORE):
        for match in pattern.finditer(answer):
            if re.search(_LOCATION, match["ids"], re.IGNORECASE):
                continue  # "`a.py` [E1: b.py:3]": the ID has its own file.
            path_at = match.span(1) if pattern is _CITED_AFTER else match.span(2)
            if any(c.span[0] < path_at[1] and path_at[0] < c.span[1] for c in found):
                continue  # "`a.py` [E1] (`b.py` [E2])": b.py has its own ID.
            # "[E2] `a.py:3`, [E1] `b.py:6`": some answers put the ID first, and between
            # two IDs either one can be meant.
            left = _ID_ON_THE_LEFT.search(answer[: path_at[0]])
            before = cited_ids(left[1]) if left else set()
            start = int(match["start"] or 0)
            end = int(match["end"] or start)
            last = match.end("end") if match["end"] else match.end("start")
            found.append(
                Citation(
                    ids=tuple(sorted(cited_ids(match["ids"]) | before)),
                    path=answer[slice(*path_at)],
                    start=start,
                    end=end,
                    lines_at=(match.start("start"), last) if start else (-1, -1),
                    span=match.span(),
                )
            )
    return found


def correct_line_numbers(answer: str, evidence: list[dict[str, Any]]) -> str:
    """Give a citation the lines of its passage when only the numbers are wrong.

    The ID and the file agree, so the passage is known. Models often miscount lines.
    """
    by_id = {str(item.get("id")): item for item in evidence}
    changes = []
    for citation in citations(answer):
        items = [by_id[i] for i in citation.ids if i in by_id]
        same = [x for x in items if same_file(str(x.get("file_path")), citation.path)]
        if not citation.start or len(same) != 1 or _within(citation, same[0]):
            continue
        if any(
            same_file(str(x.get("file_path")), citation.path) and _within(citation, x)
            for x in evidence
        ):
            continue  # These lines are another passage, so the ID may be wrong.
        lines = f"{same[0].get('start_line')}-{same[0].get('end_line')}"
        changes.append((citation.lines_at, lines))
    for (start, end), lines in sorted(changes, reverse=True):
        answer = answer[:start] + lines + answer[end:]
    return answer


def _within(citation: Citation, item: dict[str, Any]) -> bool:
    if item.get("is_document"):
        return True  # Documents have no line numbers in the prompt.
    first, last = int(item.get("start_line") or 0), int(item.get("end_line") or 0)
    return first <= citation.start <= citation.end <= last


def citation_errors(
    answer: str, evidence: list[dict[str, Any]], line_counts: dict[str, int]
) -> list[str]:
    """Citations whose ID, file and lines are not one and the same passage."""
    by_id = {str(item.get("id")): item for item in evidence}
    mismatched, missing = [], []
    for citation in citations(answer):
        items = [by_id[i] for i in citation.ids if i in by_id]
        if not items:
            continue  # Unknown IDs and documents are checked elsewhere.
        if not any(
            (
                same_file(str(item.get("file_path")), citation.path)
                and (not citation.start or _within(citation, item))
            )
            # "`mkdocs.yml` lists `license.md` [E9]": the passage names the file.
            or (
                not citation.start
                and names_file(item.get("snippet"), citation.path, line_counts)
            )
            for item in items
        ):
            lines = f":{citation.start}-{citation.end}" if citation.start else ""
            mismatched.append(f"{'/'.join(citation.ids)}={citation.path}{lines}")
    for match in re.finditer(_LOCATION, _blank_code(answer), re.IGNORECASE):
        total = line_counts.get(match[1].removeprefix("./"), 0)
        last = int(match["end"] or match["start"] or 0)
        if total and last > total:
            missing.append(f"{match[1]}:{last}")
    errors = []
    if mismatched:
        errors.append("answer_citation_mismatch:" + ",".join(mismatched[:8]))
    if missing:
        errors.append("answer_cites_missing_lines:" + ",".join(missing[:8]))
    return errors


def is_small_talk(question: str) -> bool:
    return bool(_SMALL_TALK.fullmatch(question.strip()))


def _only_denies(text: str) -> bool:
    """True for "No, the cart has no discounts.", not for "No. It is cached in Redis."."""
    if len(re.split(r"(?<=[.!?])\s+", text.strip())) > 1:
        return False
    if re.match(r"(?:there (?:is|are) no|none|nothing)\b", text, re.IGNORECASE):
        return True
    denial = re.match(r"no\b\W*(.*)", text, re.IGNORECASE | re.DOTALL)
    return bool(denial) and bool(
        not denial[1]
        or re.search(
            r"\b(?:not?|never|none|nothing|without|nor)\b|n['’]t\b", denial[1], re.I
        )
    )


def needs_sources(question: str, answer: str) -> bool:
    """False for small talk, a question back, and an answer that declines."""
    # "The limit is 9000. Would you like to see the code?" does state something.
    stated = re.sub(r"[^.!?\n]*\?\s*", "", answer).strip()
    if _only_denies(stated):
        return False  # No passage proves that something is absent.
    return bool(stated) and not is_small_talk(question) and not abstains(answer)


def abstains(answer: str) -> bool:
    """True when the answer only says that the sources do not answer the question."""
    text = " ".join(answer.replace("’", "'").split())
    return not cited_ids(text) and bool(_ABSTAINS.search(text[:400]))


def opens_with_refusal(answer: str) -> bool:
    """True for "The sources do not say it. They only mention ... [E5]"."""
    text = " ".join(answer.replace("’", "'").split())
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    return bool(_ABSTAINS.search(first)) and not cited_ids(first)


def unsupported_values(answer: str, shown: str) -> list[str]:
    """Exact values and names in uncited text that no source contains.

    A wrong number or a made-up name is what a reader copies. Text next to an ID can
    contain results that follow from its passage, and so can text that repeats them.
    """
    shown = shown.lower().replace(",", "")
    prose = _FENCE.sub("\n\n", answer)
    blocks = [b for b in re.split(r"\n\s*\n|\n(?=\s*(?:[-*+]|\d+[.)])\s)", prose) if b]
    cited = [b.lower().replace(",", "") for b in blocks if cited_ids(b)]
    known = "\n".join([shown, *cited])
    numbers = {float(n) for n in re.findall(r"\d+(?:\.\d+)?|\.\d+", known)}
    found: dict[str, None] = {}
    for block in blocks:
        if cited_ids(block) or block.lstrip().startswith("#"):
            continue
        text = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", block)
        text = re.sub(_LOCATION, " ", text, flags=re.IGNORECASE)
        # Numbers that explain something are not taken from the code.
        example = bool(_ILLUSTRATES.search(text))
        for name in re.findall(r"`([^`\n]+)`", text):
            plain = name.strip().lower().replace(",", "")
            called, bracket, arguments = plain.partition("(")
            last = re.split(r"[.:/]+", called)[-1]
            is_known = (
                plain in known
                or called in known
                or bool(last and last in known)
                or _known_expression(plain, known, numbers | _results_in(block))
            )
            if (
                len(plain) > 2
                and not is_known
                and not _known_value(plain, known, numbers)
            ):
                found[name] = None
        text = re.sub(r"`[^`\n]*`", " ", text)
        text = _VERSION.sub(" ", text)
        for number, thousand in re.findall(
            r"(?<![\w.#])(\d[\d,]*(?:\.\d+)?)(k\b)?", text, re.IGNORECASE
        ):
            plain = number.replace(",", "")
            if thousand:
                plain = f"{float(plain) * 1000:g}"
            if (
                len(plain) > 1
                and not example
                and not _known_value(plain, known, numbers | _results_in(block))
            ):
                found[number.rstrip(",")] = None
    return list(found)


def _known_expression(code: str, known: str, numbers: set[float]) -> bool:
    """True for "price = 100 > limit" when each name and value in it is known."""
    if not re.search(r"[=<>+*/%()\[\]\s-]", code):
        return False
    parts = re.findall(r"\d+(?:\.\d+)?|[a-z_][\w.]*", code)
    return bool(parts) and all(
        part in _KEYWORDS
        or len(part) == 1
        or _known_value(part, known, numbers)
        or (not part[0].isdigit() and part.split(".")[-1] in known)
        for part in parts
    )


def _results_in(text: str) -> set[float]:
    """Results of sums that the text spells out, such as "100 - 20"."""
    results = set()
    for left, sign, right in re.findall(
        r"(\d+(?:\.\d+)?)\s*([-+*/×])\s*(\d+(?:\.\d+)?)", text.replace(",", "")
    ):
        a, b = float(left), float(right)
        if sign in "+-":
            results.add(round(a + b if sign == "+" else a - b, 6))
        elif sign in "*×":
            results.add(round(a * b, 6))
        elif b:
            results.add(round(a / b, 6))
    # "`total([10, 20])` gives 30"
    for arguments in re.findall(r"\w\(([^()]*)\)", text):
        values = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", arguments)]
        if len(values) > 1:
            results |= {round(sum(values), 6), round(prod(values), 6)}
    return results


def _known_value(value: str, known: str, numbers: set[float]) -> bool:
    if value in _CONSTANTS or value in _BUILTINS:
        return True
    if not re.fullmatch(r"\d+(?:\.\d+)?", value):
        return False
    if float(value) in numbers:
        return True
    unit = _UNITS.get(value)
    if unit and re.search(unit, known):
        return True
    try:  # 404 for `NotFound` or `HTTP_404_NOT_FOUND`
        phrase = HTTPStatus(int(value)).phrase if value.isdigit() else ""
    except ValueError:
        return False
    return bool(phrase) and re.sub(r"\W", "", phrase.lower()) in re.sub(
        r"[\W_]", "", known
    )


__all__ = [
    "Citation",
    "abstains",
    "citation_errors",
    "citations",
    "cited_ids",
    "correct_line_numbers",
    "explain",
    "is_small_talk",
    "names_file",
    "needs_sources",
    "opens_with_refusal",
    "same_file",
    "scripts_to_run",
    "standard_ids",
    "unsupported_values",
    "without_commands",
]
