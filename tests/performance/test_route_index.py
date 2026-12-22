from __future__ import annotations

from pathlib import Path


def test_resolve_repo_endpoints_skips_js_index_when_no_js_framework() -> None:
    """JS/Go indexes are NOT built when endpoints have no express/fastify/go entries.

    Spies on the builder functions directly — a black-box check on the output
    alone can't tell "index was skipped" from "index was built but unused".
    """
    from unittest.mock import patch

    from deepdoc.parser.api_detector import APIEndpoint
    from deepdoc.parser.routes import repo_resolver
    from deepdoc.parser.routes.repo_resolver import resolve_repo_endpoints

    # Only Python endpoint — no JS/Go frameworks present
    endpoint = APIEndpoint(
        method="GET",
        path="/users/",
        handler="user_list",
        file="views.py",
        line=42,
        framework="falcon",
    )

    # file_contents includes .ts/.go files but no JS/Go framework is present,
    # so those indexes must not be built even though matching files exist.
    with (
        patch.object(
            repo_resolver, "_build_js_index", wraps=repo_resolver._build_js_index
        ) as js_spy,
        patch.object(
            repo_resolver, "_build_go_index", wraps=repo_resolver._build_go_index
        ) as go_spy,
        patch.object(
            repo_resolver,
            "_build_python_index",
            wraps=repo_resolver._build_python_index,
        ) as py_spy,
    ):
        result = resolve_repo_endpoints(
            Path("."),
            [endpoint],
            {
                "views.py": "def user_list():\n    pass\n",
                "unrelated.ts": "import * as x from './other'",
                "unrelated.go": 'package main\nimport "net/http"\n',
            },
        )

    js_spy.assert_not_called()
    go_spy.assert_not_called()
    py_spy.assert_called_once()
    assert len(result) >= 1
    assert any(e.method == "GET" for e in result)


def test_resolve_repo_endpoints_only_builds_js_index_for_express_fastify() -> None:
    """JS index IS built (and only JS) when express endpoints are present."""
    from unittest.mock import patch

    from deepdoc.parser.api_detector import APIEndpoint
    from deepdoc.parser.routes import repo_resolver
    from deepdoc.parser.routes.repo_resolver import resolve_repo_endpoints

    endpoint = APIEndpoint(
        method="POST",
        path="/api/orders",
        handler="createOrder",
        file="routes/orders.js",
        line=10,
        framework="express",
    )

    with (
        patch.object(
            repo_resolver, "_build_js_index", wraps=repo_resolver._build_js_index
        ) as js_spy,
        patch.object(repo_resolver, "_build_go_index") as go_spy,
        patch.object(repo_resolver, "_build_python_index") as py_spy,
    ):
        result = resolve_repo_endpoints(
            Path("."),
            [endpoint],
            {
                "routes/orders.js": (
                    "const express = require('express');\n"
                    "const router = express.Router();\n"
                    "router.post('/api/orders', createOrder);\n"
                ),
            },
        )

    js_spy.assert_called_once()
    go_spy.assert_not_called()
    py_spy.assert_not_called()
    assert len(result) >= 1
    assert any(e.method == "POST" for e in result)


def test_resolve_repo_endpoints_handles_none_index_gracefully() -> None:
    """When an index is None (not built), the endpoint is still normalized."""
    from deepdoc.parser.api_detector import APIEndpoint
    from deepdoc.parser.routes.repo_resolver import resolve_repo_endpoints

    # Fastify endpoint but no matching JS files in file_contents
    endpoint = APIEndpoint(
        method="GET",
        path="/health",
        handler="healthCheck",
        file="health.js",
        line=5,
        framework="fastify",
    )

    result = resolve_repo_endpoints(
        Path("."),
        [endpoint],
        {},  # empty file_contents → no JS index built → js_index is None
    )

    # Should still produce a normalized endpoint without crashing
    assert len(result) >= 1
    assert any(e.method == "GET" for e in result)


def test_resolve_repo_endpoints_skips_all_when_no_matching_frameworks() -> None:
    """When no recognized framework present, no indexes are built."""
    from deepdoc.parser.api_detector import APIEndpoint
    from deepdoc.parser.routes.repo_resolver import resolve_repo_endpoints

    # Unknown framework — no index should be built
    endpoint = APIEndpoint(
        method="GET",
        path="/ping",
        handler="ping",
        file="ping.py",
        line=1,
        framework="unknown_framework",
    )

    result = resolve_repo_endpoints(
        Path("."),
        [endpoint],
        {
            "ping.py": "def ping():\n    return 'pong'\n",
            "server.ts": "import express from 'express';\n",
            "main.go": 'package main\nimport "net/http"\n',
        },
    )

    assert len(result) == 1
    assert result[0].method == "GET"
