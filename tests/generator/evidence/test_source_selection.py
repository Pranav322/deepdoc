from __future__ import annotations

from pathlib import Path

import pytest

from deepdoc.call_graph import build_call_graph
from deepdoc.config import DEFAULT_CONFIG
from deepdoc.generator import (
    EvidenceAssembler,
)
from deepdoc.parser.base import ParsedFile, Symbol
from deepdoc.planner import RepoScan
from tests.conftest import make_bucket, make_plan


def test_source_context_thresholds_follow_config_cutoffs(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "src").mkdir(parents=True)

    lines = ["def giant_handler():"]
    lines.extend(f"    step_{idx} = {idx}" for idx in range(1, 550))
    content = "\n".join(lines) + "\n"
    rel_path = "src/giant_handler.py"
    (repo_root / rel_path).write_text(content, encoding="utf-8")

    parsed = ParsedFile(
        path=Path(rel_path),
        language="python",
        symbols=[
            Symbol(
                name="giant_handler",
                kind="function",
                signature="def giant_handler():",
                start_line=1,
                end_line=550,
            )
        ],
        imports=[],
    )
    scan = RepoScan(
        file_tree={"src": ["giant_handler.py"]},
        file_summaries={rel_path: "summary"},
        api_endpoints=[],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=1,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={rel_path: 550},
        parsed_files={rel_path: parsed},
        file_contents={rel_path: content},
    )
    bucket = make_bucket("Core Flow", "core-flow", [rel_path])
    plan = make_plan([bucket])

    excerpt_cfg = dict(DEFAULT_CONFIG)
    excerpt_cfg["large_file_lines"] = 500
    excerpt_cfg["giant_file_lines"] = 2000
    full_cfg = dict(DEFAULT_CONFIG)
    full_cfg["large_file_lines"] = 600
    full_cfg["giant_file_lines"] = 2000

    excerpt_evidence = EvidenceAssembler(repo_root, scan, plan, excerpt_cfg).assemble(
        bucket
    )
    full_evidence = EvidenceAssembler(repo_root, scan, plan, full_cfg).assemble(bucket)

    assert "step_540 = 540" not in excerpt_evidence.source_context
    assert "step_540 = 540" in full_evidence.source_context


def test_tier3_owned_symbol_excerpts_keep_deeper_branch_logic(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "src").mkdir(parents=True)

    lines = ["def login(req):"]
    lines.extend(f"    prelude_{idx} = {idx}" for idx in range(1, 68))
    lines.append("    if is_block:")
    lines.append("        return {'blocked': True}")
    lines.extend(f"    mid_{idx} = {idx}" for idx in range(1, 15))
    lines.extend(f"    tail_{idx} = {idx}" for idx in range(1, 1980))
    content = "\n".join(lines) + "\n"
    rel_path = "src/routes.py"
    (repo_root / rel_path).write_text(content, encoding="utf-8")

    parsed = ParsedFile(
        path=Path(rel_path),
        language="python",
        symbols=[
            Symbol(
                name="login",
                kind="function",
                signature="def login(req):",
                start_line=1,
                end_line=len(lines),
            )
        ],
        imports=[],
    )
    scan = RepoScan(
        file_tree={"src": ["routes.py"]},
        file_summaries={rel_path: "summary"},
        api_endpoints=[],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=1,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={rel_path: len(lines)},
        parsed_files={rel_path: parsed},
        file_contents={rel_path: content},
    )
    bucket = make_bucket(
        "Order Login Flow",
        "order-login-flow",
        [rel_path],
        bucket_type="endpoint",
        section="API Reference",
        generation_hints={"prompt_style": "endpoint", "include_endpoint_detail": True},
    )
    bucket.owned_symbols = ["login"]
    plan = make_plan([bucket])

    evidence = EvidenceAssembler(repo_root, scan, plan, dict(DEFAULT_CONFIG)).assemble(
        bucket
    )

    assert "if is_block:" in evidence.source_context
    assert "return {'blocked': True}" in evidence.source_context


