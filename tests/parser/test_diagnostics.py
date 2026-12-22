from pathlib import Path

from deepdoc.parser import parse_file
from deepdoc.parser import python_parser, registry
from deepdoc.parser.base import ParseStatus
from deepdoc.persistent_index import PersistentIndex
from deepdoc.planner import scan_repo
from deepdoc.repo_model import build_repo_model_from_scan


def test_scan_status_is_specific_to_each_path_and_persisted(tmp_path):
    sources = {
        "valid.py": "class Thing: pass",
        "broken.py": "def broken(:\n    pass",
        "oversized.py": "x" * 256,
        "notes.rb": "puts 'hello'\n",
    }
    for path, source in sources.items():
        (tmp_path / path).write_text(source, encoding="utf-8")

    scan = scan_repo(tmp_path, {"scan": {"max_source_bytes": 128}})
    model = build_repo_model_from_scan(scan, str(tmp_path))

    assert scan.skipped_source_reasons == {"oversized.py": "oversized"}
    assert scan.skipped_source_files == {"oversized": 1}
    expected = {
        "valid.py": ParseStatus.FULL,
        "broken.py": ParseStatus.PARTIAL,
        "oversized.py": ParseStatus.SKIPPED,
        "notes.rb": ParseStatus.INVENTORY_ONLY,
    }
    assert {
        path: entry.language.parse_status for path, entry in model.files.items()
    } == expected
    assert model.coverage.total_files_skipped == 1
    assert model.coverage.total_files_partial == 1
    with PersistentIndex(tmp_path) as index:
        assert {path: index.query_file(path)["parse_status"] for path in sources} == {
            path: status.value for path, status in expected.items()
        }


def test_parser_reports_fallback_and_keeps_native_python_facts(monkeypatch):
    monkeypatch.setattr(python_parser, "_TS_AVAILABLE", False)
    parsed = parse_file(
        Path("app.py"), "import requests\nrequests.get('https://example.com')"
    )
    assert parsed is not None
    assert parsed.parse_status is ParseStatus.FALLBACK
    assert parsed.python_facts.calls[0].target == "requests.get"


def test_registry_reports_failure_without_leaking_error_text(monkeypatch):
    def fail(*args):
        raise RuntimeError("internal parser failure")

    monkeypatch.setitem(registry._REGISTRY, ".py", ("python", fail))
    parsed = parse_file(Path("app.py"), "x = 1")
    assert parsed is not None
    assert parsed.parse_status is ParseStatus.FAILED
    assert parsed.raw_content == "x = 1"


def test_python_fact_spans_use_full_source_and_utf8_columns():
    source = "import requests as r\né = r.get('https://example.com')"
    parsed = parse_file(Path("app.py"), source)
    assert parsed is not None
    facts = parsed.python_facts
    assert facts.imports[0].local_name == "r"
    assert facts.imports[0].span.start_line == 1
    assert facts.bindings[0].name == "é"
    assert facts.calls[0].span.start_column == len("é = ".encode())


def test_skip_clears_existing_index_evidence(tmp_path):
    source = tmp_path / "service.py"
    source.write_text("import requests\nclass Service: pass\n", encoding="utf-8")
    scan_repo(tmp_path, {})
    with PersistentIndex(tmp_path) as index:
        assert index.query_symbols_by_file("service.py")

    scan_repo(tmp_path, {"scan": {"max_source_bytes": 8}})
    with PersistentIndex(tmp_path) as index:
        saved = index.query_file("service.py")
        assert saved["parse_status"] == "skipped"
        assert saved["content_hash"] == ""
        assert index.query_symbols_by_file("service.py") == []
