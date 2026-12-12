"""Regression tests for Go, Laravel and NestJS route detection (handoff 7-17)."""

from __future__ import annotations

from pathlib import Path

from deepdoc.parser.routes.base import RouteResolverContext
from deepdoc.parser.routes.comment_mask import mask_comments
from deepdoc.parser.routes.go import detect_go_routes
from deepdoc.parser.routes.laravel import detect_laravel
from deepdoc.parser.routes.nestjs import detect_nestjs
from deepdoc.parser.routes.repo_resolver import resolve_repo_endpoints


def _ctx(path: str, content: str, language: str) -> RouteResolverContext:
    return RouteResolverContext(path=Path(path), content=content, language=language)


def _go(content: str):
    return detect_go_routes(_ctx("main.go", content, "go"))


def _laravel(content: str):
    return detect_laravel(_ctx("routes/web.php", content, "php"))


def _nest(content: str):
    return detect_nestjs(_ctx("src/a.controller.ts", content, "typescript"))


def _routes(endpoints):
    return sorted((e.method, e.path) for e in endpoints)


# --- comment masking -------------------------------------------------------


def test_mask_comments_preserves_offsets_and_strings() -> None:
    src = 'a := "http://x/y" // trailing\n/* block\nspan */ b := `//raw`\n'
    masked = mask_comments(src)
    assert len(masked) == len(src)
    assert masked.count("\n") == src.count("\n")
    assert '"http://x/y"' in masked
    assert "`//raw`" in masked
    assert "trailing" not in masked and "block" not in masked


def test_mask_comments_php_hash_but_not_attribute() -> None:
    src = "# note\n#[Attr]\n$a = '#not a comment';\n"
    masked = mask_comments(src, hash_comments=True)
    assert "note" not in masked
    assert "#[Attr]" in masked
    assert "'#not a comment'" in masked


# --- 7: Go commented routes -------------------------------------------------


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


# --- 8: ServeMux renamed receiver + Go 1.22 patterns ------------------------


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


# --- 9: chi callback groups scope their prefix ------------------------------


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


# --- 10: gorilla .Methods must not leak -------------------------------------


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


# --- 11-14: Laravel ---------------------------------------------------------


def test_laravel_commented_routes_ignored() -> None:
    content = (
        "// Route::get('/old', 'A@b');\n"
        "# Route::get('/older', 'A@b');\n"
        "/* Route::post('/oldest', 'A@b'); */\n"
        "Route::get('/live', 'LiveController@index');\n"
    )
    eps = _laravel(content)
    assert _routes(eps) == [("GET", "/live")]
    assert eps[0].line == 4


def test_laravel_route_match_registers_each_method_with_real_path() -> None:
    content = "Route::match(['GET', 'post'], '/users', 'UserController@handle');\n"
    eps = _laravel(content)
    assert _routes(eps) == [("GET", "/users"), ("POST", "/users")]
    assert eps[0].handler == "UserController@handle"


def test_laravel_resource_keeps_group_prefix_and_only() -> None:
    content = (
        "Route::prefix('api')->group(function () {\n"
        "    Route::resource('photos', PhotoController::class)->only(['index', 'show']);\n"
        "    Route::apiResource('posts', PostController::class)->except('destroy');\n"
        "});\n"
        "Route::resource('tags', TagController::class);\n"
    )
    eps = _laravel(content)
    routes = _routes(eps)
    assert ("GET", "/api/photos") in routes and ("GET", "/api/photos/{id}") in routes
    assert not [r for r in routes if r[0] == "POST" and r[1] == "/api/photos"]
    assert ("POST", "/api/posts") in routes
    assert not [r for r in routes if r[0] == "DELETE" and r[1].startswith("/api/posts")]
    assert not [r for r in routes if r[1].startswith("/api/posts") and "create" in r[1]]
    # Plain resource: full action set incl. create/edit and PATCH, no prefix.
    assert ("GET", "/tags/create") in routes
    assert ("GET", "/tags/{id}/edit") in routes
    assert ("PATCH", "/tags/{id}") in routes
    assert any(e.handler == "TagController@index" for e in eps)


