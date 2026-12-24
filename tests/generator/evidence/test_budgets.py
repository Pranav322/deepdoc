from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from deepdoc.config import DEFAULT_CONFIG
from deepdoc.generator import (
    AssembledEvidence,
    EvidenceAssembler,
    PageGenerator,
)
from deepdoc.generator.page_lifecycle import PageWorker
from deepdoc.llm import ModelCapabilities, build_prompt_budget
from deepdoc.parser.base import ParsedFile, Symbol
from deepdoc.planner import RepoScan
from tests.conftest import make_bucket, make_plan

from .builders import _make_scan


def test_evidence_helper_indexes_are_built_once_per_assembler(tmp_path: Path) -> None:
    scan = _make_scan(tmp_path)
    bucket = make_bucket(
        "Authentication",
        "authentication",
        ["src/routes.py"],
        bucket_type="feature",
        generation_hints={"prompt_style": "feature"},
    )
    plan = make_plan([bucket])

    class CountingAssembler(EvidenceAssembler):
        module_builds = 0
        symbol_builds = 0

        def _build_module_file_index(self):
            self.module_builds += 1
            return super()._build_module_file_index()

        def _build_symbol_index(self):
            self.symbol_builds += 1
            return super()._build_symbol_index()

    assembler = CountingAssembler(tmp_path, scan, plan, dict(DEFAULT_CONFIG))

    assert assembler.module_builds == 1
    assert assembler.symbol_builds == 1
    assert assembler._resolve_repo_local_module("services.auth_service") == {
        "src/services/auth_service.py"
    }
    assembler._resolve_repo_local_module("services.auth_service")
    assert assembler.module_builds == 1
    assert assembler.symbol_builds == 1


def test_evidence_assembly_is_deterministic_across_threads(tmp_path: Path) -> None:
    scan = _make_scan(tmp_path)
    for rel_path, content in scan.file_contents.items():
        path = tmp_path / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    bucket = make_bucket(
        "Authentication",
        "authentication",
        ["src/routes.py"],
        bucket_type="feature",
        generation_hints={"prompt_style": "feature"},
    )
    plan = make_plan([bucket])
    assembler = EvidenceAssembler(tmp_path, scan, plan, dict(DEFAULT_CONFIG))

    with ThreadPoolExecutor(max_workers=4) as executor:
        evidence = list(executor.map(lambda _: assembler.assemble(bucket), range(12)))

    assert len({item.source_context for item in evidence}) == 1
    assert len({item.helper_context for item in evidence}) == 1


def test_context_window_controls_effective_evidence_budget(tmp_path: Path) -> None:
    scan = _make_scan(tmp_path)
    bucket = make_bucket("Feature", "feature", ["src/routes.py"])
    plan = make_plan([bucket])
    small_cfg = deepcopy(DEFAULT_CONFIG)
    small_cfg["llm"]["context_window_tokens"] = 16000
    small_cfg["llm"]["output_reserve_tokens"] = 4000
    large_cfg = deepcopy(DEFAULT_CONFIG)
    large_cfg["llm"]["context_window_tokens"] = 128000
    large_cfg["llm"]["output_reserve_tokens"] = 16000

    small = EvidenceAssembler(tmp_path, scan, plan, small_cfg)
    large = EvidenceAssembler(tmp_path, scan, plan, large_cfg)

    assert small.evidence_budget_chars < large.evidence_budget_chars
    assert small.source_budget <= small.evidence_budget_chars * 0.60
    assert small.source_budget < int(small_cfg["source_context_budget"])


def test_all_evidence_categories_share_one_budget(tmp_path: Path) -> None:
    scan = _make_scan(tmp_path)
    bucket = make_bucket("Feature", "feature", ["src/routes.py"])
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg["llm"]["context_window_tokens"] = 16000
    cfg["llm"]["output_reserve_tokens"] = 4000
    assembler = EvidenceAssembler(tmp_path, scan, make_plan([bucket]), cfg)
    contexts = {
        "source_context": "source\n" * 10000,
        "endpoints_detail": "endpoint\n" * 10000,
        "artifact_context": "artifact\n" * 10000,
    }

    fitted, trimmed = assembler._fit_evidence_contexts(contexts)

    assert (
        sum(len(value) for value in fitted.values()) <= assembler.evidence_budget_chars
    )
    assert trimmed
    assert fitted["source_context"].endswith("[trimmed to model context budget]")


def test_page_evidence_fits_a_small_model_without_explicit_limits(
    tmp_path: Path,
) -> None:
    source = "".join(
        f"def handler_{index}(request):\n    return request.value + {index}\n\n"
        for index in range(4000)
    )
    (tmp_path / "app.py").write_text(source, encoding="utf-8")
    bucket = make_bucket("Feature", "feature", ["app.py"])
    scan = _make_scan(tmp_path)
    scan.file_contents = {"app.py": source}
    scan.file_line_counts = {"app.py": source.count("\n")}
    scan.parsed_files = {
        "app.py": ParsedFile(path=Path("app.py"), language="python", symbols=[])
    }
    llm = MagicMock()
    llm.capabilities = ModelCapabilities("small", "small", 32768, 8192, "litellm")
    llm.output_reserve_tokens = 8192
    llm.prompt_budget = build_prompt_budget(llm.capabilities)
    llm.complete.return_value = "# Feature\n"
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg["giant_file_lines"] = cfg["large_file_lines"] = 100000

    worker = PageWorker(tmp_path, cfg, llm, scan, make_plan([bucket]), tmp_path)
    evidence = worker.assembler.assemble(bucket)

    assert worker.generator.generate(evidence, "", "") == "# Feature\n"
    assert evidence.prompt_input_tokens <= llm.prompt_budget.maximum_input_tokens