def test_helper_context_only_follows_directly_imported_local_helpers(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "src" / "helpers").mkdir(parents=True)

    controller_path = "src/controller.py"
    helpers_path = "src/helpers/auth.py"
    unrelated_path = "src/other_helpers.py"

    controller_content = (
        "from src.helpers.auth import create_token, sync_cart\n\n"
        "def login(req):\n"
        "    token = create_token(req)\n"
        "    sync_cart(req)\n"
        "    return token\n"
    )
    helpers_content = (
        "def create_token(req):\n"
        "    return {'token': req}\n\n"
        "def sync_cart(req):\n"
        "    return {'cart': req}\n\n"
        "def unused_helper(req):\n"
        "    return {'unused': req}\n"
    )
    unrelated_content = "def create_token(req):\n    return {'wrong': req}\n"

    for rel_path, content in {
        controller_path: controller_content,
        helpers_path: helpers_content,
        unrelated_path: unrelated_content,
    }.items():
        path = repo_root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    parsed_files = {
        controller_path: ParsedFile(
            path=Path(controller_path),
            language="python",
            symbols=[
                Symbol(
                    name="login",
                    kind="function",
                    signature="def login(req):",
                    start_line=3,
                    end_line=6,
                )
            ],
            imports=["src.helpers.auth"],
        ),
        helpers_path: ParsedFile(
            path=Path(helpers_path),
            language="python",
            symbols=[
                Symbol(
                    name="create_token",
                    kind="function",
                    signature="def create_token(req):",
                    start_line=1,
                    end_line=2,
                ),
                Symbol(
                    name="sync_cart",
                    kind="function",
                    signature="def sync_cart(req):",
                    start_line=4,
                    end_line=5,
                ),
                Symbol(
                    name="unused_helper",
                    kind="function",
                    signature="def unused_helper(req):",
                    start_line=7,
                    end_line=8,
                ),
            ],
            imports=[],
        ),
        unrelated_path: ParsedFile(
            path=Path(unrelated_path),
            language="python",
            symbols=[
                Symbol(
                    name="create_token",
                    kind="function",
                    signature="def create_token(req):",
                    start_line=1,
                    end_line=2,
                )
            ],
            imports=[],
        ),
    }
    scan = RepoScan(
        file_tree={
            "src": ["controller.py", "other_helpers.py"],
            "src/helpers": ["auth.py"],
        },
        file_summaries={path: "summary" for path in parsed_files},
        api_endpoints=[],
        languages={"python": len(parsed_files)},
        has_openapi=False,
        openapi_paths=[],
        total_files=len(parsed_files),
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={
            controller_path: len(controller_content.splitlines()),
            helpers_path: len(helpers_content.splitlines()),
            unrelated_path: len(unrelated_content.splitlines()),
        },
        parsed_files=parsed_files,
        file_contents={
            controller_path: controller_content,
            helpers_path: helpers_content,
            unrelated_path: unrelated_content,
        },
    )
    bucket = make_bucket(
        "Login Endpoint",
        "login-endpoint",
        [controller_path],
        bucket_type="endpoint",
        section="API Reference",
        generation_hints={"prompt_style": "endpoint", "include_endpoint_detail": True},
    )
    bucket.owned_symbols = ["login"]
    plan = make_plan([bucket])

    evidence = EvidenceAssembler(repo_root, scan, plan, dict(DEFAULT_CONFIG)).assemble(
        bucket
    )

    assert "Resolved Helper Functions" in evidence.helper_context
    assert "`create_token()` (`src/helpers/auth.py:1`)" in evidence.helper_context
    assert "`sync_cart()` (`src/helpers/auth.py:4`)" in evidence.helper_context
    assert "unused_helper" not in evidence.helper_context
    assert "src/other_helpers.py" not in evidence.helper_context


