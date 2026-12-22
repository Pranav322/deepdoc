from __future__ import annotations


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
