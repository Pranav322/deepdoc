from __future__ import annotations

from pathlib import Path

from deepdoc.generator import (
    AssembledEvidence,
    PageValidator,
)
from deepdoc.planner import RepoScan
from tests.conftest import make_bucket

from .builders import _make_scan


def test_validator_invalidates_strict_pages_with_hallucinated_paths(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    scan = _make_scan(repo_root)
    bucket = make_bucket(
        "Auth Feature",
        "auth-feature",
        ["src/app.py", "src/routes.py", "src/services/auth_service.py"],
        bucket_type="feature",
    )
    content = (
        "# Auth Feature\n\n"
        "`src/app.py`, `src/routes.py`, and `src/services/auth_service.py` are covered. "
        "`orders/fake_one.py` and `orders/fake_two.py` do not exist. "
        + "This grounded sentence repeats enough words to avoid short-page validation. "
        * 12
    )

    result = PageValidator(repo_root, scan).validate(content, bucket)

    assert result.is_valid is False
    assert result.hallucinated_paths == ["orders/fake_one.py", "orders/fake_two.py"]


def test_validator_matches_human_readable_start_here_headings(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    scan = _make_scan(repo_root)
    bucket = make_bucket(
        "Start Here",
        "start-here",
        ["src/app.py"],
        bucket_type="start_here_index",
        section="Start Here",
        generation_hints={"always_generate": True},
    )
    bucket.required_sections = [
        "what_this_does",
        "tech_at_a_glance",
        "five_key_files",
    ]
    content = (
        "# Start Here\n\n"
        "## What This Service Does\n\n"
        "`src/app.py` is the entrypoint for this generated overview. "
        + "Grounded onboarding prose. " * 18
        + "\n\n## Technology At a Glance\n\n"
        + "Python powers the generator and `src/app.py` anchors this example. " * 10
        + "\n\n## The 5 Files Every Developer Must Know\n\n"
        + "Start with `src/app.py` before exploring the rest of the repository. " * 10
    )

    result = PageValidator(repo_root, scan).validate(content, bucket)

    assert "what_this_does" not in result.missing_sections
    assert "tech_at_a_glance" not in result.missing_sections
    assert "five_key_files" not in result.missing_sections


def test_validator_invalidates_unresolved_placeholder_sections(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    scan = _make_scan(repo_root)
    bucket = make_bucket("Auth", "auth", ["src/app.py"])
    content = (
        "# Auth\n\n"
        "`src/app.py` is referenced for grounding. "
        + "Detailed prose for validator coverage. " * 20
        + "\n\n## what_this_does\n\n"
        + "*TODO: This section (what_this_does) needs to be filled in with details from the source files listed above.*\n"
    )

    result = PageValidator(repo_root, scan).validate(content, bucket)

    assert result.is_valid is False
    assert result.placeholder_sections == ["what_this_does"]


def test_validator_flags_hallucinated_symbols_but_allows_known_symbols(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    scan = _make_scan(repo_root)
    bucket = make_bucket(
        "Auth Feature",
        "auth-feature",
        ["src/routes.py", "src/services/auth_service.py"],
        bucket_type="feature",
    )
    content = (
        "# Auth Feature\n\n"
        "`src/routes.py` calls `login()` and `src/services/auth_service.py` defines "
        "`authenticate()`. The page must not invent `process_order()`, "
        "`SubmitOrder`, `fakeAuthFlow`, `ghostToken`, or `phantomSession`. "
        + "The rest of this paragraph is grounded filler for the validator. "
        * 14
    )

    result = PageValidator(repo_root, scan).validate(content, bucket)

    assert result.is_valid is True  # symbol check is warning-only
    assert result.hallucinated_symbols == [
        "SubmitOrder",
        "fakeAuthFlow",
        "ghostToken",
        "phantomSession",
        "process_order",
    ]


def test_validator_allows_known_bucket_symbols(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    scan = _make_scan(repo_root)
    bucket = make_bucket(
        "Auth Feature",
        "auth-feature",
        ["src/routes.py", "src/services/auth_service.py"],
        bucket_type="feature",
    )
    content = (
        "# Auth Feature\n\n"
        "`src/routes.py` exposes `login()` and `src/services/auth_service.py` "
        "uses `authenticate()`. "
        + "This paragraph repeats grounded implementation context for validation. "
        * 18
    )

    result = PageValidator(repo_root, scan).validate(content, bucket)

    assert result.hallucinated_symbols == []


def test_validator_file_coverage_threshold_fails_feature_pages(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    files = [f"src/module_{idx}.py" for idx in range(10)]
    scan = RepoScan(
        file_tree={"src": [Path(path).name for path in files]},
        file_summaries={path: "summary" for path in files},
        api_endpoints=[],
        languages={"python": len(files)},
        has_openapi=False,
        openapi_paths=[],
        total_files=len(files),
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        parsed_files={},
        file_contents={},
    )
    bucket = make_bucket("Large Feature", "large-feature", files, bucket_type="feature")
    content = (
        "# Large Feature\n\n"
        "`src/module_0.py`, `src/module_1.py`, and `src/module_2.py` are referenced. "
        + "Detailed grounded prose repeats enough words for validation. "
        * 18
    )

    result = PageValidator(repo_root, scan).validate(content, bucket)

    assert result.is_valid is True  # file coverage check is warning-only
    assert result.missing_file_refs[:3] == [
        "src/module_3.py",
        "src/module_4.py",
        "src/module_5.py",
    ]


def test_validator_file_coverage_excludes_compressed_files(tmp_path: Path) -> None:
    """Coverage check should only count full-source files, not compressed ones."""
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    all_files = [f"src/module_{idx}.py" for idx in range(10)]
    compressed = {f"src/module_{idx}.py" for idx in range(4, 10)}  # 6 compressed
    full_source = [f for f in all_files if f not in compressed]  # 4 full-source

    scan = RepoScan(
        file_tree={"src": [Path(path).name for path in all_files]},
        file_summaries={path: "summary" for path in all_files},
        api_endpoints=[],
        languages={"python": len(all_files)},
        has_openapi=False,
        openapi_paths=[],
        total_files=len(all_files),
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        parsed_files={},
        file_contents={},
    )
    bucket = make_bucket(
        "Cart Feature", "cart-feature", all_files, bucket_type="feature"
    )

    # Cite all 4 full-source files (100% of checkable) — should be valid
    content = (
        "# Cart Feature\n\n"
        + " ".join(f"`{f}`" for f in full_source)
        + " are covered. "
        + "Detailed grounded prose repeats enough words for validation checks to pass smoothly. "
        * 18
    )
    evidence = AssembledEvidence(
        bucket=bucket,
        source_context="",
        endpoints_detail="",
        integration_context="",
        cluster_context="",
        artifact_context="",
        graph_context="",
        cross_ref_context="",
        evidence_file_paths=set(full_source),
        total_evidence_chars=0,
        flow_context="",
        compressed_file_paths=compressed,
        files_compressed=len(compressed),
    )

    result = PageValidator(repo_root, scan).validate(content, bucket, evidence)

    assert result.is_valid is True, f"Unexpected warnings: {result.warnings}"


def test_validator_file_coverage_all_compressed_skips_check(tmp_path: Path) -> None:
    """When all owned files are compressed, coverage check should be skipped."""
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    all_files = [f"src/heavy_{idx}.py" for idx in range(5)]

    scan = RepoScan(
        file_tree={"src": [Path(path).name for path in all_files]},
        file_summaries={path: "summary" for path in all_files},
        api_endpoints=[],
        languages={"python": len(all_files)},
        has_openapi=False,
        openapi_paths=[],
        total_files=len(all_files),
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        parsed_files={},
        file_contents={},
    )
    bucket = make_bucket(
        "Heavy Feature", "heavy-feature", all_files, bucket_type="feature"
    )

    # Content cites none of the owned files — normally would fail coverage check
    content = (
        "# Heavy Feature\n\nThis page describes the feature at a high level. " * 20
    )
    evidence = AssembledEvidence(
        bucket=bucket,
        source_context="",
        endpoints_detail="",
        integration_context="",
        cluster_context="",
        artifact_context="",
        graph_context="",
        cross_ref_context="",
        evidence_file_paths=set(),
        total_evidence_chars=0,
        flow_context="",
        compressed_file_paths=set(all_files),
        files_compressed=len(all_files),
    )

    result = PageValidator(repo_root, scan).validate(content, bucket, evidence)

    # No coverage warning — all files were compressed so check was skipped
    coverage_warnings = [w for w in result.warnings if "coverage" in w.lower()]
    assert coverage_warnings == [], f"Unexpected coverage warnings: {coverage_warnings}"
