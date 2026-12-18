"""Regression tests for AST-backed FastAPI route detection and repo mount resolution."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from deepdoc.config import DEFAULT_CONFIG
from deepdoc.generator.evidence import EvidenceAssembler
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


def test_fastapi_endpoint_refs_receive_composed_routes(tmp_path: Path) -> None:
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
