from __future__ import annotations


import copy
from pathlib import Path

from deepdoc.config import DEFAULT_CONFIG
from deepdoc.scanner.repository import scan_repo

from .detection import _routes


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


def test_express_scan_repo_preserves_literal_camelcase_paths_and_ignores_map_get(
    tmp_path: Path,
):
    (tmp_path / "app.js").write_text(
        "const express = require('express');\n"
        "const app = express();\n"
        "const cache = new Map();\n"
        "cache.get('/cachedUser');\n"
        "const routes = new Map();\n"
        "routes.get('/mapLookup');\n"
        "app.get('/getUserProfile', (req, res) => {});\n"
        "app.get('/profile', (req, res) => {});\n",
        encoding="utf-8",
    )

    scan = scan_repo(tmp_path, copy.deepcopy(DEFAULT_CONFIG))

    published = [(ep["method"], ep["path"]) for ep in scan.published_api_endpoints]
    assert published == [("GET", "/getUserProfile"), ("GET", "/profile")]
