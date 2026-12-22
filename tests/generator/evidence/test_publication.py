from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from deepdoc import __version__ as DEEPDOC_VERSION
from deepdoc.config import DEFAULT_CONFIG
from deepdoc.generator import (
    AssembledEvidence,
    BucketGenerationEngine,
    GenerationResult,
    ValidationResult,
    summarize_generation_results,
)
from tests.conftest import make_bucket, make_plan

from .builders import _make_scan


def test_generation_summary_marks_invalid_and_degraded_pages_partial() -> None:
    bucket = make_bucket("Auth", "auth", ["src/auth.py"])
    summary = summarize_generation_results(
        [
            GenerationResult(
                bucket=bucket,
                content="# Auth",
                validation=ValidationResult(
                    is_valid=False,
                    warnings=["Missing runtime grounding"],
                ),
                degraded=True,
            )
        ]
    )

    assert summary.status == "partial"
    assert summary.invalid == 1
    assert summary.degraded == 1
    assert summary.invalid_slugs == ["auth"]
    assert summary.degraded_slugs == ["auth"]


def test_generation_quality_feedback_is_actionable(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    bucket = make_bucket("Auth", "auth", ["src/auth.py"])
    engine = BucketGenerationEngine(
        repo_root,
        dict(DEFAULT_CONFIG),
        SimpleNamespace(),
        _make_scan(repo_root),
        make_plan([bucket]),
        repo_root / "docs",
    )
    validation = ValidationResult(
        is_valid=False,
        hallucinated_paths=["fake/path.py"],
        hallucinated_symbols=["process_order"],
        out_of_evidence_refs=["src/other.py"],
        warnings=["Low file coverage"],
    )

    feedback = engine._quality_feedback_to_instructions(validation)

    assert "Remove every reference to these non-existent paths" in feedback
    assert "`fake/path.py`" in feedback
    assert "Remove or correct these symbol names" in feedback
    assert "`process_order`" in feedback


def test_degradation_fixes_do_not_append_todo_sections(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    bucket = make_bucket("Auth", "auth", ["src/auth.py"])
    engine = BucketGenerationEngine(
        repo_root,
        dict(DEFAULT_CONFIG),
        SimpleNamespace(),
        _make_scan(repo_root),
        make_plan([bucket]),
        repo_root / "docs",
    )
    validation = ValidationResult(is_valid=False, missing_sections=["overview"])

    degraded = engine._apply_degradation_fixes("# Auth\n\nBody", bucket, validation)

    assert "TODO: This section" not in degraded
    assert "## overview" not in degraded


def test_generated_pages_receive_provenance_frontmatter(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    bucket = make_bucket("Auth", "auth", ["src/auth.py"])
    engine = BucketGenerationEngine(
        repo_root,
        dict(DEFAULT_CONFIG),
        SimpleNamespace(),
        _make_scan(repo_root),
        make_plan([bucket]),
        repo_root / "docs",
    )
    content = "# Auth\n\nBody"
    evidence = AssembledEvidence(
        bucket=bucket,
        source_context="source",
        endpoints_detail="",
        integration_context="",
        cluster_context="",
        artifact_context="",
        graph_context="",
        cross_ref_context="",
        evidence_budget_chars=10000,
        evidence_chars_used=9000,
        trimmed_contexts=["repo_docs_context"],
    )

    updated = engine._add_provenance_frontmatter(
        content,
        bucket,
        ValidationResult(is_valid=True),
        evidence,
    )

    assert "deepdoc_generated_at:" in updated
    assert f'deepdoc_generated_version: "{DEEPDOC_VERSION}"' in updated
    assert 'deepdoc_status: "valid"' in updated
    assert "deepdoc_evidence_files:" in updated
    assert "deepdoc_evidence_budget_chars: 10000" in updated
    assert "deepdoc_evidence_chars_used: 9000" in updated
    assert "deepdoc_evidence_trimmed:" in updated
    assert '  - "repo_docs_context"' in updated


def test_claim_invalidity_directly_invalidates_generation_validation(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    bucket = make_bucket("Auth", "auth", ["src/auth.py"])
    engine = BucketGenerationEngine(
        repo_root,
        dict(DEFAULT_CONFIG),
        SimpleNamespace(),
        _make_scan(repo_root),
        make_plan([bucket]),
        repo_root / "docs",
    )
    claim_result = SimpleNamespace(
        is_valid=False,
        errors=["Page has 5 ungrounded route claims"],
    )
    engine.claim_extractor.extract = lambda content: []
    engine.claim_validator.validate = lambda claims: claim_result

    validation, returned_claims = engine._validate_page(
        "# Auth\n\n" + "word " * 120, bucket, None
    )

    assert returned_claims is claim_result
    assert not validation.is_valid
    assert "[claims] Page has 5 ungrounded route claims" in validation.warnings


def test_generation_coverage_report_counts_files_endpoints_and_symbols(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    scan = _make_scan(repo_root)
    bucket = make_bucket(
        "Auth", "auth", ["src/routes.py", "src/services/auth_service.py"]
    )
    engine = BucketGenerationEngine(
        repo_root,
        dict(DEFAULT_CONFIG),
        SimpleNamespace(),
        scan,
        make_plan([bucket]),
        repo_root / "docs",
    )
    result = GenerationResult(
        bucket=bucket,
        content=(
            "`src/routes.py` handles `POST /api/v1/login` via `login()` and "
            "`src/services/auth_service.py` uses `authenticate()`."
        ),
    )

    report = engine._build_coverage_report([result])

    assert report["api_endpoints"]["documented"] == 1
    assert report["source_files"]["documented"] == 2
    assert report["public_symbols"]["documented"] >= 2
