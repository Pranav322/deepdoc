"""Persistence helpers for chatbot corpora."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any

from ..persistence_v2 import atomic_write_json, atomic_write_text
from ..source_metadata import classify_source_kind
from .types import ChunkRecord, RetrievedChunk, SourceCatalogEntry

CORPUS_FILES = {
    "code": ("code_chunks.jsonl", "code_vectors.npy", "code.faiss"),
    "symbol": ("symbol_chunks.jsonl", "symbol_vectors.npy", "symbol.faiss"),
    "artifact": ("artifact_chunks.jsonl", "artifact_vectors.npy", "artifacts.faiss"),
    "doc_summary": ("doc_chunks.jsonl", "doc_vectors.npy", "docs.faiss"),
    "doc_full": ("doc_full_chunks.jsonl", "doc_full_vectors.npy", "docs_full.faiss"),
    "repo_doc": ("repo_doc_chunks.jsonl", "repo_doc_vectors.npy", "repo_docs.faiss"),
    "relationship": (
        "relationship_chunks.jsonl",
        "relationship_vectors.npy",
        "relationship.faiss",
    ),
}
LEXICAL_DB_FILE = "lexical_index.sqlite3"
SOURCE_CATALOG_FILE = "source_catalog.json"
SOURCE_ARCHIVE_DB_FILE = "source_archive.sqlite3"
LEGACY_SOURCE_ARCHIVE_FILE = "source_archive.json.gz"
SOURCE_ARCHIVE_SCHEMA_VERSION = 1
INDEX_MANIFEST_FILE = "index_manifest.json"


def ensure_index_dir(index_dir: Path) -> Path:
    index_dir.mkdir(parents=True, exist_ok=True)
    return index_dir


def lexical_index_path(index_dir: Path) -> Path:
    return ensure_index_dir(index_dir) / LEXICAL_DB_FILE


def corpus_paths(index_dir: Path, corpus: str) -> dict[str, Path]:
    chunk_file, vector_file, index_file = CORPUS_FILES[corpus]
    return {
        "chunks": index_dir / chunk_file,
        "vectors": index_dir / vector_file,
        "index": index_dir / index_file,
        "meta": index_dir / f"{corpus}_meta.json",
    }


def load_corpus(index_dir: Path, corpus: str) -> tuple[list[ChunkRecord], Any]:
    paths = corpus_paths(index_dir, corpus)
    if not paths["chunks"].exists():
        return [], []

    records = [
        ChunkRecord.from_dict(json.loads(line))
        for line in paths["chunks"].read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if not paths["vectors"].exists():
        return records, []
    try:
        import numpy as np

        vectors = np.load(paths["vectors"], allow_pickle=False)
        if vectors.ndim == 1 and vectors.size == 0:
            return records, []
        return records, vectors
    except Exception:
        raw = paths["vectors"].read_text(encoding="utf-8").strip()
        return records, json.loads(raw) if raw else []


def load_vector_index(index_dir: Path, corpus: str) -> Any | None:
    paths = corpus_paths(index_dir, corpus)
    if not paths["index"].exists():
        return None
    try:
        import faiss  # type: ignore

        return faiss.read_index(str(paths["index"]))
    except Exception:
        return None


def save_corpus(
    index_dir: Path,
    corpus: str,
    records: list[ChunkRecord],
    vectors: Any,
    meta: dict[str, Any] | None = None,
) -> None:
    ensure_index_dir(index_dir)
    paths = corpus_paths(index_dir, corpus)
    # The metadata says that everything else belongs together, so it goes first and
    # comes back last. Without it, an interrupted save is built again.
    paths["meta"].unlink(missing_ok=True)
    lines = [json.dumps(record.to_dict(), sort_keys=True) for record in records]
    atomic_write_text(paths["chunks"], "\n".join(lines) + ("\n" if lines else ""))

    try:
        import numpy as np

        arr = np.asarray(vectors, dtype="float32")
        if arr.size == 0:
            arr = np.zeros((0, 0), dtype="float32")
        _atomic_save_numpy(paths["vectors"], arr)
        write_vector_index(paths["index"], arr)
    except Exception:
        atomic_write_text(paths["vectors"], json.dumps(vectors))
        write_vector_index(paths["index"], vectors)
    save_lexical_corpus(index_dir, corpus, records)
    atomic_write_json(paths["meta"], meta or {})


def save_lexical_corpus(
    index_dir: Path,
    corpus: str,
    records: list[ChunkRecord],
) -> None:
    db_path = lexical_index_path(index_dir)
    conn = sqlite3.connect(db_path)
    try:
        _ensure_lexical_schema(conn)
        conn.execute("DELETE FROM lexical_chunks WHERE corpus = ?", (corpus,))
        if records:
            conn.executemany(
                """
                INSERT INTO lexical_chunks (
                    corpus,
                    chunk_id,
                    file_path,
                    file_name,
                    title,
                    symbols,
                    metadata,
                    text
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        corpus,
                        record.chunk_id,
                        record.file_path or record.doc_path,
                        Path(record.file_path or record.doc_path or "").name,
                        record.title,
                        " ".join(record.symbol_names or []),
                        _lexical_metadata_blob(record),
                        record.text,
                    )
                    for record in records
                ],
            )
        conn.commit()
    finally:
        conn.close()


