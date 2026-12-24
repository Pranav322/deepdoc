"""Real routes, how prominent they are, and what happens to invented ones."""

from __future__ import annotations

import pytest

from deepdoc.generator.generation import BucketGenerationEngine
from deepdoc.generator.routes import RouteIndex, remove_routes
from deepdoc.parser import parse_file
from deepdoc.planner import RepoScan
from tests.conftest import make_bucket, make_plan, make_planner_llm

_ORDERS = (
    "class Order:\n    def on_get(self):\n        return 1\n\n"
    "    def on_post(self):\n" + "        step()\n" * 40 + "\n"
    "class Cancel:\n    def on_post(self):\n        return 2\n"
)
_MAIN = (
    "PREFIX = '/api/v2'\n"
    "app.add_route(PREFIX + '/order', Order())\n"
    "app.add_route(PREFIX + '/order/cancel/{id:int}', Cancel())\n"
    "app.add_route(PREFIX + '/sendotp', SendOtp())\n"
    "# app.add_route(PREFIX + '/legacy', Legacy())\n"
)
_CLIENT = (
    "requests.post(f'{HOST}/api/v2/order')\n"
    "requests.post('https://sms.example.com/messages/send')\n"
)


def _endpoint(method: str, path: str, handler: str, file: str = "orders.py") -> dict:
    return {
        "method": method,
        "path": path,
        "handler": handler,
        "file": file,
        "handler_file": file,
        "route_file": "main.py",
    }


def _scan(root, contents=None, endpoints=None) -> RepoScan:
    contents = contents or {
        "orders.py": _ORDERS,
        "main.py": _MAIN,
        "client.py": _CLIENT,
        "docs/old.md": "`POST /api/v2/removed`",
        "pages/api/health.ts": "export default handler",
    }
    parsed = {}
    for name, text in contents.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
        if name.endswith(".py"):
            parsed[name] = parse_file(root / name, content=text)
    if endpoints is None:
        endpoints = [
            _endpoint("GET", "/api/v2/order", "orders.Order.on_get"),
            _endpoint("POST", "/api/v2/order", "orders.Order.on_post"),
            _endpoint("POST", "/api/v2/order/cancel/{id:int}", "orders.Cancel.on_post"),
            _endpoint("POST", "/api/v2/sendotp", "orders.SendOtp.on_post"),
        ]
    return RepoScan(
        file_tree={},
        file_summaries=dict.fromkeys(contents, "s"),
        api_endpoints=endpoints,
        languages={"python": 3},
        has_openapi=False,
        openapi_paths=[],
        total_files=len(contents),
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_contents=contents,
        parsed_files=parsed,
    )


@pytest.mark.parametrize(
    ("path", "real"),
    [
        ("/api/v2/order", True),
        ("/api/v2/order/", True),
        ("/api/v2/order?page=2", True),
        ("/order", True),  # the common prefix may be left out
        ("/api/v2/order/cancel/{order_id}", True),
        ("/api/v2/order/cancel/:id", True),
        ("/api/v2/order/cancel/42", True),
        ("/messages/send", True),  # an external API that the code calls
        ("/api/health", True),  # routed by file name
        ("/api/v2/order/cancel", False),
        ("/cancel/{id}", False),
        ("/anything", False),
        ("/api/v2/send-otp", False),
        ("/api/v2/legacy", False),  # commented out
        ("/api/v2/removed", False),  # only in old prose
    ],
)
def test_which_paths_are_real(tmp_path, path, real) -> None:
    assert RouteIndex(_scan(tmp_path)).is_real(path) is real


def test_unresolved_prefix_is_not_held_against_a_page(tmp_path) -> None:
    index = RouteIndex(_scan(tmp_path, endpoints=[_endpoint("GET", "/items", "x")]))
    assert index.is_real("/api/v1/items")


def test_repository_without_known_routes_is_left_alone(tmp_path) -> None:
    assert RouteIndex(_scan(tmp_path, endpoints=[])).invented("`GET /ghost`") == []


def test_claims_are_found_in_every_notation(tmp_path) -> None:
    index = RouteIndex(_scan(tmp_path))
    page = "**POST `/a-ghost`** and `GET /b-ghost`\n\n| PUT | `/c-ghost` |\n"
    assert index.invented(page) == ["/a-ghost", "/b-ghost", "/c-ghost"]


def test_routes_are_ranked_by_logic_and_use(tmp_path) -> None:
    scan = _scan(tmp_path)
    routes = RouteIndex(scan).for_page(make_bucket("Orders", "orders", ["orders.py"]))
    assert routes[0].label == "POST /api/v2/order"
    assert routes[0].start_line == 5 and routes[0].lines == 41
    assert routes[0].used_in == 1
    assert "path used in 1 other file(s)" in routes[0].describe()


