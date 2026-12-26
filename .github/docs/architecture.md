# DeepDoc architecture

Start with the command that owns the work. Follow the links to the implementation
when changing a stage. Run commands from the repository root.

| Entry point | Owner | Responsibility |
| --- | --- | --- |
| `deepdoc` and `python -m deepdoc` | [Console script](../../pyproject.toml), [module entry point](../../deepdoc/__main__.py), [Click commands](../../deepdoc/cli.py) | Register commands and translate arguments into configuration. [Workflow helpers](../../deepdoc/cli_workflows.py) handle overrides, baseline selection and quality checks. |
| `generate` | [PipelineV2.run](../../deepdoc/pipeline_v2.py) | Lock the run, protect output paths, scan, reuse or create a plan, generate pages, persist results and build the site scaffold. |
| `update` | [SmartUpdater.update](../../deepdoc/smart_update_v2.py) | Check outputs, lock the run, compare with the sync baseline and execute the selected strategy. [UpdaterV2](../../deepdoc/updater_v2.py) still handles file-centric mode. |
| `serve` and `deploy` | [CLI](../../deepdoc/cli.py) and [Next.js builder](../../deepdoc/site/builder/next_builder.py) | Refresh the scaffold from a saved bucket plan and current site configuration before serving or building. |

## From source files to a plan

1. The [planner entry points](../../deepdoc/planner/__init__.py) expose `scan_repo`.
   The [engine](../../deepdoc/planner/engine.py) delegates it to the
   [repository scanner](../../deepdoc/scanner/repository.py). This initial scan does
   not call a model. [Inventory](../../deepdoc/scanner/inventory.py) decides service
   boundaries, file eligibility and skips. [Documentation](../../deepdoc/scanner/documentation.py)
   assigns document roles. [Workers](../../deepdoc/scanner/sources.py) collect parsed
   files in order. [Indexing](../../deepdoc/scanner/indexing.py) handles the optional
   repository model and persistent index.
2. The [parser registry](../../deepdoc/parser/registry.py) selects a language parser.
   [Route resolution](../../deepdoc/parser/routes/repo_resolver.py) combines framework
   evidence across files. The repository scanner owns endpoint publication.
   Shared `RepoScan`, `DocPlan` and `DocBucket` types live in [v2_models](../../deepdoc/v2_models.py).
3. On a new plan, `plan_docs` runs `run_phase2_scans` once before unit planning.
   The planner requests [runtime discovery](../../deepdoc/scanner/runtime.py),
   [integrations](../../deepdoc/scanner/integrations.py) and [endpoint bundles](../../deepdoc/scanner/endpoints.py).
   Runtime discovery filters eligible files, invokes the [language detectors](../../deepdoc/scanner/runtime_detectors/),
   links dispatch evidence and deduplicates results. Put language-specific extraction
   in the detectors and shared facts in [scanner common](../../deepdoc/scanner/common.py).
4. [Partitioning](../../deepdoc/planner/partitioning.py) builds bounded sub-scans.
   [Boundary refinement](../../deepdoc/planner/unit_boundaries.py) uses local evidence.
   [Local steps](../../deepdoc/planner/local_steps.py) classify, propose and assign.
   The engine owns split and retry decisions. [Merge](../../deepdoc/planner/merge.py)
   combines unit plans before the global stage adds repository-wide pages,
   shapes navigation and checks the [plan contract](../../deepdoc/plan_contract.py).

### Where to change a detector or planning rule

| Change | Implementation |
| --- | --- |
| JS/TS and PHP symbols | [JS/TS parser](../../deepdoc/parser/js_ts_parser.py) and [PHP parser](../../deepdoc/parser/php_parser.py) select grammars. [JS symbols](../../deepdoc/parser/js_symbols.py) and [PHP symbols](../../deepdoc/parser/php_symbols.py) walk syntax. Missing grammars use the [JS](../../deepdoc/parser/js_fallback.py) or [PHP](../../deepdoc/parser/php_fallback.py) fallback. |
| Binding and route evidence | [JS bindings](../../deepdoc/parser/js_bindings.py) support [HTTP](../../deepdoc/parser/js_http.py) and [ORM](../../deepdoc/parser/js_orm.py) detection. [Laravel facts](../../deepdoc/parser/php_runtime.py) support runtime discovery. [Python import indexing](../../deepdoc/parser/routes/python_index.py) serves [Django](../../deepdoc/parser/routes/django_resolver.py) and [FastAPI](../../deepdoc/parser/routes/fastapi_resolver.py) route resolution. |
| Domain pages and navigation | [Topology](../../deepdoc/planner/topology.py) derives clusters from the [call graph](../../deepdoc/call_graph/). [Heuristics](../../deepdoc/planner/heuristics.py) handle assignments and the [no-model fallback](../../deepdoc/planner/page_groups.py). [Refinement](../../deepdoc/planner/bucket_refinement.py) handles decomposition and consolidation. [Specializations](../../deepdoc/planner/specializations.py) attach [flow hints](../../deepdoc/planner/flow_candidates.py). [Navigation](../../deepdoc/planner/nav_shaping.py) orders sections. |
| Routes and wording | [Routes](../../deepdoc/generator/routes.py) decide which endpoints are real, by method and path, and rank them for the evidence. [Route text](../../deepdoc/generator/route_text.py) finds endpoints in Markdown and removes invented ones without harming the text around them. [Wording](../../deepdoc/generator/wording.py) drops sentences about missing input. |
| Outline | [Outline review](../../deepdoc/planner/outline_review.py) applies safe title, section and merge proposals for the whole plan. Updates skip it. [Nav tidy](../../deepdoc/planner/nav_tidy.py) joins and orders the sections. |
| Page quality | [Page rules](../../deepdoc/generator/page_rules.py) check structure and coverage. [Grounding rules](../../deepdoc/generator/grounding_rules.py) check runtime, flow, configuration and integration evidence. |