def query_lexical_index(
    index_dir: Path,
    corpus: str,
    match_query: str,
    limit: int,
) -> list[str]:
    if not match_query.strip():
        return []
    db_path = lexical_index_path(index_dir)
    if not db_path.exists():
        return []
    conn = sqlite3.connect(db_path)
    try:
        _ensure_lexical_schema(conn)
        rows = conn.execute(
            """
            SELECT chunk_id
            FROM lexical_chunks
            WHERE corpus = ? AND lexical_chunks MATCH ?
            ORDER BY bm25(lexical_chunks, 8.0, 6.0, 5.0, 4.0, 3.0, 2.0, 1.0)
            LIMIT ?
            """,
            (corpus, match_query, max(int(limit), 1)),
        ).fetchall()
        return [str(row[0]) for row in rows if row and row[0]]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def lexical_corpus_record_count(index_dir: Path, corpus: str) -> int | None:
    """Return an existing corpus row count without creating lexical state."""
    db_path = index_dir / LEXICAL_DB_FILE
    if not db_path.exists():
        return None
    conn = sqlite3.connect(db_path)
    try:
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'lexical_chunks'"
        ).fetchone()
        if table is None:
            return None
        row = conn.execute(
            "SELECT COUNT(*) FROM lexical_chunks WHERE corpus = ?", (corpus,)
        ).fetchone()
        return int(row[0]) if row is not None else None
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _ensure_lexical_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS lexical_chunks USING fts5(
            corpus UNINDEXED,
            chunk_id UNINDEXED,
            file_path,
            file_name,
            title,
            symbols,
            metadata,
            text,
            tokenize='unicode61'
        )
        """
    )


def _lexical_metadata_blob(record: ChunkRecord) -> str:
    metadata_bits: list[str] = [
        record.language,
        record.framework,
        record.artifact_type,
        record.section_name,
        record.source_kind,
        record.publication_tier,
        record.doc_path,
        record.doc_url,
        " ".join(record.imports_summary or []),
        " ".join(record.linked_file_paths or []),
        " ".join(record.related_doc_paths or []),
        " ".join(record.related_doc_urls or []),
        " ".join(record.related_doc_titles or []),
    ]
    if record.metadata:
        metadata_bits.append(json.dumps(record.metadata, sort_keys=True))
    return " ".join(bit for bit in metadata_bits if bit)


def source_archive_path(index_dir: Path) -> Path:
    return index_dir / SOURCE_ARCHIVE_DB_FILE


def save_source_archive(
    index_dir: Path,
    archive_data: dict[str, str],
    *,
    entries: list[SourceCatalogEntry] | None = None,
    policy_fingerprint: str = "",
) -> None:
    """Atomically replace the content-addressed source archive."""
    ensure_index_dir(index_dir)
    archive_path = source_archive_path(index_dir)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{archive_path.name}.", suffix=".tmp", dir=str(archive_path.parent)
    )
    os.close(fd)
    Path(tmp_name).unlink(missing_ok=True)
    tmp_path = Path(tmp_name)
    entry_by_path = {
        entry.file_path: entry
        for entry in (entries or _catalog_for_archive(archive_data))
    }
    try:
        conn = sqlite3.connect(tmp_path)
        try:
            _ensure_source_archive_schema(conn)
            _replace_source_archive_rows(
                conn,
                archive_data,
                entry_by_path,
                policy_fingerprint=policy_fingerprint,
            )
            integrity = conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise RuntimeError("Source archive integrity check failed")
            conn.commit()
        finally:
            conn.close()
        tmp_path.replace(archive_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def load_source_archive(index_dir: Path) -> dict[str, str]:
    archive_path = source_archive_path(index_dir)
    if archive_path.exists():
        try:
            conn = sqlite3.connect(archive_path)
            rows = conn.execute(
                """
                SELECT files.file_path, blobs.compressed_content
                FROM files JOIN blobs USING (content_hash)
                ORDER BY files.file_path
                """
            ).fetchall()
            return {
                str(path): gzip.decompress(payload).decode("utf-8")
                for path, payload in rows
            }
        except Exception:
            return {}
        finally:
            if "conn" in locals():
                conn.close()

    legacy_path = index_dir / LEGACY_SOURCE_ARCHIVE_FILE
    if not legacy_path.exists():
        return {}
    try:
        with gzip.open(legacy_path, "rt", encoding="utf-8") as handle:
            raw = json.load(handle)
        if not isinstance(raw, dict) or not all(
            isinstance(path, str) and isinstance(content, str)
            for path, content in raw.items()
        ):
            return {}
        return raw
    except Exception:
        return {}


def save_source_catalog(
    index_dir: Path,
    entries: list[SourceCatalogEntry],
) -> None:
    archive_path = source_archive_path(index_dir)
    if archive_path.exists():
        conn = sqlite3.connect(archive_path)
        try:
            with conn:
                for entry in entries:
                    conn.execute(
                        """
                        UPDATE files
                        SET source_kind = ?, language = ?, total_lines = ?, size_bytes = ?
                        WHERE file_path = ? AND content_hash = ?
                        """,
                        (
                            entry.source_kind,
                            entry.language,
                            entry.total_lines,
                            entry.size_bytes,
                            entry.file_path,
                            entry.content_hash,
                        ),
                    )
        finally:
            conn.close()
        return
    ensure_index_dir(index_dir)
    atomic_write_json(
        index_dir / SOURCE_CATALOG_FILE,
        [entry.to_dict() for entry in entries],
    )


def load_source_catalog(index_dir: Path) -> list[SourceCatalogEntry]:
    archive_path = source_archive_path(index_dir)
    if archive_path.exists():
        try:
            conn = sqlite3.connect(archive_path)
            rows = conn.execute(
                """
                SELECT file_path, content_hash, source_kind, language,
                       total_lines, size_bytes
                FROM files ORDER BY file_path
                """
            ).fetchall()
            return [
                SourceCatalogEntry(
                    file_path=str(row[0]),
                    content_hash=str(row[1]),
                    source_kind=str(row[2]),
                    language=str(row[3]),
                    total_lines=int(row[4]),
                    size_bytes=int(row[5]),
                )
                for row in rows
            ]
        except Exception:
            return []
        finally:
            if "conn" in locals():
                conn.close()
    catalog_path = index_dir / SOURCE_CATALOG_FILE
    if not catalog_path.exists():
        return []
    try:
        raw = json.loads(catalog_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    entries: list[SourceCatalogEntry] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            entries.append(SourceCatalogEntry.from_dict(item))
        except TypeError:
            continue
    return entries


def source_archive_metadata(index_dir: Path) -> dict[str, str]:
    archive_path = source_archive_path(index_dir)
    if not archive_path.exists():
        return {}
    try:
        conn = sqlite3.connect(archive_path)
        return {
            str(key): str(value)
            for key, value in conn.execute("SELECT key, value FROM metadata")
        }
    except sqlite3.Error:
        return {}
    finally:
        if "conn" in locals():
            conn.close()


def apply_source_archive_changes(
    index_dir: Path,
    *,
    upserts: dict[str, tuple[str, SourceCatalogEntry]],
    deleted_paths: set[str],
    policy_fingerprint: str,
) -> dict[str, int]:
    """Apply changed archive entries without rewriting unaffected blobs."""
    archive_path = source_archive_path(index_dir)
    if not archive_path.exists():
        raise FileNotFoundError(archive_path)
    conn = sqlite3.connect(archive_path)
    try:
        with conn:
            _ensure_source_archive_schema(conn)
            if deleted_paths:
                conn.executemany(
                    "DELETE FROM files WHERE file_path = ?",
                    [(path,) for path in sorted(deleted_paths)],
                )
            for path, (content, entry) in sorted(upserts.items()):
                encoded = content.encode("utf-8")
                content_hash = hashlib.sha256(encoded).hexdigest()
                conn.execute(
                    "INSERT OR IGNORE INTO blobs VALUES (?, ?)",
                    (content_hash, gzip.compress(encoded, mtime=0)),
                )
                conn.execute(
                    """
                    INSERT INTO files VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(file_path) DO UPDATE SET
                        content_hash = excluded.content_hash,
                        source_kind = excluded.source_kind,
                        language = excluded.language,
                        total_lines = excluded.total_lines,
                        size_bytes = excluded.size_bytes
                    """,
                    (
                        path,
                        content_hash,
                        entry.source_kind,
                        entry.language,
                        entry.total_lines,
                        entry.size_bytes,
                    ),
                )
            conn.execute(
                "DELETE FROM blobs WHERE content_hash NOT IN (SELECT content_hash FROM files)"
            )
            _set_source_archive_metadata(conn, policy_fingerprint)
        return {
            "upserted": len(upserts),
            "deleted": len(deleted_paths),
        }
    finally:
        conn.close()


def _ensure_source_archive_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS blobs (
            content_hash TEXT PRIMARY KEY,
            compressed_content BLOB NOT NULL
        );
        CREATE TABLE IF NOT EXISTS files (
            file_path TEXT PRIMARY KEY,
            content_hash TEXT NOT NULL REFERENCES blobs(content_hash),
            source_kind TEXT NOT NULL,
            language TEXT NOT NULL,
            total_lines INTEGER NOT NULL,
            size_bytes INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS files_content_hash_idx ON files(content_hash);
        """
    )


