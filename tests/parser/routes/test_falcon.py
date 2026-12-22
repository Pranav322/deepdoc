from __future__ import annotations


from .detection import _routes


_FALCON_RES = (
    "class UserResource:\n    def on_get(self, req, resp): ...\n"
    "class ItemResource:\n    def on_post(self, req, resp): ...\n"
)


def test_falcon_renamed_receiver():
    src = (
        "import falcon\n"
        + _FALCON_RES
        + "server = falcon.App()\nserver.add_route('/users', UserResource())\n"
    )
    assert ("GET", "/users") in _routes("a.py", src, "python")


def test_falcon_dict_loop_registration():
    src = (
        "import falcon\n"
        + _FALCON_RES
        + "ROUTES = {'/users': UserResource(), '/items': ItemResource()}\n"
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
    src = (
        "import falcon\n"
        + _FALCON_RES
        + "registry = Registry()\nregistry.add_route('/x', UserResource())\n"
    )
    assert ("GET", "/x") not in _routes("a.py", src, "python")
