"""The routes a repository serves: which exist, how prominent they are, where they belong.

Pages get the real routes in their evidence. A route that a page names anyway without
the repository knowing it is corrected or removed here, never published.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cached_property
from pathlib import PurePosixPath
import re

from ..planner import DocBucket, DocPlan, RepoScan

_METHODS = "GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS"
# "POST /orders", "**POST `/orders`**" and "| POST | /orders |".
ROUTE_CLAIM = re.compile(
    rf"\b(?P<method>{_METHODS})\b(?P<gap>[`*| \t]{{1,6}})"
    r"(?P<path>/[\w\-./{}<>:$*~%+@\[\]]*)"
)
_PARAMETER = re.compile(r"^(?:\$?\{.*\}|<.*>|:.+|\[.*\]|\$\w+|\*+\w*)$")
_CATCH_ALL = re.compile(r":path\b|path:|\.\.\.|^\*")
_VERSION = re.compile(r"^(?:api|rest|v\d+(?:\.\d+)*)$")
_HOST = re.compile(r"https?://[^/\s\"'`]+")
_SLASHED = re.compile(r"(?<![\w/<])/[\w\-.{}<>:$*~%+@\[\]][\w\-./{}<>:$*~%+@\[\]]*")
_QUOTED = re.compile(r"[\"'`]([\w\-./{}<>:$\[\]]+)[\"'`]")
_ROUTE_CALL = re.compile(
    r"(?:get|post|put|patch|delete|controller|route|router|path|url|mapping|prefix|"
    r"resources?|scope|group|mount|map)\w*\s*[(:]",
    re.IGNORECASE,
)
_MAX_INLINE_LINES = 80
_COMMENT = ("#", "//", "*", "/*", "--", "<!--")
_PROSE = {".md", ".mdx", ".rst", ".txt", ".adoc"}
_FENCE = re.compile(r"^\s*(?:```|~~~)")
_STOP_WORDS = {"api", "and", "the", "for", "with", "on", "get", "post", "put", "delete"}


def _segments(path: str) -> tuple[str, ...]:
    """Comparable segments, with every kind of path parameter written as ``{}``."""
    path = _HOST.sub("", path.strip()).split("?", 1)[0].split("#", 1)[0]
    result = []
    for part in path.rstrip(".,:;").strip("/").split("/"):
        if not part:
            continue
        if _CATCH_ALL.search(part) and _PARAMETER.match(part):
            result.append("**")
        elif _PARAMETER.match(part):
            result.append("{}")
        else:
            result.append(part.lower())
    return tuple(result)


def _covers(route: tuple[str, ...], claim: tuple[str, ...]) -> bool:
    """True when a claimed path is this route, or a concrete example of it."""
    if route and route[-1] == "**":
        head = route[:-1]
        return len(claim) > len(head) and _covers(head, claim[: len(head)])
    return len(route) == len(claim) and all(
        own == other or own == "{}" for own, other in zip(route, claim)
    )


def _has_name(segments: tuple[str, ...]) -> bool:
    return any(part not in {"{}", "**"} for part in segments)


def _words(text: str) -> set[str]:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    words = {w.rstrip("s") for w in re.findall(r"[a-z0-9]+", text.lower())}
    return {w for w in words if len(w) > 2 and w not in _STOP_WORDS}


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    handler: str
    file: str
    start_line: int
    lines: int
    # Other source files that name the path: clients, jobs and tests.
    used_in: int

    @property
    def label(self) -> str:
        return f"{self.method} {self.path}"

    @property
    def weight(self) -> int:
        """How much a reader is likely to care, from what the code itself shows."""
        return min(self.lines, 400) + 60 * min(self.used_in, 10)

    def describe(self) -> str:
        where = f"{self.file}:{self.start_line}" if self.start_line else self.file
        facts = []
        if self.lines:
            facts.append(f"{self.lines} lines")
        if self.used_in:
            facts.append(f"path used in {self.used_in} other file(s)")
        extra = f" [{', '.join(facts)}]" if facts else ""
        return f"- {self.label} → {self.handler or '?'} (`{where}`){extra}"


class RouteIndex:
    """Real routes of one scan. Shared by all page workers and read-only."""

    def __init__(self, scan: RepoScan, plan: DocPlan | None = None):
        self._scan = scan
        self._plan = plan
        self._known = {
            _segments(ep["path"])
            for ep in getattr(scan, "api_endpoints", None) or []
            if ep.get("path")
        }

    def __bool__(self) -> bool:
        return bool(self._known)

    # ── What exists ──────────────────────────────────────────────────────

    @cached_property
    def _literals(self) -> set[tuple[str, ...]]:
        """Paths written in the code: external APIs, clients, undetected routes."""
        found: set[tuple[str, ...]] = set()
        for path, content in self._scan.file_contents.items():
            if PurePosixPath(path).suffix.lower() not in _PROSE:
                found |= _paths_in(content)
        return found

    @cached_property
    def _file_paths(self) -> set[tuple[str, ...]]:
        """Tails of source paths, because some frameworks route by file name."""
        tails: set[tuple[str, ...]] = set()
        for path in self._scan.file_summaries:
            pure = PurePosixPath(path)
            parts = _segments(str(pure.with_suffix("")))
            if parts and parts[-1] in {"index", "route", "page"}:
                parts = parts[:-1]
            tails.update(parts[i:] for i in range(len(parts)))
        return tails

    def is_real(self, path: str, evidence: str = "") -> bool:
        claim = _segments(path)
        if not _has_name(claim):
            return True
        for route in self._known:
            if _covers(route, claim):
                return True
            if len(route) < len(claim):
                # The page may know a prefix that the scan could not resolve.
                if _has_name(route) and _covers(route, claim[-len(route) :]):
                    return True
            # Leaving out the common prefix is fine, any other part is not:
            # "/send-otp" is not "/change-mobile/send-otp".
            elif (
                _has_name(route[-len(claim) :])
                and _covers(route[-len(claim) :], claim)
                and (
                    all(_VERSION.match(part) for part in route[: -len(claim)])
                    or route[: -len(claim)] in self._literals - self._known
                )
            ):
                return True
        if claim in self._literals or claim in self._file_paths:
            return True
        # A prefix and a path that are both written in the code, joined by the page.
        if any(
            claim[:i] in self._literals and claim[i:] in self._literals
            for i in range(1, len(claim))
        ):
            return True
        return bool(evidence) and claim in _paths_in(evidence)

    def invented(self, content: str, evidence: str = "") -> list[str]:
        """Paths the page presents as routes although nothing in the code has them."""
        if not self:
            return []
        paths = dict.fromkeys(m["path"] for m in ROUTE_CLAIM.finditer(content))
        return [path for path in paths if not self.is_real(path, evidence)]

    # ── How prominent it is, and which page it belongs to ────────────────

    @cached_property
    def routes(self) -> list[Route]:
        uses = self._uses()
        starts: dict[str, set[int]] = defaultdict(set)
        for ep in self._scan.published_api_endpoints:
            if ep.get("line"):
                starts[ep.get("route_file") or ep.get("file") or ""].add(
                    int(ep["line"])
                )
        routes = []
        for ep in self._scan.published_api_endpoints:
            if not ep.get("path"):
                continue
            file = ep.get("handler_file") or ep.get("file") or ""
            handler = str(ep.get("handler") or "")
            if handler == "inline_handler":
                handler = "inline function"
            start, lines = self._span(file, handler)
            if not lines and ep.get("line") and ep.get("route_file", file) == file:
                # A handler written inline in the registration, without a name.
                start = int(ep["line"])
                lines = self._lines_until_next(starts[file], start, file)
            routes.append(
                Route(
                    method=str(ep.get("method") or "ANY").upper(),
                    path=ep["path"],
                    handler=handler,
                    file=file,
                    start_line=start,
                    lines=lines,
                    used_in=len(
                        uses[_segments(ep["path"])]
                        - {file, ep.get("file"), ep.get("route_file")}
                    ),
                )
            )
        return routes

    def _lines_until_next(self, starts: set[int], start: int, file: str) -> int:
        total = self._scan.file_contents.get(file, "").count("\n") + 1
        following = min((line for line in starts if line > start), default=total + 1)
        return max(min(following - start, _MAX_INLINE_LINES), 0)

    def _uses(self) -> dict[tuple[str, ...], set[str]]:
        uses: dict[tuple[str, ...], set[str]] = defaultdict(set)
        for path, content in self._scan.file_contents.items():
            if PurePosixPath(path).suffix.lower() in _PROSE:
                continue
            for found in _paths_in(content) & self._known:
                uses[found].add(path)
        return uses

    def _span(self, file: str, handler: str) -> tuple[int, int]:
        """First line and length of a handler such as ``OrderController.Order.on_get``."""
        parsed = self._scan.parsed_files.get(file)
        parts = [part for part in re.split(r"[.@:]+|::", handler) if part]
        symbols = getattr(parsed, "symbols", None) or []
        if not parts or not symbols:
            return 0, 0
        classes = [s for s in symbols if s.kind == "class"]
        owner = next((c for c in classes if c.name in parts[:-1]), None)
        if owner is None and sum(s.name == parts[-1] for s in symbols) > 1:
            # One of several "on_post" methods, and no way to tell which.
            return 0, 0
        after = owner.start_line if owner else 0
        until = min(
            (c.start_line for c in classes if owner and c.start_line > after),
            default=float("inf"),
        )
        for symbol in symbols:
            if symbol.name == parts[-1] and after <= symbol.start_line < until:
                length = symbol.end_line - symbol.start_line + 1
                return symbol.start_line, max(length, 0)
        return after, 0

    @cached_property
    def _home(self) -> dict[Route, str]:
        """The one API page that is the reference for each route."""
        pages = [
            bucket
            for bucket in (self._plan.buckets if self._plan else [])
            if (bucket.generation_hints or {}).get("is_endpoint_family")
        ]
        names = {b.slug: _words(f"{b.title} {b.slug}") for b in pages}
        texts = {b.slug: _words(b.description) for b in pages}
        spread = Counter(word for words in names.values() for word in words)
        owned = {b.slug: set(b.owned_files) for b in pages}
        home = {}
        for route in self.routes:
            words = _words(f"{route.path} {route.handler} {route.file}")

            def score(bucket: DocBucket) -> tuple:
                slug = bucket.slug
                named = sum(1 / spread[w] for w in words & names[slug])
                # A controller can serve several topics, so owning its file is only
                # one sign of where a route belongs.
                owner = 0.6 if route.file in owned[slug] else 0
                about = named + 0.25 * len(words & texts[slug])
                return (about + owner, -len(owned[slug]), slug)

            best = max(pages, key=score, default=None)
            if best is not None and score(best)[0] >= 0.5:
                home[route] = best.slug
        return home

    def for_page(self, bucket: DocBucket) -> list[Route]:
        """Routes this page is about, most prominent first."""
        if (bucket.generation_hints or {}).get("is_endpoint_family"):
            found = [r for r, slug in self._home.items() if slug == bucket.slug]
        else:
            files = set(bucket.owned_files)
            found = [r for r in self.routes if r.file in files]
            words = _words(f"{bucket.title} {bucket.description}")
            # A controller with fifty routes is not what a page about one flow needs.
            related = [
                r for r in found if len(words & _words(f"{r.path} {r.handler}")) > 0
            ]
            found = related or found
        return sorted(found, key=lambda r: (-r.weight, r.path, r.method))

    # ── Repair ───────────────────────────────────────────────────────────

    def correct(self, content: str, invented: list[str]) -> str:
        """Replace invented paths whose real route is beyond doubt."""
        wrong = set(invented)
        lines = content.split("\n")
        for number, line in enumerate(lines):
            for match in reversed(list(ROUTE_CLAIM.finditer(line))):
                if match["path"] not in wrong:
                    continue
                # A heading names its handler on one of the next lines.
                nearby = line
                if line.lstrip().startswith("#"):
                    nearby = "\n".join(lines[number : number + 5])
                real = self._by_handler(match["method"], nearby) or self._by_name(
                    match["path"]
                )
                if real:
                    line = (
                        line[: match.start("path")] + real + line[match.end("path") :]
                    )
            lines[number] = line
        return "\n".join(lines)

    def _by_handler(self, method: str, text: str) -> str:
        paths = {
            route.path
            for route in self.routes
            if route.method == method
            and "." in route.handler
            and re.search(
                rf"\b{re.escape('.'.join(route.handler.split('.')[-2:]))}\b", text
            )
        }
        return paths.pop() if len(paths) == 1 else ""

    def _by_name(self, path: str) -> str:
        """``/send-otp`` for ``/api/v2/sendotp``: the same words, spelled differently."""

        def compact(value: str) -> str:
            named = [
                part
                for part in _segments(value)
                if part not in {"{}", "**"} and not _VERSION.match(part)
            ]
            return re.sub(r"[^a-z0-9/]", "", "/".join(named))

        wanted = compact(path)
        paths = {route.path for route in self.routes if compact(route.path) == wanted}
        return paths.pop() if wanted and len(paths) == 1 else ""


def _paths_in(text: str) -> set[tuple[str, ...]]:
    found = set()
    for line in text.splitlines():
        if line.lstrip().startswith(_COMMENT):
            continue
        if "/" in line:
            found.update(map(_segments, _SLASHED.findall(_HOST.sub("", line))))
        if _ROUTE_CALL.search(line):
            found.update(map(_segments, _QUOTED.findall(line)))
    return {path for path in found if path}


def replace_routes(content: str, mapping: dict[str, str]) -> str:
    """Rename the claimed paths that have a real counterpart."""

    def swap(match: re.Match) -> str:
        real = mapping.get(match["path"])
        return f"{match['method']}{match['gap']}{real}" if real else match[0]

    return ROUTE_CLAIM.sub(swap, content)


def remove_routes(content: str, invented: list[str]) -> str:
    """Take invented routes out of a page together with what is said about them."""
    wrong = set(invented)
    lines = content.split("\n")
    kept: list[str] = []
    fenced = False
    skip_level = 0
    skip_indent = -1
    for line in lines:
        is_fence = bool(_FENCE.match(line))
        heading = re.match(r"(#+)\s", line) if not fenced else None
        if is_fence:
            fenced = not fenced
        if skip_level:
            # The section of an invented route goes up to the next heading.
            if not heading or len(heading[1]) > skip_level:
                continue
            skip_level = 0
        if skip_indent >= 0:
            indent = len(line) - len(line.lstrip())
            if line.strip() and indent > skip_indent:
                continue
            skip_indent = -1
        claims = [m for m in ROUTE_CLAIM.finditer(line) if m["path"] in wrong]
        if not claims:
            kept.append(line)
            continue
        others = [m for m in ROUTE_CLAIM.finditer(line) if m["path"] not in wrong]
        if heading and not others:
            skip_level = len(heading[1])
        elif re.match(r"\s*(?:[-*+]|\d+\.)\s", line) and not others and not fenced:
            skip_indent = len(line) - len(line.lstrip())
        elif line.lstrip().startswith("|") and not others:
            continue
        else:
            kept.append(_without_claims(line, wrong))
    return without_empty_sections("\n".join(kept))


def _without_claims(line: str, wrong: set[str]) -> str:
    def plain(match: re.Match) -> str:
        return "the endpoint" if match["path"] in wrong else match[0]

    line = re.sub(rf"`({ROUTE_CLAIM.pattern})`", plain, line)
    line = ROUTE_CLAIM.sub(plain, line)
    return line.replace("the endpoint`", "the endpoint")


def without_empty_sections(content: str) -> str:
    """Drop headings that lost everything below them."""
    lines = content.split("\n")
    result: list[str] = []
    fenced = False
    for number, line in enumerate(lines):
        if _FENCE.match(line):
            fenced = not fenced
        heading = None if fenced else re.match(r"(#{2,})\s", line)
        if heading:
            following = next((x for x in lines[number + 1 :] if x.strip()), "")
            after = re.match(r"(#+)\s", following)
            if not following or (after and len(after[1]) <= len(heading[1])):
                continue
        result.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(result))


__all__ = [
    "ROUTE_CLAIM",
    "Route",
    "RouteIndex",
    "remove_routes",
    "replace_routes",
    "without_empty_sections",
]
