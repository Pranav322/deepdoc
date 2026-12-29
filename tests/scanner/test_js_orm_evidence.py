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


def test_deferred_orm_calls_do_not_prove_a_reassigned_outer_binding():
    found = scan_models(
        {
            "src/data.ts": """
                import { pgTable } from 'drizzle-orm/pg-core';
                let table = pgTable;
                const real = table('real', {});
                export function build() { return table('phantom', {}); }
                table = (name, columns) => ({ name });
                build();
            """
        }
    )
    assert [model.model_names for model in found.model_files] == [["real"]]


@pytest.mark.parametrize(
    ("path", "declaration", "receiver"),
    [
        ("migrations/001.js", "exports.up = function(knex)", "db"),
        ("db/migrate/up.ts", "export async function up(knex)", "knex"),
        ("db/changes/20260101010101_add.ts", "export async function up(knex)", "knex"),
        ("db/changes/add.migration.ts", "export async function up(knex)", "knex"),
    ],
)
def test_migration_receiver_is_proven_in_all_classified_migrations(
    path, declaration, receiver
):
    source = (
        f"{declaration} {{ const db = knex; "
        f"{receiver}.schema.createTable('orders', t => t.string('id')); }}"
    )
    found = scan_models({path: source})
    assert found.migration_files == [path]
    assert [(a.table_name, a.columns) for a in found.knex_artifacts] == [
        ("orders", ["id"])
    ]


def test_knex_columns_require_a_live_builder_and_keep_all_callbacks():
    found = scan_models(
        {
            "migrations/orders.ts": """
                export function up(knex) {
                    knex.schema.createTable('orders', t => {
                        t.string('id');
                        t = fakeBuilder;
                        t.string('phantom');
                    });
                    knex.schema.alterTable('orders', t => {
                        t.integer('customer').references('customers.id');
                    });
                }
            """
        }
    )
    assert [
        (a.table_name, a.columns, a.foreign_keys) for a in found.knex_artifacts
    ] == [("orders", ["id", "customer"], ["customers.id"])]


def test_mongoose_model_lookups_do_not_declare_models():
    found = scan_models(
        {
            "data.ts": """
                import mongoose, { Schema } from 'mongoose';
                const conn = mongoose.createConnection();
                const schema = new Schema({ name: String });
                mongoose.model('Lookup');
                conn.model('CollectionLookup', 'collection');
                mongoose.model('ExplicitUndefined', undefined);
                conn.model('Defined', schema);
            """
        }
    )
    assert [model.model_names for model in found.model_files] == [["Defined"]]


@pytest.mark.parametrize("suffix", [".mts", ".cts"])
def test_scan_repo_detects_typeorm_entities_in_node_typescript_files(tmp_path, suffix):
    from deepdoc.planner import run_phase2_scans, scan_repo

    path = tmp_path / f"orders{suffix}"
    path.write_text(
        "import { Entity, Column } from 'typeorm';\n"
        "@Entity() export class Order { @Column() amount: number; }",
        encoding="utf-8",
    )
    scan = scan_repo(tmp_path, {"scan": {"persistent_index": False}})
    run_phase2_scans(scan, {}, None, tmp_path)
    assert [
        (m.file_path, m.model_names)
        for m in scan.artifact_scan.database_scan.model_files
    ] == [(path.name, ["Order"])]


def test_database_group_counts_every_orm_record_in_a_file():
    found = scan_models(
        {
            "src/data.ts": """
                import { pgTable } from 'drizzle-orm/pg-core';
                import mongoose, { Schema } from 'mongoose';
                pgTable('accounts', {});
                mongoose.model('Order', new Schema({}));
            """
        }
    )
    assert len(found.groups) == 1
    assert found.groups[0].file_paths == ["src/data.ts"]
    assert found.groups[0].model_names == ["Order", "accounts"]
    assert found.groups[0].orm_frameworks == ["drizzle", "mongoose"]


