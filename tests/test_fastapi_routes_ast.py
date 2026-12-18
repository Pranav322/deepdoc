"""Regression tests for AST-backed FastAPI route detection and repo mount resolution."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import re
from types import SimpleNamespace

from deepdoc.config import DEFAULT_CONFIG
from deepdoc.generator.evidence import EvidenceAssembler
from deepdoc.generator.generation import BucketGenerationEngine
from deepdoc.llm.token_budget import ModelCapabilities
from deepdoc.plan_contract import bucket_output_path
from deepdoc.parser.routes.base import RouteResolverContext
from deepdoc.parser.routes.fastapi import detect_fastapi
from deepdoc.planner import scan_repo
from deepdoc.planner.endpoint_refs import _auto_generate_endpoint_refs
from deepdoc.scanner.endpoints import build_endpoint_bundles
from deepdoc.v2_models import DocBucket, DocPlan


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_fastapi_include_router_with_dependencies_before_prefix(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "main.py",
        (
            "from fastapi import Depends, FastAPI\n"
            "import notes\n"
            "def require_auth(): pass\n"
            "app = FastAPI()\n"
            "app.include_router(\n"
            "    notes.router,\n"
            "    dependencies=[Depends(require_auth)],\n"
            "    prefix='/notes',\n"
            ")\n"
        ),
    )
    _write(
        tmp_path,
        "notes.py",
        (
            "from fastapi import APIRouter\n"
            "router = APIRouter()\n"
            "@router.get('/list')\n"
            "def list_notes(): return []\n"
        ),
    )

    scan = scan_repo(tmp_path, deepcopy(DEFAULT_CONFIG))
    routes = {(ep["method"], ep["path"]) for ep in scan.published_api_endpoints}
    assert routes == {("GET", "/notes/list")}


def test_fastapi_ignores_commented_and_string_include_router(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "main.py",
        (
            "from fastapi import FastAPI\n"
            "import notes\n"
            "app = FastAPI()\n"
            '"""Example: app.include_router(notes.router, prefix="/docstring")"""\n'
            '# app.include_router(notes.router, prefix="/commented")\n'
            "app.include_router(notes.router, prefix='/real')\n"
        ),
    )
    _write(
        tmp_path,
        "notes.py",
        (
            "from fastapi import APIRouter\n"
            "router = APIRouter()\n"
            "@router.get('/ping')\n"
            "def ping(): return {}\n"
        ),
    )

    scan = scan_repo(tmp_path, deepcopy(DEFAULT_CONFIG))
    routes = {(ep["method"], ep["path"]) for ep in scan.published_api_endpoints}
    assert routes == {("GET", "/real/ping")}


def test_fastapi_ignores_unproven_client_include_router(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "main.py",
        (
            "from fastapi import FastAPI\n"
            "import notes\n"
            "class FakeClient:\n"
            "    def include_router(self, *args, **kwargs): pass\n"
            "client = FakeClient()\n"
            "client.include_router(notes.router, prefix='/fake')\n"
            "app = FastAPI()\n"
            "app.include_router(notes.router, prefix='/real')\n"
        ),
    )
    _write(
        tmp_path,
        "notes.py",
        (
            "from fastapi import APIRouter\n"
            "router = APIRouter()\n"
            "@router.get('/items')\n"
            "def items(): return []\n"
        ),
    )

    scan = scan_repo(tmp_path, deepcopy(DEFAULT_CONFIG))
    routes = {(ep["method"], ep["path"]) for ep in scan.published_api_endpoints}
    assert routes == {("GET", "/real/items")}


def test_fastapi_scopes_multiple_routers_and_same_file_mounts(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "main.py",
        (
            "from fastapi import APIRouter, FastAPI\n"
            "import routes\n"
            "app = FastAPI()\n"
            "local_router = APIRouter()\n"
            "@app.get('/health')\n"
            "def health(): return {'ok': True}\n"
            "@local_router.get('/local')\n"
            "def local_ep(): return {}\n"
            "app.include_router(local_router, prefix='/v1')\n"
            "app.include_router(routes.public_router, prefix='/public')\n"
            "app.include_router(routes.admin_router, prefix='/admin')\n"
        ),
    )
    _write(
        tmp_path,
        "routes.py",
        (
            "from fastapi import APIRouter\n"
            "public_router = APIRouter()\n"
            "admin_router = APIRouter()\n"
            "@public_router.get('/status')\n"
            "def status(): return {}\n"
            "@admin_router.post('/reset')\n"
            "def reset(): return {}\n"
        ),
    )

    scan = scan_repo(tmp_path, deepcopy(DEFAULT_CONFIG))
    routes = {(ep["method"], ep["path"]) for ep in scan.published_api_endpoints}
    assert routes == {
        ("GET", "/health"),
        ("GET", "/v1/local"),
        ("GET", "/public/status"),
        ("POST", "/admin/reset"),
    }


def test_fastapi_router_constructor_prefix_and_nested_include_router(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "main.py",
        (
            "from fastapi import FastAPI\n"
            "from api.v1 import api_router\n"
            "app = FastAPI()\n"
            "app.include_router(api_router, prefix='/api')\n"
        ),
    )
    _write(tmp_path, "api/__init__.py", "")
    _write(
        tmp_path,
        "api/v1.py",
        (
            "from fastapi import APIRouter\n"
            "from api.notes import router as notes_router\n"
            "api_router = APIRouter(prefix='/v1')\n"
            "api_router.include_router(notes_router)\n"
        ),
    )
    _write(
        tmp_path,
        "api/notes.py",
        (
            "from fastapi import APIRouter\n"
            "NOTES_PREFIX = '/notes'\n"
            "router = APIRouter(prefix=NOTES_PREFIX)\n"
            "@router.get('/{note_id}')\n"
            "def read_note(note_id: int): return {}\n"
        ),
    )

    scan = scan_repo(tmp_path, deepcopy(DEFAULT_CONFIG))
    routes = {(ep["method"], ep["path"]) for ep in scan.published_api_endpoints}
    assert routes == {("GET", "/api/v1/notes/{note_id}")}
    bundles = {
        b.endpoint_family: b
        for b in build_endpoint_bundles(
            scan.published_api_endpoints,
            scan.parsed_files,
            scan.file_summaries,
            tmp_path,
        )
    }
    assert "notes" in bundles
    assert "GET /api/v1/notes/{note_id}" in bundles["notes"].methods_paths


def test_fastapi_qualified_module_import_and_scope_shadowing() -> None:
    content = (
        "import fastapi as fa\n"
        "import httpx\n\n"
        "def make_other():\n"
        "    leaked = fa.FastAPI()\n"
        "    return leaked\n\n"
        "leaked = httpx.Client()\n"
        "@leaked.get('/phantom-leaked')\n"
        "def bad1(): pass\n\n"
        "app = fa.FastAPI()\n"
        "@app.get('/ok')\n"
        "def ok(): pass\n\n"
        "def helper(app: httpx.Client):\n"
        "    @app.get('/phantom-shadowed')\n"
        "    def bad2(): pass\n\n"
        "app = httpx.Client()\n"
        "@app.get('/phantom-rebound')\n"
        "def bad3(): pass\n"
    )
    ctx = RouteResolverContext(path=Path("app.py"), content=content, language="python")
    routes = {(ep.method, ep.path) for ep in detect_fastapi(ctx)}
    assert routes == {("GET", "/ok")}


def test_fastapi_dynamic_path_and_dynamic_prefix_are_not_guessed(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "main.py",
        (
            "from fastapi import FastAPI\n"
            "import notes\n"
            "def get_prefix(): return '/dyn'\n"
            "app = FastAPI()\n"
            "app.include_router(notes.router, prefix=get_prefix())\n"
            "@app.get(compute_path())\n"
            "def bad(): pass\n"
        ),
    )
    _write(
        tmp_path,
        "notes.py",
        (
            "from fastapi import APIRouter\n"
            "router = APIRouter()\n"
            "@router.get('/ok')\n"
            "def ok(): return {}\n"
        ),
    )

    scan = scan_repo(tmp_path, deepcopy(DEFAULT_CONFIG))
    routes = {(ep["method"], ep["path"]) for ep in scan.published_api_endpoints}
    assert routes == {("GET", "/ok")}


def test_fastapi_cross_file_constant_prefix_reexport_and_dual_mount(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "config.py", "API_PREFIX = '/v1'\n")
    _write(
        tmp_path,
        "pkg/__init__.py",
        "from .notes import router as notes_router\n",
    )
    _write(
        tmp_path,
        "pkg/notes.py",
        (
            "from fastapi import APIRouter\n"
            "router = APIRouter()\n"
            "@router.get('/items')\n"
            "def list_items(): return []\n"
        ),
    )
    _write(
        tmp_path,
        "main.py",
        (
            "from fastapi import FastAPI\n"
            "from config import API_PREFIX\n"
            "from pkg import notes_router\n"
            "app = FastAPI()\n"
            "app.include_router(notes_router)\n"
            "app.include_router(notes_router, prefix=API_PREFIX)\n"
        ),
    )

    scan = scan_repo(tmp_path, deepcopy(DEFAULT_CONFIG))
    routes = {(ep["method"], ep["path"]) for ep in scan.published_api_endpoints}
    assert routes == {("GET", "/items"), ("GET", "/v1/items")}


def test_fastapi_endpoint_page_preserves_composed_routes(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "main.py",
        (
            "from fastapi import FastAPI\n"
            "import orders\n"
            "app = FastAPI()\n"
            "app.include_router(\n"
            "    orders.router,\n"
            "    prefix='/api/v1',\n"
            ")\n"
        ),
    )
    _write(
        tmp_path,
        "orders.py",
        (
            "from fastapi import APIRouter\n"
            "router = APIRouter(prefix='/orders')\n"
            "@router.get('/')\n"
            "def list_orders(): return []\n"
            "@router.post('/')\n"
            "def create_order(): return {}\n"
        ),
    )

    scan = scan_repo(tmp_path, deepcopy(DEFAULT_CONFIG))
    plan = DocPlan(
        buckets=[
            DocBucket(
                bucket_type="overview",
                title="Overview",
                slug="overview",
                section="Start Here",
                description="Intro",
                owned_files=["main.py"],
                generation_hints={"is_introduction_page": True},
            )
        ],
        nav_structure={"Start Here": ["overview"]},
        skipped_files=[],
        classification={"repo_profile": {"primary_type": "backend_service"}},
    )
    updated = _auto_generate_endpoint_refs(
        plan, scan, include_endpoint_pages=True, cfg=deepcopy(DEFAULT_CONFIG)
    )
    ref_buckets = [
        b
        for b in updated.buckets
        if (b.generation_hints or {}).get("is_endpoint_family")
    ]
    assert len(ref_buckets) == 1
    assert ref_buckets[0].owned_files == ["orders.py"]
    evidence = EvidenceAssembler(
        tmp_path, scan, updated, deepcopy(DEFAULT_CONFIG)
    ).assemble(ref_buckets[0])
    assert "GET /api/v1/orders" in evidence.endpoints_detail
    assert "POST /api/v1/orders" in evidence.endpoints_detail

    def complete(_system: str, prompt: str) -> str:
        routes = sorted(set(re.findall(r"\b(?:GET|POST) /api/v1/orders\b", prompt)))
        if not routes:
            return "# Overview\n\nThis service handles orders. See `main.py`."
        headings = ["Overview", "Endpoints", "Authentication", "Request and Response"]
        body = "\n\n".join(
            f"## {heading}\n\nThe order endpoints are implemented in `orders.py`. "
            "Callers can list existing orders or create an order. The FastAPI "
            "application registers the order router under its API prefix."
            for heading in headings
        )
        return (
            "# Orders API\n\n"
            + body
            + "\n\n"
            + "\n".join(f"- `{route}`" for route in routes)
        )

    model = SimpleNamespace(
        complete=complete,
        capabilities=ModelCapabilities("test", "test", 32000, 2048, "test"),
        output_reserve_tokens=1024,
    )
    output = tmp_path / "generated"
    cfg = dict(DEFAULT_CONFIG, rate_limit_pause=0)
    results = BucketGenerationEngine(
        tmp_path, cfg, model, scan, updated, output
    ).generate_all()
    result = next(item for item in results if item.bucket.slug == ref_buckets[0].slug)
    assert result.error is None
    assert result.validation is not None and result.validation.is_valid
    page = (output / bucket_output_path(result.bucket)).read_text(encoding="utf-8")
    assert page == result.content
    assert set(re.findall(r"`((?:GET|POST) /[^`]+)`", page)) == {
        "GET /api/v1/orders",
        "POST /api/v1/orders",
    }


def _published_routes(root: Path) -> set[tuple[str, str, str, str, str]]:
    scan = scan_repo(root, deepcopy(DEFAULT_CONFIG))
    return {
        (
            ep["method"],
            ep["path"],
            ep["handler_file"],
            ep["route_file"],
            ep["publication_reason"],
        )
        for ep in scan.published_api_endpoints
    }


def test_fastapi_mount_and_registration_share_router_alias_identity(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "main.py",
        (
            "from fastapi import FastAPI, APIRouter\n"
            "app = FastAPI()\n"
            "router = APIRouter(prefix='/orders')\n"
            "public = router\n"
            "@router.get('/items')\n"
            "def items(): pass\n"
            "@public.post('/items')\n"
            "def create(): pass\n"
            "app.include_router(public, prefix='/v1')\n"
        ),
    )
    assert _published_routes(tmp_path) == {
        ("GET", "/v1/orders/items", "main.py", "main.py", "runtime_route"),
        ("POST", "/v1/orders/items", "main.py", "main.py", "runtime_route"),
    }


def test_fastapi_mount_resolves_alias_exported_from_another_file(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "main.py",
        (
            "from fastapi import FastAPI\nfrom orders import public_router\n"
            "app = FastAPI()\napp.include_router(public_router, prefix='/v1')\n"
        ),
    )
    _write(
        tmp_path,
        "orders.py",
        (
            "from fastapi import APIRouter\nrouter = APIRouter()\n"
            "public_router = router\n@router.get('/items')\ndef items(): pass\n"
        ),
    )
    assert _published_routes(tmp_path) == {
        ("GET", "/v1/items", "orders.py", "orders.py", "runtime_route"),
    }


def test_fastapi_unreachable_branch_cannot_rebind_receiver_or_publish_route(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "main.py",
        (
            "from fastapi import FastAPI\napp = FastAPI()\n"
            "if False:\n"
            "    @app.get('/dead')\n    def dead(): pass\n"
            "    app = object()\n"
            "@app.get('/real')\ndef endpoint(): pass\n"
        ),
    )
    assert _published_routes(tmp_path) == {
        ("GET", "/real", "main.py", "main.py", "runtime_route"),
    }


def test_fastapi_unknown_branches_do_not_leak_bindings_to_siblings_or_join(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "main.py",
        (
            "from fastapi import FastAPI\napp = FastAPI()\n"
            "if enabled:\n"
            "    app = object()\n"
            "else:\n"
            "    @app.get('/other-branch')\n    def valid(): pass\n"
            "@app.get('/ambiguous')\ndef skipped(): pass\n"
        ),
    )
    assert _published_routes(tmp_path) == {
        ("GET", "/other-branch", "main.py", "main.py", "runtime_route"),
    }


def test_fastapi_assignment_rhs_keeps_add_api_route_side_effect(tmp_path: Path) -> None:
    _write(tmp_path, "handlers.py", "def items(): pass\n")
    _write(
        tmp_path,
        "main.py",
        (
            "from fastapi import FastAPI\nfrom handlers import items\n"
            "app = FastAPI()\n"
            "registered = app.add_api_route('/items', items, methods=['POST'])\n"
            "other: None = app.add_api_route('/other', items)\n"
            "app = app.add_api_route('/before-rebind', items)\n"
            "app.add_api_route('/after-rebind', items)\n"
        ),
    )
    assert _published_routes(tmp_path) == {
        ("POST", "/items", "handlers.py", "main.py", "runtime_route"),
        ("GET", "/other", "handlers.py", "main.py", "runtime_route"),
        ("GET", "/before-rebind", "handlers.py", "main.py", "runtime_route"),
    }


def test_fastapi_mount_alias_keeps_original_router_after_reassignment(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "main.py",
        (
            "from fastapi import FastAPI, APIRouter\n"
            "app = FastAPI()\n"
            "router = APIRouter(prefix='/original')\n"
            "public = router\n"
            "router = APIRouter(prefix='/replacement')\n"
            "@public.get('/items')\n"
            "def original(): pass\n"
            "@router.get('/items')\n"
            "def replacement(): pass\n"
            "app.include_router(public, prefix='/v1')\n"
        ),
    )
    assert _published_routes(tmp_path) == {
        ("GET", "/v1/original/items", "main.py", "main.py", "runtime_route"),
        ("GET", "/replacement/items", "main.py", "main.py", "runtime_route"),
    }


def test_fastapi_agrees_on_receiver_across_debug_and_production_branches(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        "main.py",
        "import os\nfrom fastapi import FastAPI\n"
        "if os.getenv('DEBUG'):\n    app = FastAPI(debug=True)\n"
        "else:\n    app = FastAPI()\n"
        "@app.get('/health')\ndef health(): pass\n",
    )
    assert _published_routes(tmp_path) == {
        ("GET", "/health", "main.py", "main.py", "runtime_route"),
    }


def test_fastapi_preserves_only_agreed_prefix_at_branch_join(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "main.py",
        "from fastapi import APIRouter\n"
        "if enabled:\n    same = APIRouter(prefix='/common')\n"
        "    different = APIRouter(prefix='/left')\n"
        "else:\n    same = APIRouter(prefix='/common')\n"
        "    different = APIRouter(prefix='/right')\n"
        "@same.get('/items')\ndef items(): pass\n"
        "@different.get('/health')\ndef health(): pass\n",
    )
    assert _published_routes(tmp_path) == {
        ("GET", "/common/items", "main.py", "main.py", "runtime_route"),
        ("GET", "/health", "main.py", "main.py", "runtime_route"),
    }
