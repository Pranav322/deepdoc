"""Regression coverage for route findings 1-6 (Fastify, Express, FastAPI,
publication, Falcon, Next.js App Router). Positive and negative cases."""

from __future__ import annotations

from pathlib import Path

from deepdoc.parser.routes import detect_endpoints
from deepdoc.source_metadata import endpoint_publication_decision


def _routes(path: str, content: str, language: str) -> set[tuple[str, str]]:
    return {(e.method, e.path) for e in detect_endpoints(Path(path), content, language)}


# 1. Fastify -----------------------------------------------------------------
def test_fastify_renamed_instance_receiver():
    src = "const Fastify = require('fastify')\nconst api = Fastify()\napi.get('/users', handler)\n"
    assert ("GET", "/users") in _routes("server.js", src, "javascript")


def test_fastify_route_method_array_emits_every_method():
    src = (
        "import Fastify from 'fastify'\nconst app = Fastify()\n"
        "app.route({ method: ['GET', 'POST'], url: '/users', handler: list })\n"
    )
    routes = _routes("server.ts", src, "typescript")
    assert {("GET", "/users"), ("POST", "/users")} <= routes


def test_fastify_plugin_prefix_and_hooks_preserved():
    src = (
        "const fastify = require('fastify')()\n"
        "async function routes(instance) {\n"
        "  instance.route({ method: ['GET', 'PUT'], url: '/x', preHandler: auth, handler: h })\n"
        "}\n"
        "fastify.register(routes, { prefix: '/v1' })\n"
    )
    eps = [e for e in detect_endpoints(Path("s.js"), src, "javascript") if e.framework == "fastify"]
    assert {(e.method, e.path) for e in eps} == {("GET", "/v1/x"), ("PUT", "/v1/x")}
    assert all("auth" in e.middleware for e in eps)


def test_fastify_http_client_is_not_a_route():
    src = "import Fastify from 'fastify'\nconst app = Fastify()\naxios.get('/users')\n"
    assert ("GET", "/users") not in _routes("s.js", src, "javascript")


# 2. Express -----------------------------------------------------------------
def test_express_ignores_axios_in_express_file():
    src = (
        "const express = require('express')\nconst axios = require('axios')\n"
        "const app = express()\napp.get('/health', h)\naxios.get('/users')\n"
    )
    routes = _routes("app.js", src, "javascript")
    assert ("GET", "/health") in routes and ("GET", "/users") not in routes


def test_express_api_client_instance_is_not_a_route():
    src = "import express from 'express'\nconst api = axios.create({})\napi.get('/users')\n"
    assert _routes("c.js", src, "javascript") == set()


def test_express_mounts_chains_and_aliases_still_work():
    src = (
        "import e, { Router as R } from 'express'\n"
        "const app = e()\nconst users = R()\n"
        "users.route('/:id').get(a).post(b)\n"
        "app.use('/users', users)\n"
    )
    routes = _routes("app.js", src, "javascript")
    assert {("GET", "/users/:id"), ("POST", "/users/:id")} <= routes


# 3. FastAPI -----------------------------------------------------------------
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
    assert {("POST", "/a"), ("GET", "/b"), ("DELETE", "/c")} <= _routes("r.py", src, "python")


# 4. Publication -------------------------------------------------------------
def test_camel_case_path_parameters_publishable():
    for path in ("/users/:userId", "/users/{userId}", "/users/<int:userId>"):
        assert endpoint_publication_decision(path, framework="express")[0], path


def test_uppercase_literal_segment_still_rejected():
    assert not endpoint_publication_decision("/Users/list")[0]


# 5. Falcon ------------------------------------------------------------------
_FALCON_RES = (
    "class UserResource:\n    def on_get(self, req, resp): ...\n"
    "class ItemResource:\n    def on_post(self, req, resp): ...\n"
)


def test_falcon_renamed_receiver():
    src = "import falcon\n" + _FALCON_RES + "server = falcon.App()\nserver.add_route('/users', UserResource())\n"
    assert ("GET", "/users") in _routes("a.py", src, "python")


def test_falcon_dict_loop_registration():
    src = (
        "import falcon\n" + _FALCON_RES + "ROUTES = {'/users': UserResource(), '/items': ItemResource()}\n"
        "application = falcon.App()\nfor path, res in ROUTES.items():\n    application.add_route(path, res)\n"
    )
    assert {("GET", "/users"), ("POST", "/items")} <= _routes("a.py", src, "python")


def test_falcon_unresolved_dynamic_path_not_guessed():
    src = (
        "import falcon\n" + _FALCON_RES + "app = falcon.App()\n"
        "app.add_route(compute_path(), UserResource())\n"
        "for p, r in load_routes():\n    app.add_route(p, r)\n"
    )
    paths = {path for _, path in _routes("a.py", src, "python")}
    assert "p" not in paths and "compute_path()" not in paths
    assert not any(path.startswith("/") for path in paths)


def test_falcon_non_falcon_receiver_ignored():
    src = "import falcon\n" + _FALCON_RES + "registry = Registry()\nregistry.add_route('/x', UserResource())\n"
    assert ("GET", "/x") not in _routes("a.py", src, "python")


# 6. Next.js -----------------------------------------------------------------
def test_nextjs_app_router_methods_dynamic_and_groups():
    src = "export async function GET(req) {}\nexport const POST = async () => {}\n"
    routes = _routes("src/app/(shop)/api/users/[id]/route.ts", src, "typescript")
    assert routes == {("GET", "/api/users/{id}"), ("POST", "/api/users/{id}")}


def test_nextjs_catch_all_and_reexport_list():
    src = "async function handler() {}\nexport { handler as GET, handler as DELETE }\n"
    assert _routes("app/api/files/[...path]/route.js", src, "javascript") == {
        ("GET", "/api/files/{path}"),
        ("DELETE", "/api/files/{path}"),
    }


def test_nextjs_ignores_unrelated_files_and_comments():
    src = "export function GET() {}\n"
    assert _routes("app/api/users/page.ts", src, "typescript") == set()
    assert _routes("lib/route.ts", src, "typescript") == set()
    assert _routes("app/_private/route.ts", src, "typescript") == set()
    commented = "/*\nexport function GET() {}\n*/\n// export function POST() {}\n"
    assert _routes("app/api/x/route.ts", commented, "typescript") == set()
    assert _routes("app/api/x/route.ts", "export function helper() {}\n", "typescript") == set()
