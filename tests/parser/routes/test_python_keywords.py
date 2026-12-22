"""Route arguments may be supplied by keyword in any order."""

from pathlib import Path

from deepdoc.config import DEFAULT_CONFIG
from deepdoc.planner import scan_repo


def test_fastapi_keyword_routes_reach_the_published_inventory(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text(
        "from fastapi import Depends, FastAPI\n"
        "app = FastAPI()\n"
        "def auth(): pass\n"
        '@app.get(path="/items", dependencies = [Depends(auth)])\n'
        "async def items(): pass\n"
        'app.add_api_route(methods = ["PUT", "POST"], endpoint=items, path="/write")\n'
        '@app.api_route(path="/default")\n'
        "def default(): pass\n"
        '"""Example: app.add_api_route("/unused", items)"""\n',
        encoding="utf-8",
    )

    scan = scan_repo(tmp_path, DEFAULT_CONFIG)
    routes = {
        (ep["method"], ep["path"], ep["handler"]) for ep in scan.published_api_endpoints
    }
    assert routes == {
        ("GET", "/items", "items"),
        ("PUT", "/write", "items"),
        ("POST", "/write", "items"),
        ("GET", "/default", "default"),
    }
    assert next(ep for ep in scan.api_endpoints if ep["path"] == "/items")[
        "middleware"
    ] == ["auth"]


def test_django_keyword_paths_compose_through_includes(tmp_path: Path) -> None:
    (tmp_path / "urls.py").write_text(
        "from django.urls import include, path\n"
        'urlpatterns = [path(view=include(module="catalog"), route="api/")]\n',
        encoding="utf-8",
    )
    (tmp_path / "catalog.py").write_text(
        "from django.urls import re_path\n"
        "from views import details\n"
        'urlpatterns = [re_path(r"^items/(?P<item_id>[0-9]+)/$", view=details)]\n',
        encoding="utf-8",
    )
    (tmp_path / "views.py").write_text(
        'def details(request, item_id):\n    return request.GET.get("format")\n',
        encoding="utf-8",
    )

    scan = scan_repo(tmp_path, DEFAULT_CONFIG)
    assert [
        (ep["method"], ep["path"], ep["handler_file"], ep["route_file"])
        for ep in scan.published_api_endpoints
    ] == [("GET", "/api/items/{item_id}", "views.py", "catalog.py")]
