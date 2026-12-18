"""Exercise JS/TS HTTP evidence through the scanner, including false positives."""

from pathlib import Path

import pytest

from deepdoc.parser import parse_file
from deepdoc.scanner.integrations import _collect_integration_candidates


def _http_targets(source: str, path: str = "src/service.ts") -> list[str]:
    parsed = parse_file(Path(path), source)
    assert parsed is not None
    candidates = _collect_integration_candidates(
        {path: parsed}, {path: source}, [], Path(".")
    )
    return [c.name_hint for c in candidates if c.signal_type == "http_client"]


@pytest.mark.parametrize(
    ("source", "path", "expected"),
    [
        (
            "import client from 'axios';\nexport async function send() {\n"
            "  return client.post(\n    'https://shipping.example.com/orders', {}\n  );\n}",
            "src/service.ts",
            ["shipping"],
        ),
        (
            "import { get as load } from 'axios';\nload('https://catalog.example.com');",
            "src/service.mjs",
            ["catalog"],
        ),
        (
            "const { get: load } = require('axios');\nload('https://billing.example.com');",
            "src/service.cjs",
            ["billing"],
        ),
        (
            "import http from 'axios';\nconst api = http.create();\n"
            "export const view = () => <button onClick={() => api.get(\n"
            "  `https://inventory.example.com/items/${id}`\n)}>Load</button>;",
            "src/view.tsx",
            ["inventory"],
        ),
        (
            "import { fetch as send } from 'undici';\nsend('https://warehouse.example.com');",
            "src/service.js",
            ["warehouse"],
        ),
        (
            "import axios from 'axios';\n"
            "axios.request({ method: 'post', url: 'https://payments.example.com' });\n"
            "axios({ url: 'https://orders.example.com' });",
            "src/service.ts",
            ["payments", "orders"],
        ),
        (
            "import axios from 'axios';\naxios.get(url);\n"
            "fetch('https://second.example.com');\nfetch(url);",
            "src/service.ts",
            ["unknown_http", "second", "unknown_http"],
        ),
        (
            "import axios from 'axios';\n// axios.get('https://comment.example.com');\n"
            "const example = `fetch('https://example.example.com');`;\n"
            "other.fetch('https://object.example.com');",
            "src/service.ts",
            [],
        ),
        (
            "import axios from 'axios';\nfunction load(axios, fetch) {\n"
            "  axios.get('https://shadow.example.com');\n"
            "  fetch('https://shadow.example.com');\n"
            "}\nfetch('https://global.example.com');",
            "src/service.js",
            ["global"],
        ),
        (
            "let client = require('axios');\nclient.get('https://first.example.com');\n"
            "client = custom;\nclient.get('https://wrong.example.com');\n"
            "fetch = custom;\nfetch('https://wrong.example.com');",
            "src/service.js",
            ["first"],
        ),
        (
            "globalThis.fetch('https://global.example.com');\n"
            "globalThis.fetch = custom;\nfetch('https://wrong.example.com');",
            "src/service.js",
            ["global"],
        ),
        (
            "import type { Axios as axios } from 'axios';\naxios.get('https://wrong.example.com');",
            "src/service.ts",
            [],
        ),
        (
            "const axios = require('./axios');\naxios.get('https://wrong.example.com');",
            "src/service.js",
            [],
        ),
        ("fetch('https://wrong.example.com');\nlet = ;", "src/broken.js", []),
    ],
)
def test_js_http_requires_proven_callee_and_own_url(source, path, expected):
    assert _http_targets(source, path) == expected


def test_js_deferred_calls_reject_later_global_and_lexical_rebindings():
    source = (
        "let http = require('axios');\n"
        "function run() {\n"
        "  http.get('https://wrong.example.com/');\n"
        "  fetch('https://wrong.example.com/');\n"
        "}\n"
        "http = other;\n"
        "fetch = other;\n"
        "globalThis.fetch('https://wrong.example.com/');\n"
    )
    assert _http_targets(source) == []


def test_js_axios_config_respects_property_order_and_shorthand():
    source = (
        "import axios from 'axios';\n"
        "const api = axios.create();\n"
        "api({ url: 'https://shipping.example.com', headers } as const);\n"
        "api({ url: 'https://ignored.example.com', ...options });\n"
        "api({ ...options, url: 'https://billing.example.com' });\n"
    )
    assert _http_targets(source) == ["shipping", "unknown_http", "billing"]