def test_helper_context_handles_module_imports_without_pulling_unused_symbols(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "src" / "helpers").mkdir(parents=True)

    controller_path = "src/controller.py"
    helpers_path = "src/helpers/auth.py"
    settings_path = "src/settings.py"

    controller_content = (
        "import src.helpers.auth as auth\n"
        "import json\n\n"
        "def login(req):\n"
        "    payload = auth.create_token(req)\n"
        "    return json.dumps(payload)\n"
    )
    helpers_content = (
        "def create_token(req):\n"
        "    return {'token': req}\n\n"
        "def sync_cart(req):\n"
        "    return {'cart': req}\n"
    )
    settings_content = "VALUE = 'x'\n"

    for rel_path, content in {
        controller_path: controller_content,
        helpers_path: helpers_content,
        settings_path: settings_content,
    }.items():
        path = repo_root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    parsed_files = {
        controller_path: ParsedFile(
            path=Path(controller_path),
            language="python",
            symbols=[
                Symbol(
                    name="login",
                    kind="function",
                    signature="def login(req):",
                    start_line=4,
                    end_line=6,
                )
            ],
            imports=["src.helpers.auth", "json"],
        ),
        helpers_path: ParsedFile(
            path=Path(helpers_path),
            language="python",
            symbols=[
                Symbol(
                    name="create_token",
                    kind="function",
                    signature="def create_token(req):",
                    start_line=1,
                    end_line=2,
                ),
                Symbol(
                    name="sync_cart",
                    kind="function",
                    signature="def sync_cart(req):",
                    start_line=4,
                    end_line=5,
                ),
            ],
            imports=[],
        ),
        settings_path: ParsedFile(
            path=Path(settings_path),
            language="python",
            symbols=[],
            imports=[],
        ),
    }
    scan = RepoScan(
        file_tree={"src": ["controller.py", "settings.py"], "src/helpers": ["auth.py"]},
        file_summaries={path: "summary" for path in parsed_files},
        api_endpoints=[],
        languages={"python": len(parsed_files)},
        has_openapi=False,
        openapi_paths=[],
        total_files=len(parsed_files),
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={
            controller_path: len(controller_content.splitlines()),
            helpers_path: len(helpers_content.splitlines()),
            settings_path: len(settings_content.splitlines()),
        },
        parsed_files=parsed_files,
        file_contents={
            controller_path: controller_content,
            helpers_path: helpers_content,
            settings_path: settings_content,
        },
    )
    bucket = make_bucket(
        "Login Endpoint",
        "login-endpoint",
        [controller_path],
        bucket_type="endpoint",
        section="API Reference",
        generation_hints={"prompt_style": "endpoint", "include_endpoint_detail": True},
    )
    bucket.owned_symbols = ["login"]
    plan = make_plan([bucket])

    evidence = EvidenceAssembler(repo_root, scan, plan, dict(DEFAULT_CONFIG)).assemble(
        bucket
    )

    assert "`create_token()` (`src/helpers/auth.py:1`)" in evidence.helper_context
    assert "sync_cart" not in evidence.helper_context
    assert "json" not in evidence.helper_context