def test_inline_handlers_are_located_by_their_registration(tmp_path) -> None:
    source = (
        "router.get('/items', async (req, res) => {\n  res.json([]);\n});\n"
        "router.post('/items', async (req, res) => {\n  save(req.body);\n"
        "  notify();\n  res.json({});\n});\n"
    )
    endpoints = [
        {**_endpoint(method, "/items", "inline_handler", "items.ts"), "line": line}
        for method, line in (("GET", 1), ("POST", 4))
    ]
    for endpoint in endpoints:
        endpoint["route_file"] = "items.ts"
    routes = RouteIndex(_scan(tmp_path, {"items.ts": source}, endpoints)).routes
    assert [(r.start_line, r.lines) for r in routes] == [(1, 3), (4, 6)]


def test_api_pages_show_the_handlers_first(tmp_path) -> None:
    hints = {"is_endpoint_family": True, "include_endpoint_detail": True}
    page = "# Orders\n\n" + "Orders are priced here. " * 60
    _, prompts = _generate(tmp_path, [page], hints)
    handlers = prompts[0].index("## Handlers of the Most Prominent Endpoints")
    assert handlers < prompts[0].index("### File: `orders.py`")
    assert "### POST /api/v2/order\n`orders.Order.on_post`" in prompts[0]


def test_every_route_has_one_reference_page(tmp_path) -> None:
    hints = {"is_endpoint_family": True, "include_endpoint_detail": True}
    files = ["orders.py"]
    pages = [
        make_bucket("Orders", "orders", files, generation_hints=dict(hints)),
        make_bucket("OTP Login", "otp-login", files, generation_hints=dict(hints)),
    ]
    index = RouteIndex(_scan(tmp_path), make_plan(pages))
    orders, login = (index.for_page(page) for page in pages)
    assert {r.path for r in login} == {"/api/v2/sendotp"} or not (
        set(orders) & set(login)
    )
    assert len(orders) + len(login) == 4


def test_invented_paths_are_corrected_only_when_certain(tmp_path) -> None:
    index = RouteIndex(_scan(tmp_path))
    page = (
        "- `POST /send-otp` sends a code\n"
        "### `POST /orders/create`\n\n**Handler**: `Order.on_post()`\n"
        "- `POST /order-things/order` is unclear\n"
    )
    fixed = index.correct(page, index.invented(page))
    assert "`POST /api/v2/sendotp` sends" in fixed
    assert "### `POST /api/v2/order`" in fixed
    assert "/order-things/order" in fixed


def test_what_cannot_be_matched_is_removed_with_its_text() -> None:
    page = (
        "# Orders\n\n## Endpoints\n\n### `POST /ghost`\n\nInvented text.\n\n"
        "#### Errors\n\nMore.\n\n### `GET /order`\n\nReal text.\n\n"
        "## List\n\n- `POST /ghost` does things\n  and more\n- `GET /order` lists\n\n"
        "| `POST /ghost` | x |\n| `GET /order` | y |\n\n"
        "Call `POST /ghost` first.\n\n## Only ghosts\n\n- `POST /ghost`\n\n## End\n\nBye.\n"
    )
    cleaned = remove_routes(page, ["/ghost"])
    assert "ghost`" not in cleaned and "Invented" not in cleaned
    assert "More." not in cleaned and "and more" not in cleaned
    assert "## Only ghosts" not in cleaned
    assert "Call the endpoint first." in cleaned
    for kept in ("### `GET /order`", "Real text.", "- `GET /order` lists", "Bye."):
        assert kept in cleaned


def _generate(root, replies, hints=None):
    scan = _scan(root)
    bucket = make_bucket(
        "Orders", "orders", ["orders.py"], "feature", generation_hints=hints or {}
    )
    llm = make_planner_llm()
    prompts: list[str] = []

    def complete(system: str, user: str) -> str:
        prompts.append(user)
        return replies.pop(0)

    llm.complete = complete
    engine = BucketGenerationEngine(
        root, {}, llm, scan, make_plan([bucket]), root / "docs"
    )
    return engine._generate_one(bucket, ("", "")).content, prompts


def test_feature_pages_get_the_real_routes(tmp_path) -> None:
    page = "# Orders\n\n" + "Orders are priced here. " * 60
    _, prompts = _generate(tmp_path, [page], {"prompt_style": "feature"})
    assert "## Registered API Routes" in prompts[0]
    assert "POST /api/v2/order/cancel/{id:int} → orders.Cancel.on_post" in prompts[0]


def test_no_published_page_names_an_invented_route(tmp_path) -> None:
    page = (
        "# Orders\n\n"
        + "Orders are priced here. " * 60
        + "\n\n- `POST /order-cancellation` cancels an order\n- `POST /ghost` haunts\n"
    )
    answer = (
        '{"/order-cancellation": "/api/v2/order/cancel/{id:int}", "/ghost": "/nope"}'
    )
    content, prompts = _generate(tmp_path, [page, answer])
    assert len(prompts) == 2
    assert "`POST /api/v2/order/cancel/{id:int}` cancels an order" in content
    assert "ghost" not in content