def test_laravel_middleware_does_not_leak_from_later_route() -> None:
    content = (
        "Route::get('/a', 'AController@index');\n"
        "Route::get('/b', 'BController@index')->middleware('auth');\n"
        "Route::get('/c', ['middleware' => 'throttle', 'uses' => 'CController@index']);\n"
    )
    by_path = {e.path: e for e in _laravel(content)}
    assert by_path["/a"].middleware == []
    assert by_path["/a"].handler == "AController@index"
    assert by_path["/b"].middleware == ["auth"]
    assert by_path["/c"].middleware == ["throttle"]


def test_laravel_class_handler_and_chain_middleware_array() -> None:
    content = (
        "Route::post('/orders/sync', [SyncController::class, 'run'])\n"
        "    ->middleware(['auth', 'verified'])\n"
        "    ->name('orders.sync');\n"
        "Route::get('/next', fn () => 1);\n"
    )
    by_path = {e.path: e for e in _laravel(content)}
    assert by_path["/orders/sync"].handler == "SyncController@run"
    assert by_path["/orders/sync"].middleware == ["auth", "verified"]
    assert by_path["/next"].middleware == []


# --- 15-17: NestJS ----------------------------------------------------------


def test_nest_controller_prefix_is_scoped_to_its_class() -> None:
    content = (
        "@Controller('users')\n"
        "export class UsersController {\n"
        "  @Get()\n"
        "  list() {}\n"
        "}\n"
        "@Controller()\n"
        "export class RootController {\n"
        "  @Get('health')\n"
        "  health() {}\n"
        "}\n"
    )
    assert _routes(_nest(content)) == [("GET", "/health"), ("GET", "/users")]


def test_nest_object_style_controller_path() -> None:
    content = (
        "@Controller({ path: 'users', version: '1' })\n"
        "export class UsersController {\n"
        "  @Post(':id')\n"
        "  update() {}\n"
        "}\n"
        "@Controller({ path: ['a', 'b'] })\n"
        "export class MultiController {\n"
        "  @Get()\n"
        "  all() {}\n"
        "}\n"
    )
    assert _routes(_nest(content)) == [
        ("GET", "/a"),
        ("GET", "/b"),
        ("POST", "/users/:id"),
    ]


def test_nest_commented_decorators_ignored_and_lines_preserved() -> None:
    content = (
        "@Controller('users')\n"
        "export class UsersController {\n"
        "  // @Get('old')\n"
        "  /* @Post('older') */\n"
        "  @Get('live')\n"
        "  live() {}\n"
        "}\n"
    )
    eps = _nest(content)
    assert _routes(eps) == [("GET", "/users/live")]
    assert eps[0].line == 5
    assert eps[0].handler == "live"


def test_nest_commented_controller_is_not_a_controller() -> None:
    content = (
        "// @Controller('ghost')\n"
        "export class NotAController {\n"
        "  @Get('x')\n"
        "  x() {}\n"
        "}\n"
    )
    assert _nest(content) == []


def test_nest_commented_global_prefix_does_not_count_or_conflict() -> None:
    controller = "@Controller('users')\nexport class C {\n  @Get()\n  f() {}\n}\n"
    main = "// app.setGlobalPrefix('old');\napp.setGlobalPrefix('api');\n"
    ctx = _ctx("src/c.controller.ts", controller, "typescript")
    eps = detect_nestjs(ctx)
    for ep in eps:
        ep.route_file = str(ctx.path)
        ep.framework = "nestjs"
    resolved = resolve_repo_endpoints(
        Path("."), eps, {"src/c.controller.ts": controller, "src/main.ts": main}
    )
    assert resolved[0].path == "/api/users"

    only_commented = "// app.setGlobalPrefix('api');\n"
    resolved = resolve_repo_endpoints(
        Path("."),
        eps,
        {"src/c.controller.ts": controller, "src/main.ts": only_commented},
    )
    assert resolved[0].path == "/users"
