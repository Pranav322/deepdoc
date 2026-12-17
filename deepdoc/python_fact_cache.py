"""Versioned SQLite storage and lookup for file-local Python source facts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from threading import Lock

from .parser.python_facts import (
    BindingFact,
    CallFact,
    ClassFact,
    ImportFact,
    PythonFacts,
    SourceSpan,
)

from .parser import python_facts as _python_facts_module

# Bump for changes the source fingerprint below cannot see (rare).
_EXTRACTOR_VERSION = 1


def _source_fingerprint() -> str:
    """Hash the extractor and this codec so any edit to either invalidates rows."""
    digest = hashlib.sha256()
    for module_file in (_python_facts_module.__file__, __file__):
        try:
            digest.update(Path(module_file).read_bytes())
        except (OSError, TypeError):
            digest.update(b"<unavailable>")
    return digest.hexdigest()[:16]


CACHE_VERSION = (
    f"{_EXTRACTOR_VERSION}:{_source_fingerprint()}:{sys.implementation.name}:"
    f"{'.'.join(map(str, sys.version_info[:3]))}"
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS python_source_facts (
    rel_path TEXT PRIMARY KEY NOT NULL,
    content_hash TEXT NOT NULL,
    version TEXT NOT NULL,
    payload TEXT NOT NULL,
    payload_hash TEXT NOT NULL
);
"""


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _coords(span: SourceSpan) -> tuple[int, int, int, int]:
    return span.start_line, span.start_column, span.end_line, span.end_column


def encode_facts(facts: PythonFacts) -> tuple[str, str]:
    """Return compact JSON and a checksum for accidental corruption."""
    data = (
        [(f.local_name, f.target, _coords(f.span)) for f in facts.imports],
        [(f.name, _coords(f.span)) for f in facts.bindings],
        [
            (f.target, f.first_argument, f.keyword_url, _coords(f.span))
            for f in facts.calls
        ],
        [
            (
                f.name,
                f.identity,
                f.bases,
                f.module_level,
                f.has_django_fields,
                _coords(f.span),
            )
            for f in facts.classes
        ],
        sorted(facts.module_writes),
        facts.module_wildcards,
    )
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return payload, _sha256(payload)


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Expected a string in cached Python facts")
    return value


def _optional_text(value: object) -> str | None:
    return None if value is None else _text(value)


def _span(values: list[int]) -> SourceSpan:
    start, column, end, end_column = values
    if (
        any(type(value) is not int for value in values)
        or start < 1
        or end < start
        or min(column, end_column) < 0
        or (end == start and end_column < column)
    ):
        raise ValueError("Invalid span in cached Python facts")
    return SourceSpan(start, column, end, end_column)


def _texts(values: object) -> tuple[str, ...]:
    if not isinstance(values, list):
        raise ValueError("Expected a list in cached Python facts")
    return tuple(_text(item) for item in values)


def _class_fact(
    name, identity, bases, module_level, has_django_fields, span
) -> ClassFact:
    if type(module_level) is not bool or type(has_django_fields) is not bool:
        raise ValueError("Invalid class flags in cached Python facts")
    return ClassFact(
        _text(name),
        _span(span),
        _text(identity),
        _texts(bases),
        module_level,
        has_django_fields,
    )


def decode_facts(payload: str, checksum: str) -> PythonFacts | None:
    try:
        if _sha256(payload) != checksum:
            return None
        imports, bindings, calls, classes, writes, wildcards = json.loads(payload)
        if any(
            not isinstance(group, list) for group in (imports, bindings, calls, classes)
        ):
            return None
        return PythonFacts(
            tuple(
                ImportFact(_text(name), _optional_text(target), _span(span))
                for name, target, span in imports
            ),
            tuple(BindingFact(_text(name), _span(span)) for name, span in bindings),
            tuple(
                CallFact(
                    _text(target),
                    _span(span),
                    _optional_text(first),
                    _optional_text(url),
                )
                for target, first, url, span in calls
            ),
            tuple(_class_fact(*item) for item in classes),
            frozenset(_texts(writes)),
            _texts(wildcards),
        )
    except (ValueError, TypeError, AttributeError, RecursionError):
        return None


class PythonFactReader:
    """Read one entry at a time without retaining a second repo-wide copy."""

    def __init__(self, repo_root: Path) -> None:
        self._path = repo_root / ".deepdoc" / "index.db"
        self._conn: sqlite3.Connection | None = None
        self._lock = Lock()

    def __enter__(self) -> PythonFactReader:
        if not self._path.is_file():
            return self
        connection = None
        try:
            connection = sqlite3.connect(
                self._path.resolve().as_uri() + "?mode=ro",
                uri=True,
                timeout=0.2,
                check_same_thread=False,
            )
            connection.execute("SELECT rel_path FROM python_source_facts LIMIT 0")
            self._conn = connection
        except sqlite3.Error:
            if connection is not None:
                connection.close()
        return self

    def __exit__(self, *args: object) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def lookup(self, path: str, source: str) -> PythonFacts | None:
        if self._conn is None:
            return None
        try:
            digest = _sha256(source)
            with self._lock:
                row = self._conn.execute(
                    """SELECT payload, payload_hash FROM python_source_facts
                    WHERE rel_path = ? AND content_hash = ? AND version = ?""",
                    (path, digest, CACHE_VERSION),
                ).fetchone()
        except sqlite3.Error:
            return None
        return decode_facts(*row) if row else None