def test_js_integration_evidence_reaches_generated_page(tmp_path):
    from types import SimpleNamespace

    from deepdoc.config import DEFAULT_CONFIG
    from deepdoc.generator.generation import BucketGenerationEngine
    from deepdoc.llm.token_budget import ModelCapabilities
    from deepdoc.plan_contract import bucket_output_path
    from deepdoc.planner import DocBucket, DocPlan, run_phase2_scans, scan_repo

    (tmp_path / "client.ts").write_text(
        "import http from 'axios';\n"
        "export function getOrders() { return http.get('https://shipping.example.com/orders'); }\n"
        "// fetch('https://phantom.example.com');\n",
        encoding="utf-8",
    )
    scan = scan_repo(tmp_path, {"scan": {"persistent_index": False}})
    run_phase2_scans(scan, {}, None, tmp_path)
    assert [
        (identity.name, identity.files) for identity in scan.integration_identities
    ] == [("shipping", ["client.ts"])]

    overview = DocBucket(
        bucket_type="overview",
        title="Overview",
        slug="overview",
        section="Start Here",
        description="Intro",
        owned_files=["client.ts"],
        generation_hints={"is_introduction_page": True},
    )
    integration = DocBucket(
        bucket_type="integration",
        title="Shipping",
        slug="shipping",
        section="Integrations",
        description="Outbound order integration",
        owned_files=["client.ts"],
        generation_hints={"include_integration_detail": True},
    )
    plan = DocPlan(
        buckets=[overview, integration],
        nav_structure={"Start Here": ["overview"], "Integrations": ["shipping"]},
        skipped_files=[],
    )

    def complete(_system, prompt):
        if "**Integration: Shipping**" not in prompt:
            return (
                "# Overview\n\n"
                "This repository contains a client for loading orders from the Shipping service. "
                "The implementation lives in `client.ts`, which exposes the `getOrders` function. "
                "The function imports Axios and issues an outbound GET request. "
                "Its return value is the result of that HTTP call. The file is the source of "
                "the integration details on the Shipping page. Refer to that page for the URL "
                "and to the source file for how the client constructs the request."
            )
        assert "**Integration: Phantom**" not in prompt
        return (
            "# Shipping integration\n\n"
            "## Overview\n\nThe service retrieves orders from the Shipping integration. "
            "The outbound HTTP call lives in `client.ts`.\n\n"
            "## Request\n\n`getOrders` uses the imported Axios client to send "
            "a GET request to the shipping service. The request reads the order "
            "collection at `https://shipping.example.com/orders`. The function returns "
            "the result of the Axios request to the caller.\n\n"
            "## Source\n\nThe import and call are both defined in `client.ts`. "
            "To trace the integration, start with the exported function and follow its "
            "return expression to the HTTP client. The URL passed to that call identifies "
            "the remote service used for this operation.\n"
        )

    llm = SimpleNamespace(
        complete=complete,
        capabilities=ModelCapabilities("test", "test", 32000, 2048, "test"),
        output_reserve_tokens=1024,
    )
    output = tmp_path / "generated"
    cfg = dict(DEFAULT_CONFIG, rate_limit_pause=0)
    results = BucketGenerationEngine(
        tmp_path, cfg, llm, scan, plan, output
    ).generate_all()
    result = next(item for item in results if item.bucket.slug == integration.slug)
    assert result.error is None
    assert result.validation is not None and result.validation.is_valid
    page = (output / bucket_output_path(integration)).read_text(encoding="utf-8")
    assert "https://shipping.example.com/orders" in page
    assert "phantom.example.com" not in page


def test_js_fetch_alias_can_only_capture_the_original_host_function():
    source = (
        "const original = globalThis.fetch;\n"
        "globalThis.fetch = replacement;\n"
        "const overridden = globalThis.fetch;\n"
        "original('https://original.example.com/');\n"
        "overridden('https://wrong.example.com/');\n"
    )
    assert _http_targets(source) == ["original"]


def test_js_recovers_clean_external_fetch_after_unrelated_jsx_error():
    source = (
        "const view = <div>&nbsp</div>;\n"
        "// fetch('https://phantom.example.com');\n"
        "fetch('https://external.example.com/v1');\n"
        "fetch('/api/data');\n"
    )
    path = "src/Example.tsx"
    parsed = parse_file(Path(path), source)
    assert parsed is not None and parsed.parse_status.value == "partial"
    candidates = _collect_integration_candidates(
        {path: parsed}, {path: source}, [], Path(".")
    )
    assert [
        (c.name_hint, c.confidence)
        for c in candidates
        if c.signal_type == "http_client"
    ] == [("external", 0.4)]


def test_js_skips_static_relative_urls_but_keeps_dynamic_and_external_targets():
    source = (
        "import axios from 'axios';\n"
        "fetch('/api/data');\nfetch('./local');\n"
        "fetch(`/api/orders/${id}`);\nfetch(`orders/${id}`);\n"
        "axios({url: '../local'});\n"
        "fetch(url);\n"
        "fetch('https://external.example.com');"
    )
    assert _http_targets(source) == ["unknown_http", "external"]


@pytest.mark.parametrize(
    "mutation",
    [
        "Object.assign(client, {get: replacement})",
        "Reflect.set(client, 'get', replacement)",
        "delete client.get",
    ],
)
def test_js_deferred_mutation_invalidates_replaced_axios_method(mutation):
    source = (
        "import client from 'axios';\n"
        "export function run(replacement) {\n"
        "  client.get('https://real.example.com/');\n"
        f"  {mutation};\n"
        "  client.get('https://phantom.example.com/');\n"
        "}\n"
        "client.get('https://module.example.com/');\n"
    )
    assert _http_targets(source) == ["real", "module"]


@pytest.mark.parametrize(
    ("source", "path"),
    [
        ("// requests.get('https://phantom.example.com');", "app.ts"),
        ('"""fetch(\'https://phantom.example.com\')"""', "app.py"),
    ],
)
def test_http_does_not_run_other_languages_legacy_patterns(source, path):
    assert _http_targets(source, path) == []
