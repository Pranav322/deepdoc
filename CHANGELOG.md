# Changelog

All notable changes to this project will be documented in this file.

The automated release workflow reads the section that matches the version in
`pyproject.toml` and uses it as the GitHub Release notes.

## [0.7.9] - 2026-12-26

### Sidebar

- Page titles are short. The step that looks at the whole outline can shorten long ones now, such as "Refund Request Orchestration and Follow-Up Workflows".
- Each topic has one section with several pages. "Shipping & Returns" and "Shipping and Returns" are joined, names such as "Orders > Refunds" are gone, and a technical page is no longer alone in a section of the same name.
- Sections are in reading order: what the product does first, technical foundations last.
- Small sections list their pages directly. "Orders Overview" was a folder with a page of the same name in it.
- A page such as "Stock Release" is no longer sorted under "CI/CD and Release" because of the word "release".
- Settings of coding assistants, such as `.claude/`, get no page.

**To get all of this on an existing site:** run `deepdoc generate --clean`. It regenerates every page. An update that plans pages for new files can move some pages to another section; their addresses and titles stay. The new code blocks come with every rebuild of the site, also by `deepdoc update`.

### Site

- Code blocks are plain blocks with a copy button. Every line had a small box of its own.

## [0.7.8] - 2026-12-25

**After upgrading:** `deepdoc update` corrects endpoints on the pages it rewrites, and keeps the existing outline. Run `deepdoc generate --clean` to get the new outline. It regenerates every page.

### CLI

- `deepdoc generate` names the missing provider key and how to set it before starting generation or cleaning old output.

### API endpoints

- Pages no longer name endpoints that do not exist. Pages about a feature were asked to list endpoints without being given them, so some paths were made up from class names. They now get the real routes, and an endpoint that the code does not have, by its path or its method, is corrected or removed before the page is saved. Endpoints of other products, such as Stripe, stay.
- API pages know which endpoints matter: how much logic a handler has, and how many files in the repository use its path. The model documents the important ones in full, lists simple ones in a table and can leave out the rest.
- Each endpoint has one API page as its reference. It could be handed to several pages, and then be missing from all of them.
- API pages start from the code of the endpoints they document, also when a handler is written inline. On pages with many or very large files that code was missing, which left "unknown" fields and empty examples.
- In a repository with several services, an API page only gets endpoints of its own service. It is updated when a file with one of its handlers changes.
- API pages with many endpoints may be longer.

### Outline

- `deepdoc generate` looks at the whole outline once before writing: it renames pages called after a file or class, gives the sidebar a few clear sections, and joins pages that would explain the same thing.
- Sidebar sections are never file names such as `docs-architecture-md`, and a group no longer repeats the name of its section.
- `deepdoc update` keeps the name and section of a published page, and does not add a second page about the same files.
- Certificates, keys, logs, HTML templates and stylesheets do not get a page of their own, unless styles or templates are most of the product.
- A page is judged by how much product code it covers, not by how many test files it lists. In a project with many tests, pages about its core could turn into "Testing" or "Examples".
- The glossary is never merged into the testing page.

### Writing

- Pages leave out what is unknown. They are no longer told to say that something is "not shown in the snippet" or "directly grounded".

### Chatbot search

- Search finds the right code more often, with the same index. Results of the different searches are combined by their place. Scores on different scales were compared before, so weak matches and neighbouring files could push out the best ones.
- The functions that the best matches call come with them, also from another file. An answer could assume that such a function changes nothing.
- Relevance decides the order of code and config. The kind of a file, such as core or supporting, came first before.
- Tests and examples come a little later than product code, but stay in the results, because some behaviour is only visible in a test. A question with a word like "special" or "latest" no longer counts as one about specs or tests.
- A short follow-up such as "and what happens then?" searches with the previous question. A question that names its own topic comes first.
- Page summaries, pages and other documents take turns in the results, and the best keyword matches among them are kept. A command that is written in one document only is found.
- Deep mode keeps the order that the search gave, and new code from its second search gets a place.
- All words of a long question are searched. Only the first eight in alphabetical order were.

### Chatbot answers

- The Ask page shows the checked answer. It kept the first draft on screen when the check had corrected it, sent that draft along with follow-up questions, and could load forever when no text was streamed.
- A source ID such as `[E3]` means the same passage in the answer and on its source card, and the card shows the ID. IDs could move to another file.
- An answer is corrected once when an ID, file and line numbers do not belong together, when it cites nothing, or when it states an uncited value that no source contains. If the sources are still wrong or missing, the answer is withheld. A value that is still open is named in a note below the answer.
- Only what the model has read can be a source. A file that an answer just named was added as a source afterwards, and deep mode accepted passages that had not fit into the prompt.
- Answers can cite documents, such as a README, as `[D1]`. Setup steps no longer need a source file to back them up.
- Deep mode shows the passages its research read. It showed the results of a second, separate search. It no longer refuses answers over small citation mistakes, and is faster.
- `Dockerfile` and variants such as `Dockerfile_worker` count as sources, and config files keep their place next to many code results.
- An answer that says the sources do not cover a question comes without source cards.
- For a question with input values, the answer works through the code step by step before it states the result. When the code of a function in between is missing, it says so and gives no exact value.

**To get these:** run `pip install -U "deepdoc[chatbot]"` and `deepdoc update`, then restart the chatbot and rebuild the site.

## [0.7.7] - 2026-12-24

### Chatbot

- Indexing with the default settings takes seconds. The default local embedding model is now `blink-code-16M`, a small model made for code search (17 MB to download). The previous default could take hours on a large repository.
- The previous model is still there. It finds the right code more often and is much slower. `deepdoc generate` says so, with an estimate for your repository, and shows how to switch: `deepdoc config set chatbot.embeddings.backend fastembed`, then `deepdoc update`.
- Updates embed only text that changed, and a run that was interrupted continues with the next part of the index. This also saves money with a hosted embedding model.
- The slow model shows its progress.
- "Is this question about the project?" and the confidence of deep answers use limits that fit the embedding model.
- An index that was built with another embedding model is not searched. The backend asks you to run `deepdoc update`.
- The generated backend installs what its local model needs.

**After upgrading:** run `pip install -U "deepdoc[chatbot]"`. If the chatbot has no index yet, it uses the fast model, also when your config still lists the old default. An index that exists stays with the slow model it was built with, and the run shows the command for the fast one.

## [0.7.6] - 2026-12-24

### Setup

- `deepdoc init` asks which model to use, and works out the provider, the API key it needs and the context window. It used to pick a model without telling you, `gpt-4o` for Azure and OpenAI for example, and then ask for the limits of a model you had not chosen.
- For Azure it asks for the deployment and the endpoint, and for the model behind the deployment when the name does not say it. Reasoning models behind a deployment work without setting `temperature: null` by hand.
- When the API key is already set, it offers to send one short request to check that everything works.
- `deepdoc generate` offers the setup in a repository that does not have a config yet.
- Every LiteLLM provider works: `deepdoc init --model groq/llama-3.3-70b-versatile`. Providers without a built-in default used to get a config without a model.
- New options: `--base-url`, `--api-version` and `--base-model`. `--provider` is only needed when the model name does not say it.
- **Changed for scripts:** where `init` cannot ask, `--model` is required, and an existing config is not overwritten.

### Updates

- When a page fails, the next `deepdoc update` of the same commit writes only what is missing. It wrote every changed page again, and you paid for them twice.

## [0.7.5] - 2026-12-24

This release makes `generate`, `update` and `deploy` safe to run in any order, and writes far fewer and shorter pages. On `python-dotenv` it plans about 7 pages where 0.7.4 wrote 51.

**After upgrading:** `deepdoc update` keeps the existing page structure and length. Run `deepdoc generate --clean` to get the new ones. It regenerates every page.

### Running it

- `deepdoc update` and `deepdoc generate` work after `deepdoc serve` or `deepdoc deploy`. They took `package-lock.json` and `next-env.d.ts` for your own files and refused to run.
- `deepdoc generate --clean` checks that it can rebuild before it deletes anything. It could delete the docs and the saved plan, and then refuse to continue.
- Pages you add to the docs folder no longer block a run, as the documentation always said. A generated page never replaces one of them.
- If you edited a generated page, the run stops, names the file and changes nothing.
- A generated page that you delete comes back at the same address with the next `update`, and does not stop a deploy.
- An interrupted run, or one with failed pages, continues when you run `deepdoc generate` again. The plan and the finished pages are reused, so you do not pay for them twice.
- `generate` and `update` exit with an error when pages or the chatbot index fail, and name them. They reported success before, even when every page had failed.
- When a page cannot be refreshed, its published version stays. It was replaced by a stub.
- `deepdoc deploy` works again once `update` has repaired a failed page.
- Two introductions or repeated page names in the model's plan no longer crash the run or drop a page.
- The check for your own files skips `node_modules`. It could take minutes.

### Page count and length

- The number of pages follows the amount of code: 7 to 40 product pages, plus at most one page each for setup, glossary, debugging, tests, examples, CI and tooling. `max_pages` sets a different limit for all of them. API, database and runtime reference pages come on top.
- `include_supporting_pages: false` leaves out tests, examples, CI, tooling and design notes.
- Files such as a license or an empty marker no longer get their own page. Very small services share one.
- Pages have a target length for their kind, start with what the thing is and when you need it, and leave out sections with nothing to say. A page far over its target is shortened once.
- Every product file of 150 lines or more is covered by a page about it. Models sometimes left out central files, such as a project's own command line, without any warning.
- A source folder named `site` is documented. It was taken for a built website at any depth. Page titles that only contain the letters "ci" are no longer filed under CI.
- The home page starts with how to install and use the project.

### Accuracy

- `deepdoc update` edits the published page instead of writing it again, and shows the model what changed in the code. In a test, a one-line code change rewrote 4 lines of one page.
- Command-line pages have their own template. They used the one for HTTP APIs, which made up authentication and status codes.
- File paths in diagrams are checked. A path that does not exist is corrected or removed, and `[path-not-found]` no longer appears in pages.
- Sidebar sections are not named after folders such as `src` or `scripts`.

### Models and git

- A request without an answer is given up after 3 minutes (10 for Ollama) instead of 100, and tried up to three times with a message each time. `llm.request_timeout_seconds` changes the limit.
- A prompt larger than your token quota for a whole minute fails at once with an explanation, instead of being retried.
- `deepdoc update` explains shallow clones, rewritten history and folders without git, and mentions uncommitted changes that it does not document.
- `deepdoc deploy` warns about dead links in pages you wrote yourself.
- The example GitHub workflow commits `deepdoc-docs/`, which is the default output folder.

## [0.7.4] - 2026-12-24

This release fixes `deepdoc update` refusing to run a second time, dead links on generated sites, and requests to models that accept only their default temperature.

**After upgrading:** the next `deepdoc update` that finds changes repairs the links on an existing site. It keeps the existing page structure, so if your pages are named after folders, run `deepdoc generate --clean` to plan them again. That regenerates every page.

### Updates

- `deepdoc update` no longer refuses to run after an earlier update. It did not record the pages it had rewritten, so the next `update` or `generate` took them for hand-edited files and stopped with "Refusing to write DeepDoc output into existing repository content". Projects already blocked by this work again after upgrading. A page you edited by hand still stops the run.
- The chatbot index receives pages after their links are repaired.
- Edits you make by hand to a generated page stay protected after DeepDoc repairs a link on that page, including pages written by older versions.

### Generated sites

- Pages in subfolders are now part of the static build, the sitemap and search. In repositories with several services, `deepdoc deploy` left out every page below the top level, so its sidebar link returned 404.
- Internal links are checked against the published pages after every `generate` and `update`. Links to renamed pages are corrected, and links to pages that do not exist become plain text. "See also", glossary and endpoint links no longer point at `.md` files or an `/api/` prefix. Hand-written pages are never changed.
- Links to source files, including the list at the top of every page, open the file on GitHub at the documented commit. They were relative paths that returned 404 on a published site. Files that are not in that commit, or repositories without a GitHub remote, get plain text instead.
- The sidebar leaves out planned pages that were not written, and warns about them. `What's Changed` links only to pages that still exist.
- `deepdoc generate --force` removes stale pages before it checks links and builds the sidebar, so nothing points to a page the same run deleted.

### Page planning

- A planning call that fails or returns unusable JSON is tried up to three times, using the provider's JSON mode for the retries where it is supported. Previously one bad response dropped the whole repository to a one-page-per-folder plan.
- When planning still fails, pages are sized by lines of code instead of by folder: large packages are split by subsystem and small folders share one "Tooling & Infrastructure" page. The run prints a warning saying the model was not used.
- Pages are no longer titled after a dot-folder or a generic folder such as `root`, `scripts` or `src`. Existing slugs do not change.
- The home page draws on the README and the most connected product files. It no longer uses entry points and config files from tests, fixtures and examples.
- In repositories with several services, `max_pages` is shared out by lines of code instead of by file count.
- The no-model plan respects `max_pages`. API endpoint pages are still added on top of it.
- Overview pages no longer get titles such as "Platform Overview Overview".

### Model limits

- Models that accept only their default temperature, such as OpenAI's o-series and GPT-5 and recent Claude models, work with the default config. Every request used to fail before it was sent because DeepDoc set `temperature`; unsupported parameters are now dropped.
- Ollama requests state the context window DeepDoc planned for, so Ollama no longer cuts long prompts to its own default. The automatic window is the model's maximum up to 32,768 tokens; set `llm.context_window_tokens` for a different one. **Check existing Ollama configs:** `deepdoc init` may have written `context_window_tokens: 128000`, which is now requested from Ollama and can need far more memory. Lower or remove it if so.
- `ollama/` models are called through LiteLLM's `ollama_chat/` route and streamed internally, so truncated output is detected.
- GPT-5 family models with separate 272,000-token input and 128,000-token output limits no longer lose the output reserve from their input allowance.
- Page evidence is sized from the resolved model limits instead of an assumed 128,000-token window. Pages for small models fit instead of failing, and larger models omit less supporting evidence. Raw source is still capped by `source_context_budget`.
- The chatbot detects answers cut off by the provider. It continues them from the exact cut, keeps the partial answer if continuing fails, and says so if the answer is still incomplete.
- The truncated-output error names the setting that controls output length.
- An empty reply that the provider cut off is reported as an error in the chatbot instead of a blank answer.

