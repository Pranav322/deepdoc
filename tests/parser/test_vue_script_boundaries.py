from pathlib import Path

import pytest

from deepdoc.parser import parse_file
from deepdoc.parser.routes.detector import detect_endpoints
from deepdoc.parser.vue_parser import executable_script_view


def test_vue_quoted_attribute_text_does_not_override_language_or_src():
    content = (
        '<script data-note=" lang=python src=decoy " lang="ts">\n'
        "export function visible(value: string) { return value; }\n"
        "</script>\n"
    )
    parsed = parse_file(Path("View.vue"), content)
    assert parsed is not None
    assert {symbol.name: symbol.start_line for symbol in parsed.symbols}["visible"] == 2


def test_vue_self_closed_script_and_unicode_keep_the_companion_script():
    content = (
        '<!-- İ🚀 and <script>app.get("/fake")</script> -->\n'
        '<script src="./external.ts" />\n'
        '<script setup lang="ts">\n'
        'import express from "express";\n'
        "const app = express();\n"
        'app.get("/visible", (req, res) => res.send("ok"));\n'
        "</script>\n"
    )
    view = executable_script_view(content)
    assert len(view) == len(content)
    assert view.index('app.get("/visible"') == content.index('app.get("/visible"')
    assert "/fake" not in view and "external.ts" not in view
    endpoints = detect_endpoints(Path("View.vue"), content, "vue")
    assert [(ep.method, ep.path, ep.line) for ep in endpoints] == [
        ("GET", "/visible", 6)
    ]


def test_vue_tag_like_string_does_not_end_script_and_tsx_uses_tsx_grammar():
    content = (
        '<template><div data-example="<script>fake()</script>" /></template>\n'
        '<script setup lang="tsx">\n'
        'const example = "</scriptish>";\n'
        "export const View = () => <div>{example}</div>;\n"
        "</script>\n"
    )
    parsed = parse_file(Path("Widget.vue"), content)
    assert parsed is not None and parsed.parse_status.value == "full"
    assert {symbol.name: symbol.start_line for symbol in parsed.symbols}["View"] == 4


def test_vue_integration_and_orm_evidence_come_only_from_executable_blocks():
    from deepdoc.scanner.database import discover_database_schema
    from deepdoc.scanner.integrations import discover_integrations

    source = (
        "<template><div>{{ \"fetch('https://phantom.example.com')\" }}</div></template>\n"
        '<script type="application/json">fetch("https://json.example.com");</script>\n'
        '<script setup lang="ts">\n'
        "import { pgTable as table } from 'drizzle-orm/pg-core';\n"
        "import http from 'axios';\n"
        "const orders = table('orders', {});\n"
        "const load = () => http.get('https://shipping.example.com/orders');\n"
        "</script>\n"
    )
    path = "View.vue"
    parsed = parse_file(Path(path), source)
    assert parsed is not None
    files = {path: source}
    parsed_files = {path: parsed}
    assert [
        identity.name
        for identity in discover_integrations(parsed_files, files, [], Path("."))
    ] == ["shipping"]
    database = discover_database_schema(parsed_files, files, {}, Path("."))
    assert [(m.orm_framework, m.model_names) for m in database.model_files] == [
        ("drizzle", ["orders"])
    ]


def test_malformed_raw_vue_block_does_not_admit_nested_script():
    source = (
        '<script src="./other.ts">\n'
        'const text = "</scriptish>";\n'
        '<script setup>fetch("https://phantom.example.com");\n'
    )
    assert "fetch" not in executable_script_view(source)


@pytest.mark.parametrize(
    "template",
    [
        "<template>{{ /'/.test(value) }}</template>",
        "<template>{{ /[}]{2}/.test(value) /* ' */ }}</template>",
        "<template>{{ count / 2 // ' \\n }}</template>".replace("\\n", "\n"),
        "<template><div v-pre><span>{{</span></div></template>",
        "<template v-pre><div>{{</div></template>",
    ],
)
def test_vue_literal_template_text_preserves_companion_script(template):
    content = (
        template + "\n<script>\n"
        "import express from 'express';\n"
        "const app = express();\n"
        "export function visible() {}\n"
        "app.get('/health', visible);\n</script>"
    )
    file = Path("View.vue")
    parsed = parse_file(file, content)
    assert parsed is not None
    assert {symbol.name for symbol in parsed.symbols} >= {"visible"}
    assert [(ep.method, ep.path) for ep in detect_endpoints(file, content, "vue")] == [
        ("GET", "/health")
    ]


def test_unclosed_vue_template_reports_incomplete_parse():
    parsed = parse_file(Path("View.vue"), "<template><div>unfinished")
    assert parsed is not None
    assert parsed.parse_status.value in {"partial", "failed"}


@pytest.mark.parametrize(
    "template",
    ["<template><p>text</template>", "<template><ul><li>one<li>two</ul></template>"],
)
def test_vue_companion_script_survives_optional_html_end_tags(template):
    content = template + "\n<script>export function visible() {}</script>"
    parsed = parse_file(Path("View.vue"), content)
    assert parsed is not None and parsed.parse_status.value == "full"
    assert {symbol.name: symbol.start_line for symbol in parsed.symbols}["visible"] == 2


@pytest.mark.parametrize(
    "expression",
    ["/'/.test(value)", "/[}]{2}/.test(value) /* ' }} */", "value / 2 // ' }}\n"],
)
def test_vue_fallback_handles_regex_and_comment_tokens(monkeypatch, expression):
    from deepdoc.parser import js_ts_parser

    monkeypatch.setattr(js_ts_parser, "_TS_AVAILABLE", False)
    source = (
        "<template>{{ " + expression + " }}</template>\n"
        "<script>export function visible() {}</script>"
    )
    assert "export function visible" in executable_script_view(source)


def test_invalid_vue_interpolation_bounds_total_bytes_sent_to_parser():
    from types import SimpleNamespace

    from deepdoc.parser.vue_parser import _interpolation_end

    class RejectingParser:
        total_bytes = 0

        def parse(self, source):
            self.total_bytes += len(source)
            return SimpleNamespace(root_node=SimpleNamespace(has_error=True))

    source = "invalid syntax " + "}} next " * 1200
    parser = RejectingParser()
    assert _interpolation_end(source, 0, parser) is None
    assert parser.total_bytes <= 4 * len(source)


def test_vue_custom_block_keeps_literal_mustaches_and_ignores_nested_scripts():
    content = (
        "<docs>{{ how to use }} <script>phantom()</script></docs>\n"
        "<template>{{ value }}</template>\n"
        "<script>export function visible() {}</script>"
    )
    parsed = parse_file(Path("View.vue"), content)
    assert parsed is not None and parsed.parse_status.value == "full"
    assert {symbol.name: symbol.start_line for symbol in parsed.symbols}["visible"] == 3
    assert "phantom" not in executable_script_view(content)
