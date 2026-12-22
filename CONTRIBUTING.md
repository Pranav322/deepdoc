# Contributing to DeepDoc

Thanks for your interest in contributing. This guide covers everything you need: setting up locally, finding good first issues, writing code that fits the codebase, running tests, and getting your PR merged.

---

## Table of contents

- [Ways to contribute](#ways-to-contribute)
- [Local development setup](#local-development-setup)
- [Codebase orientation](#codebase-orientation)
- [Code style](#code-style)
- [Testing](#testing)
- [Working on tracked issues](#working-on-tracked-issues)
- [Submitting a pull request](#submitting-a-pull-request)
- [Release tracks](#release-tracks)
- [Release flow — Python package](#python-package-release-flow)
- [Release flow — VS Code extension](#vs-code-extension-release-flow)

---

## Ways to contribute

| Type | How |
|---|---|
| **Bug report** | Open a [GitHub issue](https://github.com/Pranav322/deepdoc/issues) with steps to reproduce, the command you ran, and relevant error output with secrets and private paths removed. |
| **Feature request** | Open an issue describing the use case. Include a concrete example of what the output should look like. |
| **Code fix / feature** | Fork → branch → PR against `main`. Link the issue in your PR description. |
| **Documentation** | Same PR flow. Keep changes in sync with `README.md` and `CHANGELOG.md` if the behaviour changes. |
| **Tests** | Standalone test PRs are welcome, especially for edge cases and regression coverage. |

Before starting work on a large feature, open an issue first so we can discuss the design and avoid wasted effort.

---

## Local development setup

**Prerequisites:** Python 3.10+, Node 18+ (for building generated sites locally).

```bash
# 1. Fork and clone
git clone https://github.com/<you>/deepdoc.git
cd deepdoc

# 2. Set up a Python environment and the test tools used by CI
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e . pytest coverage==7.10.7 ruff==0.17.7

# 3. Run a local smoke test without a provider key
python -m deepdoc.cli --help
python -m pytest -q tests/cli/test_persistence.py
```

For optional chatbot dependencies, run `python -m pip install -e ".[chatbot]"`. See [the CI workflow](.github/workflows/tests.yml) for the current tool versions.

**Optional real generation** uses a provider and may incur charges. For example, with `OPENAI_API_KEY` set in your environment, run these commands in a repository you want to document.

```bash
deepdoc init --provider openai
deepdoc generate
```

Supported providers (via LiteLLM): OpenAI, Anthropic, Azure OpenAI, Gemini, any Ollama model. See `deepdoc config show` after `init`.

---

## Codebase orientation

DeepDoc is a five-phase pipeline. A high-level map of what lives where:

```
deepdoc/
  cli.py                     # Click entry-points (generate, update, serve, deploy …)
  cli_workflows.py           # Generate/update/clean/quality helpers used by cli.py
  pipeline_v2.py             # Orchestrates the five phases end-to-end
  config.py                  # .deepdoc.yaml loading and defaults
  persistence_v2.py          # Thin state facade over persistence/
  persistence/               # Atomic I/O, sync state, plan store, scan cache, ledger

  planner/
    engine.py                # Public scan facade, planning units, retries and global shaping
    local_steps.py           # Fit prompts and run classify, propose and assign per unit
    topology.py              # Call-graph-based domain clustering (no LLM)
    heuristics.py            # LLM response handling and deterministic assignment
    bucket_refinement.py     # Bucket decomposition / consolidation (canonical)
    nav_shaping.py           # Nav tree shaping (canonical)
    flow_candidates.py       # Execution path tracing
    specializations.py       # Database / runtime / flow bucket builders

  generator/
    generation.py            # Batch scheduling, manifests and coverage
    page_lifecycle.py        # Page retries, validation, degradation and publication
    page_prompt.py           # Prompt fitting and single model call
    evidence.py              # Evidence pack assembly
    evidence_sources.py      # Source eligibility, loading and ranking
    evidence_format.py       # Source tiers and compressed cards
    evidence_contexts.py     # Specialized page sections
    evidence_budget.py       # Character limits and fitting before prompt tokenization
    post_processors.py       # MDX repair pipeline (fence fixes, directive normalisation …)
    validation.py            # Ordered validation and source and route checks
    page_rules.py            # Structure, concepts and citation coverage
    grounding_rules.py       # Runtime, flow, config and integration grounding

  scanner/
    repository.py            # Scan orchestration, route publication and metrics
    inventory.py             # Service discovery, file selection and skip rules
    documentation.py         # Documentation roles and summaries
    sources.py               # File workers and ordered result collection
    indexing.py              # Optional repository model and persistent index
    runtime.py               # Source eligibility, dispatch linking and deduplication
    runtime_detectors/       # Python, JS/TS/Vue, PHP and Go extraction
    integrations.py, artifacts.py, database.py  # Other Phase 2 extraction
  parser/
    js_ts_parser.py, php_parser.py  # Registry entry points and grammar selection
    js_symbols.py, php_symbols.py  # Syntax traversal and symbol extraction
    js_fallback.py, php_fallback.py  # Missing-grammar fallback
    js_bindings.py, php_runtime.py  # Bound calls and Laravel runtime facts
    routes/
      repo_resolver.py       # Coordinates resolution across frameworks
      python_index.py        # Shared Python imports and constant resolution
      django_resolver.py     # URL configurations and includes
      fastapi_resolver.py    # Router mounts and prefixes
  chatbot/                   # Chatbot service, indexer, retrieval, FastAPI app
  site/builder/              # Fumadocs Next.js scaffold generators

tests/                       # pytest suite
vscode-extension/            # VS Code extension (separate release track)
web/                         # deepdoc.tech and product docs (static Astro), demo video in web/video/
```

[`AGENTS.md`](AGENTS.md) maps the pipeline and lists the invariants that have caused real bugs.

---

## Code style

- `from __future__ import annotations` at the top of every package module.
- Import order: stdlib → third-party → local (relative imports inside the package).
- 4-space indentation, PEP 8. No autoformatter is enforced — match the surrounding style.
- Type hints on new public functions. Use built-in generic forms (`dict[str, Any]`, `list[str]`) rather than `typing.Dict` / `typing.List`.
- `dataclass` for structured records.
- Naming: `snake_case` functions/variables, `PascalCase` classes, `UPPER_SNAKE_CASE` module-level constants.
- No speculative code. Only add what the PR actually needs.

When editing existing code: don't reformat adjacent lines, rename things that aren't broken, or add error handling for scenarios that can't happen. Touch only what you must.

---

## Testing

Run the suite with:

```bash
python3 -m pytest -q                                    # all tests
python3 -m pytest tests/persistence/test_state.py -q                # one file
python3 -m pytest -k "route or stale or chatbot" -q     # by expression
```

CI runs Ruff for syntax and name checks across `deepdoc/` and `tests/` and
checks formatting on changed Python files in those directories. Parser fixtures
under `tests/fixtures/` are excluded. To run the checks locally, install the
Ruff version pinned in [tests.yml](.github/workflows/tests.yml) and run:

```bash
ruff check deepdoc tests
ruff format --check path/to/changed_file.py
```

### Python quality baselines

The [Tests workflow](.github/workflows/tests.yml) uploads two artifacts for
comparing runs. `python-coverage` contains statement and branch counts for
`deepdoc/`. `python-complexity` lists functions whose McCabe complexity
is above 15. The measurements have no pass/fail thresholds for coverage or
complexity. Test failures and report-generation errors still fail CI.

Reproduce the reports with the tool versions pinned in the workflow:

```bash
python -m coverage run -m pytest
python -m coverage report
python -m coverage json -o coverage.json
ruff check --select C901 --exit-zero --output-format json deepdoc > complexity.json
```

The initial local baseline uses Python 3.12 on macOS and the default pytest
suite (1,301 passed, 10 skipped). CI results can vary with the platform and
installed optional dependencies.

| Measurement | Initial result |
|---|---:|
| Statement coverage | 78.24% (20,691 of 26,447) |
| Branch coverage | 66.42% (7,986 of 12,024) |
| Combined coverage | 74.54% |
| Functions above complexity 15 | 83 |
| Highest complexity | 57 (`scan_repo`) |

### Where to put tests

Choose the package that owns the behavior. Keep regressions beside the
feature they protect, and name modules for that behavior. Reserve the
root of `tests/` for shared infrastructure and repository-wide checks.

| Area | Test packages |
|---|---|
| Source analysis | [Parser](tests/parser/), [routes](tests/parser/routes/), [scanner](tests/scanner/), [runtime](tests/scanner/runtime/), [call graph and repo model](tests/analysis/) |
| Documentation | [Planner](tests/planner/), [generator](tests/generator/), [site](tests/site/) |
| Commands and state | [CLI](tests/cli/), [pipeline](tests/pipeline/), [update](tests/update/), [persistence](tests/persistence/) |
| Model services | [LLM](tests/llm/), [chatbot](tests/chatbot/) |
| Cross-cutting behavior | [Integration](tests/integration/), [framework scenarios](tests/integration/frameworks/), [performance](tests/performance/) |

Run a whole area with `python -m pytest -q tests/planner/` or pass a
specific module. Keep domain fixtures in the nearest package's
`conftest.py` and reserve `tests/conftest.py` for shared fixtures.

### What to test

| Change area | Minimum expected coverage |
|---|---|
| Route detection / parser | Route-detector unit tests + at least one `scan_repo(...)` regression. |
| Planner / topology | Topology clustering unit tests + downstream bucket and nav behaviour. |
| Post-processors / MDX repair | Unit tests for the new function with representative inputs and edge cases (empty input, already-correct input, malformed input). |
| Freshness / smart update | Stale-detection tests + smart-update integration tests. |
| Runtime discovery | [Runtime scan tests](tests/scanner/runtime/) cover language bindings, dispatch, scheduler and endpoint linking. |
| Chatbot / scaffold | [Query tests](tests/chatbot/query/) cover retrieval, answers, citations and APIs. Run [scaffold tests](tests/chatbot/test_scaffold.py) and [site builder tests](tests/site/test_next_builder.py) for generated sites. |
| Generator / evidence | [Generation evidence tests](tests/generator/evidence/) cover source selection, budgets, grounding, validation and publication. Mock model calls. |

Run one package at a time, or pass all three paths to pytest. Keep helpers
beside the tests that use them. Share builders or fake clients within a package
only when multiple modules need them.

```bash
python -m pytest -q tests/scanner/runtime tests/generator/evidence tests/chatbot/query
```

Tests that exercise LLM calls should mock `LLMClient.complete` (or the target function in `deepdoc/planner/heuristics.py` for planner tests). Do not make real API calls in tests.

### Test fixtures

Shared fixture data lives in `tests/fixtures/`. If your test needs a fake repo or a pre-built plan, add a minimal fixture there rather than constructing large objects inline.

---

## Working on tracked issues

All known problems and planned work (including Phase 3 and Phase 4) are GitHub issues. These rules apply to people and coding agents.

### Find work

Start with [good first issues](https://github.com/Pranav322/deepdoc/issues?q=is%3Aopen+is%3Aissue+label%3A%22good+first+issue%22+-label%3Ain-progress) for a small, focused task. [Help wanted](https://github.com/Pranav322/deepdoc/issues?q=is%3Aopen+is%3Aissue+label%3A%22help+wanted%22+-label%3Ain-progress) includes larger contributions. Check comments and linked PRs even when a task appears available.

| Label | How to use it |
|---|---|
| `no-api-key-required` | Reproduce the issue and run its focused tests locally without a provider key. |
| `python`, `target:typescript` | The first identifies the implementation language. The second identifies input the scanner analyzes. A Python fix can need a TypeScript fixture. |
| `difficulty:beginner`, `difficulty:intermediate`, `difficulty:advanced` | Expect a local change, a change across several functions, or a change requiring framework or architecture expertise. |
| `needs-repro` | Try the report on current main. A small public fixture and actual output are useful contributions on their own. |
| `needs-discussion`, `maintainer-led` | Discuss the desired behavior or coordinate with maintainers before implementing. |
| `in-progress` | Someone has started. Coordinate with them before opening another PR. |
| `P1` through `P3`, `area:*`, `phase-3`, `phase-4` | Priority, subsystem and roadmap. P1 is the highest priority. |

```bash
gh issue list -R Pranav322/deepdoc -l "help wanted" -l python -l no-api-key-required --search "-label:in-progress"
```

### Pick up an issue

1. Read related issues and check for active work. Comment with the approach you plan to take and how you will test it. A maintainer can apply `in-progress` for you. Let them know if you stop so they can make the task available again.
2. For `needs-repro`, report the revision, minimal steps and actual result before editing code. If it no longer reproduces, share the evidence so a maintainer can decide whether to close it.
3. Branch from the latest upstream main. After cloning a fork, add the original repository as a remote once.

   ```bash
   git remote add upstream https://github.com/Pranav322/deepdoc.git
   git fetch upstream main
   git switch -c fix/123-short-description upstream/main
   ```

   Replace the example branch name with your issue number and a short description. If you cloned the original repository directly, use `origin` instead of `upstream` and skip adding the remote.

4. Push your branch to your fork and open a draft PR against `Pranav322/deepdoc` on `main`. Include `Fixes #<issue>` with the actual issue number in the PR description. For a task split from a larger issue, link the parent with `Related to #<parent>` so only your task closes on merge.

### Plan, then change

- Name the pipeline entry point you'll exercise (`scan_repo`, `generate`, `update`, `deploy`) and say what output should change and what must stay the same.
- **Bug fix:** write a failing regression test first and run it before changing code.
- **Refactor (phase-4):** add characterization tests that pass on the starting revision; output must compare equal after the move. Keep the old entry point as a thin facade where callers depend on it.
- **Accuracy change (scanner/planner):** list the specific additions and removals you expect.
- Keep formatting-only or file-move commits separate from behaviour changes. One issue per PR.
- Update `AGENTS.md`, `README.md` and the Unreleased section of `CHANGELOG.md` when changing CLI behavior, config keys, persistence, routing or generated-site behavior.

### Verify outward from the change

```bash
ruff check deepdoc tests
ruff format --check <changed files>
python -m compileall deepdoc
python -m deepdoc.cli --help
python -m coverage run -m pytest
python -m coverage report
```

- Run the full suite from a clean, writable checkout (SQLite fixture tests write under the checkout).
- Scanner/planner changes: compare `main` against your branch on representative repositories and explain every removed model, route, integration or nav entry. Equal counts aren't enough, because additions can hide losses. Never commit private source or generated output.
- Generated-docs changes: rebuild at least one real site and check for dead internal links, sensible page titles, page count, duplicate topics, and that setup, main workflows and reference pages are easy to find.
- Product website (`web/`) changes: test the affected flow by hand where possible. Never print or commit secrets, tokens, or database/storage contents.

### Finish

- Describe scope, before/after results, test commands and known limits in the PR.
- Address review comments (including automated ones) on the same branch and confirm checks pass on the final commit.
- Found something new while working? Open a new issue with the same sections (Problem, Evidence, Fix, Done when) and labels instead of widening your PR.

**Security issues:** don't open public issues for vulnerabilities in the hosted service. Report them privately to the maintainer.

---

## Submitting a pull request

1. **Branch** off `main`. Use a descriptive name: `fix/mermaid-fence`, `feat/go-route-detection`, `docs/contributing`.
2. **Keep the diff small.** One logical change per PR. If you're fixing a bug and noticed unrelated dead code, mention it in the PR description but don't delete it in the same PR.
3. **Test your change.** Run the relevant test subset (see table above). New behaviour should have new tests.
4. **Update docs** if CLI behaviour changed: `README.md` and a `CHANGELOG.md` entry under `## Unreleased`.
5. **PR description** should answer:
   - What problem does this fix or what does it add?
   - How did you test it?
   - Any design decisions worth noting?
6. Maintainers aim to review within a few days. If you don't hear back in a week, ping on the issue.

### Important rules (from `AGENTS.md`)

- Prefer extending `_v2` modules over creating new parallel flows.
- `_decompose_buckets` is canonical in `bucket_refinement.py` only — do not re-introduce duplicates elsewhere.
- `_normalize_nav_section` is canonical in `nav_shaping.py` only.
- Put repo-aware route fixes in the relevant resolver under `deepdoc/parser/routes/`. Use `resolver_paths.py` for shared endpoint path normalization.
- If a change touches persisted state, audit plan, ledger, sync state, manifest, stale detection, and `_append_changelog` call sites together.
- `pipeline_v2._build_site()` must be called after `_record_changelog()`.
- CLI-facing failures should raise `click.ClickException` or print a clear Rich message.

---

## Release tracks

There are two independent release tracks. **Do not mix version numbers or changelog entries between them.**

| Track | Version file | Changelog | Workflow |
|---|---|---|---|
| Python package | `pyproject.toml` + `deepdoc/__init__.py` | `CHANGELOG.md` | `.github/workflows/release.yml` |
| VS Code extension | `vscode-extension/package.json` | `vscode-extension/CHANGELOG.md` | `.github/workflows/release-vscode-extension.yml` |

---

## Python package release flow

Releases are fully automated. When you push to `main`, the workflow checks whether the version in `pyproject.toml` already has a matching Git tag. If not, it builds and publishes to PyPI, creates the tag, and creates a GitHub Release using the matching section from `CHANGELOG.md`.

### Steps for each release

1. Update `version = "..."` in `pyproject.toml`.
2. Update `__version__ = "..."` in `deepdoc/__init__.py` to match.
3. Add a section to `CHANGELOG.md` (any of these heading styles work):
   ```md
   ## [1.2.3] - 2026-06-01

   ### Bug Fixes
   - Fixed X
   
   ### Features  
   - Added Y
   ```
4. Also bump the version at the top of `AGENTS.md`. The website's
   `softwareVersion` is read from `pyproject.toml` automatically.
5. Open a PR, wait for `pytest` to pass, and merge. The workflow publishes to PyPI.
6. Then do the steps that are not automatic: deploy the website (Cloudflare Pages
   is direct-upload; `npm run deploy` in `web/`) and tell the hosted service
   maintainer to move the runner to the new version. The full checklist is
   in `AGENTS.md` under "Releasing the Python package".

### One-time PyPI setup (maintainers only)

1. On PyPI → `deepdoc` project → Publishing → add a Trusted Publisher:
   - Owner: `tss-pranavkumar`, repository: `deepdoc`, workflow: `release.yml`, environment: `pypi`
2. GitHub → Settings → Actions → General → Workflow permissions → `Read and write permissions`

---

## VS Code extension release flow

The extension workflow triggers when files under `vscode-extension/` change on `main`. It checks whether tag `vscode-extension-v<version>` exists, builds the extension, publishes to the Marketplace, and creates a GitHub Release.

### Steps for each release

1. Update `version` in `vscode-extension/package.json`.
2. Add a matching section to `vscode-extension/CHANGELOG.md`.
3. Commit and push to `main`.

### One-time Marketplace setup (maintainers only)

Create a VS Code Marketplace PAT with Manage scope for publisher `Pranawww` and add it as repo secret `VSCE_PAT` in GitHub → Settings → Secrets and variables → Actions.

---

## Questions?

Open an issue or reach out at `pranavdotdev@gmail.com`.
