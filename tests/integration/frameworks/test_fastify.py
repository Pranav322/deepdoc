from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from deepdoc.config import DEFAULT_CONFIG
from deepdoc.parser.api_detector import detect_endpoints
from deepdoc.planner import scan_repo


def test_fastify_detects_registered_plugin_prefixes_and_schema():
    content = """
const fastify = require('fastify')()

async function apiRoutes(instance) {
  instance.get('/users', {
    schema: {
      body: { type: 'object' },
      response: { 200: { type: 'object' } },
    },
  }, listUsers)

  instance.route({
    method: 'POST',
    url: '/users',
    schema: {
      body: { type: 'object' },
      response: { 201: { type: 'object' } },
    },
    handler: createUser,
  })
}

fastify.register(apiRoutes, { prefix: '/api/v1' })
"""

    endpoints = detect_endpoints(Path("server.js"), content, "javascript")
    by_key = {(ep.method, ep.path): ep for ep in endpoints}

    assert ("GET", "/api/v1/users") in by_key
    assert ("POST", "/api/v1/users") in by_key
    assert by_key[("GET", "/api/v1/users")].request_body
    assert by_key[("GET", "/api/v1/users")].response_type
    assert by_key[("POST", "/api/v1/users")].handler == "createUser"


def test_fastify_detects_route_hooks_as_middleware():
    content = """
const fastify = require('fastify')()

async function apiRoutes(instance) {
  instance.get('/users', {
    preHandler: [auth, audit],
    schema: {
      body: { type: 'object' },
      response: { 200: { type: 'object' } },
    },
  }, listUsers)

  instance.route({
    method: 'POST',
    url: '/users',
    onRequest: [auth],
    preValidation: validateUser,
    handler: createUser,
  })
}

fastify.register(apiRoutes, { prefix: '/api/v1' })
"""

    endpoints = detect_endpoints(Path("server.js"), content, "javascript")
    by_key = {(ep.method, ep.path): ep for ep in endpoints}

    assert by_key[("GET", "/api/v1/users")].middleware == ["auth", "audit"]
    assert by_key[("POST", "/api/v1/users")].middleware == ["auth", "validateUser"]


def test_scan_repo_resolves_fastify_imported_plugin_prefixes_hooks_and_handler_files(
    tmp_path,
):
    repo_root = tmp_path / "fastify-app"
    routes_dir = repo_root / "routes"
    controllers_dir = repo_root / "controllers"
    routes_dir.mkdir(parents=True)
    controllers_dir.mkdir(parents=True)

    (repo_root / "server.js").write_text(
        """
const fastify = require('fastify')()
const usersRoutes = require('./routes/users')

fastify.addHook('onRequest', trace)
fastify.register(usersRoutes, { prefix: '/api/v1', preHandler: [auth] })
""",
        encoding="utf-8",
    )
    (routes_dir / "users.js").write_text(
        """
const usersController = require('../controllers/usersController')

async function usersRoutes(instance) {
  instance.addHook('preHandler', audit)
  instance.get('/users', usersController.listUsers)
}

module.exports = usersRoutes
""",
        encoding="utf-8",
    )
    (controllers_dir / "usersController.js").write_text(
        "exports.listUsers = async (req, reply) => reply.send([])\n",
        encoding="utf-8",
    )

    scan = scan_repo(repo_root, deepcopy(DEFAULT_CONFIG))
    endpoint = next(ep for ep in scan.api_endpoints if ep["path"] == "/api/v1/users")

    assert endpoint["handler"] == "usersController.listUsers"
    assert endpoint["handler_file"] == "controllers/usersController.js"
    assert endpoint["middleware"] == ["trace", "auth", "audit"]
