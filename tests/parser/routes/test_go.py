from __future__ import annotations


from .context import _ctx, _routes
from deepdoc.parser.routes.go import detect_go_routes


def _go(content: str):
    return detect_go_routes(_ctx("main.go", content, "go"))


def test_go_commented_routes_ignored_but_url_strings_kept() -> None:
    content = (
        "r := chi.NewRouter()\n"
        '// r.Get("/old", h)\n'
        '/* r.Post("/older", h) */\n'
        'r.Get("/live", http.RedirectHandler("http://x/y", 302)) // r.Get("/c", h)\n'
        'r.Get("/after", h)\n'
    )
    eps = _go(content)
    assert _routes(eps) == [("GET", "/after"), ("GET", "/live")]
    assert {e.path: e.line for e in eps} == {"/live": 4, "/after": 5}


def test_go_servemux_renamed_receiver_and_method_patterns() -> None:
    content = (
        "api := http.NewServeMux()\n"
        'api.HandleFunc("GET /users/{id}", getUser)\n'
        'api.HandleFunc("/health", health)\n'
        'api.Handle("POST /users", http.HandlerFunc(createUser))\n'
    )
    eps = _go(content)
    assert ("GET", "/users/{id}") in _routes(eps)
    assert ("ANY", "/health") in _routes(eps)
    assert ("POST", "/users") in _routes(eps)


def test_go_handlefunc_on_unknown_receiver_is_not_a_route() -> None:
    content = 'client.HandleFunc("/users", cb)\n'
    assert _go(content) == []


def test_go_chi_route_callback_prefix_is_scoped() -> None:
    content = (
        "r := chi.NewRouter()\n"
        'r.Route("/api", func(r chi.Router) {\n'
        "    r.Use(auth)\n"
        '    r.Get("/users", list)\n'
        '    r.Route("/v2", func(r chi.Router) {\n'
        '        r.Post("/items", create)\n'
        "    })\n"
        "})\n"
        'r.Get("/health", health)\n'
    )
    eps = {(e.method, e.path): e for e in _go(content)}
    assert ("GET", "/api/users") in eps
    assert ("POST", "/api/v2/items") in eps
    assert ("GET", "/health") in eps  # outside the callback: no prefix
    assert "auth" in eps[("GET", "/api/users")].middleware
    assert "auth" not in eps[("GET", "/health")].middleware


def test_go_chi_group_callback_without_path_keeps_parent_prefix() -> None:
    content = (
        "r := chi.NewRouter()\n"
        'r.Route("/api", func(r chi.Router) {\n'
        "    r.Group(func(r chi.Router) {\n"
        "        r.Use(admin)\n"
        '        r.Delete("/users/{id}", del)\n'
        "    })\n"
        '    r.Get("/users", list)\n'
        "})\n"
    )
    eps = {(e.method, e.path): e for e in _go(content)}
    assert "admin" in eps[("DELETE", "/api/users/{id}")].middleware
    assert "admin" not in eps[("GET", "/api/users")].middleware


def test_go_methods_chain_does_not_leak_to_earlier_route() -> None:
    content = (
        "r := mux.NewRouter()\n"
        'r.HandleFunc("/a", a)\n'
        'r.HandleFunc("/b", b).Methods("POST")\n'
        'r.HandleFunc("/c", c).Name("c").Methods(http.MethodPut, "PATCH")\n'
    )
    eps = _go(content)
    by_path = {}
    for e in eps:
        by_path.setdefault(e.path, set()).add(e.method)
    assert by_path["/a"] == {"ANY"}
    assert by_path["/b"] == {"POST"}
    assert by_path["/c"] == {"PUT", "PATCH"}
