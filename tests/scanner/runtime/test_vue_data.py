"""Coverage for Vue routes/symbols, Drizzle/doc ORM evidence, SQS and Java calls."""

from __future__ import annotations

from pathlib import Path

from deepdoc.call_graph import build_call_graph
from deepdoc.parser.registry import parse_file
from deepdoc.parser.routes import detect_endpoints
from deepdoc.parser.vue_parser import executable_script_view
from deepdoc.scanner.database import discover_database_schema
from deepdoc.scanner.runtime import discover_runtime_surfaces


def _runtime(files: dict[str, str]):
    parsed = {}
    for path, content in files.items():
        parsed_file = parse_file(Path(path), content)
        if parsed_file is not None:
            parsed[path] = parsed_file
    return discover_runtime_surfaces(parsed, files)


# ── 19: Vue routes come from executable script only ─────────────────────────

VUE_ROUTE_SFC = """<template>
  <div>
    <p>{{ app.get('/from-template') }}</p>
    <!-- app.get('/from-comment', h) -->
  </div>
</template>

<script>
import express from 'express'
const app = express()
app.get('/real', realHandler)
</script>
"""


def test_vue_routes_come_only_from_script_with_original_lines() -> None:
    endpoints = detect_endpoints(Path("src/Api.vue"), VUE_ROUTE_SFC, "vue")
    assert [(e.method, e.path) for e in endpoints] == [("GET", "/real")]
    assert (
        endpoints[0].line
        == VUE_ROUTE_SFC.splitlines().index("app.get('/real', realHandler)") + 1
    )


def test_vue_template_only_route_text_yields_no_endpoint() -> None:
    sfc = "<template>\n  <pre>app.get('/x', h)</pre>\n</template>\n"
    assert detect_endpoints(Path("A.vue"), sfc, "vue") == []


def test_executable_script_view_preserves_offsets_and_skips_non_executable() -> None:
    sfc = '<template>x</template>\n<script src="./a.js"></script>\n<script>\nlet a\n</script>\n'
    view = executable_script_view(sfc)
    assert len(view) == len(sfc)
    assert view.count("\n") == sfc.count("\n")
    assert "let a" in view and "template" not in view


# ── 20: normal + setup scripts both contribute symbols, with original lines ─

DUAL_SFC = """<template><div/></template>

<script>
import { api } from './api'
export function legacyHelper() {
  return 1
}
</script>

<script setup>
import { ref } from 'vue'
function run() {
  helper()
}
function helper() {
  return 2
}
</script>
"""


def test_vue_normal_and_setup_script_symbols_map_to_original_lines() -> None:
    parsed = parse_file(Path("src/Dual.vue"), DUAL_SFC)
    by_name = {s.name: s for s in parsed.symbols}
    assert {"legacyHelper", "run", "helper"} <= set(by_name)
    lines = DUAL_SFC.splitlines()
    for name, decl in {
        "legacyHelper": "export function legacyHelper() {",
        "run": "function run() {",
        "helper": "function helper() {",
    }.items():
        assert by_name[name].start_line == lines.index(decl) + 1
    assert any("./api" in imp for imp in parsed.imports)
    assert any("'vue'" in imp or '"vue"' in imp for imp in parsed.imports)


def test_vue_local_call_edge_resolves_with_script_setup_lines() -> None:
    parsed = parse_file(Path("src/Dual.vue"), DUAL_SFC)
    graph = build_call_graph({"src/Dual.vue": parsed}, {"src/Dual.vue": DUAL_SFC})
    edges = {
        (e["caller_symbol"], e["callee_symbol"]) for e in graph.serialize()["edges"]
    }
    assert ("run", "helper") in edges


def test_vue_options_api_methods_without_ranges_emit_no_edges() -> None:
    sfc = (
        "<script>\nexport default {\n  methods: {\n    a() { return 1 },\n  }\n}\n"
        "function other() { a() }\n</script>\n"
    )
    parsed = parse_file(Path("O.vue"), sfc)
    graph = build_call_graph({"O.vue": parsed}, {"O.vue": sfc})
    assert not any(e["caller_symbol"] == "a" for e in graph.serialize()["edges"])


# ── 21: Drizzle schemas in, Markdown ORM examples out ───────────────────────

DRIZZLE_SCHEMA = """import { pgTable, serial, text } from 'drizzle-orm/pg-core';

export const users = pgTable('users', {
  id: serial('id').primaryKey(),
  name: text('name'),
});
// export const ghost = pgTable('ghost', {});
"""