### Internal

- Large modules are split by responsibility: scanning, runtime detection, the JavaScript/TypeScript and PHP parsers, Django and FastAPI route resolution, planning, evidence, page generation, validation, chatbot ranking and prompts, persistence, and the CLI and update workflows. Existing imports, saved state and output are meant to stay the same.

## [0.7.3] - 2026-12-19

### License

- From this release DeepDoc is licensed under the PolyForm Internal Use License 1.0.0. You can use it on your own and your company's repositories; you may not redistribute or resell it. Docs you generate are yours. Releases up to 0.7.2 remain MIT. The VS Code extension keeps its own MIT license.

### Deploy

- `deepdoc deploy` no longer blocks on pages marked invalid or stub by default. They are published with a warning, so a false positive from the claim validator cannot stop a new user from getting a site. Set `quality.strict: true` in `.deepdoc.yaml` to restore the blocking behaviour; `--allow-invalid` still overrides it for a single run. Pages that failed outright always block.

### Python scanning

- Python source facts come from the standard library AST of each whole file. Django models and `requests`/`httpx` integrations are recognised only from proven imports and bindings, so look-alike names no longer count. Scans report each file's parser outcome and why a path was skipped.
- Repeat scans reuse cached per-file Python facts from the local index when the file, extractor and interpreter are unchanged. On a 272-file project a warm scan took 2.4 s instead of 6.5 s. `scan.persistent_index: false` turns the cache off.
- FastAPI routes: `include_router` chains, router prefixes, aliased and re-exported routers, and qualified imports are resolved from the syntax tree instead of a regular expression. Local variables no longer leak into module scope, and reassigned names stop counting as apps.

### JavaScript, TypeScript and Vue

- Database models and queries are found for Drizzle, Knex, TypeORM, Sequelize and Mongoose, including `.mts` and `.cts` files, when the library is imported. Two conventions count without an import: the `sequelize` parameter of a Sequelize CLI model factory (`module.exports = (sequelize, DataTypes) => …`) and the `knex` parameter of `up`/`down` in a migration file. Knex schema and query calls are kept separate from declared models.
- Vue files contribute only their executable script blocks. Template, style, external and non-executable blocks are ignored, and reported locations stay correct.

### Quality

- Call claims such as "the CLI calls `run_generate`" are checked against `run_generate`, not against a symbol named `calls`. Correct pages were being rejected, and unrelated `calls` symbols could make wrong claims look grounded.

### Packaging

- Removed unused vendored site assets (`highlight.min.js`, `hljs-theme.css`, `markdown-it.min.js`) and dead internal code. No public CLI or config change.

## [0.7.2] - 2026-12-13

### Hosted generation

- One flagged page no longer discards a whole hosted build. `deepdoc deploy` has a new `--allow-invalid` flag that publishes pages marked invalid or stub and lists them as warnings; failed pages still block. The hosted runner passes it.
- Build progress is live. The runner publishes the running command's output every few seconds, the progress screen shows the current step under the active stage, and a collapsible build log shows the output as it arrives. The stage list also stays lit while the build machine is starting (`queued`) instead of going blank for a few seconds.
- The owner of a private site now sees a live, scaled preview of it on the project page. The shared screenshot service is signed out and cannot capture a private site, so it used to show a placeholder.

- The runner redacts the GitHub token from everything it prints and publishes (command output, `status.json` log tail, errors), not only from the echoed command line, and cuts the log tail so it can never begin inside a terminal escape sequence.
- A build whose machine dies (out of memory, evicted) is now noticed and shown as failed with the reason, instead of spinning in "running" forever and blocking regeneration. The task ARN is recorded at dispatch so ECS can be asked about it.
- A failed build no longer spends one of the user's two daily starts.
- Regenerating with a different letter case (`Acme/Widgets` vs `acme/widgets`) reuses the existing site instead of creating a second one. Casing comes from what is stored, then GitHub's own.
- Deleting a project now releases its repo and removes its site files, status and thumbnails from storage, not just the database row.
- The runner image pre-installs the generated site's npm dependencies, so builds skip a multi-minute `npm install`.
- The private-site preview is clickable across the whole card, and its frame no longer flashes white before it loads.

### Quality

- `ClaimValidator` no longer fails a page for a single unmatched file path or framework mention. Up to 2 of each warn; 3 or more mark the page invalid. This was failing frontend pages on regex false positives.

## [0.7.1] - 2026-12-12

### Generated sites

- New `site.url` setting. When set, every generated page gets a canonical URL and Open Graph/Twitter tags, and the site publishes `/sitemap.xml` and `/robots.txt`. Left empty, none of that is emitted; DeepDoc never guesses a public URL. An invalid value warns and is treated as unset.
- `site.url` rejects a stray `?` or `#` (even empty), spaces, a missing host and an invalid port. With it unset, `app/sitemap.ts` and `app/robots.ts` are not shipped, and copies left by an earlier run are removed.
- Sitemap URLs are XML-escaped (Next 15.5 writes `<loc>` verbatim, so an `&` produced invalid XML) and each page-name segment is URL-encoded, so a hand-written `a#b.md` no longer turns into a fragment.

### Packaging

- Project URLs on PyPI pointed at the wrong GitHub organisation; they now point at this repository, with Documentation and Changelog links added, plus keywords and classifiers.

## [0.7.0] - 2026-12-12

### Scanner coverage

- Added C# declarations, imports and source ranges, plus direct Spring controller route detection for Java.
- Fixed Express chained route leakage and missing router mounts, FastAPI/Django keyword registrations, decorated Python methods, Java/Rust Unicode symbol extraction and missing Rust methods/constants.
- Service planning retains registered language counts and source diagnostics list all parsers.
- Route detection is stricter about receivers: Express and Fastify no longer report `axios.get(...)`-style client calls, FastAPI ignores client decorators, and Fastify/Falcon recognise renamed app instances (Fastify `route()` emits every method; Falcon resolves literal dict/loop registrations).
- Added Next.js App Router `route.*` detection and camelCase `:param` route publication.
- Go, Laravel and NestJS detectors ignore commented-out code; added Go ServeMux renamed receivers and 1.22 method patterns, chi callback-scoped prefixes, Laravel `match`/`resource`/`apiResource` handling and per-class NestJS controller prefixes.
- Vue routes come from executable script blocks only; Vue normal and setup scripts both contribute symbols; Drizzle schemas are detected; Markdown ORM examples are no longer models; SQS consumers are detected from source-backed boto3/`sqs-consumer` use; Java inline-bodied methods now produce call edges.
- Review fixes: Next.js ignores non-function `export const GET = 1`, FastAPI no longer trusts router-like names imported from client/unrelated modules, Spring handles escaped quotes, `RequestMethod . GET` combines a trailing `/*` type prefix like AntPathMatcher (`/api/*` + `/items` is `/api/items`) and skips other wildcard routes, Django `include(arg=...)` resolves, Python symbols use UTF-8 byte offsets, and clustering keeps every range of same-named symbols.
- Known gaps: NestJS `@Cron`, `@aws-sdk/client-sqs` consumers, Next.js Pages Router.


### Changed

- **One website, one design.** deepdoc.tech, its product docs and the hosted app at
  cloud.deepdoc.tech now share one palette (`web/src/styles/tokens.css`): warm
  charcoal or paper surfaces and a single vermilion accent in place of the lime, with
  a fine pixel grid and film grain for texture. The landing page leads with the demo
  recording on a full-width pixel grid you can paint with the pointer. The sections
  below it are live demos (files wiring into pages, a chat with citations, an update
  run, a self-playing pipeline, the repo picker and CLI) animated with Motion.
  The product docs moved from a separate Next.js + Fumadocs app into the same Astro
  project at `/docs` (same URLs), with a sidebar, table of contents, client-side
  search (⌘K) and a new DeepDoc Cloud page.
- **New demo video.** A real `deepdoc generate` run (verbatim output) followed by
  the real site it produced, replacing the slideshow-style explainer.
- The README is now a short user-first overview that links to the docs.
- The changelog page renders the latest releases from this file.

### Removed

- `web/docs-site/`, Tailwind, and unused landing components; stale planning and
  generated-report markdown (`deepdoc/git-integration-plan.md`, `deepdoc/README.md`,
  `benchmarks/results/*`, `docs/HOSTED_UI_SPEC.md`).

## [0.6.3] - 2026-11-12

Found by running the README quick start, as a new user, on a small public FastAPI
repo (`testdrivenio/fastapi-crud-async`). Before these fixes the first run could
not be deployed.

### Fixed

- **FastAPI router prefixes were lost in a `src/` layout.** Absolute imports were
  resolved only from the repo root, so `from app.api import notes` in
  `src/app/main.py` never reached `src/app/api/notes.py` and
  `include_router(..., prefix="/notes")` was dropped: routes were recorded as `/`
  and `/{id}`. The docs then cited the real `/notes/...` routes, the claim validator
  marked them ungrounded, and the page went `invalid`, which blocks `deepdoc deploy`.
  The resolver now also tries the importing file's ancestor directories (repo root
  still wins; if two ancestors match, the import stays unresolved instead of
  guessed). The engine fingerprint changed, so existing projects replan once.
- **Source files with doc-like words in their names were treated as docs.** Any
  name containing `notes`, `history`, `readme`, `changelog` or `glossary` (for
  example `notes.py`, `order_history.py`) was classified `docs` and lost code
  priority. The rule now applies only to prose files (`.md`, `.mdx`, `.rst`,
  `.txt`, `.adoc`).
- **DeepDoc documented itself.** `.deepdoc.yaml` and the legacy
  `.deepdoc_plan.json` / `.deepdoc_file_map.json` were scanned as project files,
  producing a "Documentation Generation Configuration" page in the user's docs.
  They are now always excluded.
- **Dead-end recovery messages.** After a partial first run, `deepdoc update` said
  "run `deepdoc generate` first" and `deepdoc deploy` said "run `deepdoc generate`
  again", while plain `generate` refuses over existing docs. Both now point to
  `deepdoc generate --force`.

### Docs

- README: the `chatbot` extra needs Python 3.10–3.14, or 3.10–3.13 on Intel Macs
  (`onnxruntime` wheel availability); corrected the clone URL and the Azure
  example's `output_dir`.
- Troubleshooting: Python 3.15 install failure, Hugging Face 429 on the first
  embedding-model download, and recovering from a `partial` run.

## [0.6.2] - 2026-11-12

### Fixed

- **`generate` crashed on an OpenAPI spec with empty values.** A spec containing
  `info:` (or `paths`, `responses`, `tags`, … ) with nothing under it parses to
  `None`, and `dict.get(key, default)` returns that `None`, so
  `spec_to_context_string` raised `AttributeError` inside
  `BucketGenerationEngine.__init__` and aborted the whole run. `deepdoc/openapi.py`
  now coerces non-mapping/non-list values, `parse_openapi_spec` rejects a spec that
  is not a mapping, and a spec that still cannot be rendered is skipped instead of
  killing generation.

## [0.6.1] - 2026-09-01

### Fixed

- **Misleading "litellm not installed" error.** `deepdoc/llm/client.py` caught
  any `ImportError` raised while preparing litellm and always reported it as
  a missing package, even when litellm was installed but its own import chain
  failed for another reason (a broken sub-dependency, a mismatched venv). The
  error now includes the real underlying message instead of a generic one, so
  reinstalling litellm isn't the only diagnostic step offered when it isn't
  the actual cause.

## [0.6.0] - 2026-08-30

### Added

- **`site.repo_url` is auto-detected from the git `origin` remote** when left
  empty, the same way the commit SHA already was. SSH-style remotes are
  normalised to https, and an explicit config value still wins.

- **UI strings are overridable via `site.labels`.** Covers Fumadocs' own
  strings (`search`, `toc`, `lastUpdate`, `editOnGithub`, `nextPage`,
  `previousPage`, `chooseTheme`, …) and DeepDoc's callout headings (`note`,
  `tip`, `warning`, `danger`, `info`). An unrecognised label warns rather than
  being silently dropped. No language switcher is added — this is relabelling,
  not internationalisation.

- **Sidebar navigation is controllable via `site.nav`.** Pin or reorder
  top-level sections (`sections`), hoist pages above them (`pin`), rename a
  page or section (`rename`), remove one from the sidebar while leaving it
  URL-reachable (`hide`), and add entries the planner never produced (`extra`)
  — either a hand-written Markdown page or an external link.
  - `extra` closes a real gap: a hand-written `.md` dropped into the output
    directory already rendered and was reachable by URL, but had no way into
    the sidebar. Generation now also reports pages in that state.
  - Everything is derived from the saved plan, so reordering a sidebar costs no
    LLM call and no repository scan — it applies on the next `deepdoc serve`.
  - An override naming a page that does not exist warns and is skipped; a stale
    entry can never break a build.

- **Site chrome is configurable via `site.chrome`.** Sidebar (on/off, default
  open level, collapsible), table of contents (on/off, `clerk`/`normal` style,
  heading depth), breadcrumbs, previous/next page footer, edit-this-page,
  last-updated, theme switch, search toggle, the sidebar commit/date strip, and
  extra navbar links. A configured `site.logo` replaces the project name in the
  navbar, with an optional separate dark-mode logo swapped in CSS so it is
  correct on first paint.

- **Branding: palette presets, fonts, code theme, logo and favicon.**
  `site.theme.preset` selects one of seven built-in palettes (neutral, black,
  vitepress, ocean, catppuccin, dusk, purple); `site.theme.tokens` overrides any
  individual Fumadocs design token in light or dark; `site.theme.code_theme`
  picks the Shiki theme; and the long-dead `site.logo`, `site.logo_dark`,
  `site.favicon` and `site.repo_url` keys now do something — assets are copied
  into the site's `public/` and the repo URL drives the edit-this-page link.
  - Fonts (`site.theme.fonts`) are opt-in: empty by default, so the site makes
    no external request unless a family is named. Every stack keeps a real
    system fallback.
  - The theme is composed into CSS in Python and injected per request, so it
    re-applies on `deepdoc serve` with no regeneration. Precedence is
    preset → brand → explicit token overrides.

