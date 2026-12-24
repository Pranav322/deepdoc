"""Real routes, how prominent they are, and what happens to invented ones."""

from __future__ import annotations

import pytest

from deepdoc.generator.evidence import EvidenceAssembler
from deepdoc.generator.generation import BucketGenerationEngine
from deepdoc.generator.route_text import remove_routes
from deepdoc.generator.routes import RouteIndex, shared_words
from deepdoc.parser import parse_file
from deepdoc.planner import RepoScan, tracked_bucket_files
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


@pytest.mark.parametrize(
    ("source", "real"),
    [
        ("app.use('/admin', legacy)\n", True),  # mounts something not resolved
        ("Route::prefix('admin')->group(legacy)\n", True),
        ("path('admin/', include(urls))\n", True),
        ('router = r.Group("/admin")\n', True),
        ("link = '/admin'\n", False),
        ("get(age_group, 'admin')\n", False),
        ("x = 1\n", False),
    ],
)
def test_a_prefix_needs_an_unresolved_mount(tmp_path, source, real) -> None:
    endpoints = [_endpoint("GET", "/status", "x")]
    index = RouteIndex(_scan(tmp_path, {"app.js": source}, endpoints))
    assert index.is_real("/admin/status", "GET") is real
    endpoints.append(_endpoint("GET", "/admin/users", "y"))
    index = RouteIndex(_scan(tmp_path, {"app.js": source}, endpoints))
    assert not index.is_real("/admin/status", "GET")


@pytest.mark.parametrize(
    ("method", "path", "real"),
    [
        ("DELETE", "/api/v2/order", False),
        ("DELETE", "/order", False),
        ("GET", "/api/v2/sendotp", False),
        ("PUT", "/api/v2/order/cancel/42", False),
        ("HEAD", "/api/v2/order", True),
        ("OPTIONS", "/api/v2/order", True),
        ("PATCH", "/api/v2/order", True),  # a client in the code sends it
        ("DELETE", "/any", True),  # the scan could not tell the method
    ],
)
def test_the_method_must_exist_too(tmp_path, method, path, real) -> None:
    contents = {"main.py": _MAIN, "c.js": "client.patch(\n  '/api/v2/order', x)\n"}
    endpoints = _scan(tmp_path).api_endpoints + [_endpoint("ANY", "/any", "x")]
    index = RouteIndex(_scan(tmp_path, contents, endpoints))
    assert index.is_real(path, method) is real


def test_a_path_with_capitals_is_real(tmp_path) -> None:
    endpoint = _endpoint("POST", "/callDetails", "x")
    endpoint["publication_ready"] = False
    endpoint["publication_reason"] = "unexpected_uppercase_segment"
    endpoints = [endpoint, _endpoint("GET", "/x", "x")]
    index = RouteIndex(_scan(tmp_path, {"a.py": ""}, endpoints))
    assert index.is_real("/callDetails", "POST")


def test_test_routes_count_only_where_the_page_shows_them(tmp_path) -> None:
    code = "@app.get('/test-fixture/{id}')\ndef fixture(id): ...\n"
    endpoints = [
        _endpoint("GET", "/orders", "x"),
        {
            **_endpoint("GET", "/test-fixture/{id}", "f", "tests/app.py"),
            "publication_ready": False,
        },
    ]
    scan = _scan(tmp_path, {"tests/app.py": code}, endpoints)
    index = RouteIndex(scan)
    assert not index.is_real("/test-fixture/{id}", "GET")
    assert index.is_real("/test-fixture/{id}", "GET", evidence=code)


@pytest.mark.parametrize(
    ("file", "source", "path"),
    [
        ("src/routes/api/users/[id]/+server.ts", "", "/api/users/{id}"),
        ("server/api/users/[id].get.ts", "", "/api/users/42x"),
        ("app/(shop)/cart/route.ts", "", "/cart"),
        ("config/routes.rb", "resources :orders do\n resources :items", "/orders/:id"),
    ],
)
def test_routes_of_undetected_frameworks_stay(tmp_path, file, source, path) -> None:
    path = path.replace("42x", "{id}")
    index = RouteIndex(_scan(tmp_path, {file: source}, [_endpoint("GET", "/x", "x")]))
    assert index.is_real(path, "GET")
    assert not index.is_real("/ghost", "GET")