@pytest.mark.skip()
def test_call_graph_context_prefers_exact_method_symbol_and_counts_extra_context(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "src").mkdir(parents=True)
    (repo_root / "config").mkdir(parents=True)
    route_content = (
        "class AuthController:\n"
        "    def on_post(self, req, resp):\n"
        "        return authenticate(req)\n"
    )
    service_content = "def authenticate(req):\n    return req\n"
    env_content = "API_KEY = os.environ.get('API_KEY')\n"
    (repo_root / "src" / "routes.py").write_text(route_content, encoding="utf-8")
    (repo_root / "src" / "service.py").write_text(service_content, encoding="utf-8")
    (repo_root / "config" / "settings.py").write_text(env_content, encoding="utf-8")

    parsed_files = {
        "src/routes.py": ParsedFile(
            path=Path("src/routes.py"),
            language="python",
            symbols=[
                Symbol(
                    name="AuthController",
                    kind="class",
                    signature="class AuthController:",
                    start_line=1,
                    end_line=3,
                ),
                Symbol(
                    name="AuthController.on_post",
                    kind="method",
                    signature="def on_post(self, req, resp):",
                    start_line=2,
                    end_line=3,
                ),
            ],
            imports=["src.service"],
        ),
        "src/service.py": ParsedFile(
            path=Path("src/service.py"),
            language="python",
            symbols=[
                Symbol(
                    name="authenticate",
                    kind="function",
                    signature="def authenticate(req):",
                    start_line=1,
                    end_line=2,
                ),
            ],
            imports=[],
        ),
        "config/settings.py": ParsedFile(
            path=Path("config/settings.py"),
            language="python",
            symbols=[],
            imports=[],
        ),
    }
    file_contents = {
        "src/routes.py": route_content,
        "src/service.py": service_content,
        "config/settings.py": env_content,
    }
    scan = RepoScan(
        file_tree={},
        file_summaries={path: "summary" for path in file_contents},
        api_endpoints=[
            {
                "path": "/auth/login",
                "handler": "AuthController.on_post",
                "file": "src/routes.py",
                "route_file": "src/routes.py",
                "handler_file": "src/routes.py",
            }
        ],
        languages={"python": 3},
        has_openapi=False,
        openapi_paths=[],
        total_files=3,
        frameworks_detected=["falcon"],
        entry_points=[],
        config_files=["config/settings.py"],
        file_line_counts={
            path: len(content.splitlines()) for path, content in file_contents.items()
        },
        parsed_files=parsed_files,
        file_contents=file_contents,
    )
    scan.call_graph = build_call_graph(parsed_files, file_contents)

    bucket = make_bucket(
        "Auth API",
        "auth-api",
        ["src/routes.py", "src/service.py", "config/settings.py"],
        bucket_type="endpoint-family",
        generation_hints={"prompt_style": "endpoint"},
    )
    bucket.owned_symbols = ["AuthController.on_post"]
    plan = make_plan([bucket])

    evidence = EvidenceAssembler(repo_root, scan, plan, dict(DEFAULT_CONFIG)).assemble(
        bucket
    )

    assert "Execution chain: `AuthController.on_post`" in evidence.call_graph_context
    assert "`authenticate`" in evidence.call_graph_context
    assert evidence.total_evidence_chars >= (
        len(evidence.call_graph_context) + len(evidence.config_env_context)
    )


def test_tier1_owned_symbol_bodies_extracts_only_owned(tmp_path):
    """Tier 1 file with 5 fns, bucket owns 2 → only owned bodies in source_context."""
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    src = "\n".join(
        [
            "import os",
            "",
            "def alpha():",
            "    return 'alpha'",
            "",
            "def beta():",
            "    return 'beta'",
            "",
            "def gamma():",
            "    return 'gamma'",
            "",
            "def delta():",
            "    return 'delta'",
            "",
            "def epsilon():",
            "    return 'epsilon'",
        ]
    )
    (repo_root / "mod.py").write_text(src)

    symbols = [
        Symbol(
            name="alpha",
            kind="function",
            signature="def alpha():",
            start_line=3,
            end_line=4,
        ),
        Symbol(
            name="beta",
            kind="function",
            signature="def beta():",
            start_line=6,
            end_line=7,
        ),
        Symbol(
            name="gamma",
            kind="function",
            signature="def gamma():",
            start_line=9,
            end_line=10,
        ),
        Symbol(
            name="delta",
            kind="function",
            signature="def delta():",
            start_line=12,
            end_line=13,
        ),
        Symbol(
            name="epsilon",
            kind="function",
            signature="def epsilon():",
            start_line=15,
            end_line=16,
        ),
    ]
    parsed = ParsedFile(
        path=Path("mod.py"), language="python", symbols=symbols, imports=["os"]
    )

    scan = RepoScan(
        file_tree={"": ["mod.py"]},
        file_summaries={"mod.py": "utility module"},
        file_contents={"mod.py": src},
        parsed_files={"mod.py": parsed},
        file_line_counts={"mod.py": len(src.splitlines())},
        api_endpoints=[],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=1,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
    )

    bucket = make_bucket("Mod", "mod", ["mod.py"])
    bucket.owned_symbols = ["beta", "delta"]
    plan = make_plan([bucket])

    evidence = EvidenceAssembler(repo_root, scan, plan, dict(DEFAULT_CONFIG)).assemble(
        bucket
    )

    # Owned function bodies present
    assert "return 'beta'" in evidence.source_context
    assert "return 'delta'" in evidence.source_context
    # Unowned function bodies absent
    assert "return 'alpha'" not in evidence.source_context
    assert "return 'gamma'" not in evidence.source_context
    assert "return 'epsilon'" not in evidence.source_context
    assert "Owned symbols only" in evidence.source_context


