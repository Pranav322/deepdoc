from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from deepdoc.config import DEFAULT_CONFIG
from deepdoc.parser.api_detector import detect_endpoints
from deepdoc.planner import scan_repo


def test_falcon_detects_app_middleware_on_routes():
    content = """
import falcon

app = falcon.App(middleware=[AuthMiddleware(), TraceMiddleware()])

class Login:
    def on_post(self, req, res):
        pass

app.add_route('/login', Login())
"""

    endpoints = detect_endpoints(Path("app.py"), content, "python")
    endpoint = next(
        ep for ep in endpoints if ep.path == "/login" and ep.method == "POST"
    )

    assert endpoint.middleware == ["AuthMiddleware", "TraceMiddleware"]


def test_falcon_inherited_responders_from_base_class():
    content = """
import falcon

class BaseResource:
    def on_get(self, req, res):
        pass
    def on_delete(self, req, res):
        pass

class UserResource(BaseResource):
    def on_post(self, req, res):
        pass

app = falcon.App()
app.add_route('/users', UserResource())
"""
    endpoints = detect_endpoints(Path("app.py"), content, "python")
    user_endpoints = [ep for ep in endpoints if ep.path == "/users"]
    methods = {ep.method for ep in user_endpoints}
    assert "GET" in methods, "inherited on_get not detected"
    assert "POST" in methods, "own on_post not detected"
    assert "DELETE" in methods, "inherited on_delete not detected"


def test_scan_repo_resolves_falcon_prefixes_and_imported_resources(tmp_path):
    repo_root = tmp_path / "falcon-app"
    controllers_dir = repo_root / "controllers"
    controllers_dir.mkdir(parents=True)

    (repo_root / "settings.py").write_text(
        """
API_PREFIX = '/api/v2'
NEW_API_PREFIX = '/api/v3'
""",
        encoding="utf-8",
    )
    (repo_root / "main.py").write_text(
        """
import falcon
import settings
from controllers import AuthController

app = falcon.App()
app.add_route(settings.API_PREFIX + '/login', AuthController.Login())
app.add_route(settings.NEW_API_PREFIX + '/login', AuthController.RecaptchaLogin())
""",
        encoding="utf-8",
    )
    (controllers_dir / "AuthController.py").write_text(
        """
class Login:
    def on_get(self, req, res):
        pass

    def on_post(self, req, res):
        pass


class RecaptchaLogin:
    def on_post(self, req, res):
        pass
""",
        encoding="utf-8",
    )

    scan = scan_repo(repo_root, deepcopy(DEFAULT_CONFIG))
    method_paths = {
        (ep["method"], ep["path"], ep["handler"], ep["handler_file"])
        for ep in scan.api_endpoints
    }

    assert (
        "GET",
        "/api/v2/login",
        "AuthController.Login.on_get",
        "controllers/AuthController.py",
    ) in method_paths
    assert (
        "POST",
        "/api/v2/login",
        "AuthController.Login.on_post",
        "controllers/AuthController.py",
    ) in method_paths
    assert (
        "POST",
        "/api/v3/login",
        "AuthController.RecaptchaLogin.on_post",
        "controllers/AuthController.py",
    ) in method_paths


def test_scan_repo_resolves_falcon_package_exported_resources(tmp_path):
    repo_root = tmp_path / "falcon-export"
    controllers_dir = repo_root / "controllers"
    controllers_dir.mkdir(parents=True)

    (repo_root / "main.py").write_text(
        """
import falcon
from controllers import LoginResource

app = falcon.App()
app.add_route('/login', LoginResource())
""",
        encoding="utf-8",
    )
    (controllers_dir / "__init__.py").write_text(
        "from .auth import LoginResource\n",
        encoding="utf-8",
    )
    (controllers_dir / "auth.py").write_text(
        """
class LoginResource:
    def on_post(self, req, res):
        pass
""",
        encoding="utf-8",
    )

    scan = scan_repo(repo_root, deepcopy(DEFAULT_CONFIG))
    endpoint = next(ep for ep in scan.api_endpoints if ep["path"] == "/login")

    assert endpoint["handler"] == "LoginResource.on_post"
    assert endpoint["handler_file"] == "controllers/auth.py"


def test_scan_repo_ignores_commented_falcon_routes(tmp_path):
    repo_root = tmp_path / "falcon-comments"
    controllers_dir = repo_root / "controllers"
    controllers_dir.mkdir(parents=True)

    (repo_root / "settings.py").write_text(
        """
API_PREFIX = '/api/v2'
""",
        encoding="utf-8",
    )
    (repo_root / "main.py").write_text(
        """
import falcon
import settings
from controllers import AuthController

app = falcon.App()
app.add_route(settings.API_PREFIX + '/login', AuthController.Login())
# app.add_route(settings.API_PREFIX + '/logout', AuthController.Logout())
""",
        encoding="utf-8",
    )
    (controllers_dir / "AuthController.py").write_text(
        """
class Login:
    def on_post(self, req, res):
        pass


class Logout:
    def on_post(self, req, res):
        pass
""",
        encoding="utf-8",
    )

    scan = scan_repo(repo_root, deepcopy(DEFAULT_CONFIG))
    method_paths = {(ep["method"], ep["path"]) for ep in scan.api_endpoints}

    assert ("POST", "/api/v2/login") in method_paths
    assert ("POST", "/api/v2/logout") not in method_paths