@pytest.mark.parametrize(
    ("file", "source", "declaration", "excluded"),
    [
        (
            "data.ts",
            "import { pgTable } from 'drizzle-orm/pg-core';\n"
            + "// filler line\n" * 305
            + "export const accounts = pgTable('accounts', {});\n",
            "export const accounts = pgTable('accounts', {});",
            ["// filler line"],
        ),
        (
            "View.vue",
            "<template><p>template_marker</p></template>\n"
            '<script type="application/json">"json_marker"</script>\n'
            '<script setup lang="ts">\n'
            "import { pgTable } from 'drizzle-orm/pg-core';\n"
            "const accounts = pgTable('accounts', {});\n"
            "</script>\n<style>/* style_marker */</style>",
            "const accounts = pgTable('accounts', {});",
            ["template_marker", "json_marker", "style_marker"],
        ),
    ],
)
def test_database_evidence_includes_only_proven_model_source(
    tmp_path, file, source, declaration, excluded
):
    from deepdoc.generator.evidence import EvidenceAssembler
    from deepdoc.planner import DocBucket, DocPlan, run_phase2_scans, scan_repo

    (tmp_path / file).write_text(source, encoding="utf-8")
    scan = scan_repo(tmp_path, {"scan": {"persistent_index": False}})
    run_phase2_scans(scan, {}, None, tmp_path)
    bucket = DocBucket(
        bucket_type="database",
        title="Accounts",
        slug="accounts",
        section="Data Model",
        description="Stored accounts",
        owned_files=[file],
        generation_hints={"include_database_context": True},
    )
    plan = DocPlan(buckets=[bucket], nav_structure={}, skipped_files=[])
    evidence = EvidenceAssembler(tmp_path, scan, plan, {}).assemble(bucket)
    assert declaration in evidence.database_context
    assert all(marker not in evidence.database_context for marker in excluded)
    if file.endswith(".vue"):
        assert all(marker not in evidence.source_context for marker in excluded)


def test_sequelize_cli_factory_proves_its_instance_parameter():
    found = scan_models(
        {
            "models/user.js": """
                module.exports = (sequelize, DataTypes) => {
                    const User = sequelize.define('User', { name: DataTypes.STRING });
                    return User;
                };
            """,
            "models/decoy.js": "function fake(sequelize, DataTypes) { sequelize.define('Fake', {}); }",
        }
    )
    assert [(m.file_path, m.model_names) for m in found.model_files] == [
        ("models/user.js", ["User"])
    ]


def test_shared_clients_follow_proven_local_commonjs_and_esm_exports():
    found = scan_models(
        {
            "src/db/index.js": "const { Sequelize } = require('sequelize'); module.exports = new Sequelize('unused');",
            "src/db/knex.ts": "import make from 'knex'; const client = make({client:'pg'}); export default client;",
            "src/models/user.js": "const sequelize = require('../db'); sequelize.define('User', {});",
            "src/models/decoy.js": "const sequelize = require('../fake'); sequelize.define('Fake', {});",
            "src/fake.js": "module.exports = {define() {}};",
            "src/api/list.ts": "import knex from '../db/knex'; const list = () => knex('users').where({enabled:true});",
            "src/api/list.cjs": "const knex = require('../db/knex'); knex('orders').where({ready:true});",
        }
    )
    assert [(m.file_path, m.model_names) for m in found.model_files] == [
        ("src/models/user.js", ["User"])
    ]
    assert sorted((a.file_path, a.table_name) for a in found.knex_artifacts) == [
        ("src/api/list.cjs", "orders"),
        ("src/api/list.ts", "users"),
    ]


def test_reflective_replacement_inside_arrow_does_not_prove_a_model():
    found = scan_models(
        {
            "changed.ts": """
                import * as drizzle from 'drizzle-orm/pg-core';
                const build = () => {
                    Reflect.set(drizzle, 'pgTable', () => ({}));
                    return drizzle.pgTable('phantom', {});
                };
                build();
            """,
            "unchanged.ts": """
                import * as drizzle from 'drizzle-orm/pg-core';
                export const build = () => drizzle.pgTable('real', {});
            """,
        }
    )
    assert [(m.file_path, m.model_names) for m in found.model_files] == [
        ("unchanged.ts", ["real"])
    ]


@pytest.mark.parametrize(
    ("emitted", "source"), [("js", "ts"), ("mjs", "mts"), ("cjs", "cts")]
)
def test_typescript_import_resolves_emitted_suffix_before_javascript(emitted, source):
    found = scan_models(
        {
            f"db.{source}": "import make from 'knex'; export default make({client:'pg'});",
            f"db.{emitted}": "module.exports = () => {};",
            "query.ts": f"import db from './db.{emitted}'; db('orders').where({{ready:true}});",
        }
    )
    assert [(a.file_path, a.table_name) for a in found.knex_artifacts] == [
        ("query.ts", "orders")
    ]


def test_local_client_namespace_requires_default_member():
    found = scan_models(
        {
            "db.ts": "import {Sequelize} from 'sequelize'; export default new Sequelize('unused');",
            "model.ts": """
                import * as storage from './db';
                const alias = storage;
                storage.define('Phantom', {});
                alias.default.define('Order', {});
            """,
        }
    )
    assert [(m.file_path, m.model_names) for m in found.model_files] == [
        ("model.ts", ["Order"])
    ]