## From a plan to published pages

[BucketGenerationEngine](../../deepdoc/generator/generation.py) schedules work and
checkpoints the manifest. [PageWorker](../../deepdoc/generator/page_lifecycle.py)
owns individual page retries, validation and publication. Its
[page prompt](../../deepdoc/generator/page_prompt.py) fits the model call using
[token budgets](../../deepdoc/llm/token_budget.py).

[EvidenceAssembler](../../deepdoc/generator/evidence.py) composes four helpers.
Change [source selection](../../deepdoc/generator/evidence_sources.py) for eligibility
or ranking, [formatting](../../deepdoc/generator/evidence_format.py) for source tiers
and cards, [contexts](../../deepdoc/generator/evidence_contexts.py) for specialized
sections, and [budgets](../../deepdoc/generator/evidence_budget.py) for character
limits before token fitting.

[Markdown repair](../../deepdoc/generator/post_processors.py), [validation](../../deepdoc/generator/validation.py)
and [claims](../../deepdoc/generator/claims.py) operate on individual pages.
The pipeline runs [cross-page consistency](../../deepdoc/generator/consistency.py)
after generation and before summarizing results. It stages OpenAPI assets,
saves state and quality, records the [changelog](../../deepdoc/changelog_writer.py)
and builds navigation in that order.

The generated site uses the [Next.js template](../../deepdoc/site/builder/next_template/).
The [Astro product site](../../web/) and [VS Code extension](../../vscode-extension/)
are independent projects. Hosted execution lives in a separate repository.

## State and incremental updates

| State | Owner and lifecycle |
| --- | --- |
| Run lock and writes | [Persistence I/O](../../deepdoc/persistence/io.py) owns locking, file names and atomic writes. [Output safety](../../deepdoc/output_safety.py) guards authored files. |
| Plan, file map, cache and ledger | [Persistence facade](../../deepdoc/persistence_v2.py) coordinates `save_all`. [Plan storage](../../deepdoc/persistence/plan_store.py) writes the plan and file map, [scan cache](../../deepdoc/persistence/scan_cache.py) is best effort, and [ledger](../../deepdoc/persistence/ledger.py) tracks page results. |
| Source ownership | [Manifest](../../deepdoc/manifest.py) associates a source hash with its owning pages under the output directory. |
| Sync baseline and receipt | [Sync state](../../deepdoc/persistence/sync_state.py) distinguishes the last successful baseline from the attempted commit. A failed page or chatbot sync must not advance the generation baseline. |

A no-op update records sync state and a receipt without rebuilding navigation.
Incremental and targeted updates append the changelog before rebuilding
navigation. A forced replan or engine fingerprint mismatch delegates generation
to the full pipeline, which writes its own baseline. The updater records what
actually ran. See the [compatibility inventory](compatibility.md) before
changing legacy readers, mirrors or public imports.

## Optional chatbot

The [indexer](../../deepdoc/chatbot/indexer.py) builds corpora using [chunk builders](../../deepdoc/chatbot/chunker.py)
and [relationship chunks](../../deepdoc/chatbot/relationship_chunks.py).
[Archive updates](../../deepdoc/chatbot/source_archive.py) preserve source for
grounding. [Query service](../../deepdoc/chatbot/service.py) coordinates [retrieval](../../deepdoc/chatbot/retrieval_mixin.py),
[ranking](../../deepdoc/chatbot/ranking.py), [answer preparation](../../deepdoc/chatbot/answer_mixin.py)
[prompt rendering](../../deepdoc/chatbot/answer_prompts.py)
and [answer checks](../../deepdoc/chatbot/grounding.py). The [research log](../../deepdoc/chatbot/research_log.py)
keeps the passages a deep answer was written from. Documentation links
are references. Source evidence backs implementation claims.

## Dependency checks

The [rules](../../tests/architecture.py) check direct Python imports, including local
imports and aliases. They do not model dynamic loading or transitive dependencies.

| Allowed direction | Reverse dependency to avoid |
| --- | --- |
| Planner engine → repository scanner and local planning steps | Scanner code importing the planner or pipeline coordinators, scan stages importing their coordinator, or local steps calling the engine via planner entry points |
| CLI → workflow helpers and persistence facade → state modules | Workflow helpers importing Click command registration, or persistence internals importing the facade, CLI or pipeline coordinators |
| Runtime coordinator → language detectors | A detector importing the coordinator or its package-level discovery entry point |
| Evidence assembler → source, formatting, context and budget helpers | Helpers importing the assembler, page lifecycle or generation engine |

Compatibility facades may import implementations to re-export their entry
points. This includes the planner scan wrapper, [scanner exports](../../deepdoc/scanner/__init__.py),
[generator exports](../../deepdoc/generator/__init__.py) and the persistence facade.
Evidence helpers can still import shared model types through the planner.
Keep exceptions specific and add a positive and negative case when changing a rule.

From a clean checkout, follow [local setup](../../CONTRIBUTING.md#local-development-setup).
The [CI pytest job](../../.github/workflows/tests.yml) runs the [architecture tests](../../tests/test_architecture.py)
without loading the shared fixtures first. This lets a forbidden import produce a
file and line number even if it would break application startup. These commands require no provider key.

```bash
python -m pytest --noconftest -q tests/test_architecture.py
python -m compileall -q deepdoc
ruff check deepdoc tests
python -m pytest -q
```

Use relative Markdown links for source paths in this map. The tests verify that
each local link points to an existing file or directory inside the checkout.
