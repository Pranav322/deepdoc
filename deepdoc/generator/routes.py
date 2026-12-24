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
from ..source_metadata import LOW_TRUST_KINDS, classify_source_kind
from .route_text import RouteClaim, claims_in, rewrite_claims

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
# Lines that put a prefix in front of other routes.
_MOUNT = re.compile(
    r"\.use\s*\(|\bmount|\b(?:include|register|nest|scope|namespace|route)\w*\s*\(|"
    r"\bgroup\s*\(|\bnamespace\s+[:\"']|prefix\w*[\"']?\s*(?:[=:(]|=>)|"
    r"(?:base|root|context)[_-]?(?:path|url)|\bservers?\b|\blocation\s",
    re.IGNORECASE,
)
_METHOD_WORD = re.compile(
    r"\b(?:Method)?(get|post|put|patch|delete|head|options)(?:Mapping)?\b",
    re.IGNORECASE,
)
_ANY_METHOD = {"", "*", "ALL", "ANY"}
_WEB_FILE = re.compile(r"\.(?:[cm]?[jt]sx?|vue|svelte|astro)$")
_IMPORT = re.compile(
    r"^\s*(?:import|from|use)\s+[\"']?@?([A-Za-z]\w+)"
    r"|(?:require\(|\bfrom\s)\s*[\"']@?([A-Za-z][\w-]+)",
    re.MULTILINE,
)
_API_HOST = re.compile(r"https?://(?:[\w-]+\.)*([\w-]+)\.[a-z]{2,}\b")
# "Stripe's `POST /v1/charges`" and "the Stripe Charges API".
_OWNER = re.compile(r"\b([A-Z][\w-]+)['’]s\b")
_OTHER_API = re.compile(r"\b([A-Z][\w-]+)\s+(?:[A-Z]\w+\s+)?(?:APIs?|endpoints?)\b")
_MANIFESTS = {
    "Gemfile",
    "Pipfile",
    "composer.json",
    "go.mod",
    "package.json",
    "pyproject.toml",
    "requirements.txt",
}
_OWN_TOOLS = {
    "axios",
    "django",
    "express",
    "falcon",
    "fastapi",
    "fastify",
    "flask",
    "http",
    "laravel",
    "nestjs",
    "next",
    "nuxt",
    "rails",
    "react",
    "requests",
    "rest",
    "spring",
    "starlette",
    "svelte",
    "vue",
}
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
        # Methods by path. Routes that only tests or examples register do not count.
        self._known: dict[tuple[str, ...], set[str]] = defaultdict(set)
        for ep in scan.api_endpoints:
            # A path with capitals is not listed as published, but it does exist.
            exists = ep.get("publication_ready", True) or (
                ep.get("publication_reason") == "unexpected_uppercase_segment"
            )
            if ep.get("path") and exists:
                methods = re.split(r"[,|\s]+", str(ep.get("method") or "ANY").upper())
                self._known[_segments(ep["path"])].update(methods)

    def __bool__(self) -> bool:
        return bool(self._known)

    # ── What exists ──────────────────────────────────────────────────────

    @cached_property
    def _product_files(self) -> dict[str, str]:
        kinds = self._scan.source_kind_by_file
        return {
            path: content
            for path, content in self._scan.file_contents.items()
            if PurePosixPath(path).suffix.lower() not in _PROSE
            and kinds.get(path, classify_source_kind(path)) not in LOW_TRUST_KINDS
        }

    @cached_property
    def _literals(self) -> set[tuple[str, ...]]:
        """Paths written in the code: external APIs, clients, undetected routes."""
        return {p for text in self._product_files.values() for p in _paths_in(text)}

    @cached_property
    def _requests(self) -> set[tuple[str, tuple[str, ...]]]:
        """Methods and paths written next to each other in the code."""
        return {r for text in self._product_files.values() for r in _requests_in(text)}

    @cached_property
    def _mounts(self) -> set[tuple[str, ...]]:
        """Prefixes that the code mounts something under, where no known route is."""
        found = {
            path
            for file, text in self._product_files.items()
            if "lock" not in PurePosixPath(file).name
            for path in _paths_in(text, only=_MOUNT)
        }
        return {
            path
            for path in found
            if not any(route[: len(path)] == path for route in self._known)
        }

    def _is_mount(self, prefix: tuple[str, ...]) -> bool:
        return prefix in self._mounts or any(
            prefix[:i] in self._mounts and self._is_mount(prefix[i:])
            for i in range(1, len(prefix))
        )

    @cached_property
    def _routed_files(self) -> set[tuple[str, ...]]:
        """Paths served by frameworks that route by file name, such as Nuxt."""
        found = set()
        for path in self._scan.file_summaries:
            if not _WEB_FILE.search(path):
                continue
            parts = PurePosixPath(_WEB_FILE.sub("", path)).parts
            name = re.sub(r"\.(?:get|post|put|patch|delete|server)$", "", parts[-1])
            for i, part in enumerate(parts[:-1]):
                served = (
                    (part == "pages")
                    or (part == "app" and name in {"route", "page"})
                    or (part == "routes" and name.startswith("+"))
                    or (part in {"api", "routes"} and parts[i - 1 : i] == ("server",))
                    or (part == "api" and i == 0)
                )
                if served:
                    folders = [*parts[i:-1]] if part == "api" else [*parts[i + 1 : -1]]
                    if name not in {"index", "route", "page"} and name[0] != "+":
                        folders.append(name)
                    shown = [f for f in folders if not re.match(r"\(.*\)$", f)]
                    found.add(_segments("/".join(shown)))
        return found - {()}

    @cached_property
    def _rails_names(self) -> set[str]:
        """Names in Rails route files, which build paths from ``resources :orders``."""
        return {
            word.lower()
            for path, text in self._product_files.items()
            if PurePosixPath(path).name == "routes.rb"
            for quoted in re.findall(r":(\w+)|[\"']([^\"']+)[\"']", text)
            for word in re.findall(r"\w+", " ".join(quoted))
        }

    def _tails(self, claim: tuple[str, ...]) -> dict[tuple[str, ...], set[str]]:
        """Known routes, or their ends, that a claimed path can stand for."""
        found: dict[tuple[str, ...], set[str]] = defaultdict(set)
        for route, methods in self._known.items():
            if _covers(route, claim):
                found[route] |= methods
            elif len(route) < len(claim):
                # The page may know a prefix that the scan could not resolve.
                rest = claim[-len(route) :]
                if (
                    _has_name(route)
                    and _covers(route, rest)
                    and self._is_mount(claim[: -len(route)])
                ):
                    found[route] |= methods
            else:
                # Leaving out the common prefix is fine, any other part is not:
                # "/send-otp" is not "/change-mobile/send-otp".
                head, tail = route[: -len(claim)], route[-len(claim) :]
                if (
                    _has_name(tail)
                    and _covers(tail, claim)
                    and (
                        all(_VERSION.match(part) for part in head)
                        or head in self._literals - set(self._known)
                    )
                ):
                    found[tail] |= methods
        return found

    def is_real(self, path: str, method: str = "", evidence: str = "") -> bool:
        """True when the code has this route. Without a method any will do."""
        claim = _segments(path)
        if not _has_name(claim):
            return True
        method = method.upper()
        tails = self._tails(claim)
        if tails:
            allowed = set().union(*tails.values())
            if not method or method in allowed or allowed & _ANY_METHOD:
                return True
            if method == "OPTIONS" or (method == "HEAD" and "GET" in allowed):
                return True
        requests = self._requests | (_requests_in(evidence) if evidence else set())
        if (method, claim) in requests:
            return True
        if any(claim[-len(tail) :] == tail for tail in tails):
            return False  # The path exists, but not with this method.
        if claim in self._literals or claim in self._routed_files:
            return True
        # A mounted prefix and a path that are both written in the code.
        if any(
            self._is_mount(claim[:i])
            and claim[i:] in self._literals
            and claim[i:] not in self._known
            for i in range(1, len(claim))
        ):
            return True
        named = {part for part in claim if part != "{}"} - {"new", "edit"}
        if self._rails_names and named <= self._rails_names:
            return True
        return bool(evidence) and claim in _paths_in(evidence)

    @cached_property
    def _outside_names(self) -> set[str]:
        """Packages and hosts the code uses, by the name a reader knows them."""
        own = {
            PurePosixPath(part).stem.lower()
            for path in self._scan.file_summaries
            for part in PurePosixPath(path).parts
        }
        # "services/stripe.py" often wraps the package of the same name.
        for path, text in self._scan.file_contents.items():
            if PurePosixPath(path).name in _MANIFESTS:
                own -= set(re.findall(r"[a-z][a-z0-9]+", text.lower()))
        names, hosts = set(), set()
        for text in self._product_files.values():
            for match in _IMPORT.finditer(text):
                names.add((match[1] or match[2]).split("-")[0].lower())
            hosts.update(name.lower() for name in _API_HOST.findall(text))
        return (names - own | hosts) - _OWN_TOOLS

    def _is_external(self, claim: RouteClaim, line: str, headings: list[str]) -> bool:
        """True when the text says that the route belongs to another product's API."""
        said = _OWNER.findall(line[: claim.start]) + _OTHER_API.findall(line)
        for heading in headings:
            said += _OTHER_API.findall(heading)
        return any(name.lower() in self._outside_names for name in said)

    def invented(self, content: str, evidence: str = "") -> list[str]:
        """Routes, as "POST /orders", that a page names although no code has them."""
        if not self:
            return []
        found: dict[str, bool] = {}
        headings: list[str] = []
        for line in content.split("\n"):
            heading = re.match(r"(#+)\s", line)
            if heading:
                level = len(heading[1])
                headings = [h for h in headings if len(h.split(" ")[0]) < level]
                headings.append(line)
            for claim in claims_in(line):
                if found.get(claim.label) is None:
                    found[claim.label] = self.is_real(
                        claim.path, claim.method, evidence
                    )
                if not found[claim.label] and self._is_external(claim, line, headings):
                    found[claim.label] = True
        return [label for label, real in found.items() if not real]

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
            for found in _paths_in(content) & set(self._known):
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

            nearby = [page for page in pages if self._serves(page, route)]
            best = max(nearby, key=score, default=None)
            if best is not None and score(best)[0] >= 0.5:
                home[route] = best.slug
        return home

    def _serves(self, bucket: DocBucket, route: Route) -> bool:
        """True when a page is about the service that a route belongs to."""
        return self.near(bucket, route.file)

    def near(self, bucket: DocBucket, file: str) -> bool:
        """True when a file is on the page, or in the same service as its files."""
        if file in bucket.owned_files:
            return True
        services = self._scan.file_services

        def area(path: str) -> str:
            # Without known services, the first folder is the closest thing to one.
            folder = path.split("/", 1)[0] if "/" in path else ""
            return services.get(path, "") if services else folder

        return area(file) in {area(path) for path in bucket.owned_files}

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
        """Replace invented routes whose real path is beyond doubt."""
        wrong = set(invented)

        def change(claim: RouteClaim, number: int, lines: list[str]):
            if claim.label not in wrong:
                return None
            # A heading names its handler on one of the next lines.
            heading = lines[number].lstrip().startswith("#")
            nearby = "\n".join(lines[number : number + (5 if heading else 1)])
            real = self._by_handler(claim.method, nearby) or self._by_name(
                claim.method, claim.path
            )
            return (claim.method, real) if real else None

        return rewrite_claims(content, change)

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

    def _by_name(self, method: str, path: str) -> str:
        """``/send-otp`` for ``/api/v2/sendotp``: the same words, spelled differently."""

        def compact(value: str) -> str:
            # Parameters count: "/orders/{id}" is not "/orders".
            parts = [p for p in _segments(value) if not _VERSION.match(p)]
            return re.sub(r"[^a-z0-9/{}*]", "", "/".join(parts))

        wanted = compact(path)
        paths = {
            route.path
            for route in self.routes
            if compact(route.path) == wanted and route.method in {method, *_ANY_METHOD}
        }
        return paths.pop() if _has_name(_segments(path)) and len(paths) == 1 else ""