- **A configurable site surface in `.deepdoc.yaml`.** New optional `site.theme`,
  `site.chrome`, `site.nav` and `site.labels` blocks cover palette preset, raw
  design-token overrides, fonts, code theme, TOC/sidebar/breadcrumb/footer
  toggles, navbar links, nav ordering and UI labels. Every key is optional and
  empty means "built-in default", so an existing config renders exactly as
  before. `site.colors` is unchanged and stays where it is.
  - Invalid values never fail a build: an unknown preset, a malformed hex, a bad
    TOC style or depth, a navbar link missing a URL, or an edit link with no
    `repo_url` each warn and fall back.
  - Fonts are opt-in — empty by default, so no external font request is made.
- **`deepdoc config set` now rejects unknown keys** instead of silently creating
  and persisting them, with a "did you mean" suggestion. User-defined maps
  (`site.labels`, `site.nav.rename`, `site.theme.tokens.*`, `endpoint_groups`)
  still accept any key.

- **Search works again.** The generated site rendered Fumadocs' search UI but
  had no `/api/search` endpoint, so the box opened and could never return a
  result. The route was lost in the MkDocs migration — the old one used the
  MDX-era source adapter this template no longer has. Rebuilt on
  `createSearchAPI` reading the generated Markdown directly, exported as a
  static index so it works in a fully static site with no server at runtime.
  Indexed prose is capped per page, which keeps the browser download to
  ~680 KB for a 48-page repo instead of ~3 MB.
- **Mermaid diagrams follow the site theme and open full screen.** The
  renderer hardcoded mermaid's `neutral` theme, which is a *light* theme, so
  every diagram was unreadable in dark mode. The theme now tracks the live
  `.dark` class and diagrams re-render when the theme is toggled. Clicking a
  diagram opens it full screen with wheel zoom, drag to pan, `+`/`-`/`0`
  shortcuts and Escape to close — previously a large diagram could only be
  scrolled horizontally, with no way to zoom.
- **`deepdoc serve` now re-applies `.deepdoc.yaml` before starting the dev
  server.** Edit your config, run `deepdoc serve`, and the change is live — no
  regeneration, no LLM calls, no repository scan. The site config and scaffold
  are rebuilt from the saved `.deepdoc/plan.json`, and changed settings are
  reported on startup. `deepdoc deploy` does the same, so a deploy can no
  longer ship a UI that is stale relative to the config.
  - A missing or pre-v2 saved plan warns and serves the existing site rather
    than failing.
  - The resync runs before the npm check, so a dependency change in the
    refreshed `package.json` triggers a reinstall.

### Fixed

- **`deepdoc serve` and `deepdoc deploy` no longer refuse when the site
  directory is missing.** Both checked for `<site_dir>/package.json` *before*
  re-applying the config, so a fresh clone — where site directories are
  normally gitignored, leaving docs and a saved plan but no site — was told to
  run `deepdoc generate` and pay for a full regeneration to rebuild something
  the saved plan already describes. The resync now runs first and rebuilds the
  scaffold with no LLM call; the guard only fires when there is genuinely no
  plan to rebuild from.

- **Brand colours now actually apply to the generated site.** The template
  targeted Fumadocs v14 CSS variables (`--fd-*`) while shipping v15, which
  renamed every colour token to `--color-fd-*` and changed their values to
  complete colours. 28 references were therefore dead in both directions:
  `--fd-primary: var(--brand)` set a variable nothing reads, so the configured
  colour never reached the sidebar, TOC, search or buttons; and 27
  `hsl(var(--fd-*))` reads were invalid at computed-value time, so table and
  `<hr>` borders vanished, inline code lost its background, and muted text was
  not muted. Renamed the tokens and stripped the now-wrong `hsl()` wrapper.
- **`site.colors.light` and `site.colors.dark` do something.** Both were
  written into CSS variables that nothing consumed. `light` now drives the
  dark-mode primary (better contrast on a dark background) and `dark` drives
  the light-mode link hover.
- **Empty brand colours no longer emit invalid CSS.** `DEFAULT_CONFIG` ships
  `site.colors.*` as `""`, so the key exists and `.get(key, default)` returned
  `""` rather than the default — emitting the invalid declaration
  `--brand: ;`. Colour resolution is now a single validated owner
  (`resolve_colors`) that also rejects malformed hex with a warning.
- **Template fixes now reach already-generated sites.** The builder skipped any
  template file that already existed, so only `deepdoc.config.json` and
  `app/globals.css` were ever refreshed — changes to the layouts, `lib/*.ts` or
  the chatbot never arrived on upgrade. The builder now owns every file in
  `next_template/`; user-added files, `node_modules/`, `.next/`, `openapi/` and
  `public/` are untouched.
- **Non-English pages no longer fail the length gate.** Page word count used
  `str.split()`, which undercounts Chinese and Japanese by 5-10x and drove
  every such page below the `< 100 words` validity check — burning a quality
  retry and a full rewrite each. CJK and kana characters are now counted
  individually. English counts are unchanged.
- Aligned two stale in-code config fallbacks with their shipped defaults:
  `decompose_threshold` (5 → 7) and `consolidation_similarity_threshold`
  (0.70 → 0.55). Unreachable in production since `load_config` always merges
  over `DEFAULT_CONFIG`; the defaults themselves are unchanged.

### Removed

- **Config keys that were never implemented.** Each had zero readers, so
  setting one did nothing:
  - `github_pages.*` — deploy is a static export to `<site_dir>/out/`; there is
    no gh-pages path
  - `chatbot.answer.rate_limits.*` and `chatbot.embeddings.rate_limits.*` —
    rate limiting is real but wired only for `llm.rate_limits`, so these never
    affected chatbot requests. `llm.rate_limits` is unchanged.
  - `chatbot.vector_store.kind` — FAISS is hardcoded
  - `chatbot.retrieval.deep_research_chunk_chars` / `_top_k` — orphans from an
    earlier retrieval shape
  - `include_feature_pages` — its two siblings are live; this one never was
  - `compatibility.deprecated_version_warning.minimum_version` /
    `.upgrade_command` — the check compares major versions in code and
    hardcodes its own remedy text

  Existing `.deepdoc.yaml` files are unaffected: the keys are ignored rather
  than rejected, and nothing reads them. They can be deleted by hand.

### Changed

- Brand colours are written only to `deepdoc.config.json` and injected into
  `<head>` at request time; they are no longer baked into `app/globals.css`.
  This removes a duplicate source of truth and means a colour change applies on
  `deepdoc serve` without regenerating any Markdown.
- `_ensure_node_modules` reinstalls when `package.json` content changes, tracked
  via a `node_modules/.deepdoc-pkg-sha` stamp rather than mtime.

## [0.5.5] - 2026-08-30

### Added
- **Safe generated-output defaults and ownership-aware cleanup.** New projects write generated Markdown to `deepdoc-docs/` and the Next.js scaffold to `deepdoc-site/`. DeepDoc now classifies exact generated paths, refuses tracked or unmanaged output/site collisions before writing, and makes `--clean` remove only DeepDoc-owned artifacts rather than recursively deleting an entire configured directory.
- **One-run output overrides.** `deepdoc generate --docs PATH --site PATH` selects safe repository-relative output roots for a single generation without mutating `.deepdoc.yaml`; explicit overrides still refuse authored or unmanaged collisions.
- **Evidence-safe authored documentation intake.** Existing authored docs are classified before they enter evidence, while DeepDoc/DeepWiki exports, generated references, and built docs sites remain inventoried but cannot become factual generation context.
- **Universal repository evidence foundation.** DeepDoc now carries a repository model, persistent SQLite symbol/index store, content-addressed source storage, explicit unsupported-language inventory, and 50K-file scale validation.
- **Java and Rust parser support.** Java and Rust files receive structured symbol extraction; Java additionally has AST-backed call extraction.
- **Fail-closed runtime evidence.** Python, JS/TS/Vue, PHP/Laravel, and Go runtime facts now require parser-backed API/binding proof, bounded dispatch identities, and product/document-role eligibility. Documentation examples, AI exports, generated references, and built sites cannot create runtime facts.
- **Evidence provenance and reader citations.** Claim validity now directly controls page/ledger quality state; source citations are reader-visible, commit-pinned when a known GitHub commit is available, and safe around frontmatter and code fences.
- **Hierarchical site navigation.** Parent-child pages render recursively and retain parent reachability after incremental cleanup.
- **Product regression and benchmark gates.** Adversarial/framework benchmark coverage and a FastAPI-shaped output-safety product gate are included, with an optional shallow real-FastAPI smoke verifier.

### Fixed
- **`generate --clean` could delete repository-owned documentation and site content.** Output and site roots are now validated before generation, cleaning, deployment, and site building; configured `site_dir` is honored across the builder, OpenAPI staging, serve, deploy, and update paths.
- **Modified generated pages could still be removed by legacy frontmatter adoption.** A changed hash in the ownership manifest now preserves the file, even if it still has DeepDoc provenance fields.
- **Output migration could leave a generate/update run bound to the old unsafe directory.** Generate and update now rebind their output paths and manifests after safety migration.
- **Runtime examples could become production architecture facts.** Runtime discovery now excludes all document roles before parser/runtime analysis, including when callers use the public runtime API without supplying precomputed roles.
- **Runtime proof boundaries could accept transitive mutation, stale Go scheduler, and closure-callback false positives.** JS mutation effects propagate through proven invocations, Go scheduler links use receiver provenance identity, and Laravel schedule proof revokes by-reference callback bindings.

## [0.5.4] - 2026-08-25

### Added
- **Deterministic semantic refinement of planning-unit boundaries (Slice B).** A file left in the fallback "core" unit by service-name grouping can now be conservatively adopted into the named unit it actually belongs to, using call-graph, topology-cluster, endpoint-bundle, and runtime-task affinity as independent signals against a fixed-weight/margin threshold. Files with an explicit `file_services` assignment or marked foundational (e.g. shared topology dependencies) never move, regardless of affinity score.
- **Bounded cross-unit boundary context in planning prompts.** Each planning unit's CLASSIFY prompt can now include a `cross_unit_context` section — bounded, path-free `BoundaryStub`s (slug/direction/aggregate counts/evidence kinds only) describing related cross-service work, recomputed fresh on every retry-split, so a unit can be aware of adjacent services without any remote file path or title ever entering its local prompt.

### Fixed
- **Boundary-refinement evidence could leak a remote service's file paths into a local unit's prompt.** `EndpointBundle.evidence` and `RuntimeTask.producer_files` kept their full unfiltered lists in `make_sub_scan()`, and flow labels were derived from arbitrary upstream `FlowCandidate` titles (sometimes a slugified file path) that no character-level sanitizer could reliably distinguish from a real identifier. Nested evidence lists are now trimmed to the unit's own files, and `BoundaryStub.flow_labels` — along with its sanitizer — was removed outright; flow co-occurrence now only contributes to the aggregate "flow" evidence kind and its score.
- **A service literally named "core" could seize the fallback unclaimed-files slot and have its own anchored files redistributed away.** The unclaimed group is now identified by a structural `PlanningUnit.unclaimed` flag (preserved across split children) instead of a slug comparison against `"core"`. An unclaimed unit that refinement resolves down to zero files is now dropped instead of still being planned (which reserved a page budget and spent three real LLM calls on an empty sub-scan).
- **Flow-based affinity signals were always dead in production.** Flow candidates were only ever built inside the global plan stage, which runs after every unit is already planned — so `scan.flow_candidates` was empty during refinement. Flow candidates are now built once in `plan_docs()` before boundary refinement runs.
- **Topology cluster co-membership could move a file on weak evidence.** `topology.py` assigns any leftover file to its best-guess cluster, and ties are broken by picking the single biggest cluster with no correctness signal attached. Its affinity weight is now below the minimum acceptance threshold, so it can only corroborate another signal, never justify a move on its own.
- **The CLASSIFY prompt's bounded cross-unit context could get starved by unbounded optional sections filling the budget first.** `fit_prompt_sections` fills optional sections greedily in list order; `cross_unit_context` is now ordered first among them, since (unlike the other, in-principle-unbounded sections) it's the one section with a fixed small cap.
- **Unit membership changes now bump `ENGINE_FINGERPRINT`**, forcing a full replan instead of reusing a plan/ledger computed under the old core-file assignment.
- **Redundant call-graph serialization.** `CallGraph.serialize()` re-materialized a full edge/relation dict once per unit, per coarse unit, and per retry-split against the same scan. `local_call_edges` is now derived once in `plan_docs()` and threaded through instead.

## [0.5.3] - 2026-08-25

### Added
- **Bounded per-service planning units for large multi-service repos.** Monorepos with several distinct services no longer have to fit one whole-repo required inventory (CLASSIFY/PROPOSE/ASSIGN) into a single model budget. `deepdoc/planner/partitioning.py` groups files by detected service into deterministic `PlanningUnit`s, `bound_planning_unit()` recursively splits any unit that fails an exact-token acceptance gate (real tokenizer count against the real rendered prompt, not a file-count guess) until every part fits, and a unit that still can't be split (a single indivisible oversized file) is marked `coarse` and gets a deterministic placeholder page instead of an LLM call it's guaranteed to overflow. Repos with zero or one meaningful service plan exactly as before — same scan object, no prefixing, no merge.
- **Global bucket injection now runs once after merge, not once per service.** Start Here, glossary, setup, debug, and database/runtime/interface buckets used to get duplicated per planning unit on multi-service repos. `_apply_global_plan_stage()` now runs exactly once against the merged plan and the full repo scan, so a multi-service repo gets one consolidated global set instead of one per service.
- **Deterministic merge across planning units.** `deepdoc/planner/merge.py` namespaces every non-introduction bucket under its unit's slug (so two services proposing the same local slug, like `auth`, never collide), rewrites `depends_on`/`parent_slug`/nav references through the same slug map, keeps one global introduction, and unions skipped/orphaned files — validated by `validate_plan_contract()` before it's used.
- **Scan coverage and unsupported-language warnings in the CLI.** `deepdoc generate`/`update` now warn when a repo contains known-but-unparsed languages (`.java`, `.rs`, `.cs`, ...) and print a documented-vs-orphaned/skipped coverage panel right after planning, built from the existing plan and scan data — no extra scanning, just visibility into what silently didn't make it into the docs.
- **Size/binary/generated-file scan guards.** Oversized, binary, and generated source files are now skipped during scan (`scan.max_source_bytes` config) instead of being read into evidence and diluting the token budget.
- **Conservative capability fallback for unknown LLM models.** An unrecognized model alias (custom Azure/self-hosted deployments LiteLLM has no metadata for) no longer hard-fails at client construction. It now falls back to a loud, conservative default (128k context / 16k output reserve) with a `RuntimeWarning`, and `deepdoc init` bakes the resolved default into `.deepdoc.yaml` so it's explicit and editable. Explicit `context_window_tokens`/`output_reserve_tokens`/`base_model` config still wins and silences the warning.
- **Clear CLI error for empty or unsupported-only repos.** Pointing `generate` at an empty directory, or one with only unsupported languages (e.g. a lone `.java` file), now raises a `click.ClickException` naming the supported languages instead of failing later with an opaque plan-contract error.

