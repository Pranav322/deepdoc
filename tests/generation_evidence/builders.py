from __future__ import annotations

from pathlib import Path

from deepdoc.parser.base import ParsedFile, Symbol
from deepdoc.planner import RepoScan
from deepdoc.scanner import RuntimeScan, RuntimeScheduler, RuntimeTask


def _make_scan(repo_root: Path) -> RepoScan:
    parsed_files = {
        "src/app.py": ParsedFile(
            path=Path("src/app.py"),
            language="python",
            symbols=[
                Symbol(
                    name="create_app",
                    kind="function",
                    signature="def create_app():",
                    start_line=1,
                    end_line=5,
                )
            ],
            imports=["services.auth_service"],
        ),
        "src/routes.py": ParsedFile(
            path=Path("src/routes.py"),
            language="python",
            symbols=[
                Symbol(
                    name="login",
                    kind="function",
                    signature="def login(req, res):",
                    start_line=1,
                    end_line=4,
                )
            ],
            imports=["services.auth_service"],
        ),
        "src/services/auth_service.py": ParsedFile(
            path=Path("src/services/auth_service.py"),
            language="python",
            symbols=[
                Symbol(
                    name="authenticate",
                    kind="function",
                    signature="def authenticate(user):",
                    start_line=1,
                    end_line=4,
                )
            ],
            imports=["settings"],
        ),
        "settings.py": ParsedFile(
            path=Path("settings.py"),
            language="python",
            symbols=[
                Symbol(
                    name="API_PREFIX",
                    kind="constant",
                    signature="API_PREFIX = '/api/v1'",
                    start_line=1,
                    end_line=1,
                )
            ],
            imports=[],
        ),
    }

    file_contents = {
        "src/app.py": "def create_app():\n    return 'ok'\n",
        "src/routes.py": "def login(req, res):\n    return {'ok': True}\n",
        "src/services/auth_service.py": (
            "def authenticate(user):\n    return {'user': user}\n"
        ),
        "settings.py": "API_PREFIX = '/api/v1'\n",
    }

    return RepoScan(
        file_tree={"src": ["app.py", "routes.py"], ".": ["settings.py"]},
        file_summaries={path: "summary" for path in file_contents},
        api_endpoints=[
            {
                "method": "POST",
                "path": "/api/v1/login",
                "handler": "login",
                "file": "src/routes.py",
                "route_file": "src/routes.py",
                "handler_file": "src/routes.py",
                "line": 1,
            }
        ],
        languages={"python": 4},
        has_openapi=False,
        openapi_paths=[],
        total_files=4,
        frameworks_detected=[],
        entry_points=["src/app.py"],
        config_files=["settings.py"],
        file_line_counts={
            path: len(content.splitlines()) for path, content in file_contents.items()
        },
        parsed_files=parsed_files,
        file_contents=file_contents,
        config_impacts=[
            {
                "key": "API_PREFIX",
                "kind": "setting",
                "file_path": "settings.py",
                "default_value": "'/api/v1'",
                "related_files": ["src/routes.py"],
                "related_endpoints": ["POST /api/v1/login"],
            }
        ],
        runtime_scan=RuntimeScan(
            tasks=[
                RuntimeTask(
                    name="send_login_audit",
                    file_path="src/services/auth_service.py",
                    runtime_kind="celery",
                    producer_files=["src/routes.py"],
                    linked_endpoints=["POST /api/v1/login"],
                )
            ],
            schedulers=[
                RuntimeScheduler(
                    name="nightly-auth-sync",
                    file_path="settings.py",
                    scheduler_type="beat",
                    cron="0 2 * * *",
                    invoked_targets=["send_login_audit"],
                )
            ],
        ),
        flow_candidates=[],
    )
