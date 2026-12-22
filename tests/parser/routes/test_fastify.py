from __future__ import annotations

from pathlib import Path

from .detection import _routes
from deepdoc.parser.routes import detect_endpoints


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
    eps = [
        e
        for e in detect_endpoints(Path("s.js"), src, "javascript")
        if e.framework == "fastify"
    ]
    assert {(e.method, e.path) for e in eps} == {("GET", "/v1/x"), ("PUT", "/v1/x")}
    assert all("auth" in e.middleware for e in eps)


def test_fastify_http_client_is_not_a_route():
    src = "import Fastify from 'fastify'\nconst app = Fastify()\naxios.get('/users')\n"
    assert ("GET", "/users") not in _routes("s.js", src, "javascript")
