from __future__ import annotations

import gzip
import json
from pathlib import Path
import sqlite3

from deepdoc.chatbot.answer_mixin import AnswerMixin
from deepdoc.chatbot.persistence import (
    LEGACY_SOURCE_ARCHIVE_FILE,
    SOURCE_ARCHIVE_DB_FILE,
    load_source_archive,
    load_source_catalog,
    save_source_archive,
)
from deepdoc.chatbot.source_archive import (
    build_source_archive,
    source_archive_needs_rebuild,
    update_source_archive,
)


def test_parser_extensions_reach_the_catalog_and_citation_lookup(
    tmp_path: Path,
) -> None:
    languages = {
        "Catalog.cs": "csharp",
        "server.mjs": "javascript",
        "client.cjs": "javascript",
    }
    for path in languages:
        (tmp_path / path).write_text("// source\n", encoding="utf-8")
    index_dir = tmp_path / ".deepdoc" / "chatbot"
    build_source_archive(tmp_path, index_dir, {})
    assert {
        e.file_path: e.language for e in load_source_catalog(index_dir)
    } == languages

    answer = AnswerMixin()
    for path, language in languages.items():
        assert answer._mentioned_workspace_references(f"`{path}:1`") == [
            {"file_path": path, "start_line": 1, "end_line": 1}
        ]
        assert answer._answer_file_references(f"See `{path}:1`.") == {path}
        assert answer._language_for_path(path) == language
    assert (
        answer._mentioned_workspace_references("docs/Catalog.cs Catalog.csproj") == []
    )


