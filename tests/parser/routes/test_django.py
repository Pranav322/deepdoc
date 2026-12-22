from __future__ import annotations

from pathlib import Path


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
