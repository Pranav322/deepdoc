from __future__ import annotations


from .detection import _routes


def test_fastapi_ignores_http_client_decorator():
    src = (
        "from fastapi import FastAPI\nimport httpx\napp = FastAPI()\nclient = httpx.Client()\n"
        "@app.get('/ok')\ndef ok(): ...\n@client.get('/users')\ndef bad(): ...\n"
    )
    routes = _routes("main.py", src, "python")
    assert ("GET", "/ok") in routes and ("GET", "/users") not in routes


def test_fastapi_imported_router_alias_and_annotated_param():
    src = (
        "from fastapi import APIRouter as R\nfrom .shared import api_router\n"
        "local = R()\n"
        "@local.post('/a')\ndef a(): ...\n"
        "@api_router.get('/b')\ndef b(): ...\n"
        "def register(r: R):\n    @r.delete('/c')\n    def c(): ...\n"
    )
    assert {("POST", "/a"), ("GET", "/b"), ("DELETE", "/c")} <= _routes(
        "r.py", src, "python"
    )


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
    assert _routes("main.py", src, "python") == {
        ("GET", "/a"),
        ("GET", "/b"),
        ("GET", "/c"),
    }
