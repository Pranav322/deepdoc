# DeepDoc compatibility inventory

The default workflow uses bucket plans. Existing projects can still have a
file-centric configuration, a page plan, or an index written by an older version.
A search for current writers alone cannot establish that a reader is unused.

## Keep these entry points

| Contract | Caller and reason |
| --- | --- |
| `generation_mode` and `deepdoc.updater_v2.UpdaterV2` | `cli.update` dispatches the default `feature_buckets` mode to `SmartUpdater` and other modes, including `file_centric`, to `UpdaterV2`. The latter also recognizes bucket plans. The CLI expects an integer count from this path. |
| `PipelineV2._build_sitemap_context` and `_build_dependency_context` | `UpdaterV2._update_page` calls both when preparing a legacy update. The dependency builder still uses `_normalize_import_statement` and `_resolve_import`. |
| `deepdoc.persistence_v2` | `pipeline_v2`, `smart_update_v2` and `updater_v2` import state operations here. The module coordinates `save_all` and re-exports the implementations in `persistence/`, including `DocPage` and `LegacyDocPlan`. |
| `DocPlan.pages` and `_BucketAsPage` | `persistence.plan_store.save_file_map` iterates pages and uses the backing bucket to include tracked artifacts. Page-style callers can read prompt style and update the bucket through `source_files`. |
| `deepdoc.parser.api_detector` | `scanner.sources` imports detection and endpoint types here. `scanner.repository` also imports the endpoint type. Keep the same objects as `parser.routes`. |
| `deepdoc.scanner` and `deepdoc.site.builder` exports | Scanner callers and the legacy updater use package-level imports. Retain explicit re-exports, including historical names, until a public API change is agreed. |
| `deepdoc.chatbot.chunker` | `chatbot.indexer` imports the chunk builders here. The relationship implementations live in `relationship_chunks`. Keep the original helper paths covered by `tests/test_chatbot_contracts.py`. |

## Keep these persisted representations

| Input | Reader, precedence and write behavior |
| --- | --- |
| `.deepdoc_plan.json` and `.deepdoc_file_map.json` | `persistence.plan_store.load_plan` and `load_file_map` prefer the corresponding files in `.deepdoc/`. They consult root mirrors only when the canonical file is absent. Corrupt canonical JSON does not revive stale mirrors. Both writers still mirror the canonical JSON for old clients. |
| Unversioned and `v1_legacy` page plans | `_load_legacy_plan` builds pages for the file-centric updater. Missing fields such as `depends_on` default safely. `SmartUpdater` requires a bucket plan. |
| Older `v2_buckets` plans | `_dict_to_bucket` restores missing or empty generation hints from `bucket_type`. Explicit nonempty hints take precedence. Preserve identity and publication defaults for incremental updates. |
| Manifest `doc_path` | `Manifest.get_doc_paths` prefers a list of owners and falls back to a single path. `update` carries owners forward for the same hash and resets them on content changes. `get_doc_path` still exposes the first owner. |
| `source_archive.json.gz` | `chatbot.persistence.load_source_archive` can read older archives. `chatbot.source_archive.update_source_archive` migrates a readable legacy archive to `source_archive.sqlite3` and removes the migrated gzip. The service needs the source for evidence hydration. |
| Output directories predating ownership records | `output_safety` checks recognizable generated files during migration and cleanup. Keep the checks that protect authored and modified files. |

## Removed private adapter

The two local renderers in `generator.post_processors.repair_internal_doc_links`
called `_to_mkdocs_relative` after resolving a URL. Its entire implementation
returned its argument unchanged. Neither the Markdown nor the HTML path needs
a second transformation. Both now use the resolved URL directly. The package
continues to export `repair_internal_doc_links`.

## Verification

Run these offline contracts before retiring any compatibility path.

```bash
python -m pytest -q tests/test_legacy_compatibility.py tests/test_cli_persistence_characterization.py tests/test_manifest_performance.py tests/test_chatbot_source_archive.py tests/test_output_safety.py
python -m pytest -q tests/test_state.py tests/test_smart_update.py tests/test_cli_generate.py tests/test_cli_update.py
```

Retiring a public import, changing a writer, or dropping a reader needs a
separate migration decision with representative old data and an upgrade test.