def _parts(path: str) -> list[str]:
    names = [p for p in _segments(path) if p != "{}" and not _VERSION.match(p)]
    return [w for w in re.findall(r"[a-z0-9]+", " ".join(names)) if len(w) > 2]


def shared_words(path: str, route: Route) -> float:
    """Share of the words in a path that a route has in its own path or handler."""
    own = _words(f"{route.path} {route.handler}")
    joined = re.sub(r"[^a-z0-9]", "", f"{route.path}{route.handler}".lower())
    words = _parts(path)
    found = [
        # "cancellation" is "cancel", and "send-otp" can be written "sendotp".
        w in joined or any(len(o) > 3 and w.startswith(o) for o in own)
        for w in words
    ]
    return sum(found) / len(words) if words else 0.0


def _code_lines(text: str) -> list[str]:
    return [x for x in text.splitlines() if not x.lstrip().startswith(_COMMENT)]


def _paths_on(line: str) -> set[tuple[str, ...]]:
    found = set()
    if "/" in line:
        found.update(map(_segments, _SLASHED.findall(_HOST.sub("", line))))
    if _ROUTE_CALL.search(line):
        found.update(map(_segments, _QUOTED.findall(line)))
    return {path for path in found if path}


def _paths_in(text: str, only: re.Pattern | None = None) -> set[tuple[str, ...]]:
    return {
        path
        for line in _code_lines(text)
        if only is None or only.search(line)
        for path in _paths_on(line)
    }


def _requests_in(text: str) -> set[tuple[str, tuple[str, ...]]]:
    """``client.delete("/orders")`` as a method and a path, also over two lines."""
    found = set()
    previous = ""
    for line in _code_lines(text):
        methods = _METHOD_WORD.findall(line)
        if not methods and previous.rstrip().endswith(("(", "{", ",")):
            methods = _METHOD_WORD.findall(previous)
        if methods:
            found.update((m.upper(), p) for p in _paths_on(line) for m in methods)
        previous = line
    return found


def replace_routes(content: str, mapping: dict[str, str]) -> str:
    """Rename claimed routes to real ones, both written like "POST /orders"."""

    def change(claim: RouteClaim, _number: int, _lines: list[str]):
        real = mapping.get(claim.label)
        return tuple(real.split(" ", 1)) if real else None

    return rewrite_claims(content, change)


__all__ = ["Route", "RouteIndex", "replace_routes", "shared_words"]