def _replace_source_archive_rows(
    conn: sqlite3.Connection,
    archive_data: dict[str, str],
    entry_by_path: dict[str, SourceCatalogEntry],
    *,
    policy_fingerprint: str,
) -> None:
    for content in archive_data.values():
        encoded = content.encode("utf-8")
        content_hash = hashlib.sha256(encoded).hexdigest()
        conn.execute(
            "INSERT OR IGNORE INTO blobs VALUES (?, ?)",
            (content_hash, gzip.compress(encoded, mtime=0)),
        )
    for path, content in sorted(archive_data.items()):
        entry = entry_by_path[path]
        conn.execute(
            "INSERT INTO files VALUES (?, ?, ?, ?, ?, ?)",
            (
                path,
                entry.content_hash,
                entry.source_kind,
                entry.language,
                entry.total_lines,
                entry.size_bytes,
            ),
        )
    _set_source_archive_metadata(conn, policy_fingerprint)


def _set_source_archive_metadata(
    conn: sqlite3.Connection, policy_fingerprint: str
) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO metadata VALUES (?, ?)",
        [
            ("schema_version", str(SOURCE_ARCHIVE_SCHEMA_VERSION)),
            ("policy_fingerprint", policy_fingerprint),
        ],
    )


def _catalog_for_archive(
    archive_data: dict[str, str],
) -> list[SourceCatalogEntry]:
    entries: list[SourceCatalogEntry] = []
    for path, content in sorted(archive_data.items()):
        encoded = content.encode("utf-8")
        entries.append(
            SourceCatalogEntry(
                file_path=path,
                content_hash=hashlib.sha256(encoded).hexdigest(),
                source_kind=classify_source_kind(path),
                language=Path(path).suffix.lower().lstrip("."),
                total_lines=len(content.splitlines()),
                size_bytes=len(encoded),
            )
        )
    return entries


