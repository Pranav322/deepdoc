import json
from pathlib import Path
import sqlite3

import pytest

from deepdoc.parser import python_parser
from deepdoc.parser.python_facts import extract_python_facts
from deepdoc.planner import scan_repo
from deepdoc.python_fact_cache import CACHE_VERSION, decode_facts, encode_facts
from deepdoc.scanner import discover_database_schema, discover_integrations


def _write(repo, name, text):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _cache_rows(repo):
    with sqlite3.connect(repo / ".deepdoc" / "index.db") as conn:
        return dict(
            conn.execute("SELECT rel_path, content_hash FROM python_source_facts")
        )


@pytest.fixture
def extraction_count(monkeypatch):
    original = python_parser.extract_python_facts
    calls = []

    def count(source):
        calls.append(source)
        return original(source)

    monkeypatch.setattr(python_parser, "extract_python_facts", count)
    return calls


def _evidence(scan, root):
    models = discover_database_schema(scan.parsed_files, scan.file_contents, {}, root)
    integrations = discover_integrations(
        scan.parsed_files, scan.file_contents, [], root
    )
    return models, integrations


def test_parallel_warm_scan_preserves_facts_and_scanner_evidence(
    tmp_path, extraction_count
):
    for i in range(8):
        _write(
            tmp_path,
            f"app/client_{i}.py",
            "import requests as r\nr.get('https://shop.example.com')\n",
        )
    _write(
        tmp_path,
        "app/models.py",
        "from django.db import models\nclass Order(models.Model): pass",
    )
    cold = scan_repo(tmp_path, {"scan": {"max_workers": 4}})
    assert len(extraction_count) == 9
    warm = scan_repo(tmp_path, {"scan": {"max_workers": 4}})
    serial = scan_repo(tmp_path, {"scan": {"max_workers": 1}})
    assert len(extraction_count) == 9
    assert cold.parsed_files == warm.parsed_files == serial.parsed_files
    assert (
        _evidence(cold, tmp_path)
        == _evidence(warm, tmp_path)
        == _evidence(serial, tmp_path)
    )
    assert all(len(digest) == 64 for digest in _cache_rows(tmp_path).values())


def test_only_edited_paths_are_reparsed_and_repository_resolution_is_fresh(
    tmp_path, extraction_count
):
    _write(
        tmp_path,
        "core/base.py",
        "from django.db import models\nclass Timestamped(models.Model): pass",
    )
    _write(
        tmp_path,
        "app/models.py",
        "from core.base import Timestamped\nclass Order(Timestamped): pass",
    )
    baseline = scan_repo(tmp_path, {})
    initial_digest = _cache_rows(tmp_path)
    models, _ = _evidence(baseline, tmp_path)
    assert any(m.model_names == ["Order"] for m in models.model_files)

    _write(tmp_path, "core/base.py", "class Timestamped: pass")
    edited = scan_repo(tmp_path, {})
    models, _ = _evidence(edited, tmp_path)
    assert not models.model_files
    assert len(extraction_count) == 3
    edited_digest = _cache_rows(tmp_path)
    assert edited_digest["app/models.py"] == initial_digest["app/models.py"]
    assert edited_digest["core/base.py"] != initial_digest["core/base.py"]


def test_scope_does_not_prune_other_paths_and_full_scan_prunes_renames(
    tmp_path, extraction_count
):
    for path in ("a.py", "b.py", "c.py"):
        _write(tmp_path, path, "import requests\n")
    scan_repo(tmp_path, {})
    scan_repo(tmp_path, {}, scan_paths={"a.py"})
    assert set(_cache_rows(tmp_path)) == {"a.py", "b.py", "c.py"}
    assert len(extraction_count) == 3

    (tmp_path / "b.py").rename(tmp_path / "renamed.py")
    (tmp_path / "c.py").unlink()
    scan_repo(tmp_path, {})
    assert set(_cache_rows(tmp_path)) == {"a.py", "renamed.py"}
    assert len(extraction_count) == 4


def test_disabled_persistence_creates_no_index_and_ignores_existing_cache(
    tmp_path, extraction_count
):
    _write(tmp_path, "app.py", "import requests\n")
    disabled = {"scan": {"persistent_index": False}}
    scan_repo(tmp_path, disabled)
    assert not (tmp_path / ".deepdoc" / "index.db").exists()
    scan_repo(tmp_path, {})
    scan_repo(tmp_path, disabled)
    assert len(extraction_count) == 3
    assert set(_cache_rows(tmp_path)) == {"app.py"}