### Fixed
- **`fit_prompt_sections()` could still exceed the token budget it was supposed to guarantee.** Per-record token estimates are additive, but the real tokenizer recount after joining records isn't (separator/line overhead grows with record count), so the post-loop recount could report an over-budget total without re-trimming. It now trims accepted records from the end (using already-computed per-record counts, no re-render per drop) until the recount is back under budget.
- **Global bucket slugs could collide across monorepo modules.** Two modules independently proposing the same top-level slug (e.g. both calling it `auth`) previously hard-aborted `validate_plan_contract`. Slugs are now globally deduplicated right after merge and before nav shaping, same as the existing endpoint-family dedup.
- **Route dedup kept both claims when two framework detectors matched the same physical route.** A false-positive match (e.g. Flask-style) and the real framework's route (e.g. Django) could both survive `dedupe_endpoints`. Conflicting claims sharing method+line+file are now arbitrated by `FRAMEWORK_PRIORITIES`, keeping only the highest-priority one.
- **NestJS global route prefixes and Laravel fluent route groups weren't composed into the final path.** `app.setGlobalPrefix(...)` is now composed into every handler path when exactly one unambiguous prefix call exists repo-wide, and Laravel's `Route::prefix('x')->group(fn)` fluent style is now recognized alongside the existing array-style `Route::group(['prefix' => 'x'], fn)`.
- **FastAPI phantom endpoints from unrelated decorator calls.** The `@obj.(get|post|...)(...)` decorator regex could match unrelated calls like `@mock.patch("myapp.services.billing.charge")` in any file that also uses FastAPI, emitting a phantom endpoint whose "path" was actually an import string. Decorator matches whose resolved path doesn't start with `/` are now rejected at detection time. Published (non-phantom) endpoints are also now the authoritative source for planner exclusions, evidence indexing, and OpenAPI ownership — raw detected endpoints remain available for diagnostics only.
- **Multi-unit planning could reuse a stale single-unit plan/ledger after an engine upgrade, and could silently drop root-level source files from per-unit evidence.** The planning-engine fingerprint is now bumped whenever merge/namespacing semantics change, forcing a full replan instead of reusing incompatible cached state; and the per-unit file-tree projection now correctly matches files stored under the scan's root (`"."`) directory instead of dropping them.
- **`max_pages` smaller than the number of planning units crashed with a raw traceback.** `_allocate_page_budgets()` now raises a `click.ClickException` naming the shortfall instead of an unhandled `ValueError`.
- **Phase-2 giant-file and integration-normalization LLM prompts weren't budget-fit.** `cluster_giant_file()` sent one unbounded symbol inventory straight to the LLM, and integration normalization capped candidates at a fixed `[:80]` regardless of the model's real context window. Both now go through `fit_prompt_sections()`, so oversized inputs drop records from the end (same prefix-truncation semantics) and print an omitted-count message instead of silently truncating or overflowing.

## [0.5.2] - 2026-07-25

### Fixed
- **Generated sites could fail to build when the documented repo is itself a JS/Next.js project with its own `postcss.config.js`/`tailwind.config.*`.** Next.js's PostCSS loader searches upward through parent directories for a config file, so it could pick up the target repo's own Tailwind config instead of the generated site's — crashing with `Cannot find module 'tailwindcss'` since the generated site never depends on it. The Next.js template now ships its own minimal `postcss.config.mjs`, which always shadows any ancestor config.
- **`deepdoc deploy` silently reported success even when `next build` failed.** It printed "Build failed." but still exited 0, hiding the real error behind a much less useful downstream "site/out/ was not produced" message. It now raises properly on a failed build.

## [0.5.1] - 2026-07-24

### Added
- **Full FastAPI framework support.** DeepDoc can now accurately parse FastAPI codebases, including `add_api_route` declarations and cross-file router resolution. 

## [0.5.0] - 2026-07-19

### Added

- **LiteLLM-first model capability resolution.** DeepDoc now has one local,
  provider-neutral capability and token-budget layer. Explicit model limits win;
  known models resolve from LiteLLM metadata; custom aliases require a known
  `base_model` or explicit context instead of receiving a guessed limit.
- **Planner token fitting.** Classify, propose, assign, and decomposition prompts
  now preserve complete required inventories and fit optional records into the
  resolved model token envelope, replacing raw planner character slices and the
  previous 50-endpoint formatter cap.
- **Complete page prompt fitting.** Active V2 page generation now token-fits the
  final request, including templates, required evidence, OpenAPI, sitemap links,
  and retry instructions. Omitted supplemental contexts are exposed in page
  provenance instead of causing a late approximate context failure.
- **Chatbot answer prompt fitting.** Answer, continuation, reranker, and
  correction requests now use the selected answer model's local LiteLLM
  capability envelope. Retrieval fan-out remains bounded separately, and local
  capacity failures are reported clearly before a provider request.
- **Deep-research prompt fitting.** Research decomposition, initial evidence,
  ReAct turns, and synthesis now use the answer-model token envelope. Required
  transcript and research findings cannot be silently dropped on context limits.
- **Embedding capability profiles.** Local FastEmbed and hosted LiteLLM
  embeddings now resolve input capacity separately from completion models. Index
  records are fitted before persistence so vector text, lexical text, hashes, and
  IDs agree; capacity-policy changes trigger safe corpus rebuilds.
- **Automatic capability defaults.** New configurations now resolve model context
  and output reservation locally from LiteLLM by default. Existing integer
  overrides remain supported, while unknown custom aliases require a base-model
  or explicit capability declaration.
- **Local pipeline performance telemetry.** `deepdoc generate` and
  `deepdoc update` now record sanitized phase timings, LLM latency/token usage,
  retry backoff, evidence size, page-write bytes, and chatbot indexing stages in
  a rotating `.deepdoc/performance/runs.jsonl` history. The new
  `deepdoc performance` command renders the latest phase and model breakdown.
- **Scan subphase visibility.** Performance records now distinguish file
  walking, source/document reads, parsing, framework and endpoint detection,
  route resolution, scanner families, call graph, topology, and flow work, with
  source-file and byte counters.
- **Single-scan smart updates.** Semantic endpoint classification now carries
  its current repository scan into incremental generation or targeted planning,
  avoiding a second complete scan in the common endpoint-aware update path.
- **Dependency-scoped update scans.** Safe modifications to existing source
  files now restrict collection, reads, parsing, and endpoint detection to
  affected bucket and route dependencies. Unaffected cached endpoints and scan
  metadata are retained, while structural, configuration, artifact, Django, or
  otherwise uncertain changes visibly fall back to one complete scan.
- **Incremental chatbot corpus writes.** Update runs now load each corpus once
  and skip healthy corpora without effective mutations. Touched corpora retain
  complete JSONL/vector/FAISS/FTS replacement, while stronger FAISS and FTS
  health checks preserve interrupted-write recovery.
- **Content-addressed source archive.** Chatbot source evidence now uses one
  transactional SQLite store with independently compressed SHA-256 blobs, so a
  one-file update no longer decompresses and recompresses every source. Existing
  gzip archives migrate automatically on the first update.
- **Topology-safe planner assignment.** Files with one proposal candidate and
  an exact topology-cluster match are assigned deterministically before the
  serial ASSIGN request. Ambiguous and special files remain model-owned, and the
  existing full deterministic fallback remains unchanged.
- **Deterministic parallel source scanning.** Source reads, hashing, framework
  detection, parsing, and endpoint detection now use bounded workers with stable
  path-order merges. Repository-level route resolution remains serial after the
  complete content map is available.
- **Shared generation evidence indexes.** Module resolution, helper symbols,
  source lines, and symbol boundaries are indexed once per generation engine
  instead of being rebuilt and rescanned for every documentation bucket.
- **Shared scan hashes and bounded manifest checkpoints.** Generation now reuses
  hashes computed during scanning for staleness, manifest, and ledger updates;
  manifests track every owning doc page, write atomically, and checkpoint every
  10 pages or 15 seconds instead of rereading sources and rewriting per page.
- **Rolling page generation.** A single bounded executor now serves the entire
  page plan, allowing free workers to take the next page without waiting for a
  fixed batch's slowest request; result order remains deterministic.
- **Provider-neutral request limiting.** Documentation LLM calls now share
  configurable concurrency, rolling RPM and estimated TPM limits plus adaptive
  `429`/`Retry-After` cooldown. Interactive `deepdoc init` displays defaults;
  non-interactive setup uses safe defaults or explicit flags without blocking.

### Fixed

- **Scoped chatbot recovery preserves complete corpora.** A scoped smart update
  now performs one complete scan before replacing an unhealthy source-backed
  corpus, preventing unaffected indexed records from being dropped.
- **LLM output truncation is explicit.** `llm.max_tokens: null` now omits the
  provider cap instead of imposing the 16K context reserve, and provider
  `finish_reason="length"` responses raise a clear configuration error rather
  than silently falling back to a degraded planner result.
- **Generated Next.js sites compile with current Mermaid types.** The Mermaid
  runner now selects `HTMLElement` nodes explicitly before passing them to
  `mermaid.run()`, and table-of-contents extraction no longer requires an
  ES2018-only regular-expression flag. The Fumadocs root page tree also omits
  the obsolete `$ref` property rejected by current types.
- **Never-grounded artifact hints no longer cause permanent stale loops.** A
  missing tracked path now invalidates a page only when the generation ledger
  proves that path existed previously.
- **Interrupted generation with shared source files now resumes safely.** A new
  source hash resets manifest ownership to pages actually completed at that
  hash; staleness checks require the current page ownership and output file, so
  unfinished pages cannot be skipped after a checkpointed sibling finishes.
- **Context-window configuration now controls generation.** All evidence
  categories share one context-derived budget, raw source is bounded within it,
  output space is reserved, final draft/retry prompts receive a local preflight,
  and generated frontmatter identifies trimmed categories instead of silently
  overflowing a smaller provider context.

## [0.4.2] - 2026-06-23

### Fixed

- **Falcon class-based routes now detect inherited HTTP methods.** `find_falcon_responders` recurses into same-file base classes, so `class UserResource(BaseResource)` correctly picks up `on_get`/`on_delete` methods defined only in the base class. An `_visited` frozenset prevents infinite loops in diamond-inheritance edge cases.

### Improved

- **Topology: import-indegree foundational detection.** Heavily-imported files like `models.py`, `constants.py`, and `exceptions.py` are now correctly flagged as foundational even when they have few call-graph edges. The new `_build_import_maps` helper resolves raw import strings to repo file paths and augments the call indegree used for foundational detection.
- **Topology: import edges in orphan cluster assignment.** Unassigned files that only import from a cluster (without direct call edges) now score against that cluster at 0.5 weight, reducing coin-flip placements into the largest cluster.
- **Topology: cross-edge density as a cluster merge signal.** Two clusters with heavy inter-cluster call traffic now merge even when their file Jaccard is below the 0.60 threshold. The new `_CROSS_EDGE_DENSITY = 0.35` constant controls the cutoff, preventing tightly coupled micro-clusters from producing separate doc pages.

## [0.4.1] - 2026-06-15

### Fixed

- **Mermaid diagrams now render in the generated site.** Replaced the unreliable CDN `type="module"` script (which never re-fires on Next.js client-side navigation) with a `MermaidRunner` React client component that re-runs `mermaid.run()` on every route change via `usePathname`. `mermaid` is now an explicit npm dependency (`^11.4.1`) in the site template.
- **Mermaid syntax errors caused by backticks in node labels.** Mermaid 11+ treats backtick-delimited text inside node labels as its own markdown string syntax, breaking diagrams with LLM-generated file citations like `` ["foo() (`bar.py:10`)"] ``. The post-processor now strips backticks from all double-quoted string tokens inside mermaid blocks before saving.
- **`/ask` page: `file_inventory` crash.** `file_inventory` items from the backend are dicts with a `file_path` key, not raw strings. The frontend was calling `.split('/')` on an object, causing a runtime TypeError.
- **`/ask` page: deep research progress bar now fills forward.** The animated bar no longer dances left-right; it fills progressively based on research milestones (`start` → 8%, `decompose` → 18%, each `step_done` → up to 82%, `synthesise_start` → 88%, `done` → 100%) with a smooth CSS transition.

### Changed

- **`/ask` page: full trace data surfaced in right pane.** `tool_call` trace events now show the actual action and file path (e.g. `read deepdoc/chatbot/service.py`); `decompose` events expand into the sub-question list; `step_done` events list files found per step. Previously all trace fields beyond `phase` and `message` were discarded.
- **`/ask` page: right pane uses compact clickable file rows instead of inline code cards.** Each evidence item is a single row (file name, directory, line number). Clicking opens a full dark code modal with the complete snippet — no truncation. `file_inventory` (all files researched) appears as an "Also researched" list below evidence.
- **`/ask` page: redesigned to match DeepWiki aesthetic.** Question renders as an `<h1>` heading. Warm-gray OKLCH palette throughout. Shimmer skeleton loading. Dark charcoal send button. Trace moved to right pane during deep research, replaced by file rows when done.

---

## [0.4.0] - 2026-06-15

### Changed

