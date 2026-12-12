"""Regression tests for Codex review defects on PR #30 (route detectors)."""

from __future__ import annotations

from pathlib import Path

from deepdoc.parser.routes import detect_endpoints


def _routes(path: str, content: str, language: str) -> set[tuple[str, str]]:
    return {(e.method, e.path) for e in detect_endpoints(Path(path), content, language)}


# 1. Next.js: only function-like exports are handlers --------------------------
def test_nextjs_literal_export_is_not_an_endpoint():
    src = (
        "export const GET = 1\n"
        "export const POST = 'x'\n"
        "export const PUT = null\n"
        "export const PATCH = { a: 1 }\n"
        "export const DELETE = [1]\n"
    )
    assert _routes("app/api/x/route.ts", src, "typescript") == set()


def test_nextjs_function_valued_exports_still_detected():
    src = (
        "export const GET = async () => Response.json({})\n"
        "export const POST = async (req: Request) => { return new Response() }\n"
        "export const PUT = withAuth(async () => {})\n"
        "export const PATCH = handler\n"
        "export const DELETE = function () {}\n"
        "export const HEAD: Handler = async () => new Response()\n"
        "export const OPTIONS = async\n"
    )
    assert _routes("app/api/x/route.ts", src, "typescript") == {
        ("GET", "/api/x"),
        ("POST", "/api/x"),
        ("PUT", "/api/x"),
        ("PATCH", "/api/x"),
        ("DELETE", "/api/x"),
        ("HEAD", "/api/x"),
        ("OPTIONS", "/api/x"),
    }


# 2. FastAPI: imported receiver must come from a plausible routing module ------
def test_fastapi_router_imported_from_unrelated_module_is_not_a_route():
    src = (
        "import fastapi\nfrom http_client import api\n"
        "@api.get('/fake')\ndef fake(): ...\n"
    )
    assert _routes("main.py", src, "python") == set()


def test_fastapi_router_like_name_from_client_module_is_rejected():
    src = (
        "import fastapi\nfrom .http_client import api_router\n"
        "@api_router.get('/fake')\ndef fake(): ...\n"
    )
    assert _routes("main.py", src, "python") == set()


def test_fastapi_imported_routers_from_routing_modules_still_work():
    src = (
        "import fastapi\n"
        "from .routers import api\n"
        "from .shared import api_router\n"
        "from app.api.users import router as users_router\n"
        "@api.get('/a')\ndef a(): ...\n"
        "@api_router.get('/b')\ndef b(): ...\n"
        "@users_router.get('/c')\ndef c(): ...\n"
    )
    assert _routes("main.py", src, "python") == {("GET", "/a"), ("GET", "/b"), ("GET", "/c")}


# 3. Spring --------------------------------------------------------------------
_SPRING_HEAD = (
    "import org.springframework.web.bind.annotation.*;\n"
)


def test_spring_escaped_apostrophe_in_path_literal():
    src = _SPRING_HEAD + (
        "@RestController\nclass Api {\n"
        "    @GetMapping(\"/it\\'s\") void one() {}\n"
        "}\n"
    )
    assert _routes("Api.java", src, "java") == {("GET", "/it's")}


def test_spring_request_method_with_spaces_around_dot():
    src = _SPRING_HEAD + (
        "@RestController\nclass Api {\n"
        "    @RequestMapping(value = \"/x\", method = RequestMethod . POST) void x() {}\n"
        "}\n"
    )
    assert _routes("Api.java", src, "java") == {("POST", "/x")}


def test_spring_trailing_wildcard_prefix_combines_like_antpathmatcher():
    src = _SPRING_HEAD + (
        "@RestController\n@RequestMapping(\"/api/*\")\nclass Api {\n"
        "    @GetMapping(\"/items\") void items() {}\n"
        "}\n"
        "@RestController\n@RequestMapping(\"/only/*\")\nclass Bare {\n"
        "    @GetMapping void bare() {}\n"
        "}\n"
        "@RestController\nclass Ok {\n"
        "    @GetMapping(\"/files/**\") void files() {}\n"
        "    @GetMapping(\"/fine\") void fine() {}\n"
        "}\n"
    )
    assert _routes("Api.java", src, "java") == {("GET", "/api/items"), ("GET", "/fine")}


# 4. Django include(arg=...) ---------------------------------------------------
def _django_routes(tmp_path: Path, include_call: str) -> set[tuple[str, str]]:
    from deepdoc.planner import scan_repo

    (tmp_path / "manage.py").write_text("")
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "__init__.py").write_text("")
    (tmp_path / "proj" / "settings.py").write_text("ROOT_URLCONF = 'proj.urls'\n")
    (tmp_path / "proj" / "urls.py").write_text(
        "from django.urls import path, include\n"
        f"urlpatterns = [path('blog/', {include_call})]\n"
    )
    (tmp_path / "blog").mkdir()
    (tmp_path / "blog" / "__init__.py").write_text("")
    (tmp_path / "blog" / "urls.py").write_text(
        "from django.urls import path\nfrom . import views\n"
        "urlpatterns = [path('posts/', views.posts)]\n"
    )
    (tmp_path / "blog" / "views.py").write_text("def posts(request): ...\n")
    scan = scan_repo(tmp_path, {})
    return {(e["method"], e["path"]) for e in scan.api_endpoints}


def test_django_include_keyword_arg_is_resolved(tmp_path: Path):
    paths = {p for _, p in _django_routes(tmp_path, "include(arg='blog.urls')")}
    assert "/blog/posts" in paths


def test_django_include_module_keyword_still_resolved(tmp_path: Path):
    paths = {p for _, p in _django_routes(tmp_path, "include(module='blog.urls')")}
    assert "/blog/posts" in paths
