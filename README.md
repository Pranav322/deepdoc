<div align="center">
  <img src="./web/public/favicon.svg" alt="DeepDoc" width="96" height="96" />
  <h1>DeepDoc</h1>
  <p><b>Write code. Your docs will keep up.</b></p>
  <p>DeepDoc reads your repository and writes a docs site with a chatbot that cites real files, then regenerates only the pages your commits touch.</p>

  [![PyPI version](https://img.shields.io/pypi/v/deepdoc)](https://pypi.org/project/deepdoc/)
  [![Python versions](https://img.shields.io/pypi/pyversions/deepdoc)](https://pypi.org/project/deepdoc/)
  [![License: PolyForm Internal Use](https://img.shields.io/badge/License-PolyForm%20Internal%20Use-blue.svg)](./LICENSE)

  <a href="https://deepdoc.tech/docs"><b>Docs</b></a> ·
  <a href="https://cloud.deepdoc.tech"><b>Try it in the browser</b></a> ·
  <a href="https://deepdoc.tech/changelog"><b>Changelog</b></a>
</div>

<br/>

## Quick start

You need Python 3.10+ and Node.js 18+.

```bash
pip install deepdoc
cd your-project
deepdoc init           # asks which model to use, and tells you which key it needs
deepdoc generate
deepdoc serve          # http://localhost:3000
```

No install? [cloud.deepdoc.tech](https://cloud.deepdoc.tech) runs the same generator: sign in with GitHub, pick a repository (private ones too), get a docs site. Sites are private by default.

## What you get

- **Docs organised the way readers look.** Architecture, endpoints, integrations and schemas grouped by domain, not one noisy page per file. Endpoints are checked against the routes in your code.
- **Answers that cite real files.** An optional chatbot ships with the site. Every answer points to a file path and line range, in a fast mode or a deeper research mode.
- **Updates that touch only what changed.** `deepdoc update` diffs against the last synced commit and regenerates only the affected pages.
- **Theming that costs nothing.** Colours, logo, fonts, layout and navigation are re-applied from your saved plan on `deepdoc serve`, with no regeneration and no LLM calls.
- **A quality gate you opt into.** By default `deepdoc deploy` publishes everything and prints a warning for pages marked invalid or stub. Set `quality.strict: true` in `.deepdoc.yaml` to make those block instead (`--allow-invalid` overrides that for one run). Pages that failed outright always block.

## Commands

| Command | What it does | Calls an LLM |
|---|---|---|
| `deepdoc init` | Write `.deepdoc.yaml` | No |
| `deepdoc generate` | Scan, plan and write the docs | Yes |
| `deepdoc update` | Refresh docs after code changes | Yes, for changed pages |
| `deepdoc serve` | Preview locally with live reload | No |
| `deepdoc deploy` | Build a static site into `deepdoc-site/out/` | No |
| `deepdoc status` | Show what exists and what is stale | No |
| `deepdoc config show\|set` | Read or write config values | No |
| `deepdoc performance` | Timing and token metrics for recent runs | No |
| `deepdoc clean` | Remove what DeepDoc created | No |
| `deepdoc benchmark` | Score planner quality | Depends |

Every flag is documented in [Commands](https://deepdoc.tech/docs/commands).

## Providers

`--provider` accepts `anthropic`, `openai`, `azure`, `ollama`, or any [LiteLLM](https://docs.litellm.ai/docs/providers) alias such as `gemini` or `groq`. Ollama runs fully local with no API key. See [Providers](https://deepdoc.tech/docs/providers) for each provider's key, model and Azure requirements.

If a configured API key is missing, `deepdoc generate` names the environment
variable to set. Export it in your shell or put it in the repository's `.env`,
which the CLI loads automatically.

## Supported stacks

Endpoint, runtime and call-graph analysis cover:

| Language | Frameworks |
|---|---|
| Python | Django, Django REST Framework, FastAPI, Falcon |
| JavaScript / TypeScript | Express, Fastify, NestJS, Next.js (App Router) |
| PHP | Laravel |
| Go | `net/http` and common routers |
| Vue | Components and symbols |

Java supports symbol extraction and direct Spring controller mappings with literal paths. Java has a call extractor with known coverage gaps, including missed local method calls. Rust and C# support declarations, imports and source ranges. C# ASP.NET routes, Rust framework routes, and C#/Rust call graphs and Java/C#/Rust runtime discovery remain outside current coverage. DeepDoc prints a warning when it finds source it cannot analyse.

## Chatbot

Off by default. Enable it with `deepdoc init --with-chatbot` or `deepdoc config set chatbot.enabled true`, install the extra, and `deepdoc serve` starts the backend next to the site:

```bash
pip install "deepdoc[chatbot]"
```

Search uses a small local embedding model by default, so one API key is usually enough. A slower, more accurate one is a setting away. See [Chatbot](https://deepdoc.tech/docs/chatbot) for modes, models and deployment.

## Source analysis

FastAPI route analysis follows statically known router prefixes and mounts,
including mounts through router aliases. Registration calls assigned to a
variable still contribute route evidence. Literal unreachable branches do not
contribute routes or change the bindings used for later declarations. A router
created on both branches of a condition stays eligible after the branches join.
Only a matching prefix carries forward. Mount composition preserves trailing
slashes and checks registration order within the same execution scope.

DeepDoc uses Python syntax and import bindings to identify Django models and
outbound calls to `requests` and `httpx`. It can follow direct imports,
aliases, and Django model inheritance across files in the scanned repository.
A class with an unavailable imported base needs an executable Django field
declaration to count as a model. When native Python parsing fails, recognizable
direct HTTP calls can still contribute lower-confidence evidence. Comments and
string examples do not produce HTTP evidence through this fallback.

JavaScript and TypeScript scanning recognizes calls through imported Axios
bindings, supported fetch packages, and unshadowed global `fetch`. A call with
a dynamic URL can still provide HTTP evidence without naming an integration.
Known relative paths do not count as external integrations. If a parse error is
isolated to JSX children, intact calls can provide lower-confidence evidence.

JavaScript and TypeScript database evidence follows imports for Drizzle,
TypeORM, Sequelize, Mongoose, and Knex, including `.mts` and `.cts` files.
Sequelize CLI model factories and directly exported local Sequelize and Knex
clients contribute evidence, including TypeScript imports that use emitted
file extensions. Namespace imports identify the client through their default
member. Knex schema changes retain columns and foreign
keys across callbacks for the same table. Query calls are recorded separately.
Vue components contribute source evidence from executable inline script blocks.
Templates, styles, external scripts, and data blocks are excluded from Vue
database source evidence. Script locations are reported against the original
component. The next `deepdoc update` replans docs generated under the previous
engine fingerprint so existing pages can use the new evidence.

The generation scan summary reports partial, fallback, and failed parses.
Files skipped for scan limits or read errors are tracked by path in the local
index, so they do not affect the reported parse status of other files.

With `scan.persistent_index` enabled, repeated scans reuse Python source facts
for unchanged paths. DeepDoc still extracts symbols and resolves cross-file
relationships against current source. Set `scan.persistent_index: false` to
disable the local index and fact cache.

## Page structure

DeepDoc asks the model to plan the pages, in proportion to the amount of code: 7 to
40 product pages, plus setup, glossary, debugging and one short page each for tests,
examples and tooling. Set `max_pages` for a different number, or
`include_supporting_pages: false` to leave the last group out. If planning fails, it
warns you and sizes pages by lines of code instead.
Every `generate`, and every `update` that finds changes, also repairs links
between generated pages and links source files to GitHub.

If a run is interrupted or some pages fail, run `deepdoc generate` again to write
only what is missing. `deepdoc update` edits the published pages where the code
changed, and keeps the existing page structure. To plan it again after an
upgrade, run `deepdoc generate --clean`, which regenerates every page.

## Keep docs current in CI

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0          # update needs history to diff against
- run: pip install deepdoc
- run: deepdoc update --strict-quality
  env:
    ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
```

[`examples/deepdoc-refresh.yml`](./examples/deepdoc-refresh.yml) is a complete workflow. Commit `.deepdoc.yaml` and `.deepdoc/`: the saved plan is what makes theming and updates cheap.

## Repository layout

| Path | What it is |
|---|---|
| [`deepdoc/`](./deepdoc/) | The Python package: CLI, scanner, planner, generator, chatbot and site builder |
| [`web/`](./web/) | deepdoc.tech and its product docs, a static Astro site |
| [`vscode-extension/`](./vscode-extension/) | Explain selected code in Fast or Deep mode and insert comments inline |
| [`tests/`](./tests/) | The pytest suite: `python3 -m pytest -q` |

The hosted service at [cloud.deepdoc.tech](https://cloud.deepdoc.tech) runs from a separate private repository. It keeps the previous site live during a rebuild and switches to the new build after all files upload successfully.

## Contributing

New to DeepDoc? Start with a [good first issue](https://github.com/Pranav322/deepdoc/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22+-label%3Ain-progress) or browse [all tasks seeking contributors](https://github.com/Pranav322/deepdoc/issues?q=is%3Aissue+is%3Aopen+label%3A%22help+wanted%22+-label%3Ain-progress). You can [work on Python issues without an API key](https://github.com/Pranav322/deepdoc/issues?q=is%3Aissue+is%3Aopen+label%3Apython+label%3Ano-api-key-required+label%3A%22help+wanted%22+-label%3Ain-progress).

Check for a linked PR and comment with your approach before you start. The [contribution guide](./CONTRIBUTING.md#working-on-tracked-issues) covers choosing a task, testing it locally and opening a PR. Coding agents should also read [AGENTS.md](./AGENTS.md).

## License

DeepDoc is source-available under the [PolyForm Internal Use License 1.0.0](./LICENSE).

You can use DeepDoc to generate and host documentation for your own projects and for your company's internal work. You may not distribute the software, or sell it or anything built from it. Documentation you generate with DeepDoc belongs to you.

Versions released before this change were published under the MIT License and remain available under those terms.
