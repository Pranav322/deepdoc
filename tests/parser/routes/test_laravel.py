from __future__ import annotations


from .context import _ctx, _routes
from deepdoc.parser.routes.laravel import detect_laravel


def _laravel(content: str):
    return detect_laravel(_ctx("routes/web.php", content, "php"))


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
