"""Find routes that a page names, and change or remove them without harming the text.

Everything here works on Markdown only. Whether a route exists is decided in ``routes``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
import re

_METHODS = "GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS"
# "POST /orders", "**POST `/orders`**" and "| POST | /orders |".
_CLAIM = re.compile(
    rf"\b(?P<method>{_METHODS})\b(?P<gap>[`*| \t]{{1,6}})"
    r"(?P<path>/[\w\-./{}<>:$*~%+@\[\]]*)"
)
_FENCE = re.compile(r"^\s*(?:>\s*)*(`{3,}|~{3,})\s*([\w-]*)")
_HEADING = re.compile(r"(#+)\s")
_ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s+")
_SEPARATOR = re.compile(r"^\s*\|?[\s:|-]*-[\s:|-]*$")
# Code blocks that hold requests. In any other language a route is only a detail.
_REQUEST_LANGUAGES = {"", "bash", "console", "curl", "http", "rest", "sh", "shell"}
_JOINED = r"\s*(?:,|/|&|\band\b|\bor\b)+\s*"
_NOUN = r"(?:endpoint|route|request|call|API)s?\b"


@dataclass(frozen=True)
class RouteClaim:
    method: str
    path: str
    start: int
    path_start: int
    end: int
    gap: str

    @property
    def label(self) -> str:
        return f"{self.method} {self.path}"


def _path_length(path: str) -> int:
    """Length without the Markdown, HTML or punctuation that follows a path."""
    path = re.split(r"</|<br", path, maxsplit=1)[0]
    while True:
        shorter = path.rstrip(".,:;")
        # "/files/*" is a pattern, the stars in "**GET /files**" are not.
        shorter = re.sub(r"(?<=[^/*])\*+$", "", shorter)
        for opening, closing in ("[]", "{}", "<>"):
            if shorter.endswith(closing) and opening not in shorter:
                shorter = shorter[:-1]
        if shorter == path:
            return len(path)
        path = shorter


def claims_in(line: str) -> list[RouteClaim]:
    claims = []
    for match in _CLAIM.finditer(line):
        length = _path_length(match["path"])
        if length:
            start = match.start("path")
            claims.append(
                RouteClaim(
                    method=match["method"],
                    path=line[start : start + length],
                    start=match.start(),
                    path_start=start,
                    end=start + length,
                    gap=match["gap"],
                )
            )
    return claims


def blocks(content: str) -> Iterator[tuple[str | None, list[str]]]:
    """Yield single lines as ``(None, [line])`` and code blocks as ``(language, lines)``."""
    lines = content.split("\n")
    number = 0
    while number < len(lines):
        opening = _FENCE.match(lines[number])
        if not opening:
            yield None, [lines[number]]
            number += 1
            continue
        end = number + 1
        while end < len(lines):
            closing = _FENCE.match(lines[end])
            if closing and not closing[2] and closing[1].startswith(opening[1]):
                break
            end += 1
        yield opening[2].lower(), lines[number : end + 1]
        number = end + 1


def rewrite_claims(
    content: str, change: Callable[[RouteClaim, int, list[str]], tuple[str, str] | None]
) -> str:
    """Replace the method and path of claims. ``change`` returns None to keep one."""
    lines = content.split("\n")
    for number, line in enumerate(lines):
        for claim in reversed(claims_in(line)):
            real = change(claim, number, lines)
            if real:
                line = (
                    f"{line[: claim.start]}{real[0]}{claim.gap}{real[1]}"
                    f"{line[claim.end :]}"
                )
        lines[number] = line
    return "\n".join(lines)


def remove_routes(content: str, invented: list[str], title: str = "") -> str:
    """Take invented routes such as "POST /ghost" out of a page.

    Text that is about the route goes away with it: its section, list item, table row
    or request example. Where a route is only mentioned, the sentence stays.
    """
    wrong = set(invented)
    kept: list[str] = []
    skip_level = 0
    skip_indent = -1
    row_dropped = False
    for language, lines in blocks(content):
        line = lines[0]
        heading = _HEADING.match(line) if language is None else None
        bad, good = _split(line, wrong)
        if skip_level:
            # The section of an invented route ends where the next topic starts.
            if not heading or (len(heading[1]) > skip_level and not good):
                continue
            skip_level = 0
        if skip_indent >= 0:
            if not line.strip():
                kept.append(line)
                continue
            if len(line) - len(line.lstrip()) > skip_indent:
                continue
            skip_indent = -1
        if row_dropped and not line.lstrip().startswith("|"):
            _drop_empty_table(kept)
            row_dropped = False

        if language is not None:
            kept.extend(_without_requests(language, lines, wrong, kept))
        elif not bad:
            kept.append(line)
        elif heading:
            topic = _heading_without(line, bad)
            if topic:
                kept.append(topic)
            elif len(heading[1]) == 1:
                kept.append(f"# {title or 'Overview'}")
            elif good:
                kept.append(_reworded(line, bad))
            else:
                skip_level = len(heading[1])
        elif line.lstrip().startswith("|"):
            if any(_fills_cells(line, claim) for claim in bad):
                row_dropped = True
            else:
                kept.append(_reworded(line, bad))
        else:
            item = _ITEM.match(line)
            if item and not line[item.end() : bad[0].start].strip("`* "):
                skip_indent = len(line) - len(line.lstrip())
            else:
                kept.append(_reworded(line, bad))
    if row_dropped:
        _drop_empty_table(kept)
    return without_empty_sections("\n".join(kept))


def _split(line: str, wrong: set[str]) -> tuple[list[RouteClaim], list[RouteClaim]]:
    claims = claims_in(line)
    return (
        [claim for claim in claims if claim.label in wrong],
        [claim for claim in claims if claim.label not in wrong],
    )


def _without_requests(
    language: str, lines: list[str], wrong: set[str], before: list[str]
) -> list[str]:
    """Drop example requests to invented routes. Other code is never edited."""
    if language not in _REQUEST_LANGUAGES:
        return lines
    body = lines[1:-1]
    parts: list[list[str]] = [[]]
    for line in body:
        if line.strip():
            parts[-1].append(line)
        elif parts[-1]:
            parts.append([])
    claims = [[_split(line, wrong) for line in part] for part in parts]
    about_wrong = [
        any(bad for bad, _ in part) and not any(good for _, good in part)
        for part in claims
    ]
    if not any(about_wrong):
        return lines
    if language == "http" or not any(any(g for _, g in part) for part in claims):
        # The headers, body and response after a request belong to it.
        keep, current = [], True
        for part, wrong_part, found in zip(parts, about_wrong, claims):
            if any(bad or good for bad, good in found):
                current = not wrong_part
            keep.append(current)
    else:
        keep = [not wrong_part for wrong_part in about_wrong]
    remaining = [part for part, stays in zip(parts, keep) if stays and part]
    if remaining:
        text = "\n\n".join("\n".join(part) for part in remaining)
        return [lines[0], *text.split("\n"), lines[-1]]
    # "Example request:" introduces nothing any more.
    while before and not before[-1].strip():
        before.pop()
    if (
        before
        and before[-1].rstrip("* ").endswith(":")
        and not _HEADING.match(before[-1])
    ):
        before.pop()
    return []


def _heading_without(line: str, claims: list[RouteClaim]) -> str:
    """The rest of a heading such as "Cancel an order (`POST /x`)", or "" without one."""
    if len(claims) != 1:
        return ""
    start, end = _with_markup(line, claims[0])
    before = re.sub(r"[\s(\[:|–—-]+$", "", line[:start])
    after = line[end:].strip(" )]")
    topic = re.sub(r"^#+\s*(?:\d+(?:\.\d+)*[.)]?\s*)?", "", before)
    separated = re.search(r"[(\[:|–—-]\s*$", line[:start])
    return before if topic and separated and not after else ""


def _fills_cells(line: str, claim: RouteClaim) -> bool:
    """True when a table row has the route as a cell of its own, so it is about it."""
    start, end = _with_markup(line, claim)
    return line[:start].rstrip().endswith("|") and (
        not line[end:].strip() or line[end:].lstrip().startswith("|")
    )


def _with_markup(line: str, claim: RouteClaim) -> tuple[int, int]:
    """Span of a claim together with the code marks and stars around it."""
    start, end = claim.start, claim.end
    if claim.gap.count("`") % 2 and line[end : end + 1] == "`":
        end += 1  # "POST `/orders`"
    stars = claim.gap.count("*")
    if stars and line[:start].endswith("*" * stars):
        start -= stars  # "**POST** /orders"
    if claim.gap.startswith("`") and line[:start].endswith("`"):
        start -= 1  # "`POST` /orders"
        if claim.gap.count("`") == 2 and line[end : end + 1] == "`":
            end += 1  # "`POST` `/orders`"
    while start and line[start - 1] in "`*" and line[end : end + 1] == line[start - 1]:
        start -= 1
        end += 1
    return start, end


def _reworded(line: str, claims: list[RouteClaim]) -> str:
    """Say "the endpoint" instead of naming it, with the markup around it balanced."""
    for claim in reversed(claims):
        if "|" in claim.gap:
            line = f"{line[: claim.path_start]}—{line[claim.end :]}"
            continue
        start, end = _with_markup(line, claim)
        before, after = line[:start], line[end:]
        # In a list such as "`GET /a`, `POST /b`" the others say enough.
        following = re.match(rf"{_JOINED}(?=[`*]*(?:{_METHODS})\b)", after)
        previous = re.search(rf"{_JOINED}$", before)
        if following and claims_in(after):
            line = before + after[following.end() :]
            continue
        if previous and before.strip():
            others = claims_in(before)
            if others and not before[others[-1].end : previous.start()].strip("`* "):
                line = before[: previous.start()] + after
                continue
        article = re.search(r"\b(?:the|an?|this|that|its|each)\s$", before, re.I)
        if re.match(rf"\s+{_NOUN}", after):
            words = "" if article else "the"
            after = after.lstrip() if article else after
        elif article:
            words = "endpoint"
        else:
            words = "the endpoint"
        if words and re.search(r"(?:^|[.!?]\s|[-*+]\s|\d\.\s|#\s)$", before):
            words = words[0].upper() + words[1:]
        line = f"{before}{words}{after}"
    return line


def _drop_empty_table(lines: list[str]) -> None:
    """Remove a table header whose last row is gone."""
    if (
        len(lines) > 1
        and _SEPARATOR.match(lines[-1])
        and lines[-2].lstrip().startswith("|")
    ):
        del lines[-2:]


def without_empty_sections(content: str) -> str:
    """Drop headings that lost everything below them."""
    parts = list(blocks(content))
    result: list[str] = []
    for number, (language, lines) in enumerate(parts):
        if language is not None:
            result.extend(lines)
            continue
        line = lines[0]
        heading = re.match(r"(#{2,})\s", line)
        if heading:
            following = next((p[0] for _, p in parts[number + 1 :] if p[0].strip()), "")
            after = _HEADING.match(following)
            if not following or (after and len(after[1]) <= len(heading[1])):
                continue
        # Blank lines pile up where something was removed. Code keeps its own.
        if not line.strip() and len(result) > 1 and not (result[-1] or result[-2]):
            continue
        if not line and result and not result[-1]:
            continue
        result.append(line)
    return "\n".join(result)


__all__ = [
    "RouteClaim",
    "blocks",
    "claims_in",
    "remove_routes",
    "rewrite_claims",
    "without_empty_sections",
]