def test_update_source_archive_removes_stale_entry_when_file_is_oversized(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()
    source_path = repo_root / "src" / "payments.py"
    source_path.write_text('PAYMENTS_HOST = "old"\n', encoding="utf-8")

    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_source_archive(index_dir, {"src/payments.py": 'PAYMENTS_HOST = "stale"\n'})

    cfg = {"chatbot": {"indexing": {"max_file_bytes": 32}}}
    source_path.write_text("X" * 512, encoding="utf-8")

    update_source_archive(
        repo_root,
        index_dir,
        cfg,
        changed_files=["src/payments.py"],
        deleted_files=[],
    )

    archive = load_source_archive(index_dir)
    assert "src/payments.py" not in archive


def test_update_source_archive_removes_stale_entry_when_file_is_now_excluded(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()
    source_path = repo_root / "src" / "secret.py"
    source_path.write_text("API_KEY = 'abc'\n", encoding="utf-8")

    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_source_archive(index_dir, {"src/secret.py": "API_KEY = 'stale'\n"})

    cfg = {
        "exclude": ["src/secret.py"],
        "chatbot": {"indexing": {"max_file_bytes": 250000, "exclude_globs": []}},
    }

    update_source_archive(
        repo_root,
        index_dir,
        cfg,
        changed_files=["src/secret.py"],
        deleted_files=[],
    )

    archive = load_source_archive(index_dir)
    assert "src/secret.py" not in archive


def test_update_source_archive_prunes_excluded_entry_without_file_changes(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()
    (repo_root / "src" / "secret.py").write_text("API_KEY = 'abc'\n", encoding="utf-8")

    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_source_archive(index_dir, {"src/secret.py": "API_KEY = 'stale'\n"})

    cfg = {"chatbot": {"indexing": {"exclude_globs": ["src/secret.py"]}}}

    update_source_archive(
        repo_root,
        index_dir,
        cfg,
        changed_files=[],
        deleted_files=[],
    )

    archive = load_source_archive(index_dir)
    assert "src/secret.py" not in archive


def test_update_source_archive_removes_stale_entry_when_file_is_binary(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()
    source_path = repo_root / "src" / "dump.bin"
    source_path.write_bytes(b"\x00\x10\x20binary")

    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_source_archive(index_dir, {"src/dump.bin": "stale text"})

    cfg = {"chatbot": {"indexing": {"max_file_bytes": 250000}}}
    update_source_archive(
        repo_root,
        index_dir,
        cfg,
        changed_files=["src/dump.bin"],
        deleted_files=[],
    )

    archive = load_source_archive(index_dir)
    assert "src/dump.bin" not in archive


def test_update_source_archive_bootstraps_when_archive_missing(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()
    source_path = repo_root / "src" / "payments.py"
    source_path.write_text('PAYMENTS_HOST = "live"\n', encoding="utf-8")

    index_dir = repo_root / ".deepdoc" / "chatbot"
    cfg = {"chatbot": {"indexing": {"max_file_bytes": 250000}}}

    update_source_archive(
        repo_root,
        index_dir,
        cfg,
        changed_files=[],
        deleted_files=[],
    )

    archive = load_source_archive(index_dir)
    assert archive.get("src/payments.py") == 'PAYMENTS_HOST = "live"\n'


def test_update_source_archive_bootstraps_when_archive_is_empty(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()
    source_path = repo_root / "src" / "payments.py"
    source_path.write_text('PAYMENTS_HOST = "live"\n', encoding="utf-8")

    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_source_archive(index_dir, {})
    cfg = {"chatbot": {"indexing": {"max_file_bytes": 250000}}}

    update_source_archive(
        repo_root,
        index_dir,
        cfg,
        changed_files=[],
        deleted_files=[],
    )

    archive = load_source_archive(index_dir)
    assert archive.get("src/payments.py") == 'PAYMENTS_HOST = "live"\n'


def test_source_archive_needs_rebuild_when_archive_missing(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    index_dir = repo_root / ".deepdoc" / "chatbot"

    assert source_archive_needs_rebuild(repo_root, index_dir, {"chatbot": {}})


def test_source_archive_needs_rebuild_when_archive_is_corrupt(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()
    (repo_root / "src" / "payments.py").write_text("x = 1\n", encoding="utf-8")
    index_dir = repo_root / ".deepdoc" / "chatbot"
    index_dir.mkdir(parents=True)
    (index_dir / "source_archive.json.gz").write_bytes(b"not a gzip")

    assert source_archive_needs_rebuild(repo_root, index_dir, {"chatbot": {}})


def test_source_archive_needs_rebuild_when_catalog_missing(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()
    (repo_root / "src" / "payments.py").write_text("x = 1\n", encoding="utf-8")
    index_dir = repo_root / ".deepdoc" / "chatbot"
    save_source_archive(index_dir, {"src/payments.py": "x = 1\n"})

    assert source_archive_needs_rebuild(repo_root, index_dir, {"chatbot": {}})


def test_source_archive_needs_rebuild_when_existing_entry_is_now_excluded(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()
    (repo_root / "src" / "secret.py").write_text("TOKEN = 'abc'\n", encoding="utf-8")
    index_dir = repo_root / ".deepdoc" / "chatbot"
    build_source_archive(repo_root, index_dir, {"chatbot": {}})

    cfg = {"chatbot": {"indexing": {"exclude_globs": ["src/secret.py"]}}}

    assert source_archive_needs_rebuild(repo_root, index_dir, cfg)


def test_build_source_archive_uses_content_addressed_sqlite(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "a.py").write_text("same = True\n", encoding="utf-8")
    (repo_root / "b.py").write_text("same = True\n", encoding="utf-8")
    index_dir = repo_root / ".deepdoc" / "chatbot"

    build_source_archive(repo_root, index_dir, {"chatbot": {}})

    assert (index_dir / SOURCE_ARCHIVE_DB_FILE).exists()
    assert not (index_dir / LEGACY_SOURCE_ARCHIVE_FILE).exists()
    conn = sqlite3.connect(index_dir / SOURCE_ARCHIVE_DB_FILE)
    try:
        assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM blobs").fetchone()[0] == 1
    finally:
        conn.close()


def test_incremental_archive_reads_only_changed_source(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "a.py").write_text("a = 1\n", encoding="utf-8")
    (repo_root / "b.py").write_text("b = 1\n", encoding="utf-8")
    index_dir = repo_root / ".deepdoc" / "chatbot"
    cfg = {"chatbot": {}}
    build_source_archive(repo_root, index_dir, cfg)
    (repo_root / "a.py").write_text("a = 2\n", encoding="utf-8")

    from deepdoc.chatbot import source_archive as source_archive_module

    original_read = source_archive_module._read_archiveable_text
    reads: list[str] = []

    def tracked_read(repo_root, rel_path, **kwargs):
        reads.append(rel_path)
        return original_read(repo_root, rel_path, **kwargs)

    monkeypatch.setattr(source_archive_module, "_read_archiveable_text", tracked_read)
    update_source_archive(
        repo_root,
        index_dir,
        cfg,
        changed_files=["a.py"],
        deleted_files=[],
    )

    assert reads == ["a.py"]
    assert load_source_archive(index_dir) == {"a.py": "a = 2\n", "b.py": "b = 1\n"}


def test_incremental_archive_preserves_unchanged_blob_bytes(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "a.py").write_text("a = 1\n", encoding="utf-8")
    (repo_root / "b.py").write_text("b = 1\n", encoding="utf-8")
    index_dir = repo_root / ".deepdoc" / "chatbot"
    cfg = {"chatbot": {}}
    build_source_archive(repo_root, index_dir, cfg)

    def blob_for(path: str) -> bytes:
        conn = sqlite3.connect(index_dir / SOURCE_ARCHIVE_DB_FILE)
        try:
            return conn.execute(
                """
                SELECT compressed_content FROM blobs
                JOIN files USING (content_hash) WHERE file_path = ?
                """,
                (path,),
            ).fetchone()[0]
        finally:
            conn.close()

    before = blob_for("b.py")
    (repo_root / "a.py").write_text("a = 2\n", encoding="utf-8")
    update_source_archive(
        repo_root,
        index_dir,
        cfg,
        changed_files=["a.py"],
        deleted_files=[],
    )

    assert blob_for("b.py") == before


def test_incremental_archive_migrates_legacy_gzip(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "legacy.py").write_text("value = 1\n", encoding="utf-8")
    index_dir = repo_root / ".deepdoc" / "chatbot"
    index_dir.mkdir(parents=True)
    legacy_path = index_dir / LEGACY_SOURCE_ARCHIVE_FILE
    with gzip.open(legacy_path, "wt", encoding="utf-8") as handle:
        json.dump({"legacy.py": "value = 1\n"}, handle)

    update_source_archive(
        repo_root,
        index_dir,
        {"chatbot": {}},
        changed_files=[],
        deleted_files=[],
    )

    assert (index_dir / SOURCE_ARCHIVE_DB_FILE).exists()
    assert not legacy_path.exists()
    assert load_source_archive(index_dir) == {"legacy.py": "value = 1\n"}


def test_noop_archive_update_does_not_rewrite_database(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "a.py").write_text("a = 1\n", encoding="utf-8")
    index_dir = repo_root / ".deepdoc" / "chatbot"
    cfg = {"chatbot": {}}
    build_source_archive(repo_root, index_dir, cfg)
    archive_path = index_dir / SOURCE_ARCHIVE_DB_FILE
    before = archive_path.read_bytes()

    update_source_archive(
        repo_root,
        index_dir,
        cfg,
        changed_files=[],
        deleted_files=[],
    )

    assert archive_path.read_bytes() == before