- **Site builder migrated from MkDocs to Next.js + Fumadocs.** Generated docs now run on a Next.js 15 + Fumadocs shell that reads plain `.md` files at runtime via remark/rehype — no MDX compile step, so LLM-generated content with `{`, `<`, or unbalanced fences can never crash a build. `deepdoc serve` runs `next dev`; `deepdoc deploy` runs `next build` and exports to `site/out/`. Requires Node ≥ 18.
- **Chatbot `/ask` workspace redesigned.** Two-pane layout: left pane streams the answer with deep-research trace inline (trace disappears when done); right pane shows sources and references for both fast and deep mode. Ask bar is a centred card matching the docs content width.
- **Bottom-fixed ask bar.** Replaces the FAB popup with a floating input bar that sits precisely over the docs content area using Fumadocs CSS layout variables, collapsing correctly on mobile.
- **Sidebar footer.** Commit SHA and generation date appear at the bottom of the docs sidebar.
- **Chatbot response length now matches question intent.** Greetings and small-talk get a 1–3 sentence reply; technical questions remain thorough with full code and evidence citations.

---

## Pre-release history

> Versions below were internal iterations before public release. Kept for reference.

## [3.3.1] - 2026-06-11

### Fixed

- **Removed suggestion pills from quick-ask popup dock.** Deleted the `SUGGESTED` array of example questions and all associated rendering, click handler, and CSS. Textarea placeholder changed to neutral text.
- **Research steps panel now auto-collapses when deep research is done** (on SSE `done` phase, not at `finish`). Previously the expanded trace stayed open until the full answer finished streaming, hiding the answer below it. Now the panel collapses as soon as research signals completion, giving the answer full viewport space.

## [3.3.0] - 2026-06-11

### Fixed

- **`_LAST` nav pins now work without a topology map.** Bumped Testing/CI-CD/Supporting Material values from 57-59 to 997-999 so they always sort last even when no call graph data exists. Previously they sorted before unclassified fallback sections, putting Testing right after Start Here in repos without topology data.

### Changed

- **Nav ordering driven purely by topology depth.** Removed `_compute_section_tier()` (hardcoded bucket-type overrides) and `_SECTION_PRIORITY` from site builder (re-sorted after planner). Site builder now preserves planner's topology-driven `_order`. LLM-proposed sections land at their correct depth position instead of hash order.
- **Dead code cleanup.** Removed unused `_section_rank()` from `heuristics.py` and `mkdocs_builder.py`.

### Tests

- **Added `test_section_sort_key_orders_by_topology_depth`** — end-to-end topology-depth ordering with clusters at depths 0, 2, 5.

## [3.2.0] - 2026-06-10

### Features

- **Client-side conversation thread on `/ask`.** Each question appends a `.dda-turn` section (question header + optional research trace + answer body) to the panel — nothing is replaced on follow-up, so the entire Q/A history stays scrollable. Turns (capped at 20) and the latest sidebar sources persist to `sessionStorage` (per-tab, namespaced by `window.location.pathname`, never sent to the server) and are restored automatically on page reload. The "New" button clears both in-memory state and storage. Auto-scroll sticks to the bottom while streaming and detaches when the user scrolls more than 140 px above the fold. The last ~10 turns are threaded to the backend as `history` context on follow-up questions.

### Changed

- **Answer rendering rebuilt on vendored markdown-it + highlight.js.** Answers are now proper Markdown — links, ordered/unordered lists, tables, blockquotes, and fenced code blocks with syntax highlighting — using offline-bundled libs (`deepdoc/site/builder/vendor/`). No CDN or network access at render time. The `fence` rule emits `.dda-code-wrap` cards with a language label and a one-click copy button; `html: false` ensures raw HTML in answers is escaped (XSS-safe). Streaming renders are throttled to ~80 ms so the parser never runs per-token; the final syntax-highlighted pass runs once at stream end.
- **SPA-aware FAB lifecycle.** The quick-ask FAB now subscribes to Material's `document$` observable and calls `sync()` on every navigation — `build()` re-injects the FAB on docs pages (idempotent), `teardown()` removes it on `/ask`. Previously the FAB disappeared after navigating `/ask → back` via `navigation.instant` (which does not re-run `extra_javascript`) and required a hard refresh to recover.
- **Centered quick-ask popup.** `#dd-popup` is now centered horizontally at the bottom of the viewport (`left: 50%` / `translateX(-50%)`, `transform-origin: center bottom`) instead of anchored to the bottom-right corner.
- **Compact dock with proper radiogroup ARIA.** The floating dock was tightened to a single header row; the Fast / Deep Research mode selector is now a `role="radiogroup"` of `role="radio"` / `aria-checked` pills instead of the old tablist/aria-selected markup.
- **WCAG AA muted color.** Muted text now uses Material's `--md-default-fg-color--light` (opaque `#6e6e73` fallback) instead of `rgba(0,0,0,.5)`, which failed contrast in light mode.

## [3.1.0] - 2026-06-08

### Features

- **MkDocs-native chatbot widget + `/ask` answer workspace.** Delivers the in-site chat experience promised as a follow-up in 2.4.0 — a self-contained vanilla-JS floating "dock" injected on every page plus a full-page `/ask` workspace, generated directly into the MkDocs Material site (no Node/Next.js). Submitting a question opens `/ask/?q=…&mode=fast|deep`; answers stream over SSE with inline **Source evidence** cards (click to open a dark code modal with the snippet, line range, language, and symbol tags) and a **Read next** doc list. In **Deep Research** mode the page also shows a collapsible **Research steps** panel that traces the agent's decompose → retrieve → tool-call → synthesise timeline, and a collapsible **Files explored** list from the run's file inventory. Scaffolded only when `chatbot.enabled` is true.
- **`search` tool in the deep-research agent loop.** `DeepResearcher` now runs semantic FAISS `search` alongside `read_file` and `grep` inside its ReAct loop.
- **`[site]` install extra.** `pip install "deepdoc[site]"` pulls MkDocs Material + pymdown-extensions + the Swagger UI plugin, so previewing/deploying the generated site no longer needs a separate manual install.

### Changed

- **Chatbot query surface collapsed from three modes to two — `fast` and `deep`.** `POST /query` is a single-pass FAISS answer; `POST /deep` is the agentic ReAct researcher. Routes, service, config, and scaffold were simplified accordingly (`routes.py` shed ~100 lines).
- **`/ask` workspace hardened against MkDocs `navigation.instant`.** The page's chrome-hiding `dd-ask-page` body class is now toggled per-navigation via Material's `document$` instead of a one-shot add, so clicking a source no longer lands on an unstyled docs page until a manual refresh.
- **Tighter, correct answer rendering.** The in-answer Markdown renderer is now block-aware (consecutive bullets share one `<ul>`, paragraphs wrap in `<p>`, no stray `<br>` around block elements), fixing runaway vertical whitespace; the fast/deep toggle now syncs `?mode=` into the URL; and the `/ask` visual scale (title, radii, shadows, padding) was tightened.
- **Answer sidebar surfaces more of the retrieval payload** — folds in `relationship`/`live-fallback` code citations and `repo-doc`/`doc` references that were previously computed but dropped. `confidence` and internal `diagnostics` are intentionally not shown.

### Removed

- **Dropped the MDX-only post-processors** left over from the Fumadocs era (`post_processors.py` shed ~96 lines) — CommonMark output needs no JSX/brace escaping. Completes the MkDocs migration cleanup begun in 2.4.0.

## [3.0.0] - 2026-05-30

### 🎉 First Stable Release

After 2 major pre-release iterations and months of production testing, DeepDoc v3.0.0 is the **first stable release**.

#### Changed

- **Version bump from 2.4.0 → 3.0.0** — signals API stability and production readiness. No breaking config or pipeline changes from v2.4.0.
- **All web marketing pages updated** — hero badges, pipeline descriptions, and feature copy now reference v3.0 with stable-release messaging.
- **README.md cleansed of Node.js references** — `node --version` verification replaced with `pip show mkdocs-material`; `actions/setup-node` steps removed from CI workflow examples.

## [2.4.0] - 2026-05-29

### Changed

- **Site generator migrated from Fumadocs (Next.js/MDX) to MkDocs Material (pure Python).** Generated pages are now plain CommonMark `.md` rendered server-side — there is no JSX/MDX compile step, so a page can never fail to build. This removes the entire class of MDX brace/JSX escaping failures and eliminates the Node.js/npm dependency for previewing and deploying docs.
  - `deepdoc serve` now runs `mkdocs serve`; `deepdoc deploy` runs `mkdocs build` and exports static HTML to `site/out/`. Both require `pip install mkdocs-material` (and `mkdocs-swagger-ui-tag` when an OpenAPI spec is present) instead of Node.js.
  - The LLM now emits MkDocs Material **pymdownx Blocks** syntax (`/// note`, `/// tab | …`, `/// details | …`) and grid-cards HTML, taught uniformly across `system.py`, `page_types.py`, and `bucket_types.py`. The previously split-brained prompts (some teaching `:::` remark-directives, others raw `<Steps>`/`<Cards>`/`<Callout>` JSX) are unified.
  - New canonical builder `deepdoc/site/builder/mkdocs_builder.py` (`build_mkdocs_from_plan`) writes `site/mkdocs.yml` (Material theme + Mermaid superfence), a brand stylesheet, the landing page (grid cards), and consolidates OpenAPI into a single `docs/api.md` Swagger UI page. `site_dir: out` avoids colliding with deepdoc's `site/` directory.
  - Internal `/slug` links are rewritten to MkDocs-relative form (`/` → `index.md`, `/auth` → `auth.md`) by `repair_internal_doc_links` (single owner); the changelog page, consistency "See also" callouts, and short/stub-page notices all emit MkDocs syntax.

### Removed

- Deleted the Fumadocs/Next.js scaffold: `scaffold_files.py`, `chatbot_components.py`, `templates.py`, and the `engine.py` builder. The chatbot UI is no longer part of the generated site scaffold (the chatbot backend still runs via `deepdoc serve`); a MkDocs-native chatbot widget is planned as a follow-up.
- Removed MDX-only post-processors (`escape_mdx_angle_hazards`, `normalize_fumadocs_directives`, `fix_leaf_card_directives`) — CommonMark needs no JSX escaping — and vestigial MDX compile-gate ledger fields.

## [2.3.6] - 2026-05-29

### Features

- **Symbol-level evidence packs** — `EvidenceAssembler._build_source_context` now applies a focused "Tier 0.5" extraction for Tier 1 files (≤500 lines) when a bucket's `owned_symbols` is set and more than half the file's symbols are unowned. Only the owned symbol bodies + the file header (imports, module preamble) are sent to the LLM instead of the full file. Uses `Symbol.end_line` when available, falls back to next-symbol boundary inference. Consistent with the existing Tier 3 (`_extract_key_sections`) narrowing behaviour.

- **Cross-bucket consistency pass** — A single post-generation LLM call now runs after all pages are generated. It receives compact per-page summaries (slug, title, type, H2 headings) and returns cross-linking gaps — pages that discuss concepts documented elsewhere but have no link to them. For each gap, a `:::note[See also]` callout is appended to the source page if the target slug is not already linked. Skips gracefully on LLM failure and on already-linked pages. Controlled by `consistency_pass: true/false` in config (default on).

## [2.3.5] - 2026-05-29

### Bug Fixes

- **Bare language marker repair** — `fix_bare_language_markers` in `post_processors.py` detects when the LLM appends `:typescript` / `:json` / etc. directly to a sentence instead of opening a proper ` ```typescript ` fence, and inserts the correct fence. Without this, code content following the marker sits in free MDX body and causes acorn parse errors.

## [2.3.4] - 2026-05-29

### Bug Fixes

- **Bare mermaid fence repair** — `fix_bare_mermaid_fences` in `post_processors.py` detects when the LLM writes `mermaid` as a bare paragraph instead of opening a ` ```mermaid ` fence, and inserts the correct fence. Without this, `{node}` labels inside diagrams leak into free MDX body and cause acorn parse errors.
- **Leaf card directive fix** — `fix_leaf_card_directives` converts LLM-generated `::card{...}\nCONTENT\n::` blocks to `:::card{...}\nCONTENT\n:::` container directives that the fumadocs remark plugin actually understands. Previously the standalone `::` close markers rendered as visible text on the page.

## [2.3.3] - 2026-05-29

### Bug Fixes

- **Fumadocs directive normalization** — `normalize_fumadocs_directives` in `post_processors.py` maps LLM shorthand callout names (`:::warn`, `:::error`, `:::success`, etc.) to the valid fumadocs set (`:::warning`, `:::danger`, `:::tip`). Previously these rendered as raw text instead of styled callout boxes.
- **Frontmatter description cleanup** — `fix_frontmatter_description` strips trailing `::` / `:::` artefacts from the YAML `description:` field that the remark-directive plugin partially parses, corrupting the nav sidebar descriptions.
- **Mermaid error boundary silent fallback** — `MermaidErrorBoundary` in scaffold now returns `null` for broken diagrams instead of a visible error `<pre>` block, keeping pages noise-free. Source-level mermaid fixes (`_fix_mermaid_diagram`) remain in place as the primary guard.

## [2.3.2] - 2026-05-28

### Bug Fixes

- **Mermaid error boundary** — `components/mdx/mermaid.tsx` scaffold now wraps the diagram renderer in a React error boundary. Invalid Mermaid syntax generated by the LLM (e.g. malformed edge labels) shows a `[diagram parse error]` message instead of crashing the entire page.

## [2.3.1] - 2026-05-28

### Bug Fixes

- **Shiki language whitelist** — `normalize_code_fence_languages` in `post_processors.py` now falls back to `plaintext` for any code fence language not included in Shiki's default bundle (e.g. `promql`, `hql`, `cel`). Previously these caused `ShikiError` build failures during `next build`.
- **`DocsPage` prev/next props removed** — scaffold template no longer passes `prev`/`next` props that were removed in recent fumadocs releases, fixing TypeScript compile errors on fresh site builds.

## [2.3.0] - 2026-05-27

DeepDoc 2.3.0 is an internal quality and architecture release: the Node.js MDX compile gate subprocess is replaced by inline Python validation, validator checks are demoted to warnings so generation never stalls on stylistic issues, and the marketing site ships a full design-system refresh.

### Changed

