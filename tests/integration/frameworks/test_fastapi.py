from __future__ import annotations

from pathlib import Path

from deepdoc.parser.api_detector import detect_endpoints


def test_fastapi_detects_decorator_routes():
    content = """
from fastapi import FastAPI, Depends

app = FastAPI()

@app.get("/users")
def get_users():
    pass

@app.post("/users", response_model=User)
async def create_user(user: User):
    pass
"""
    endpoints = detect_endpoints(Path("main.py"), content, "python")
    method_paths = {(ep.method, ep.path, ep.handler) for ep in endpoints}

    assert ("GET", "/users", "get_users") in method_paths
    assert ("POST", "/users", "create_user") in method_paths


def test_fastapi_detects_router_routes():
    content = """
from fastapi import APIRouter

router = APIRouter()

@router.delete("/items/{item_id}")
async def delete_item(item_id: int):
    pass
"""
    endpoints = detect_endpoints(Path("items.py"), content, "python")
    method_paths = {(ep.method, ep.path, ep.handler) for ep in endpoints}

    assert ("DELETE", "/items/{item_id}", "delete_item") in method_paths


def test_fastapi_detects_api_route():
    content = """
from fastapi import FastAPI

app = FastAPI()

def common_handler():
    pass

app.add_api_route("/health", common_handler, methods=["GET", "POST"])
"""
    endpoints = detect_endpoints(Path("main.py"), content, "python")
    method_paths = {(ep.method, ep.path, ep.handler) for ep in endpoints}

    assert ("GET", "/health", "common_handler") in method_paths
    assert ("POST", "/health", "common_handler") in method_paths


def test_fastapi_rejects_mock_patch_decorators():
    content = """
from unittest.mock import patch, Mock
import pytest

@patch("services.billing.charge")
def test_billing(mock_charge):
    pass

@pytest.fixture
def mock_client():
    return Mock()
"""
    endpoints = detect_endpoints(Path("test_billing.py"), content, "python")
    assert len(endpoints) == 0, (
        f"Mock/patch decorators should not produce endpoints: {endpoints}"
    )