def _db(files: dict[str, str]):
    parsed = {
        p: parse_file(Path(p), c) for p, c in files.items() if parse_file(Path(p), c)
    }
    return discover_database_schema(parsed, files, {}, Path("."))


def test_drizzle_schema_is_detected_with_table_names() -> None:
    scan = _db({"src/db/schema.ts": DRIZZLE_SCHEMA})
    assert scan.orm_framework == "drizzle"
    [model_file] = scan.model_files
    assert model_file.model_names == ["users"]


def test_drizzle_table_call_without_import_is_not_a_model() -> None:
    scan = _db(
        {"src/lib/x.ts": "const t = pgTable('t', {});\nconst u = pgTable('u', {});\n"}
    )
    assert scan.model_files == []


def test_markdown_orm_examples_are_not_models() -> None:
    md = (
        "# Guide\n\n```python\nfrom sqlalchemy import Column\n"
        "class User(Base):\n    id = Column(Integer)\n```\n"
    )
    scan = _db({"models/README.md": md, "models/guide.mdx": md})
    assert scan.model_files == []


# ── 22: SQS consumers need executable, bound evidence ───────────────────────


def test_python_boto3_sqs_receive_message_is_a_consumer() -> None:
    src = (
        "import boto3\n\nsqs = boto3.client('sqs')\n\n"
        "def poll():\n    return sqs.receive_message(\n"
        "        QueueUrl='https://sqs.us-east-1.amazonaws.com/123/orders')\n"
    )
    tasks = _runtime({"worker.py": src}).tasks
    assert [(t.runtime_kind, t.queue) for t in tasks] == [("sqs_consumer", "orders")]


def test_python_receive_message_needs_a_proven_sqs_client() -> None:
    other = (
        "import boto3\ns3 = boto3.client('s3')\ndef f():\n    s3.receive_message()\n"
    )
    unbound = "def f(client):\n    client.receive_message(QueueUrl='x')\n"
    reassigned = (
        "import boto3\nsqs = boto3.client('sqs')\nsqs = make()\n"
        "def f():\n    sqs.receive_message(QueueUrl='x')\n"
    )
    quoted = (
        "import boto3\nDOC = \"sqs = boto3.client('sqs'); sqs.receive_message()\"\n"
    )
    for name, src in {
        "a.py": other,
        "b.py": unbound,
        "c.py": reassigned,
        "d.py": quoted,
    }.items():
        assert _runtime({name: src}).tasks == [], name


def test_js_sqs_consumer_requires_the_library_binding() -> None:
    real = (
        "import { Consumer } from 'sqs-consumer';\n"
        "const app = Consumer.create({ queueUrl: 'u', handleMessage: async () => {} });\n"
        "app.start();\n"
    )
    ctor = "const { Consumer } = require('sqs-consumer');\nnew Consumer({ queueUrl: 'u' });\n"
    local = "class Consumer { static create() {} }\nConsumer.create({});\nconst s = 'sqs-consumer';\n"
    quoted = "import { Consumer } from 'sqs-consumer';\n// Consumer.create({})\nconst x = `Consumer.create({})`;\n"
    assert [t.decorator for t in _runtime({"a.ts": real}).tasks] == ["sqs_consumer"]
    assert [t.decorator for t in _runtime({"b.js": ctor}).tasks] == ["sqs_consumer"]
    assert _runtime({"c.ts": local}).tasks == []
    assert _runtime({"d.ts": quoted}).tasks == []


# ── 23: Java local call edges ───────────────────────────────────────────────


def _java_edges(src: str) -> set[tuple[str, str]]:
    parsed = parse_file(Path("A.java"), src)
    graph = build_call_graph({"A.java": parsed}, {"A.java": src})
    return {
        (e["caller_symbol"], e["callee_symbol"]) for e in graph.serialize()["edges"]
    }


def test_java_run_calls_local_helper() -> None:
    src = "class A {\n  public void run() {\n    helper();\n  }\n  void helper() {\n  }\n}\n"
    assert ("run", "helper") in _java_edges(src)


def test_java_call_on_declaration_line_is_attributed_to_its_method() -> None:
    src = "class A {\n  void run() { helper(); }\n  void helper() {\n  }\n}\n"
    assert _java_edges(src) == {("run", "helper")}


def test_java_methods_sharing_a_line_emit_no_guessed_edges() -> None:
    src = "class A { void run() { helper(); } void helper() {} }\n"
    assert _java_edges(src) == set()