def save_index_manifest(index_dir: Path) -> dict[str, Any]:
    manifest = build_index_manifest(index_dir)
    ensure_index_dir(index_dir)
    atomic_write_text(
        index_dir / INDEX_MANIFEST_FILE,
        json.dumps(manifest, indent=2, sort_keys=True),
    )
    return manifest


def load_index_manifest(index_dir: Path) -> dict[str, Any]:
    path = index_dir / INDEX_MANIFEST_FILE
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def build_index_manifest(index_dir: Path) -> dict[str, Any]:
    artifacts: dict[str, Any] = {}
    for corpus in sorted(CORPUS_FILES):
        paths = corpus_paths(index_dir, corpus)
        chunk_text = _read_text(paths["chunks"])
        meta = _read_json_object(paths["meta"])
        artifacts[corpus] = {
            "kind": "semantic_chunks",
            "chunk_file": paths["chunks"].name,
            "vector_file": paths["vectors"].name,
            "faiss_file": paths["index"].name,
            "record_count": len(
                [line for line in chunk_text.splitlines() if line.strip()]
            ),
            "content_hash": _sha256_text(chunk_text),
            "schema_version": meta.get("schema_version"),
            "embedding_model": meta.get("embedding_model"),
        }

    catalog_entries = load_source_catalog(index_dir)
    catalog_payload = [entry.to_dict() for entry in catalog_entries]
    artifacts["source_catalog"] = {
        "kind": "source_catalog",
        "file": SOURCE_ARCHIVE_DB_FILE,
        "record_count": len(catalog_entries),
        "content_hash": _sha256_text(json.dumps(catalog_payload, sort_keys=True)),
    }
    artifacts["source_archive"] = {
        "kind": "source_archive",
        "file": SOURCE_ARCHIVE_DB_FILE,
        "format": "sqlite-content-addressed-gzip",
        "schema_version": SOURCE_ARCHIVE_SCHEMA_VERSION,
        "record_count": len(catalog_entries),
        "content_hash": _sha256_text(
            json.dumps(
                [[entry.file_path, entry.content_hash] for entry in catalog_entries],
                sort_keys=True,
            )
        ),
    }
    artifacts["lexical_index"] = {
        "kind": "lexical_index",
        "file": LEXICAL_DB_FILE,
        "record_count_by_corpus": _lexical_record_counts(index_dir),
    }
    call_graph_path = index_dir / "call_graph.json"
    artifacts["relationship_graph"] = {
        "kind": "relationship_graph",
        "file": call_graph_path.name,
        "content_hash": _sha256_text(_read_text(call_graph_path)),
        "exists": call_graph_path.exists(),
    }
    return {"version": 2, "artifacts": artifacts}