def test_routes_of_other_products_stay(tmp_path) -> None:
    contents = {"services/stripe.py": "import stripe\n", "requirements.txt": "stripe\n"}
    index = RouteIndex(_scan(tmp_path, contents, [_endpoint("GET", "/x", "x")]))
    assert index.invented("Uses Stripe's `POST /v1/charges` API.") == []
    assert index.invented("## Stripe API\n\n- `POST /v1/charges`") == []
    assert index.invented("Stripe calls `POST /ghost`.") == ["POST /ghost"]
    assert index.invented("## Stripe API\n\n## Ours\n\n`POST /ghost`") == [
        "POST /ghost"
    ]


def test_a_page_gets_only_routes_of_its_own_service(tmp_path) -> None:
    hints = {"is_endpoint_family": True, "include_endpoint_detail": True}
    shop = make_bucket(
        "Orders and Refunds", "shop/orders", ["shop/a.py"], generation_hints=dict(hints)
    )
    billing = make_bucket(
        "Billing", "billing/api", ["billing/a.py"], generation_hints=dict(hints)
    )
    endpoints = [
        _endpoint("GET", "/orders", "list_orders", "shop/a.py"),
        _endpoint("POST", "/orders/{id}/refunds", "refund", "billing/b.py"),
    ]
    scan = _scan(tmp_path, {"shop/a.py": "", "billing/b.py": ""}, endpoints)
    for services in (
        {},
        {"shop/a.py": "shop", "billing/b.py": "b", "billing/a.py": "b"},
    ):
        scan.file_services = services
        index = RouteIndex(scan, make_plan([shop, billing]))
        assert [r.path for r in index.for_page(shop)] == ["/orders"]
        assert not index.near(shop, "billing/b.py")


def test_handler_files_of_other_pages_are_tracked(tmp_path) -> None:
    hints = {"is_endpoint_family": True, "include_endpoint_detail": True}
    bucket = make_bucket("Orders", "orders", ["main.py"], generation_hints=hints)
    scan = _scan(tmp_path)
    plan = make_plan([bucket])
    evidence = EvidenceAssembler(tmp_path, scan, plan, {}).assemble(bucket)
    assert "orders.py" in evidence.evidence_file_paths
    assert "orders.py" in tracked_bucket_files(bucket)
    assert bucket.owned_files == ["main.py"]


def test_repository_without_known_routes_is_left_alone(tmp_path) -> None:
    assert RouteIndex(_scan(tmp_path, endpoints=[])).invented("`GET /ghost`") == []


def test_claims_are_found_in_every_notation(tmp_path) -> None:
    index = RouteIndex(_scan(tmp_path))
    page = "**POST `/a-ghost`** and `GET /b-ghost`\n\n| PUT | `/c-ghost` |\n"
    assert index.invented(page) == ["POST /a-ghost", "GET /b-ghost", "PUT /c-ghost"]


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
    # Another method or another number of parameters is another endpoint.
    page = "`DELETE /v2/order` `GET /order/{id}` `GET /send-otp` `POST /order/cancel`"
    assert index.correct(page, index.invented(page)) == page


def test_bold_and_punctuation_are_not_part_of_a_path(tmp_path) -> None:
    index = RouteIndex(_scan(tmp_path))
    page = (
        "**GET /api/v2/order** and *POST /api/v2/order*, [GET /order](x.md), "
        "<b>GET /order</b><br>GET /order: done. GET /order."
    )
    assert index.invented(page) == []
    page = "**POST /send-otp** sends. See POST /send-otp."
    assert index.correct(page, index.invented(page)) == (
        "**POST /api/v2/sendotp** sends. See POST /api/v2/sendotp."
    )


