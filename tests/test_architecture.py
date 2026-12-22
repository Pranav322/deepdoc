"""Executable examples for the dependency directions in .github/docs/architecture.md."""

from pathlib import Path

import pytest

from tests.architecture import check_imports, check_map, check_package

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "path, statement",
    [
        ("scanner/repository.py", "from ..planner import plan_docs"),
        ("scanner/inventory.py", "from .repository import scan_repo"),
        ("scanner/documentation.py", "from deepdoc import pipeline_v2"),
        ("generator/evidence_budget.py", "from .page_prompt import PageGenerator"),
        ("scanner/sources.py", "import os, deepdoc.planner.engine as engine"),
        ("planner/local_steps.py", "from . import engine as planning"),
        ("planner/local_steps.py", "from deepdoc.planner import scan_repo"),
        ("cli_workflows.py", "from deepdoc import cli"),
        ("persistence/ledger.py", "from ..persistence_v2 import save_all"),
        ("persistence/io.py", "from deepdoc import smart_update_v2"),
        (
            "scanner/runtime_detectors/go.py",
            "from ..runtime import discover_runtime_surfaces",
        ),
        (
            "scanner/runtime_detectors/__init__.py",
            "from .. import discover_runtime_surfaces",
        ),
        ("generator/evidence_sources.py", "from .evidence import EvidenceAssembler"),
        (
            "generator/evidence_format.py",
            "from deepdoc.generator import EvidenceAssembler",
        ),
        ("generator/evidence_contexts.py", "from . import generation"),
        ("generator/evidence_budget.py", "from .page_lifecycle import PageGenerator"),
    ],
)
def test_reverse_import_reports_location(path, statement):
    source = f"def lazy():\n    {statement}\n"
    errors = check_imports(Path("deepdoc") / path, source)
    assert len(errors) == 1
    assert f"deepdoc/{path}:2" in errors[0]
    assert "deepdoc." in errors[0]


@pytest.mark.parametrize(
    "path,statement",
    [
        (
            "planner/engine.py",
            "from ..scanner.repository import scan_repo as _scan_repo",
        ),
        ("planner/__init__.py", "from .engine import plan_docs, scan_repo"),
        ("scanner/__init__.py", "from .runtime import discover_runtime_surfaces"),
        ("scanner/runtime_detectors/php.py", "from ..common import RuntimeTask"),
        ("generator/__init__.py", "from .evidence import EvidenceAssembler"),
        ("generator/evidence.py", "from . import evidence_sources"),
        ("generator/evidence_sources.py", "from ..planner import DocBucket, RepoScan"),
        ("persistence_v2.py", "from .persistence.plan_store import load_plan"),
        ("cli_workflows.py", "from .config import CONFIG_FILE"),
        ("scanner/repository.py", "import deepdoc.planner_extra"),
        ("scanner/repository.py", "example = 'import deepdoc.planner'"),
    ],
)
def test_forward_imports_and_compatibility_facades(path, statement):
    assert check_imports(Path("deepdoc") / path, statement) == []


def test_detects_reverse_dependency_in_new_detector(tmp_path):
    detector = tmp_path / "deepdoc/scanner/runtime_detectors/new.py"
    detector.parent.mkdir(parents=True)
    detector.write_text("from .. import runtime\n", encoding="utf-8")
    assert "deepdoc.scanner.runtime" in check_package(tmp_path)[0]


def test_map_reports_missing_link(tmp_path):
    (tmp_path / ".github/docs").mkdir(parents=True)
    (tmp_path / ".github/docs/architecture.md").write_text(
        "[old module](../../deepdoc/missing.py)", encoding="utf-8"
    )
    assert "deepdoc/missing.py" in check_map(tmp_path)[0]


def test_map_resolves_links_from_document_directory(tmp_path):
    docs = tmp_path / ".github/docs"
    docs.mkdir(parents=True)
    (docs / "compatibility.md").touch()
    (tmp_path / "README.md").touch()
    (docs / "architecture.md").write_text(
        "[inventory](compatibility.md) [overview](../../README.md) [outside](../../../other)",
        encoding="utf-8",
    )
    assert check_map(tmp_path) == [
        ".github/docs/architecture.md links to missing or external path ../../../other"
    ]


def test_package_dependency_direction():
    errors = check_package(ROOT)
    assert not errors, "\n".join(errors)


def test_architecture_map_links():
    errors = check_map(ROOT)
    assert not errors, "\n".join(errors)