def _read_text(path: Path) -> str:
    if not path.exists():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()


def _lexical_record_counts(index_dir: Path) -> dict[str, int]:
    db_path = lexical_index_path(index_dir)
    if not db_path.exists():
        return {}
    conn = sqlite3.connect(db_path)
    try:
        _ensure_lexical_schema(conn)
        rows = conn.execute(
            "SELECT corpus, COUNT(*) FROM lexical_chunks GROUP BY corpus ORDER BY corpus"
        ).fetchall()
        return {str(corpus): int(count) for corpus, count in rows}
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def write_vector_index(path: Path, vectors: Any) -> None:
    try:
        import faiss  # type: ignore
        import numpy as np

        arr = np.asarray(vectors, dtype="float32")
        if arr.size == 0 or arr.ndim != 2:
            atomic_write_text(path, "empty\n")
            return
        normalized = normalize_vectors(arr)
        # FAISS IndexFlatIP performs inner product search on normalized vectors
        # The dimension is the second dimension of the array
        dim = normalized.shape[1] if normalized.ndim == 2 else 384
        index = faiss.IndexFlatIP(dim)
        index.add(normalized)
        tmp_path = path.with_name(f".{path.name}.tmp")
        faiss.write_index(index, str(tmp_path))
        tmp_path.replace(path)
    except Exception:
        atomic_write_text(path, "numpy-fallback\n")


def _atomic_save_numpy(path: Path, arr: Any) -> None:
    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with open(fd, "wb", closefd=True) as handle:
            np.save(handle, arr, allow_pickle=False)
            handle.flush()
        tmp_path.replace(path)
    except Exception:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        raise


def normalize_vectors(vectors: Any) -> Any:
    try:
        import numpy as np

        arr = np.asarray(vectors, dtype="float32")
        if arr.size == 0:
            return arr
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return arr / norms
    except Exception:
        normalized: list[list[float]] = []
        for row in vectors:
            norm = sum(value * value for value in row) ** 0.5 or 1.0
            normalized.append([float(value) / norm for value in row])
        return normalized


def similarity_search(
    records: list[ChunkRecord],
    vectors: Any,
    query_vector: list[float],
    top_k: int,
    *,
    vector_index: Any | None = None,
) -> list[RetrievedChunk]:
    if not records:
        return []
    if vector_index is not None:
        try:
            query = normalize_vectors([query_vector])
            scores, order = vector_index.search(query, top_k)
            return [
                RetrievedChunk(record=records[idx], score=float(score))
                for score, idx in zip(scores[0], order[0], strict=False)
                if idx >= 0 and idx < len(records) and score > -0.5
            ]
        except Exception:
            pass

    arr = normalize_vectors(vectors)
    try:
        import numpy as np

        if getattr(arr, "size", 0) == 0:
            return []
        query = normalize_vectors(np.asarray([query_vector], dtype="float32"))[0]
        scores = arr @ query
        order = np.argsort(scores)[::-1][:top_k]
        return [
            RetrievedChunk(record=records[idx], score=float(scores[idx]))
            for idx in order
            if idx < len(records)
        ]
    except Exception:
        if not arr:
            return []
        query = normalize_vectors([query_vector])[0]
        scored = []
        for idx, row in enumerate(arr):
            score = sum(left * right for left, right in zip(row, query, strict=False))
            scored.append((score, idx))
        scored.sort(reverse=True)
        return [
            RetrievedChunk(record=records[idx], score=float(score))
            for score, idx in scored[:top_k]
            if idx < len(records)
        ]