def test_what_cannot_be_matched_is_removed_with_its_text() -> None:
    page = (
        "# Orders\n\n## Endpoints\n\n### `POST /ghost`\n\nInvented text.\n\n"
        "#### Errors\n\nMore.\n\n### `GET /order`\n\nReal text.\n\n"
        "## List\n\n- `POST /ghost` does things\n  and more\n- `GET /order` lists\n\n"
        "| `POST /ghost` | x |\n| `GET /order` | y |\n\n"
        "Call `POST /ghost` first.\n\n## Only ghosts\n\n- `POST /ghost`\n\n## End\n\nBye.\n"
    )
    cleaned = remove_routes(page, ["POST /ghost"])
    assert "ghost`" not in cleaned and "Invented" not in cleaned
    assert "More." not in cleaned and "and more" not in cleaned
    assert "## Only ghosts" not in cleaned
    assert "Call the endpoint first." in cleaned
    for kept in ("### `GET /order`", "Real text.", "- `GET /order` lists", "Bye."):
        assert kept in cleaned


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("# POST /ghost\n\nReal text.", "# Orders\n\nReal text."),
        ("**POST `/ghost`** runs.", "The endpoint runs."),
        ("**POST** `/ghost` runs.", "The endpoint runs."),
        ("The `POST /ghost` endpoint runs.", "The endpoint runs."),
        ("Call **`POST /ghost`** or `GET /a`.", "Call `GET /a`."),
        ("### `GET /a`, `POST /ghost`\n\nX.", "### `GET /a`\n\nX."),
        ("### `POST /ghost`, `GET /a`\n\nX.", "### `GET /a`\n\nX."),
        ("- Charge, then `POST /ghost` it.", "- Charge, then the endpoint it."),
        ("## Cancel (`POST /ghost`)\n\nHow.", "## Cancel\n\nHow."),
        (
            "## POST /ghost\n\nGone.\n\n### GET /a\n\nStays.",
            "### GET /a\n\nStays.",
        ),
        (
            "T\n\n| Method | Path | Note |\n|---|---|---|\n| POST | /ghost | x |\n\nEnd",
            "T\n\nEnd",
        ),
        (
            "| Path | Note |\n|---|---|\n| `POST /ghost` | uses GET /a |\n| `GET /a` | y |",
            "| Path | Note |\n|---|---|\n| `GET /a` | y |",
        ),
        (
            "| File | Note |\n|---|---|\n| a.py | has `POST /ghost` in it |",
            "| File | Note |\n|---|---|\n| a.py | has the endpoint in it |",
        ),
        ("Example:\n\n```bash\ncurl -X POST /ghost\n```\n\nEnd", "End"),
        (
            "```http\nPOST /ghost HTTP/1.1\n\n{}\n\nGET /a HTTP/1.1\n```",
            "```http\nGET /a HTTP/1.1\n```",
        ),
        ("```python\nx = 'POST /ghost'\n\n\ny = 2\n```",) * 2,
        ("```bash\ncurl -X POST /ghost\ncurl -X GET /a\n```",) * 2,
    ],
)
def test_text_around_a_removed_route_stays_intact(text, expected) -> None:
    assert remove_routes(text, ["POST /ghost"], "Orders").strip() == expected


def test_a_match_needs_every_word_of_the_wrong_path(tmp_path) -> None:
    order, _, cancel, otp = RouteIndex(_scan(tmp_path)).routes
    assert shared_words("/order-cancellation", cancel) == 1
    assert shared_words("/send-otp", otp) == 1
    assert shared_words("/account-delete/send-otp", otp) < 1
    assert shared_words("/cache-reset/order", order) < 1


def test_a_model_cannot_force_a_match(tmp_path) -> None:
    page = "# Orders\n\n" + "Orders are priced here. " * 60
    page += "\n\n- `GET /cache-reset/order` clears the cache\n"
    answer = '{"GET /cache-reset/order": "GET /api/v2/order"}'
    content, _ = _generate(tmp_path, [page, answer])
    assert "clears the cache" not in content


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
        '{"POST /order-cancellation": "POST /api/v2/order/cancel/{id:int}",'
        ' "POST /ghost": "POST /nope"}'
    )
    content, prompts = _generate(tmp_path, [page, answer])
    assert len(prompts) == 2
    assert "`POST /api/v2/order/cancel/{id:int}` cancels an order" in content
    assert "ghost" not in content