def test_shared_clients_reject_mutated_export_objects():
    found = scan_models(
        {
            "db.ts": """
                import { Sequelize } from 'sequelize';
                const client = new Sequelize('unused');
                client.define('Local', {});
                export default client;
                const alias = client;
                alias.define = () => ({});
            """,
            "knex.ts": """
                import make from 'knex';
                const client = make({client:'pg'});
                export default client;
                Reflect.set(client, 'schema', fakeSchema);
            """,
            "safe.ts": "import {Sequelize} from 'sequelize'; export default new Sequelize('unused');",
            "model.ts": """
                import db from './db';
                import safe from './safe';
                db.define('Phantom', {});
                safe.define('Real', {});
            """,
            "query.ts": "import db from './knex'; db.schema.createTable('phantom', t => t.string('id'));",
        }
    )
    assert [(m.file_path, m.model_names) for m in found.model_files] == [
        ("db.ts", ["Local"]),
        ("model.ts", ["Real"]),
    ]
    assert not found.knex_artifacts


def test_invoked_arrow_mutation_invalidates_later_module_calls():
    found = scan_models(
        {
            "models.ts": """
                import * as drizzle from 'drizzle-orm/pg-core';
                const replace = () => Reflect.set(drizzle, 'pgTable', () => ({}));
                drizzle.pgTable('before', {});
                replace();
                drizzle.pgTable('phantom', {});
            """
        }
    )
    assert [m.model_names for m in found.model_files] == [["before"]]


@pytest.mark.parametrize(
    ("specifier", "import_clause", "call_expr"),
    [
        (
            "../db.js",
            "{ sequelize }",
            "sequelize.define('Order', { total: DataTypes.INTEGER })",
        ),
        (
            "../db",
            "{ sequelize }",
            "sequelize.define('Order', { total: DataTypes.INTEGER })",
        ),
        (
            "../db.ts",
            "{ sequelize }",
            "sequelize.define('Order', { total: DataTypes.INTEGER })",
        ),
        (
            "../db.js",
            "{ sequelize as db }",
            "db.define('Order', { total: DataTypes.INTEGER })",
        ),
        (
            "../db.js",
            "* as dbMod",
            "dbMod.sequelize.define('Order', { total: DataTypes.INTEGER })",
        ),
    ],
)
def test_ts_esm_named_sequelize_import_resolves_model(
    specifier, import_clause, call_expr
):
    found = scan_models(
        {
            "src/db.ts": (
                "import { Sequelize } from 'sequelize';\n"
                "export const sequelize = new Sequelize('x');"
            ),
            "src/models/order.ts": (
                "import { DataTypes } from 'sequelize';\n"
                f"import {import_clause} from '{specifier}';\n"
                f"export const Order = {call_expr};\n"
                "const fake = { define: () => ({}) };\n"
                "export const Ignored = fake.define('Fake', {});"
            ),
        }
    )
    assert [
        (m.file_path, m.orm_framework, m.model_names) for m in found.model_files
    ] == [("src/models/order.ts", "sequelize", ["Order"])]


def test_ts_esm_named_export_clause_and_reassignment_rules():
    found = scan_models(
        {
            "src/db.ts": (
                "import { Sequelize } from 'sequelize';\n"
                "const client = new Sequelize('x');\n"
                "export { client as sequelize };\n"
                "export let mutable = new Sequelize('y');\n"
                "mutable = { define: () => ({}) };\n"
                "export const mutated = new Sequelize('z');\n"
                "mutated.define = () => ({});\n"
                "export const safe = new Sequelize('w');\n"
                "export type Foo = { id: string };"
            ),
            "src/models/order.ts": (
                "import { DataTypes } from 'sequelize';\n"
                "import { sequelize, mutable, mutated, safe, missing } from '../db.js';\n"
                "import defaultClient from '../db.js';\n"
                "export const Order = sequelize.define('Order', { total: DataTypes.INTEGER });\n"
                "export const SafeModel = safe.define('SafeModel', {});\n"
                "export const MutableModel = mutable.define('MutableModel', {});\n"
                "export const MutatedModel = mutated.define('MutatedModel', {});\n"
                "export const MissingModel = missing.define('MissingModel', {});\n"
                "export const DefaultModel = defaultClient.define('DefaultModel', {});"
            ),
        }
    )
    assert [
        (m.file_path, m.orm_framework, m.model_names) for m in found.model_files
    ] == [("src/models/order.ts", "sequelize", ["Order", "SafeModel"])]