def test_page_generator_rejects_oversized_final_prompt_before_llm(
    tmp_path: Path,
) -> None:
    bucket = make_bucket("Feature", "feature", ["src/routes.py"])
    evidence = AssembledEvidence(
        bucket=bucket,
        source_context="x" * 30000,
        endpoints_detail="",
        integration_context="",
        cluster_context="",
        artifact_context="",
        graph_context="",
        cross_ref_context="",
    )
    llm = MagicMock()
    llm.capabilities = ModelCapabilities(
        model="test",
        capability_model="test",
        context_window_tokens=4096,
        max_output_tokens=1024,
        source="test",
    )
    llm.output_reserve_tokens = 1024
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg["llm"]["context_window_tokens"] = 4096
    cfg["llm"]["output_reserve_tokens"] = 1024
    generator = PageGenerator(llm, cfg, tmp_path)

    with pytest.raises(ValueError, match="required inventory exceeds"):
        generator.generate(evidence, "", "")

    llm.complete.assert_not_called()


def test_page_generator_omits_optional_context_before_required_evidence(
    tmp_path: Path,
) -> None:
    bucket = make_bucket("Feature", "feature", ["src/routes.py"])
    evidence = AssembledEvidence(
        bucket=bucket,
        source_context="def checkout():\n    return True\n",
        endpoints_detail="GET /checkout",
        integration_context="integration " * 20000,
        cluster_context="",
        artifact_context="",
        graph_context="",
        cross_ref_context="",
    )
    llm = MagicMock()
    llm.capabilities = ModelCapabilities(
        model="test",
        capability_model="test",
        context_window_tokens=4096,
        max_output_tokens=1024,
        source="test",
    )
    llm.output_reserve_tokens = 1024
    llm.complete.return_value = "# Feature\n"
    generator = PageGenerator(llm, deepcopy(DEFAULT_CONFIG), tmp_path)

    result = generator.generate(evidence, "## Sitemap\n", "")

    assert result == "# Feature\n"
    assert "integration" in evidence.prompt_omitted_contexts
    prompt = llm.complete.call_args.args[1]
    assert "def checkout" in prompt
    assert "## Database Schema" not in prompt


def test_evidence_assembler_compresses_overflow_files_instead_of_omitting(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "src" / "services").mkdir(parents=True)

    files = {
        "src/app.py": "def create_app():\n    return 'ok'\n",
        "src/routes.py": "def login(req, res):\n    return {'ok': True}\n",
        "src/services/auth_service.py": (
            "def authenticate(user):\n    return {'user': user}\n"
        ),
        "settings.py": "API_PREFIX = '/api/v1'\n",
    }
    for rel, content in files.items():
        path = repo_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    bucket = make_bucket(
        "System Architecture & Overview",
        "system-overview",
        ["src/app.py", "src/routes.py", "src/services/auth_service.py"],
        artifact_refs=["settings.py"],
    )
    plan = make_plan([bucket])
    cfg = dict(DEFAULT_CONFIG)
    cfg["source_context_budget"] = 260

    evidence = EvidenceAssembler(repo_root, _make_scan(repo_root), plan, cfg).assemble(
        bucket
    )

    assert evidence.coverage_files_total == 4
    assert evidence.files_compressed >= 1
    assert "Source omitted" not in evidence.source_context
    assert (
        "Card: `settings.py`" in evidence.compressed_cards_context
        or "`settings.py`" in evidence.compressed_cards_context
    )
    assert "Compressed File Coverage" not in evidence.source_context


def test_evidence_cards_preserve_all_tracked_files_when_bucket_is_large(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    bucket_files: list[str] = []
    parsed_files: dict[str, ParsedFile] = {}
    file_contents: dict[str, str] = {}

    for idx in range(8):
        rel = f"src/module_{idx}.py"
        content = f"def handler_{idx}():\n    return {idx}\n"
        path = repo_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        bucket_files.append(rel)
        file_contents[rel] = content
        parsed_files[rel] = ParsedFile(
            path=Path(rel),
            language="python",
            symbols=[
                Symbol(
                    name=f"handler_{idx}",
                    kind="function",
                    signature=f"def handler_{idx}():",
                    start_line=1,
                    end_line=2,
                )
            ],
            imports=[],
        )

    scan = RepoScan(
        file_tree={"src": [Path(f).name for f in bucket_files]},
        file_summaries={path: "summary" for path in bucket_files},
        api_endpoints=[],
        languages={"python": len(bucket_files)},
        has_openapi=False,
        openapi_paths=[],
        total_files=len(bucket_files),
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={path: 2 for path in bucket_files},
        parsed_files=parsed_files,
        file_contents=file_contents,
    )
    bucket = make_bucket("Core", "core", bucket_files)
    plan = make_plan([bucket])
    cfg = dict(DEFAULT_CONFIG)
    cfg["source_context_budget"] = 180

    evidence = EvidenceAssembler(repo_root, scan, plan, cfg).assemble(bucket)

    represented = evidence.files_included_raw + evidence.files_compressed
    assert represented == evidence.coverage_files_total == len(bucket_files)
    assert evidence.files_compressed > 0
    for rel in bucket_files:
        if rel not in evidence.source_context:
            assert rel in evidence.compressed_cards_context
