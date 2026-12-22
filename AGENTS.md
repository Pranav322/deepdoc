# AGENTS.md
Guidance for coding agents working in this repository. Keep it short: rules that
prevent real mistakes, and where things live. History, rationale and anything
you can read straight from the code do not belong here.

- **Working in `web/`** (deepdoc.tech and its product docs)? Read
  [`web/AGENTS.md`](web/AGENTS.md) too. The hosted service at
  cloud.deepdoc.tech is a separate private repository.
- **Work tracking**: all known problems and planned work (including Phase 3 and 4) are GitHub issues labelled by priority (`P1`-`P3`) and area. Follow [Working on tracked issues](CONTRIBUTING.md#working-on-tracked-issues): reproduce `needs-repro` issues first, label `in-progress` when you start, and put `Fixes #<issue>` in the PR.
- If you change CLI behaviour, config keys, persisted state, routing semantics or
  generated-site behaviour, update this file, `README.md` and `CHANGELOG.md`
  (`## Unreleased`) in the same change.
- Don't guess at direction. If a requirement is unclear, ask.
- The worktree may be dirty. Never revert changes you didn't make.

## What this repo is
- `deepdoc` (v0.7.3): a Python ≥3.10 CLI (`deepdoc = deepdoc.cli:main`) that
  scans a codebase, plans a set of doc pages with an LLM, generates them, and
  builds a static Next.js + Fumadocs site with an optional chatbot.
- Output goes to `deepdoc-docs/` (Markdown) and `deepdoc-site/` (site; `next build`
  exports to `<site_dir>/out/`) by default. `deepdoc generate --docs PATH --site PATH`
  overrides them for one run and must never write into authored or unmanaged files.
- Also in the repo: `vscode-extension/` (its own release track) and `web/`
  (deepdoc.tech, the product docs and the Remotion demo video in `web/video/`;
  see `web/AGENTS.md`).

## Pipeline map
`scan → plan → generate → validate → build site`, orchestrated by
`deepdoc/pipeline_v2.py` (`PipelineV2`). Incremental updates go through
`deepdoc/smart_update_v2.py` (`SmartUpdater`). All paths below are under `deepdoc/`.

| Stage | Where |
|---|---|
| CLI and config | `cli.py` (init, generate, update, clean, status, performance, benchmark, serve, deploy, config), `cli_workflows.py` (generate/update/clean/quality helpers), `config.py` |
| Scan | `planner.scan_repo` delegates to `scanner/repository.py`. See `scanner/inventory.py` for discovery and skip rules, `documentation.py` for doc roles, `sources.py` for workers, `indexing.py` for cache writes. Language parsers live in `parser/` (`python_facts.py`, `js_orm.py`, `js_http.py`), route detectors and `repo_resolver.py` in `parser/routes/`. |
| Runtime | `scanner/runtime.py` filters sources, coordinates detection, links evidence and deduplicates results. Language detectors live in `scanner/runtime_detectors/`. Python name resolution lives in `python_bindings.py`. |
| Plan | `planner/engine.py` orchestrates Phase 2 enrichment (`scanner/`, `call_graph/`, `planner/topology.py`) → classify/propose/assign (`local_steps.py`, `heuristics.py`) → `bucket_refinement.py`, `bucket_injection.py` (Start Here, glossary, debug), `specializations.py` (database/runtime/interface pages), `nav_shaping.py`. Multi-service repos are split by `partitioning.py`, refined by `unit_boundaries.py`, joined by `merge.py` |
| Generate | `generator/`: `generation.py` (batch orchestration), `page_lifecycle.py` (single-page retries and publication), `page_prompt.py` (prompt fitting), `evidence.py`, `post_processors.py`, `consistency.py` (one cross-link pass) |
| Validate | `generator/validation.py` coordinates `page_rules.py` and `grounding_rules.py` alongside file, symbol and route checks. `generator/claims.py` (claim grounding, source citations), `plan_contract.py` (structural gate before generation) |
| Prompts | `prompts/` — import from `deepdoc.prompts`, not the submodules |
| Site | `site/builder/next_builder.py` (the only builder); template in `site/builder/next_template/` |
| Chatbot | `chatbot/` (`service.py`, `routes.py`, `indexer.py`, `retrieval_mixin.py`, `deep_research.py`, `source_archive.py`, `scaffold.py`) |
| State | `persistence_v2.py` (facade over `persistence/`: `io.py`, `sync_state.py`, `plan_store.py`, `scan_cache.py`, `ledger.py`), `manifest.py`, `changelog_writer.py` |
| LLM plumbing | `llm/token_budget.py`, `llm/retry.py`, `llm/rate_limit.py`, `telemetry.py` |

See [the compatibility inventory](COMPATIBILITY.md) for callers and retirement decisions.
Kept only for compatibility: `updater_v2.py`, `parser/api_detector.py` (facade).
Extend the `_v2` modules rather than adding parallel flows.

## Rules that will bite you

### State, freshness and updates
- **Engine fingerprint** (`ENGINE_FINGERPRINT` in `persistence_v2.py`): bump it when
  route, runtime-evidence or planning semantics change. A mismatch forces a full
  replan on every user's next run, so don't bump it for cosmetic changes.
- Only `force_replan=True` or a fingerprint mismatch causes a full replan. Normal
  changes go `incremental` or `targeted_replan`. Targeted replans merge by
  `semantic_id` and keep existing slugs.
- A change to persisted data or freshness must be checked across all of: plan,
  ledger, sync state, manifest, stale detection and the changelog call sites.
- A missing tracked path counts as deleted only if it had a recorded generation
  hash. Manifest ownership is per page and resets when the source hash changes.
- `SmartUpdater._handle_deleted_files` is the only place orphaned buckets are removed.
- **Call order**: `_append_changelog()` before `_rebuild_nav()` (smart update);
  `_record_changelog()` before `_build_site()` (pipeline);
  `CrossBucketConsistencyPass.run()` after `generate_all()` and before
  `summarize_generation_results()`. Every `generate` and non-noop `update`
  appends to `.deepdoc/changelog.json` and rewrites `whats-changed.md`. New
  execution paths must do the same.
- State writes are atomic and generate/update hold the state lock. Keep it that way.
- A scoped update must not replace a source-backed chatbot corpus from a partial
  scan. Rebuild an unhealthy corpus from one complete scan.

### Planning
- Every full `DocPlan` passes `validate_plan_contract()` before generation:
  exactly one introduction (owns `index.md` and `/`), one owner per slug and
  output path, every nav slug resolved once.
- Prompts are fitted with `fit_prompt_sections()`. Required inventories are never
  sliced. If they don't fit, the unit splits (`UnitNeedsSplit`) or the run fails
  before the LLM call. Never fall back to a partial plan.
- `PlanningUnit.unclaimed` is the only marker for the catch-all `core` unit. Never
  infer it from the slug.
- `unit_boundaries.py` is deterministic and conservative. It moves an unclaimed
  file into a named unit only on clear evidence. Files assigned by
  `file_services` never move. Boundary stubs carry aggregates only. **No remote
  file path, symbol or flow-derived string may reach a prompt**, because flow IDs
  are slugs of real paths.
- Bucket size is controlled by `_MAX_CLUSTER_DEPTH`, `_MERGE_JACCARD` and
  `_FOUNDATIONAL_FRACTION` in `topology.py`. Loosening them creates huge pages
  with heavily compressed evidence.
- `RepoScan.published_api_endpoints` is the endpoint list for anything that
  affects output. Raw `scan.api_endpoints` is for diagnostics only.
- The Start Here setup page slug is `local-development-setup`. `setup` is the
  generic configuration page.
- Database pages: `database-schema` is the overview with child buckets. Sections
  normalise to `Data Model` (database) and `Background Jobs` (runtime).

### Scanning
- Detectors **fail closed**: emit a route, runtime task or ORM fact only with
  proof (an import, a proven receiver, executable code). Unresolved stays
  unresolved. Never guess.
- In `parser/routes/`, `repo_resolver.py` coordinates resolution. Django and FastAPI own their logic in `django_resolver.py` and `fastapi_resolver.py`. Keep shared Python imports and constants in `python_index.py`.
- Skipped before reading: minified, `dist/`/`build/`/`vendor/`/`node_modules/`,
  over `scan.max_source_bytes`, binary. Don't share a tree-sitter `Parser`
  across scan workers.
- Bump the extractor version in `python_fact_cache.py` when Python fact
  semantics change.
- Supported targets: Python (Django, DRF, Falcon, FastAPI), JS/TS (Express,
  Fastify, NestJS, Next.js App Router), PHP (Laravel), Go (net/http ServeMux,
  chi), Java (Spring controllers, literal paths), and Vue (components, scripts,
  ORM evidence). Known gaps: NestJS `@Cron` (#18), Next.js Pages Router,
  ASP.NET and Rust routing.

### Generation and quality
- `llm/token_budget.py` owns model capabilities and token counting. An unknown
  model falls back loudly (`RuntimeWarning`), never silently. Capability lookup
  must not call a provider.
- `llm/retry.py::is_retryable_llm_error()` is the only retry classifier, and both
  retry loops use it. HTTP 500 is retryable; auth, bad request and invalid model
  fail immediately.
- `finish_reason="length"` is a truncation error, never a reason to fall back.
- Evidence uses one context-derived budget (raw source ≤ 60%). Indexes are built
  once per engine and shared by bucket workers. Generation uses one persistent
  thread pool.
- Most validator checks only warn. The hard failures are truncated output,
  leaked placeholders and hallucinated file paths. `ClaimValidator` allows two
  unmatched file references and two unmatched framework mentions per page.
- `deepdoc deploy` blocks on failed pages. It publishes invalid or stub pages
  with a warning unless `quality.strict: true`. `--allow-invalid` overrides
  strict mode for one run.
- Generated pages are plain CommonMark rendered by remark/rehype. There is no
  MDX compiler and no JSX, so don't add MDX escaping. Callouts are GitHub alerts
  (`> [!NOTE]`); accordions are `<details>`.
- Fix bad output in the generators and builders, never by hand-editing
  generated output or `.deepdoc/`.

### Generated site (`next_builder.py`, `next_template/`)
- The builder overwrites every template file on every run. Don't add
  skip-if-exists. Files the user adds survive.
- Everything under `site.*` (theme, colours, chrome, nav, labels, URL) is written
  to `deepdoc.config.json` and read per request; never bake it into
  `globals.css`. `deepdoc serve` and `deploy` re-apply `.deepdoc.yaml` via
  `_resync_site_from_config` before running Next, with no scan and no LLM.
- `lib/config.ts::getConfig()` must not cache at module scope.
- Fumadocs v15 tokens are `--color-fd-*` with complete colour values. Never write
  `--fd-<colour>` or wrap tokens in `hsl()`. The template has no Tailwind; don't
  import `tailwindcss` or Fumadocs CSS presets.
- `site.url` drives canonical, OG, sitemap and robots. With no URL set none of
  it is emitted, and a URL is never guessed. Sitemap and robots routes stay
  `force-static`. Search is a static index capped by `MAX_INDEXED_CHARS`.
- Nav overrides warn and skip stale entries; they must never raise.
- `node_modules` reuse is keyed on a content hash (`.deepdoc-pkg-sha`), not mtime.

### Chatbot
- Three separate model surfaces: `llm.*` (generation), `chatbot.answer.*`,
  `chatbot.embeddings.*`. An explicitly configured answer model needs its own
  capabilities; only an inherited one inherits `llm.*`.
- Endpoints (`chatbot/routes.py`): `/query`, `/deep`, their `/stream` variants,
  `/query-context`, `/health`. Streams use a 30s timeout with `ping` keepalives.
- `evidence[]` is source proof (path plus line range). `references[]` is docs only.
- The chatbot is opt-in. With `chatbot.enabled: false` nothing chatbot-related
  is scaffolded.
- Azure: `base_url` and `api_version` are both required and validated before any call.

## Commands
```bash
python3 -m pip install -e ".[chatbot]"     # dev install
python3 -m compileall deepdoc               # CI smoke check
python3 -m pytest -q                        # full suite (CI)
python3 -m pytest tests/update/ -q
ruff check deepdoc tests                    # CI lint; version pinned in .github/workflows/tests.yml
ruff format --check <changed .py files>     # CI checks formatting of changed files only
```
Code style, PR process and release details are in [CONTRIBUTING.md](CONTRIBUTING.md).

### What to test
- Routes: the detector tests plus at least one `scan_repo(...)` regression.
- Planner: clustering together with the resulting buckets, evidence and nav,
  not `build_topology_map()` alone.
- New scan metadata must change planning or evidence in a test, not just the raw scan.
- Freshness and updates: the stale and smart-update tests.
- Site template: `tests/site/test_next_builder.py`, plus a real
  `npm install && next build` in a generated site.
- Output safety, authored docs, nav and claims: `tests/integration/test_fastapi_product_gate.py`.
  No-LLM real-repo smoke test:
  `python scripts/verify_fastapi_product_gate.py --clone /tmp/fastapi-smoke`.
- If you couldn't run something, say so and name the command.

## Generated files — do not hand-edit
`.deepdoc/`, the configured output and site directories (never assume an existing
`docs/` or `site/` belongs to DeepDoc), `build/`, `dist/`, `*.egg-info/`,
`vscode-extension/out/`, any `node_modules/`, and fixtures under
`tests/fixtures/` unless the test needs them changed.

## Releasing the Python package
1. Set `pyproject.toml` `version`, `deepdoc/__init__.py` `__version__` and the
   version at the top of this file to the same value. `git grep` for the old one.
2. Move `## Unreleased` in `CHANGELOG.md` under `## [x.y.z] - YYYY-MM-DD`. That
   section becomes the GitHub release notes.
3. Bump the engine fingerprint if semantics changed. Update `README.md` and
   `web/src/content/docs/` if CLI, config or providers changed.
4. PR, green checks, merge with a merge commit. The push to `main` runs
   `release.yml`: tag, PyPI, GitHub release.
5. Not automatic: deploy `web/` (`npm run deploy`) and tell the hosted
   service maintainer to move its runner to the new version.

The VS Code extension is a separate track (`vscode-extension/CHANGELOG.md`,
`vscode-extension/package.json`, `release-vscode-extension.yml`). Don't mix them.