def test_tier1_owned_symbol_bodies_falls_through_for_low_unowned_ratio(tmp_path):
    """Tier 1 file with 4 fns, bucket owns 3 (ratio=0.25) → full source included."""
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    src = "\n".join(
        [
            "def alpha():",
            "    return 'alpha'",
            "",
            "def beta():",
            "    return 'beta'",
            "",
            "def gamma():",
            "    return 'gamma'",
            "",
            "def delta():",
            "    return 'delta'",
        ]
    )
    (repo_root / "mod.py").write_text(src)

    symbols = [
        Symbol(
            name="alpha",
            kind="function",
            signature="def alpha():",
            start_line=1,
            end_line=2,
        ),
        Symbol(
            name="beta",
            kind="function",
            signature="def beta():",
            start_line=4,
            end_line=5,
        ),
        Symbol(
            name="gamma",
            kind="function",
            signature="def gamma():",
            start_line=7,
            end_line=8,
        ),
        Symbol(
            name="delta",
            kind="function",
            signature="def delta():",
            start_line=10,
            end_line=11,
        ),
    ]
    parsed = ParsedFile(
        path=Path("mod.py"), language="python", symbols=symbols, imports=[]
    )

    scan = RepoScan(
        file_tree={"": ["mod.py"]},
        file_summaries={"mod.py": ""},
        file_contents={"mod.py": src},
        parsed_files={"mod.py": parsed},
        file_line_counts={"mod.py": len(src.splitlines())},
        api_endpoints=[],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=1,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
    )

    bucket = make_bucket("Mod", "mod", ["mod.py"])
    bucket.owned_symbols = ["alpha", "beta", "gamma"]  # 3 of 4 owned → ratio=0.25
    plan = make_plan([bucket])

    evidence = EvidenceAssembler(repo_root, scan, plan, dict(DEFAULT_CONFIG)).assemble(
        bucket
    )

    # All four function names should appear — full source was included
    for name in ("alpha", "beta", "gamma", "delta"):
        assert name in evidence.source_context
    assert "Owned symbols only" not in evidence.source_context


def test_tier1_owned_symbol_bodies_falls_through_when_owned_symbols_empty(tmp_path):
    """Tier 1 file with owned_symbols=[] → full source included unchanged."""
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    src = "\n".join(
        [
            "def alpha():",
            "    return 1",
            "",
            "def beta():",
            "    return 2",
        ]
    )
    (repo_root / "mod.py").write_text(src)

    symbols = [
        Symbol(
            name="alpha",
            kind="function",
            signature="def alpha():",
            start_line=1,
            end_line=2,
        ),
        Symbol(
            name="beta",
            kind="function",
            signature="def beta():",
            start_line=4,
            end_line=5,
        ),
    ]
    parsed = ParsedFile(
        path=Path("mod.py"), language="python", symbols=symbols, imports=[]
    )

    scan = RepoScan(
        file_tree={"": ["mod.py"]},
        file_summaries={"mod.py": ""},
        file_contents={"mod.py": src},
        parsed_files={"mod.py": parsed},
        file_line_counts={"mod.py": len(src.splitlines())},
        api_endpoints=[],
        languages={"python": 1},
        has_openapi=False,
        openapi_paths=[],
        total_files=1,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
    )

    bucket = make_bucket("Mod", "mod", ["mod.py"])
    # owned_symbols defaults to [] — no narrowing should happen
    plan = make_plan([bucket])

    evidence = EvidenceAssembler(repo_root, scan, plan, dict(DEFAULT_CONFIG)).assemble(
        bucket
    )

    assert "alpha" in evidence.source_context
    assert "beta" in evidence.source_context
    assert "Owned symbols only" not in evidence.source_context