#### Generator
- **MDX compile gate removed** — the external Node.js subprocess (`mdx_validator/validate.mjs`) that validated generated MDX is replaced by inline Python-side validation. Generation no longer requires a Node.js process at validation time, eliminating subprocess startup overhead and environment-dependency issues on Node-less machines.
- **Validator check demotions** — most validation checks are now **warning-only** and no longer trigger Step 6 / Step 6.5 retries. Hard-fails remain only for: truncated output (`word_count < 100`), leaked placeholders (`placeholder_sections`), and hallucinated file paths (`_check_hallucinated_paths`). All other checks — missing sections, low file coverage, out-of-evidence refs, hallucinated symbols, unmatched routes, flow grounding, contract concepts, runtime entities, config keys, integration grounding — log warnings and are recorded in `generation_quality.json` but do not block the page. See `docs/validator_demotions.md` for per-check rationale.

#### Chatbot
- **Shared constants centralised** — `chatbot/constants.py` introduced as the single source of truth for shared string literals (chunk types, corpus names, field keys) used across `indexer.py`, `retrieval_mixin.py`, `answer_mixin.py`, and `service.py`.
- **Retrieval and answer cleanup** — `retrieval_mixin.py` and `answer_mixin.py` updated for the new constants module; dead code and redundant type checks removed across `linking.py`, `live_fallback_mixin.py`, `docs_summary.py`, and `settings.py`.

#### Planner
- **Topology and refinement updates** — `topology.py` cluster-merging and `bucket_refinement.py` decomposition logic updated for consistency with the new validator contract; `nav_shaping.py` and `common.py` minor cleanups.
- **Public API tightened** — `planner/__init__.py` exports trimmed to the canonical public surface; internal helpers no longer exported.

#### Legacy module removal
- `deepdoc/_legacy_types.py` deleted — all callers use `v2_models.py` directly.
- `deepdoc/prompts_v2.py` re-export facade deleted — callers import from `deepdoc/prompts/` directly.
- `deepdoc/generator/mdx_validator/` Node.js shim deleted.

#### Site builder
- `scaffold_files.py`, `mdx_utils.py`, `engine.py`, and `templates.py` updated for the removed compile-gate and new generator API surface.

### Web

- **Complete marketing site redesign** — new design system: DM Serif Display + DM Sans + JetBrains Mono + Dancing Script cursive wordmark. Chartreuse `#C2FF4D` accent replacing old cyan. Aurora gradient hero background. Typewriter terminal animation. Upward-drifting code-fragment canvas on the CTA. Light/dark mode toggle with no-flash init. Video container fixed to 16:9. `web/src/` added to git tracking.
- **Docs page** — updated to new design system; all hardcoded old-cyan color references replaced with the new cohesive palette; SVG architecture diagram updated; `DM Serif Display` headings throughout.

### Tests
- `test_mdx_compile_gate.py` removed (module deleted).
- All other affected test files updated for the new generator, chatbot, and planner APIs.

## [2.2.1] - 2026-05-22

DeepDoc 2.2.1 is a bug-fix release addressing 22 scanner, planner, and generator correctness issues identified by audit, plus adversarial-review remediations.

### Bug Fixes

#### Scanner
- **Import lookup**: `__init__.py` parent-path indexing so `from pkg.sub import X` resolves to `pkg/sub/__init__.py`.
- **Endpoint ownership**: endpoint handler now uses `endpoint_owned_files()` covering `handler_file`, `route_file`, and `file` — not just `file`.
- **Database scanner**: hybrid segment + filename-prefix test-file skip catches `test_*.py` outside a `tests/` directory.
- **Artifacts scanner**: path-segment membership check restores CI artifact detection for `.github/workflows/` and other directory-style patterns.
- **Runtime scanner**: task-name pre-filter skips files that can't contain any task name before running expensive regex loops.
- **Clustering**: duplicate symbols are deduplicated by first occurrence rather than last.
- **Integrations**: webhook regex reverted to plain `r"webhook"` (word-boundary `\b` blocked compound identifiers like `webhook_handler`); comment-only lines are now skipped.

#### Planner
- **`repo_root` threading**: `plan_docs` and `run_phase2_scans` accept and propagate a `repo_root` parameter instead of silently defaulting to `Path(".")`.
- **Topology sort**: cluster sort key corrected to `(is_foundational, min_depth, -len(all_files))` so foundational clusters are processed first.
- **Topology ID collision**: duplicate cluster IDs are disambiguated with a counter suffix instead of silently overwriting.
- **Bucket file list cap**: `_decompose_buckets` caps `owned_files` at 50 with a trailing `"... and N more"` note.
- **`parent_slug` on split children**: decomposed child buckets now carry `parent_slug` pointing to the parent.
- **Keyword merge**: `_build_repo_endpoint_keywords` union-merges new keywords into existing groups rather than overwriting.

#### Generator
- **Proportional OpenAPI budget**: first spec receives up to 4 000 chars; additional specs share the remaining budget down to a 2 000-char floor (single-spec repos recover the previous 4 000-char context).
- **Ambiguous import cap**: import-based dependency links skip any hint that resolves to more than 5 files to avoid noise from generic module names.
- **Sitemap orphans**: buckets absent from `nav_structure` are now grouped by `bucket.section` with section headers instead of being appended as a flat list.
- **`_EP_TITLE_RE`**: endpoint-title regex promoted to a module-level constant instead of being compiled inside the per-bucket hot path.
- **Artifact env context**: `artifact_refs` are now included when scanning env/config keys in evidence assembly.
- **Flow validation**: bare `"sequence"` removed from `_flow_terms`; only `"sequence diagram"` is accepted to prevent false positives on unrelated uses of the word.

#### Pipeline
- **Ordering invariant restored**: `save_all` now runs before `_record_changelog`, which runs before `_build_site`. Changelog entries reference pages that are guaranteed to be persisted, and `whats-changed.mdx` exists when the site builder checks for it.

### Other
- Added `CONTRIBUTING.md` with local setup, testing, and release instructions.
- Added `.github/workflows/deepdoc-refresh.yml` example workflow for teams running DeepDoc as an internal docs pipeline.

## [2.2.0] - 2026-05-22

DeepDoc 2.2.0 is an infrastructure and planning reliability release focused on data safety, incremental update correctness, and multi-spec API support.

### New Features

#### Persistence & Safety
- **Atomic writes across all state files** — every `.deepdoc/` write now goes through `atomic_write_text` / `atomic_write_json` (mkstemp → fsync → os.replace), eliminating partial-write corruption on crash or SIGKILL.
- **Exclusive process lock** — `deepdoc_state_lock` uses an fcntl file lock so concurrent `generate` or `update` runs on the same repo are detected and rejected immediately with a clear error message instead of silently overwriting each other's state.

#### Planning
- **DocBucket semantic identity** — `DocBucket` gains `semantic_id`, `origin`, `confidence`, `evidence_anchors`, and `planner_schema_version` fields. `build_bucket_semantic_id()` derives a deterministic, slug-stable key from endpoint family, parent slug, or owned-file fingerprint. Serialized to and from the `.deepdoc/plan.json` ledger.
- **Targeted incremental plan merge** — `SmartUpdater` replaces its naive slug-append strategy with `_merge_targeted_plan()`, which matches replanned buckets against existing ones by slug then semantic ID. Matched buckets are mutated in-place (files, hints, confidence merged) and queued for regeneration only when their ownership actually changed, avoiding unnecessary regeneration of unchanged pages.
- **Monorepo service boundary detection** — `scan_repo` now runs `_detect_service_boundaries()`, which reads an explicit `services:` list from config or auto-discovers service roots by looking for `pyproject.toml`, `package.json`, `go.mod`, `Dockerfile`, etc. one level under `services/`, `apps/`, and `packages/`. Every scanned file is tagged with its owning service in `RepoScan.file_services`.
- **Endpoint keyword map is now config-extensible** — `ENDPOINT_DOMAIN_KEYWORDS` moved to `planner/common.py` and `_build_repo_endpoint_keywords()` applies a three-layer merge: user `endpoint_groups` config wins, then families observed by the scanner, then the hardcoded fallback. Honoured in both `heuristics.py` and `endpoint_refs.py`.

#### Pipeline & CLI
- **`--strict-quality` flag** — `deepdoc generate` and `deepdoc update` now accept `--strict-quality`, which reads `pages_failed`, `pages_invalid`, `pages_degraded`, and `mdx_fallback_slugs` from the run stats and raises a `ClickException` listing all blockers. Designed for CI pipelines that should fail-fast on degraded output.
- **Multi-spec OpenAPI staging** — `stage_openapi_assets` now stages all detected specs instead of stopping at the first. Each spec gets a collision-safe `deepdoc-openapi-{n}-{stem}-{sha1}` filename and a single combined `manifest.json` is written.
- **LLM token usage in quality report** — token usage from the LLM client is captured into stats and persisted to `generation_quality.json` after every run.
- **Quality-driven staleness** — `_doc_quality_requires_regeneration` marks any page whose ledger record shows `is_valid: false`, `mdx_fallback_applied`, or whose content contains `stub: true` / `deepdoc_status: invalid` as stale so it is regenerated automatically on the next incremental run without a `--force`.
- **Duplicate changelog guard** — `append_changelog_entry` skips writing when the incoming commit matches the most recent entry's commit, preventing duplicate entries from rapid pipeline retries on the same SHA.

## [2.1.0] - 2026-05-20

DeepDoc 2.1.0 is a quality and reliability release — no new pipeline stages, but a broad set of correctness fixes across the scanner, planner, generator, chatbot, and CLI that address real-world failures observed after the 2.0.0 launch.

### Fixed

#### Scanner
- **Deepdoc-generated dirs excluded from scan** — `site/`, `.deepdoc/`, `chatbot_backend/`, and the configured `output_dir` were being scanned as source files, causing giant-file warnings on scaffold files like `chatbot-panel.tsx`. These dirs are now excluded both in `config.py` defaults and as a hardcoded implicit guard in `scan_repo()`.
- **Redis false-positive reduced** — bare `r` was included in the Redis connection-variable pattern in `scanner/common.py`, causing almost any single-letter variable to match. Removed; pattern now requires `cache`, `redis`, or `client`.
- **Artifact scan is now deterministic** — `artifacts.py` iterates `file_contents` in sorted order so artifact detection results are stable across runs.
- **Path stripping handles stacked prefixes** — `scanner/utils.py` now strips all leading `./` segments (e.g. `../../foo`) rather than only the first one.
- **NestJS multi-controller support** — `detect_nestjs` previously used `.search()` so only the first `@Controller` in a file was found. Now uses `.finditer()` with a sorted controller-span list; each `@Get`/`@Post`/etc. is assigned the base path of the nearest preceding `@Controller`.
- **Fastify mount attribute fix** — `repo_resolver.py` referenced the non-existent `parent_info.local_fastify_mounts`; corrected to `parent_info.local_mounts`.

#### Planner
- **Bucket slug collision guard** — fallback slug generation now checks for existing slugs and appends a counter suffix (`-2`, `-3`, …) to avoid silent collisions where two buckets resolve to the same slug and one overwrites the other in the plan.
- **Consolidation cycle guard** — added a `visited` set to the bucket-consolidation while-loop; a bucket that has already been considered as a merge target cannot be merged again, preventing infinite loops when the merge-candidate graph has a cycle.
- **Unified nav section normalizer** — `_normalize_nav_section` was defined in both `heuristics.py` and `nav_shaping.py` with diverging logic (the `heuristics.py` copy had backend-specific remaps the `nav_shaping.py` copy lacked). The duplicate is removed; the canonical version in `nav_shaping.py` now includes all remaps for universal and backend-specific cases.
- **Duplicate `_decompose_buckets` removed** — `heuristics.py` both imported `_decompose_buckets` from `bucket_refinement` and redefined it locally (~158 lines). The local shadow is deleted; all callers resolve to the single canonical version in `bucket_refinement.py`.
- **Terminal corruption during parallel decompose fixed** — `_llm_step` wrapped every LLM call in a `Rich.Live()` context on the shared module-level `console`. With up to 6 concurrent `ThreadPoolExecutor` workers each opening a `Live` context simultaneously, terminal output was corrupted (garbled progress bars, interleaved escape sequences). The `Live` context manager has been removed entirely.
- **Incidental HTTP bucket double-merge prevented** — `bucket_refinement.py` now tracks absorbed slugs in a `merge_target_slugs` set; a bucket that has already absorbed another cannot itself be absorbed again in the same pass.
- **Smart-update `merged_plan` was incomplete** — the `DocPlan` constructor call in `smart_update_v2.py` omitted `orphaned_files`, `integration_candidates`, and `classification`. These are now propagated so incremental replans retain full plan context.
- **Orphaned slugs removed from stale set** — after `_handle_deleted_files` runs, slugs for fully-orphaned buckets are now filtered out of `change_set.stale_bucket_slugs` to prevent a redundant regeneration attempt on pages that have already been deleted.
- **Copy-renamed files trigger regeneration** — the incremental update stale check used `status_code == "R"` (rename only); now checks `status_code in ("R", "C")` to also catch copy operations.
- **Update success requires zero failures** — `pages_failed <= 0` (always true since the count is non-negative) replaced with the correct `pages_failed == 0`.

#### Generator
- **Null guard on `generation_hints`** — `evidence.py` accessed `bucket.generation_hints.get(...)` directly; if the field was `None` this raised `AttributeError`. Now guarded with `(bucket.generation_hints or {}).get(...)`.
- **Manifest loaded once per run** — `generation.py` was loading the on-disk manifest once per bucket inside the stale check. The manifest is now loaded once in `generate_all` and passed into `_bucket_is_stale`, eliminating redundant I/O in large repos.
- **Non-transient LLM errors no longer retry** — the generation retry loop was sleeping and retrying on all exceptions. Auth failures, invalid model names, and quota errors now raise immediately; only rate-limit and transient errors trigger the backoff retry.
- **MDX brace escaping skips JSX prop lines** — the broad `{…}` → `&#123;…&#125;` escape in `post_processors.py` was mangling JSX prop assignments like `component={MyComp}`. Lines containing `={` are now excluded from broad brace escaping.
- **Dead unreachable `return` removed** — an unreachable `return content` statement at the end of a branch in `post_processors.py` was silently masking the actual return path. Deleted.
- **Empty list YAML frontmatter** — `_merge_frontmatter_fields` was writing empty lists as `key:\n  []` (block-style), which gray-matter/Fumadocs rejected. Empty lists are now written as `key: []` (flow-style).

