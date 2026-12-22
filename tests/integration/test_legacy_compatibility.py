"""Compatibility contracts for pre-bucket projects and old imports."""

import json
from unittest.mock import Mock

from deepdoc import persistence_v2 as state, updater_v2
from deepdoc.generator import repair_internal_doc_links
from deepdoc.manifest import Manifest, MANIFEST_FILE
from deepdoc.parser import api_detector, routes
from deepdoc.persistence import plan_store
from deepdoc.v2_models import DocPlan


def test_imports_retain_original_objects():
    for name in (
        "APIEndpoint",
        "ROUTE_DETECTOR_REGISTRY",
        "RegisteredRouteDetector",
        "RouteResolverContext",
        "detect_endpoints",
        "get_detectors",
    ):
        assert getattr(api_detector, name) is getattr(routes, name)
    for name in (
        "DocPage",
        "LegacyDocPlan",
        "load_plan",
        "save_plan",
        "load_file_map",
        "save_file_map",
    ):
        assert getattr(state, name) is getattr(plan_store, name)


def test_unversioned_project_can_still_update_one_page(tmp_path, monkeypatch):
    src = tmp_path / "app.py"
    src.write_text("print('v2')")
    page = {
        "title": "Start",
        "slug": "start",
        "page_type": "overview",
        "source_files": ["app.py"],
    }
    (tmp_path / ".deepdoc_plan.json").write_text(json.dumps({"pages": [page]}))
    (tmp_path / ".deepdoc_file_map.json").write_text(json.dumps({"app.py": ["start"]}))
    plan = state.load_plan(tmp_path)
    assert isinstance(plan, state.LegacyDocPlan)
    assert plan.pages[0].depends_on == []
    monkeypatch.setattr(updater_v2, "LLMClient", Mock())
    updater = updater_v2.UpdaterV2(tmp_path, {})
    monkeypatch.setattr(updater, "_get_changed_files", lambda since: [src])
    render = Mock(return_value="# Updated")
    monkeypatch.setattr(updater, "_update_page", render)
    monkeypatch.setattr(
        "deepdoc.pipeline_v2.stage_openapi_assets", Mock(return_value=False)
    )
    build = Mock()
    monkeypatch.setattr("deepdoc.site.builder.build_next_from_plan", build)
    assert updater.update() == 1
    render.assert_called_once_with(plan.pages[0], {"app.py"})
    assert (updater.output_dir / "index.md").read_text() == "# Updated"
    assert Manifest(updater.output_dir).get_doc_path("app.py") == "start"
    assert build.call_args.args[3] == plan


def test_old_bucket_hints_and_canonical_file_map_win(tmp_path):
    folder = tmp_path / ".deepdoc"
    folder.mkdir()
    (tmp_path / ".deepdoc_plan.json").write_text('{"pages":[]}')
    (tmp_path / ".deepdoc_file_map.json").write_text('{"stale.py":["old"]}')
    (folder / "file_map.json").write_text('{"models.py":["db"]}')
    bucket = {
        "slug": "db",
        "title": "Database",
        "bucket_type": "database",
        "owned_files": ["models.py"],
    }
    (folder / "plan.json").write_text(
        json.dumps({"version": "v2_buckets", "buckets": [bucket]})
    )
    plan = state.load_plan(tmp_path)
    assert isinstance(plan, DocPlan)
    assert plan.buckets[0].generation_hints["include_database_context"] is True
    assert plan.pages[0].page_type == "database"
    assert state.load_file_map(tmp_path) == {"models.py": ["db"]}
    plan.pages[0].source_files = ["renamed.py"]
    assert plan.buckets[0].owned_files == ["renamed.py"]
    state.save_plan(plan, tmp_path)
    state.save_file_map(plan, tmp_path)
    for current, mirror in [
        ("plan.json", ".deepdoc_plan.json"),
        ("file_map.json", ".deepdoc_file_map.json"),
    ]:
        assert (folder / current).read_bytes() == (tmp_path / mirror).read_bytes()
    assert state.load_file_map(tmp_path) == {"renamed.py": ["db"]}


def test_single_owner_manifest_round_trip(tmp_path):
    (tmp_path / MANIFEST_FILE).write_text('{"x.py":{"hash":"abc","doc_path":"old.md"}}')
    manifest = Manifest(tmp_path)
    manifest.update("x.py", "abc", "also.md")
    manifest.save()
    loaded = Manifest(tmp_path)
    assert loaded.get_doc_paths("x.py") == ["also.md", "old.md"]
    assert loaded.get_doc_path("x.py") == "also.md"


def test_root_links_survive_alias_repair_in_both_renderers():
    text = '[API](/old) <Card href="/old"/> [Home](/) [Missing](/missing)'
    assert (
        repair_internal_doc_links(text, {"/", "/api"}, {}, {"/old": "/api"})
        == '[API](/api) <Card href="/api"/> [Home](/) Missing'
    )


def test_obsolete_mkdocs_adapter_is_retired():
    from deepdoc.generator import post_processors

    assert not hasattr(post_processors, "_to_mkdocs_relative")