@pytest.mark.parametrize("changed", ["version", "payload", "payload_hash"])
def test_invalid_cache_entries_are_rebuilt(tmp_path, extraction_count, changed):
    _write(
        tmp_path,
        "app.py",
        "import requests\nr = requests.get('https://shop.example.com')",
    )
    original = scan_repo(tmp_path, {})
    with sqlite3.connect(tmp_path / ".deepdoc" / "index.db") as conn:
        conn.execute(f"UPDATE python_source_facts SET {changed} = 'invalid'")
    repaired = scan_repo(tmp_path, {})
    reused = scan_repo(tmp_path, {})
    assert original.parsed_files == repaired.parsed_files == reused.parsed_files
    assert len(extraction_count) == 2


def test_existing_index_without_cache_table_is_upgraded(tmp_path, extraction_count):
    _write(tmp_path, "app.py", "import requests\n")
    scan_repo(tmp_path, {})
    index = tmp_path / ".deepdoc" / "index.db"
    with sqlite3.connect(index) as conn:
        conn.execute("DROP TABLE python_source_facts")
        assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 1
    scan_repo(tmp_path, {})
    scan_repo(tmp_path, {})
    with sqlite3.connect(index) as conn:
        assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 1
        assert conn.execute("SELECT version FROM python_source_facts").fetchone() == (
            CACHE_VERSION,
        )
    assert len(extraction_count) == 2


def test_serialization_round_trip_includes_all_fact_kinds():
    source = (
        "from .handlers import *\n"
        "from django.db import models\n"
        "import requests as r\n"
        "class Café(models.Model):\n    size = models.IntegerField()\n"
        "r.get(url='https://shop.example.com/')"
    )
    facts = extract_python_facts(source)
    assert facts is not None
    payload, checksum = encode_facts(facts)
    assert decode_facts(payload, checksum) == facts
    assert json.loads(payload)
    assert decode_facts("wrong", checksum) is None


def test_wildcard_resolution_rechecks_edited_repository_exports(tmp_path):
    _write(
        tmp_path,
        "app/client.py",
        "import requests\nfrom .helpers import *\ndef send():\n"
        "    requests.get('https://shop.example.com/')",
    )
    _write(tmp_path, "app/helpers.py", "other = 1")
    cold = scan_repo(tmp_path, {})
    client_facts = cold.parsed_files["app/client.py"].python_facts
    _, integrations = _evidence(cold, tmp_path)
    assert any(item.name == "shop" for item in integrations)

    _write(tmp_path, "app/helpers.py", "requests = 1")
    warm = scan_repo(tmp_path, {})
    assert warm.parsed_files["app/client.py"].python_facts == client_facts
    _, integrations = _evidence(warm, tmp_path)
    assert not any(item.name == "shop" for item in integrations)


def test_interrupted_scan_preserves_cache_for_unvisited_paths(tmp_path, monkeypatch):
    from deepdoc.scale_utils import TimeoutGuard

    _write(tmp_path, "a.py", "import requests")
    _write(tmp_path, "b.py", "import httpx")
    scan_repo(tmp_path, {})
    monkeypatch.setattr(TimeoutGuard, "check", lambda self: True)

    interrupted = scan_repo(tmp_path, {"scan": {"timeout_seconds": 1}})

    assert interrupted.partial
    assert _cache_rows(tmp_path).keys() == {"a.py", "b.py"}


def test_shape_invalid_entry_with_valid_checksum_is_rejected():
    import hashlib

    payload = '[[],[],[],[["Name","@1:Name",[],true,false,[0,0,1,0]]],[],[]]'
    checksum = hashlib.sha256(payload.encode()).hexdigest()
    assert decode_facts(payload, checksum) is None


def test_cache_version_tracks_extractor_source(tmp_path, monkeypatch):
    from deepdoc import python_fact_cache
    from deepdoc.parser import python_facts

    original = python_fact_cache._source_fingerprint()
    edited = tmp_path / "python_facts.py"
    edited.write_bytes(Path(python_facts.__file__).read_bytes() + b"\n# changed\n")
    monkeypatch.setattr(python_facts, "__file__", str(edited))
    assert python_fact_cache._source_fingerprint() != original
    assert original in CACHE_VERSION


def test_index_write_failure_is_logged_and_scan_survives(tmp_path, monkeypatch, caplog):
    from deepdoc.persistent_index import PersistentIndex

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(PersistentIndex, "sync_python_facts", fail)
    _write(tmp_path, "app.py", "import requests\n")
    with caplog.at_level("DEBUG", logger="deepdoc.planner.engine"):
        scan = scan_repo(tmp_path, {})
    assert "app.py" in scan.parsed_files
    record = next(
        r for r in caplog.records if "Failed to persist scan index" in r.getMessage()
    )
    assert "disk I/O error" in str(record.exc_info[1])