#### Chatbot
- **FAISS invalid-embedding filter** — `chatbot/persistence.py` now filters out results with `score <= -0.5`, preventing corrupted or zero-magnitude embeddings from appearing as top search hits.
- **SSE streams no longer hang** — all three SSE endpoints (`/stream`, `/deep-research/stream`, `/code-deep/stream`) used a blocking `tokens.get()` with no timeout; a silently-dead generator thread would stall the HTTP response forever. Each endpoint now uses `tokens.get(timeout=30)` and emits a `ping` keepalive event on timeout.
- **Citation dedup by range, not just path** — `answer_mixin.py` was deduplicating citations by file path only, collapsing distinct line ranges in the same file to a single entry. The dedup key is now `(path, start_line, end_line)`.
- **Leading `./` stripped from citation paths** — regex-matched file paths in `answer_mixin.py` now have any leading `./` stripped before lookup, matching how paths are stored in the index.
- **Azure `api_version` propagated to chatbot** — when the chatbot inherits its LLM config from `llm.*`, `api_version` is now included in the inherited config alongside `base_url` and `api_key_env`.

#### CLI / Config
- **`deepdoc config set` type inference uses defaults** — `_set_nested` used the *existing* config value to infer the target type; if the value was `None` (key not yet set), it fell through to a plain string assignment. It now walks `DEFAULT_CONFIG` as a type oracle when the existing value is absent.
- **Azure provider validated before generation starts** — selecting `--provider azure` previously wrote a config that caused generation to start and then fail silently mid-run because LiteLLM couldn't reach the endpoint. `LLMClient.__init__` now validates that `base_url` and `api_version` are both present and non-empty before any LLM call is made, raising a loud box error that names exactly what is missing and shows the correct YAML snippet to fix it. The same check runs in `build_chat_client` for chatbot Azure configs. `deepdoc init --provider azure` now writes placeholder values for both fields into `.deepdoc.yaml` and shows Azure-specific next steps so users know what to fill in before running `generate`.

#### Nav / Site
- **`whats-changed` page appears in nav on first run** — two ordering bugs prevented the changelog page from appearing in the sidebar on the very first `generate`: (1) `pipeline_v2.py` was calling `_build_site()` before `_record_changelog()`, so the nav was built without the slug; (2) `smart_update_v2.py` was calling `_append_changelog()` after `_rebuild_nav()`, so the updated plan nav was never written to the site. Both fixed by reordering the calls.
- **`whats-changed` synthetic page registered before nav loop** — `engine.py` now injects a synthetic `DocPage` for `whats-changed` into `slug_to_page` before the nav-structure loop, so it isn't silently skipped (it isn't a `DocBucket` so `plan.pages` never contains it).

#### Glossary
- **Glossary evidence cap** — `bucket_injection.py` was feeding up to 30 model files as evidence for the domain-glossary bucket; capped at 10.
- **Glossary length limits enforced** — the domain-glossary prompt now enforces a 40-term hard cap, an explicit skip-list for generic fields (`id`, `created_at`, `email`, etc.), grouped output via `<Accordions>`, a single Mermaid diagram maximum, and a 300-line page length limit. Previously the LLM wrote individual entries for every model field, producing pages that exceeded 5 000 lines.

#### Changelog page
- **Richer changelog entries** — `changelog_writer.py` now generates commit metadata tables, bulleted page lists with links, source file lists, and strategy explanation blocks per entry, replacing the previous one-liner accordion entries.

## [2.0.0] - 2026-05-09

DeepDoc 2.0.0 introduces precise incremental updates (no more full replans on large commits), a commit changelog page, and MDX quality improvements.

### Added

- **Incremental-only updates** — `deepdoc update` no longer triggers a full replan regardless of how many files changed. Deleted files are handled in-place: orphaned buckets are cleaned up, partially-emptied buckets are marked stale and regenerated. Full replan is only triggered by an explicit `--force` flag or an engine fingerprint mismatch.
- **Commit changelog** — every `generate` and `update` run appends an entry to `.deepdoc/changelog.json` (newest-first, capped at 50). A `docs/whats-changed.mdx` page is regenerated automatically after each run, showing date, commit message, pages updated, and files changed per run. The `whats-changed` slug is auto-injected into the `Start Here` nav section.
- **Directional navigation** — generated pages include prev/next arrows (wired to `findNeighbour` from `fumadocs-core`) and a "Read first:" callout for pages that have prerequisites (`depends_on` on the bucket).
- **`deepdoc_prereqs` frontmatter** — prerequisite slugs are written into MDX frontmatter so the site scaffold can render them as callout links.

### Fixed

- **MDX `<Accordion>` nesting** — `repair_mdx_component_blocks` now inserts missing `</Accordion>` tags immediately before `</Accordions>` rather than appending them at document tail (which produced valid tag counts but invalid nesting). Also strips orphaned `</Accordion>` that the LLM sometimes emits after `</Accordions>`. `<Accordions type="single">` and other attribute variants are now matched correctly.
- **Stale page cleanup on deletion** — deleting source files now immediately removes orphaned `.mdx` pages and prunes the ledger rather than waiting for a full reconcile run.
- **Version warning** — the "upgrade recommended" panel now fires only when the docs' major version differs from the installed CLI's major version, and the message correctly says "run `deepdoc generate`" rather than "upgrade the CLI" (the CLI is already current; the docs need regenerating).

### Changed

