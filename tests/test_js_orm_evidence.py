from pathlib import Path

import pytest

from deepdoc.parser import parse_file
from deepdoc.scanner.database import discover_database_schema


def scan_models(files):
    parsed = {
        path: result
        for path, source in files.items()
        if (result := parse_file(Path(path), source)) is not None
    }
    return discover_database_schema(parsed, files, {}, Path("."))


@pytest.mark.parametrize(
    ("orm", "source", "expected"),
    [
        (
            "drizzle",
            "import { pgTable as table } from 'drizzle-orm/pg-core';\n"
            "export const rows = table(\n 'orders', {}\n);\n"
            "const demo = \"pgTable('fake', {})\";\n"
            "function test(table) { return table('shadow', {}); }",
            ["orders"],
        ),
        (
            "typeorm",
            "import { Entity as Row, Column } from 'typeorm';\n"
            "class Helper {}\n@Row()\nexport class Order { @Column() amount: number; }",
            ["Order"],
        ),
        (
            "sequelize",
            "import { Sequelize as Client, DataTypes } from 'sequelize';\n"
            "const db = new Client('unused');\nclass Helper {}\n"
            "export const Order = db.define('Order', {name: DataTypes.STRING});",
            ["Order"],
        ),
        (
            "mongoose",
            "const { Schema, model: register } = require('mongoose');\n"
            "class Helper {}\nexport const Order = register('Order', new Schema({name: String}));",
            ["Order"],
        ),
    ],
)
def test_orm_imports_prove_the_actual_declaration(orm, source, expected):
    found = scan_models({"src/data.ts": source})
    assert [(item.orm_framework, item.model_names) for item in found.model_files] == [
        (orm, expected)
    ]


def test_orm_text_and_unrelated_lookalikes_do_not_produce_models():
    found = scan_models(
        {
            "src/models.ts": (
                "// import { pgTable } from 'drizzle-orm/pg-core';\n"
                "const demo = \"import { pgTable } from 'drizzle-orm/pg-core'; pgTable('fake')\";\n"
                "const Entity = localDecorator;\n"
                "@Entity()\nclass Fake { @Column() amount: number; }\n"
                "const other = { model() {} }; other.model('Fake');"
            )
        }
    )
    assert found.model_files == []
    assert found.orm_frameworks == []


def test_knex_schema_columns_stay_inside_their_callback_and_queries_stay_separate():
    found = scan_models(
        {
            "migrations/20260101000000_schema.ts": (
                "import make from 'knex';\nconst db = make({client:'pg'});\n"
                "export async function up() {\n"
                "  await db.schema.createTable('orders', (t) => {\n"
                "    t.integer('customer').references('customers.id');\n"
                "  });\n"
                "  await db.schema.createTable('customers', (builder) => { builder.string('name'); });\n"
                "}\n"
                "// db.schema.createTable('fake', t => t.string('fake'));\n"
            ),
            "src/query.ts": (
                "const connect = require('knex'); const db = connect({client:'pg'});\n"
                "export const list = () => db('orders').where({ready: true});"
            ),
        }
    )
    assert not found.model_files
    assert found.migration_files == ["migrations/20260101000000_schema.ts"]
    schemas = {
        a.table_name: (a.columns, a.foreign_keys)
        for a in found.knex_artifacts
        if a.artifact_type == "schema"
    }
    assert schemas == {
        "orders": (["customer"], ["customers.id"]),
        "customers": (["name"], []),
    }
    assert [
        (a.table_name, a.query_patterns)
        for a in found.knex_artifacts
        if a.artifact_type == "query"
    ] == [("orders", ["db('orders').where({ready: true})"])]


def test_unproven_knex_parameter_cannot_emit_schema_evidence():
    found = scan_models(
        {
            "src/decoys.js": "function fake(knex) { knex.schema.createTable('fake', table => table.string('name')); }"
        }
    )
    assert found.knex_artifacts == []


def test_js_orm_model_names_reach_database_generation_evidence(tmp_path):
    from deepdoc.generator.evidence import EvidenceAssembler
    from deepdoc.planner import DocBucket, DocPlan, run_phase2_scans, scan_repo

    (tmp_path / "data.ts").write_text(
        "import { pgTable as table } from 'drizzle-orm/pg-core';\n"
        "export const accounts = table('accounts', {});\n"
        "// pgTable('phantom', {});\n",
        encoding="utf-8",
    )
    scan = scan_repo(tmp_path, {"scan": {"persistent_index": False}})
    run_phase2_scans(scan, {}, None, tmp_path)
    bucket = DocBucket(
        bucket_type="database",
        title="Accounts data model",
        slug="database-accounts",
        section="Data Model",
        description="Stored accounts",
        owned_files=["data.ts"],
        generation_hints={"include_database_context": True},
    )
    plan = DocPlan(buckets=[bucket], nav_structure={}, skipped_files=[])
    evidence = EvidenceAssembler(tmp_path, scan, plan, {}).assemble(bucket)
    assert "- `data.ts` (drizzle): accounts" in evidence.database_context.splitlines()
    assert scan.artifact_scan.database_scan.total_models == 1
