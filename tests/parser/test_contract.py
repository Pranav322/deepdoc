"""Ordered parser and repository resolver outputs captured on dc04824."""

from dataclasses import asdict
import json
from pathlib import Path

import pytest

from deepdoc.parser import js_ts_parser, php_parser
from deepdoc.parser.registry import parse_file
from deepdoc.parser.routes import detect_endpoints, resolve_repo_endpoints

_FIXTURE = Path(__file__).parents[1] / "fixtures" / "parser_contract.json"
_SOURCES = {
    "tasks.js": "import api from './api';\nexport function send() {\n return api();\n}\n",
    "orders.ts": (
        "import { save } from './db';\nimport type { User } from './types';\n"
        "export interface Order { id: number }\nexport class Orders {\n"
        "  create(user: User) { save(user); }\n}\n"
    ),
    "Orders.php": (
        "<?php\nnamespace Shop;\nuse App\\Model;\nuse App\\User;\n"
        "class Orders extends Model {\n public function save(User $user) {}\n}\n"
    ),
    "Panel.vue": (
        "<template>function ignored() {}</template>\n<script setup lang='ts'>\n"
        "import { ref } from 'vue';\nfunction reload() { return ref(0); }\n</script>"
    ),
    "broken.ts": "export function ok() {}\nfunction bad( {",
    "broken.php": "<?php\nfunction ok() {}\nclass Bad {",
}
_ROUTES = {
    "fastapi": {
        "app.py": "from fastapi import FastAPI\nfrom orders import router\napp = FastAPI()\napp.include_router(router, prefix='/v1')",
        "orders.py": "from fastapi import APIRouter\nrouter = APIRouter(prefix='/orders')\n@router.get('/open')\ndef active(): pass",
    },
    "ambiguous": {
        "app.py": "from fastapi import FastAPI, APIRouter\napp = FastAPI()\nif flag:\n router = APIRouter(prefix='/one')\nelse:\n router = APIRouter(prefix='/two')\n@router.get('/items')\ndef items(): pass\napp.include_router(router)",
    },
    "django": {
        "urls.py": "from django.urls import path, include\nurlpatterns = [path('shop/', include('shop.urls'))]",
        "shop/urls.py": "from django.urls import path\nfrom . import views\nurlpatterns = [path('orders/', views.orders)]",
        "shop/views.py": "def orders(request): pass",
    },
}


def _parse(name):
    parsed = parse_file(Path(name), _SOURCES[name])
    assert parsed is not None
    return [
        parsed.parse_status.value,
        parsed.imports,
        [[s.name, s.kind, s.start_line, s.end_line] for s in parsed.symbols],
    ]


def _resolve(name):
    files = _ROUTES[name]
    endpoints = [
        ep
        for path, content in files.items()
        for ep in detect_endpoints(Path(path), content, "python")
    ]
    return [asdict(ep) for ep in resolve_repo_endpoints(Path("."), endpoints, files)]


@pytest.mark.parametrize("name", _SOURCES)
@pytest.mark.parametrize("fallback", [False, True])
def test_ordered_parser_output(name, fallback, monkeypatch):
    if fallback:
        for module in (js_ts_parser, php_parser):
            monkeypatch.setattr(module, "_TS_AVAILABLE", False)
    expected = json.loads(_FIXTURE.read_text())["fallback" if fallback else "syntax"]
    assert _parse(name) == expected[name]


@pytest.mark.parametrize("name", _ROUTES)
def test_repository_route_output(name):
    assert _resolve(name) == json.loads(_FIXTURE.read_text())["routes"][name]