- `ChangeSet.strategy` no longer returns `full_replan` for any number of changed/new/deleted files or endpoint structure changes — all such cases route to `incremental` or `targeted_replan`.
- `_handle_deleted_files` is now a first-class pre-step inside `_targeted_replan`, handling both partial deletions (file removed from bucket's owned list) and full orphan removal (bucket + MDX + ledger entry deleted).

## [1.9.3] - 2026-05-07

DeepDoc 1.9.3 fixes backend navigation quality for real-world repos: path-slug sections produced by the classify LLM (e.g. `new-src-api-services-order-index-ts`) are now detected and replaced with proper domain sections, database and runtime buckets use flat canonical section names, and OpenAPI specs are rewritten so Fumadocs can resolve paths directly.

### Added

- Added `_looks_like_path_slug_section()` in `bucket_injection.py` and `nav_shaping.py` — detects all-lowercase-hyphenated section values that look like file path cluster IDs (e.g. `new-src-api-services-sync-index-ts`) so they are always recategorized rather than preserved.
- Added `_is_backend_placeholder_section()` in `bucket_injection.py` — rejects generic placeholder section names (`Architecture`, `Core`, `Features`, `Services`, `Subsystems`, `Runtime & Frameworks`) for backend repos so they are replaced with a specific domain section.
- Added `_BACKEND_INTEGRATION_TOKENS`, `_BACKEND_OPERATION_TOKENS`, and `_BACKEND_RUNTIME_TOKENS` token sets in `bucket_injection.py` for finer-grained backend section routing (Integrations, Operations, Background Jobs).
- Added a dedicated `_BACKEND_ORDER` section ranking list in `nav_shaping.py` — backend repos now get a fixed reader-first ordering: `Start Here` → `Overview` → `Core Workflows` → `API Reference` → `Data Model` → `Background Jobs` → `Integrations` → `Operations` → `Supporting Infrastructure` → tail sections.
- Added `_spec_base_path()` and `_write_spec()` helpers in `pipeline_v2.py` — `_spec_base_path` extracts the server base path from OpenAPI 3 `servers[]` or Swagger 2 `basePath`; `_write_spec` writes the rewritten spec as YAML or JSON depending on file suffix.
- Added "Last indexed" provenance badge to the generated Fumadocs docs page (`scaffold_files.py`) — reads `deepdoc_generated_at` and `deepdoc_generated_commit` from page frontmatter and renders a muted timestamp + short commit ID above the page body.

### Changed

- `_canonical_section_for_bucket()` now rejects path-slug sections and backend placeholder sections before preserving the existing section, so classify-step noise no longer leaks into final nav.
- Backend bucket section routing reordered: `Data Layer` check moved before runtime/integration checks; `Subsystems` fallback replaced with `Core Workflows`; added explicit `Operations` bucket for config/logging/monitoring tokens; `Supporting Infrastructure` replaces the old `Runtime & Frameworks` catch-all for middleware/auth/route/controller buckets.
- Normalized all database bucket sections from `Database > Database & Schema` to flat `Data Model` (`specializations.py`).
- Normalized all runtime bucket sections from `Background Jobs > Background Jobs & Runtime` to flat `Background Jobs` (`specializations.py`).
- OpenAPI staging in `pipeline_v2.py` now rewrites the spec before saving: bakes the server base path into every path key and resets `servers` to `[{"url": "/"}]` so Fumadocs can do a direct dict lookup without prepending the server origin.
- OpenAPI nav entries are now placed under a top-level `API Playground` folder instead of being nested inside the existing `API Reference` folder (`engine.py`).

### Tests

- Added `test_shape_plan_nav_recategorizes_path_slug_backend_sections` — verifies that `new-src-*` path-slug sections are all replaced and buckets land in `Core Workflows`, `Integrations`, `Operations`, and `Supporting Infrastructure` as appropriate.
- Updated `test_shape_plan_nav_backend_uses_reader_flow_and_dedupes_setup` section assertion from `Architecture` to `Core Workflows` to match new routing.
- Updated `test_specialized_bucket_injection_splits_large_database_docs_and_adds_runtime_pages` assertion from `Database > Database & Schema` to `Data Model`.
- Updated `test_build_fumadocs_from_plan_creates_site_scaffold` to assert provenance badge fields (`deepdoc_generated_at`, `deepdoc_generated_commit`, `Last indexed:`, `Intl.DateTimeFormat`) are present in the generated docs page.

## [1.9.2] - 2026-05-04

### Added

- Added **Step 6.5** in the generation retry loop: when Step 6 (patch retry with appended quality feedback) still fails validation, Step 6.5 performs a complete clean regeneration with a structured failure report prepended at the very top of the prompt. The report lists each specific failure category (missing sections, hallucinated paths, missing file refs, unmatched routes, etc.) with concrete items, so the LLM cannot miss or deprioritise the constraints.
- Added `BucketGenerationEngine._build_failure_prefix(validation)` — builds the top-of-prompt failure report with per-category breakdown and explicit "what you MUST do differently" instructions.
- Added `failure_prefix` parameter to `PageGenerator.generate()` and `BucketGenerationEngine._call_with_retry()` — the prefix is injected before all evidence context so it is the first thing the model reads.

## [1.9.1] - 2026-05-04

### Fixed

- Fixed classify LLM echoing cluster IDs as section names (e.g. `new-src-api-services-order-index-ts`) instead of domain names. Added `_fix_slug_cluster_sections()` post-processing guard that detects all-lowercase-hyphenated section values and replaces them with the cluster's human name from the same LLM response.
- Strengthened `CLASSIFY_PROMPT` section-naming rules with an explicit example table, a hard constraint against using cluster IDs as section values, and a target of 4–8 shared domain sections across all clusters.
- Updated `_print_classification_summary()` to display named cluster count and unique sections instead of the stale "classified N source files" message (which was always 0 with the topology-based classify format).

## [1.9.0] - 2026-05-04

DeepDoc 1.9.0 replaces the LLM-discovers-structure planning model with topology-driven nav planning: call graph analysis pre-computes cohesive domain clusters before any LLM call, the LLM names and describes them, and flows are embedded inside their owning domain pages instead of a separate "Core Workflows" section.

### Added

- Added `deepdoc/planner/topology.py` — `build_topology_map()` derives a `TopologyMap` from the call graph without any LLM involvement. It computes per-file indegree and BFS call-depth from entry points, groups files into `TopologyCluster` objects via BFS + Jaccard-based merging (threshold 0.40), and identifies a foundational cluster for shared infrastructure files (indegree ≥ 8% of repo size).
- Added `topology_map: TopologyMap | None` field to `RepoScan`; populated during Phase 2 scans immediately after call graph construction.
- Added `_format_topology_clusters()` to `utils.py` — formats topology clusters with entry files, key symbols, owned file counts, side effects, and external calls for the classify prompt.
- Added `_build_named_clusters_str()` to `utils.py` — merges LLM-assigned cluster names/sections/descriptions from the classify step with topology cluster file lists and call-graph signals into a rich context string for the propose step.
- Added `_attach_flow_hints_to_cluster_buckets()` in `specializations.py` — instead of creating a separate "Core Workflows" bucket, attaches `flow_entrypoints`, `flow_id`, `flow_entry_kind`, and `sequence_diagram` hints directly to the domain bucket that owns the flow's entry files.
- Added `_build_section_depth_map()` and `_section_sort_key()` in `nav_shaping.py` — order nav sections by topology cluster depth (entry-point-facing clusters appear first, foundational last) rather than by hardcoded section name lists.

### Changed

- **Classify step** now sends pre-computed topology clusters to the LLM instead of a compressed file tree. The LLM names each cluster and assigns it a domain section, returning a `cluster_names` dict rather than per-file classification.
- **Propose step** now receives `named_clusters` (topology clusters enriched with LLM-assigned names/sections) instead of `classification_summary` + `flow_candidates`. Buckets are created from named clusters, not discovered from a compressed file-tree blob.
- `_shape_plan_nav()` now accepts an optional `scan` argument and uses topology depth to order domain sections; the old hardcoded `_section_rank()` is replaced by `_section_sort_key()` which only pins `Start Here`/`Overview` at the front and `Testing`/`CI/CD`/`Supporting Material` at the tail.
- `_default_section_for_primary()` no longer returns `"Core Workflows"` for `backend_service` repos — domain section names come from the LLM's cluster naming step instead.
- Duplicate `_shape_plan_nav` definition removed from `heuristics.py`; the authoritative version in `nav_shaping.py` is now used throughout.
- `_ensure_flow_buckets` and `_expand_flow_bucket_ownership` removed from the public planner API and replaced by `_attach_flow_hints_to_cluster_buckets`.

### Fixed

- Fixed `heuristics.py` importing `_section_rank` from `nav_shaping` after the function was replaced by `_section_sort_key`.

## [1.8.0] - 2026-05-04

### Added

- Added call flow pipeline: `FlowCandidate` and `EntryPoint` models in `deepdoc/planner/flow_candidates.py` trace endpoint families and runtime tasks/schedulers through the call graph to collect entrypoints, call chains, side effects (Celery/signal/event dispatches), and external touchpoints.
- Added `_ensure_flow_buckets` and `_expand_flow_bucket_ownership` in the planner to automatically create "Core Workflows" documentation buckets for the top-scored flow candidates and enrich their file/symbol ownership from call chain evidence.
- Added `flow_context` to `AssembledEvidence`; the evidence assembler renders a structured call flow section (entrypoints, call chain, side effects, external touchpoints) for any bucket with a `flow_id` generation hint.
- Added `_check_flow_grounding` validator that marks pages invalid when a flow bucket omits required "Call Flow" or "Side Effects" sections despite flow context being present.
- Added `{flow_context}` placeholder to all prompt templates in `bucket_types.py` and `page_types.py`.

### Changed

- Nav sections proposed by the LLM are now preserved as-is rather than being replaced with hardcoded generic labels. `_canonical_section_for_bucket` only overrides empty or placeholder sections; supporting-tier buckets (tests, CI/CD) still get properly re-sectioned.
- `_section_rank` replaced with an anchor-only ordering model: Start Here and Overview are pinned first; Design & Notes, Testing, CI/CD and Release, and Supporting Material are pinned last; all other sections (LLM-named domain sections like "Order Management" or "Authentication & User Management") are ordered by first-appearance in the LLM's proposal.
- `_normalize_nav_section` no longer aggressively remaps domain section names (Architecture → Core Workflows, Subsystems → Core Workflows, etc.); only safe universal aliases remain.
- `PROPOSE_PROMPT` now instructs the LLM to name nav sections after business domains rather than generic technical layers.

## [1.7.1] - 2026-05-02

### Added

- Added a `deepdoc deploy` quality gate that refuses to export docs when generation quality reports failed/invalid pages or generated MDX is still marked invalid/stub.
- Added a configurable compatibility warning for repositories whose generated docs were produced by deprecated DeepDoc versions, including an upgrade command.

### Fixed

- Fixed Azure embedding retries so `maximum input length is 8192 tokens` errors split or trim oversized symbol corpus records instead of failing chatbot sync.

## [1.7.0] - 2026-05-02

DeepDoc 1.7.0 adds real token-by-token streaming to the chatbot's Fast and Deep Research modes, delivering the same live-answer experience already available in Code-aware mode.

### Added

- Added `POST /query/stream` SSE endpoint that streams the Fast mode answer token-by-token before emitting a final `result` event.
- Added `POST /deep-research/stream` SSE endpoint that streams the Deep Research synthesis answer token-by-token before emitting a final `result` event.
- Added `complete_stream()` method to `LiteLLMChatClient` using `litellm.completion(stream=True)`, yielding token strings as they arrive.
- Added `token_callback` parameter to `_complete_with_continuation()`, `query()`, `deep_research()`, and `_run_research_mode()` so the final answer generation can push tokens to any caller.
- Added `synthesis_token_callback` to `DeepResearcher` so only the synthesis step streams tokens (sub-question expansions remain non-streaming).

### Changed

- Updated the generated chatbot UI so Fast and Deep modes fetch from the new `/stream` endpoints and progressively render the answer with `ReactMarkdown` as tokens arrive, falling back to the non-streaming endpoints if the stream is unavailable.

## [1.6.0] - 2026-05-01

DeepDoc 1.6.0 makes the chatbot more trustworthy for code questions by grounding answers in archived source evidence instead of raw retrieved chunks.

### Added

- Added a dedicated symbol corpus plus SQLite FTS lexical retrieval so chatbot search can blend exact identifier matches with semantic search.
- Added source catalog and index manifest artifacts for deterministic evidence hydration and index inspection.
- Added canonical chatbot `evidence[]`, `references[]`, and diagnostics payloads, plus `/query-context` alignment with the same evidence contract.

### Changed

- Updated chatbot answer assembly to hydrate proof from the source archive/catalog, exclude generated/internal paths from source evidence, and treat docs as references instead of implementation proof.
- Updated generated chatbot UI to surface evidence IDs, reference links, diagnostics, and inline evidence navigation in the answer workspace.
- Updated README and AGENTS guidance to match the evidence-first retrieval model, symbol indexing, lexical search, and validation behavior.

### Fixed

- Fixed answer-grounding gaps by validating cited evidence IDs and source paths, retrying invalid answers, and failing closed with conservative diagnostics when validation still fails.
- Fixed MDX hazard escaping for additional raw brace and less-than sequences emitted by generated docs.

## [1.5.2] - 2026-04-27

- Added trust hardening for generated docs: provenance frontmatter, generated-site commit badges, coverage reporting, local setup verification, and warning-only cross-page consistency artifacts.
- Tightened generated-page validation for hallucinated paths, hallucinated symbols, and low file coverage on core pages.
- Improved chatbot trust behavior with explicit no-fabrication prompting, score-based out-of-scope abstention, stricter citation filtering, and similarity-based confidence.

## [1.5.1] - 2026-04-25

- Changed the generated Fumadocs scaffold to omit chatbot routes, frontend components, and `chatbot_backend/` artifacts when `chatbot.enabled` is false, keeping docs-only builds clean.

## [1.5.0] - 2026-04-25

- Changed scanned runtime endpoint planning to enrich grouped endpoint-family pages instead of generating one MDX page per route, while preserving OpenAPI-backed per-route API pages when a spec exists.
- Added a deterministic planner assignment fallback so malformed LLM JSON in the assign step no longer discards the proposed bucket plan.

## [1.4.0] - 2026-04-17

DeepDoc 1.4.0 adds a dedicated code-aware chatbot mode with live trace events
and improves planner output quality for generated docs in large repositories.

### Added

- Added a dedicated code-aware chatbot mode with `POST /code-deep` and live SSE tracing via `POST /code-deep/stream`.
- Added code-aware retrieval defaults, file inventory output, and generated site UI support for a third chatbot mode with live progress visibility.

### Changed

- Updated planner nav shaping to produce a reader-first, repo-agnostic flow that keeps backend docs in a natural order (`Start Here` → `Core Workflows` → `API Reference` → `Data Model` → runtime/integrations/ops) while preserving coverage.
- Updated endpoint-reference nav grouping to live under `API Reference` and dedupe legacy setup overlap with `local-development-setup`.
- Updated fallback orphan bucket naming/placement to reduce noisy `* and Related` module pages in generated navigation.
- Updated database grouping to coalesce large sets of sparse singleton model groups into stable aggregate groups (for example `core-models`) so database coverage stays complete without one-file nav spam.

## [1.3.0] - 2026-04-07

DeepDoc 1.3.0 improves deep-research coverage, rebalances retrieval quality,
and adds a scorecard workflow for release readiness checks.

### Added

- Added source-archive persistence for chatbot indexing (`source_archive.json.gz`)
  so deep-research workflows can inspect repository files from indexed state.
- Added an agent-style deep-research loop with bounded `read_file` and `grep`
  tool actions over archived sources for multi-step investigation.
- Added benchmark scorecard workflows in `deepdoc benchmark`, including
  catalog-based and artifact-proxy scoring, scorecard JSON output, and strict
  quality-gate enforcement.
- Added retrieval diagnostics and API enhancements for chatbot backends,
  including `POST /query-context` and `response_mode` in query responses.
- Added generated `chatbot_backend/` scaffolding (`app.py`, schemas, settings,
  requirements, and env example) for standalone chatbot deployment.

### Changed

- Updated deep-research retrieval to combine sub-question evidence with
  original-question retrieval context and deeper per-step evidence budgets.
- Rebalanced retrieval/rerank behavior across code, artifact, docs, and
  relationship corpora with per-kind candidate balancing and expanded
  query-intent heuristics.
- Updated chatbot retrieval defaults and prompt-budget behavior to improve
  runtime, flow, and architecture question coverage.
- Updated README guidance around benchmark scorecards, chatbot retrieval modes,
  and release flow details.

### Fixed

- Fixed deep-research answer continuity by routing long step and synthesis
  responses through continuation-aware completion handling.
- Fixed evidence-loss scenarios during reranking by preserving relationship
  chunks as first-class candidates in final retrieval ordering.

### Maintenance

- Removed checked-in generated DeepDoc state and static site export artifacts
  (`.deepdoc/*`, legacy plan/file-map snapshots, and `site/out/*`) to keep
  release commits focused on source changes.

### Docs And Tests

- Added/expanded regression coverage for benchmark scorecards, source-archive
  persistence, deep-research retrieval behavior, chatbot config/query/scaffold,
  generation evidence validation, Fumadocs builder behavior, and JSON parsing.

## [1.2.0] - 2026-04-06

DeepDoc 1.2.0 expands repo-grounded chatbot retrieval, broadens runtime extraction,
adds generation quality reporting, and hardens incremental update behavior.

### Added

- Added package-based v2 architecture modules for planner, scanner, generator, and
  site builder to replace large monolithic files.
- Added a dedicated repo-doc chatbot corpus with configurable indexing guardrails so
  selected repo-authored docs are indexed separately from generated docs.
- Added hybrid chatbot retrieval improvements: lexical exact-match paths, graph-aware
  relationship expansion, adjacent code-window stitching, and richer citation payloads.
- Added `/deep-research` live repo fallback with bounded evidence collection while
  keeping normal `/query` index-only.
- Added runtime extraction coverage for Django commands/signals/channels, Laravel
  jobs/events/listeners/scheduler, JS/TS worker and queue patterns, and Go workers.
- Added persisted generation quality reporting at `.deepdoc/generation_quality.json`.

### Changed

- Updated planner specializations and evidence assembly so runtime, config, and
  integration details propagate consistently into generated pages.
- Extended generated-page validation to enforce route/runtime/config/integration
  grounding when corresponding evidence exists.
- Updated README and AGENTS guidance to match the current architecture and retrieval
  behavior.

### Fixed

- Fixed incremental chatbot sync handling for deleted generated-doc files so stale
  chunks are removed correctly.

### Docs And Tests

- Expanded tests across chatbot indexing/query behavior, runtime extraction,
  planner granularity, generation evidence/validation, and framework fixtures.
- Added Falcon and Go fixture coverage for framework/runtime scan and retrieval paths.

## [1.1.0] - 2026-04-04

DeepDoc 1.1.0 improves generation grounding, chatbot retrieval depth, and generated
site/OpenAPI behavior so docs stay closer to real code and staged API assets.

### Added

- Added helper-function evidence assembly for imported repo-local utilities so feature
  and endpoint pages can describe called helpers from actual source instead of guesses.
- Added secondary internal-doc context and extracted environment/config evidence for
  overview and system-style pages.
- Added a chatbot `relationship` corpus with import-graph and symbol-index chunks,
  plus chain retrieval that pulls related code from imported files.
- Added validation checks for unmatched route claims and references to files outside
  the assembled evidence set.

### Changed

- Made evidence extraction thresholds follow config and expanded large-file excerpts so
  generated pages keep more real branch logic, symbol bodies, and owned code paths.
- Tightened generation prompts to require grounded business logic, helper behavior,
  config knobs, constants, file coverage tables, and clearer uncertainty handling.
- Reworked Fumadocs OpenAPI support to build API pages from the staged manifest,
  surface OpenAPI operations in navigation when endpoint pages are absent, and strip
  server origins from manifest paths.
- Improved generated site scaffolding by preserving handwritten landing-page content
  while still injecting frontmatter, and refined chatbot code-block styling in the UI.
- Increased default chatbot retrieval and answer budgets so responses can include more
  code, artifacts, docs, and relationship context in a single answer.
- Hardened Mermaid cleanup by sanitizing problematic flowchart edge labels.

### Docs And Tests

- Expanded regression coverage for configurable evidence thresholds, helper following,
  internal-doc context, evidence-backed validation, relationship indexing and chain
  retrieval, OpenAPI manifest routing, origin stripping, and Mermaid cleanup.

## [1.0.0] - 2026-04-03

DeepDoc 1.0.0 is the first stable release and significantly improves documentation planning,
retrieval quality, generation throughput, and release automation.

### Added

- Added source classification and publication-tier metadata across scanning, planning,
  persistence, generation, and chatbot indexing.
- Added publishability filtering for runtime API endpoints so generated API structure
  only includes validated product routes.
- Added first-party versus third-party integration classification so internal systems
  are documented as subsystems instead of external integrations when appropriate.
- Added repo-profile normalization for more accurate documentation structures across
  backend services, Falcon apps, monorepos, CLI tooling, framework libraries, and
  hybrid codebases.
- Added FAISS index loading support in chatbot retrieval paths and new retrieval
  metadata such as framework, source kind, publication tier, and trust score.
- Added concurrency controls for generation with `--max-parallel-workers` and
  `--rate-limit-pause`.
- Added site dependency sync stamping so `serve` and `deploy` can detect stale
  `node_modules` more reliably.

### Changed

- Reworked planner behavior to prefer fewer, deeper pages instead of over-splitting
  concepts into many shallow buckets.
- Raised decomposition thresholds, parallelized giant-file clustering and bucket
  decomposition, and added post-planning bucket consolidation for near-duplicate pages.
- Improved landing-page generation with a repository-wide map, richer overview prompts,
  stronger framework awareness, and better routing into deeper docs pages.
- Updated chatbot retrieval ranking to prefer core runtime/docs evidence by default
  while still allowing tests, fixtures, examples, and generated artifacts to surface
  when explicitly requested.
- Improved generated Fumadocs scaffolding, including preserved handwritten `index.mdx`
  pages, updated OpenAPI loading, and more polished chatbot answer and citation UI.
- Hardened MDX and Mermaid normalization, including safer `<Step>` heading handling,
  indented code-fence normalization, and ER diagram cleanup.
- Split GitHub release creation into changelog-driven notes when a matching version
  section exists, with auto-generated notes as the fallback.

### Docs And Tests

- Documented the changelog-based release flow in `README.md`.
- Expanded regression coverage for planner consolidation, publication metadata,
  parallel pipeline behavior, chatbot retrieval, persistence, Fumadocs generation,
  Mermaid cleanup, and CLI site dependency syncing.

## [0.1.1] - 2026-04-01

- Published DeepDoc to PyPI.
- Improved package metadata for the PyPI project page.
- Added installation instructions for `pip install deepdoc`.
- Documented `deepdoc[chatbot]` for chatbot features.
- Added automated release workflow scaffolding for future releases.
