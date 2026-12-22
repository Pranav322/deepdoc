from __future__ import annotations

from pathlib import Path

from .context import _ctx, _routes
from deepdoc.parser.routes.nestjs import detect_nestjs
from deepdoc.parser.routes.repo_resolver import resolve_repo_endpoints


def _nest(content: str):
    return detect_nestjs(_ctx("src/a.controller.ts", content, "typescript"))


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
