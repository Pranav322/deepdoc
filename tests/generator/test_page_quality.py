"""Length, templates, revised pages and diagram paths."""

from __future__ import annotations

import pytest

from deepdoc.generator.generation import BucketGenerationEngine
from deepdoc.generator.page_lifecycle import _published_body
from deepdoc.generator.post_processors import fix_diagram_paths
from deepdoc.plan_contract import page_status
from deepdoc.planner import RepoScan
from deepdoc.prompts import (
    get_prompt_for_bucket,
    length_instruction,
    length_range,
    word_limit,
)
from tests.conftest import make_bucket, make_plan, make_planner_llm


def _bucket(title: str, style: str, bucket_type: str = "feature"):
    hints = {"prompt_style": style}
    return make_bucket(
        title, title.lower().replace(" ", "-"), [], bucket_type, generation_hints=hints
    )


@pytest.mark.parametrize("title", ["CLI Reference", "Command Line Tools", "Commands"])
def test_commands_never_get_the_http_template(title) -> None:
    for style in ("endpoint", "feature", "system"):
        prompt = get_prompt_for_bucket(_bucket(title, style), has_endpoints=False)
        assert "command-line documentation" in prompt
        assert "## Authentication" not in prompt


def test_endpoint_template_needs_endpoints() -> None:
    bucket = _bucket("Payments", "endpoint")
    assert "## Authentication" in get_prompt_for_bucket(bucket, has_endpoints=True)
    assert "feature documentation" in get_prompt_for_bucket(bucket, has_endpoints=False)


def test_length_depends_on_the_kind_and_size_of_a_page() -> None:
    feature = _bucket("Orders", "feature")
    assert length_range(feature) == (400, 800)
    assert length_range(feature, source_lines=9000) == (400, 1200)
    assert length_range(_bucket("Testing", "supporting"), 9000) == (150, 350)
    assert "Write 400-800 words" in length_instruction(feature)


def _engine(root, replies):
    scan = RepoScan(
        file_tree={},
        file_summaries={},
        api_endpoints=[],
        languages={},
        has_openapi=False,
        openapi_paths=[],
        total_files=0,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
    )
    bucket = make_bucket("Orders", "orders", [])
    llm = make_planner_llm()
    prompts: list[str] = []

    def complete(system: str, user: str) -> str:
        prompts.append(user)
        return replies.pop(0)

    llm.complete = complete
    engine = BucketGenerationEngine(
        root, {}, llm, scan, make_plan([bucket]), root / "docs"
    )
    return engine, bucket, prompts


def test_overlong_page_is_shortened_once(tmp_path) -> None:
    long = "# Orders\n\n" + "Orders are priced here. " * 600
    short = "# Orders\n\n" + "Orders are priced here. " * 120
    engine, bucket, prompts = _engine(tmp_path, [long, short])
    result = engine._generate_one(bucket, ("", ""))
    assert len(prompts) == 2 and "Edit it down to" in prompts[1]
    assert len(result.content.split()) < word_limit(bucket)


def test_failed_shortening_keeps_the_page(tmp_path) -> None:
    long = "# Orders\n\n" + "Orders are priced here. " * 600
    engine, bucket, _ = _engine(tmp_path, [long, "too short"])
    result = engine._generate_one(bucket, ("", ""))
    assert result.error is None
    assert len(result.content.split()) > word_limit(bucket)


def test_updates_revise_the_published_page(tmp_path) -> None:
    page = "# Orders\n\n" + "Orders are priced here. " * 60
    engine, bucket, prompts = _engine(tmp_path, [page, page, page])
    engine._generate_one(bucket, ("", ""))
    engine._generate_one(bucket, ("", ""))
    assert "<published_page>" not in prompts[1]
    engine.revise_published = True
    engine._generate_one(bucket, ("", ""))
    assert "<published_page>\n# Orders" in prompts[2]
    assert "deepdoc_generated" not in prompts[2]


def test_published_body_drops_what_deepdoc_added(tmp_path) -> None:
    page = tmp_path / "page.md"
    page.write_text(
        '---\ndeepdoc_status: "valid"\n---\n# Orders\n\n<details>\n'
        "<summary>Relevant source files</summary>\n\n- a.py\n\n</details>\n\n"
        "See [`a.py:3`](https://github.com/acme/shop/blob/abc123/a.py#L3).\n"
    )
    assert _published_body(page) == "# Orders\n\nSee `a.py:3`."
    page.write_text("---\nstub: true\n---\n# Stub\n")
    assert _published_body(page) == ""


def test_diagram_paths_must_exist(tmp_path) -> None:
    (tmp_path / "app/site").mkdir(parents=True)
    known = {"app/cli.py", "app/deep/engine.py"}
    diagram = (
        "```mermaid\nflowchart LR\n"
        '  A["CLI (app/cli.py)"] --> B["Site (app/site.py)"]\n'
        '  B --> C["Engine (app/engine.py)"] --> D["Ghost (app/ghost.py)"]\n```\n'
        "Outside app/ghost.py stays."
    )
    fixed = fix_diagram_paths(diagram, tmp_path, known)
    assert '"CLI (app/cli.py)"' in fixed
    assert '"Site (app/site)"' in fixed
    assert '"Engine (app/deep/engine.py)"' in fixed
    assert '"Ghost"' in fixed
    assert fixed.endswith("Outside app/ghost.py stays.")


def test_no_template_uses_syntax_the_site_cannot_render() -> None:
    from deepdoc.prompts import OVERVIEW_V2, PROMPT_STYLE_TEMPLATES

    prompts = [OVERVIEW_V2, *PROMPT_STYLE_TEMPLATES.values()]
    assert not [p for p in prompts if "/// " in p or "grid cards" in p]


@pytest.mark.parametrize(
    ("title", "bucket_type", "style", "expected"),
    [
        ("Getting Started", "setup", "training", "start_here_setup"),
        ("Status Glossary", "feature", "general", "domain_glossary"),
        ("Parser", "feature", "training", "feature"),
        ("Training Loop", "training", "training", "training"),
    ],
)
def test_styles_chosen_by_association_are_corrected(
    title, bucket_type, style, expected
) -> None:
    from deepdoc.prompts import PROMPT_STYLE_TEMPLATES

    prompt = get_prompt_for_bucket(_bucket(title, style, bucket_type))
    assert prompt == PROMPT_STYLE_TEMPLATES[expected]


def test_page_status_ignores_examples_in_the_body() -> None:
    body = "\n# Page\n\n```yaml\nstub: true\n```\n"
    assert page_status('---\ndeepdoc_status: "valid"\n---\n' + body) == ""
    assert page_status(body) == ""
    assert page_status('\n\n---\ndeepdoc_status: "invalid"\n---\n') == "invalid"
    assert page_status("---\nstub: true\n---\n# Page\n") == "stub"
    assert page_status('---\ndeepdoc_status: "invalid"\n---\n') == "invalid"


def test_diagram_cleanup_keeps_calls_and_dotted_names(tmp_path) -> None:
    diagram = (
        "```mermaid\nsequenceDiagram\n  A->>B: run()\n"
        '  N["Types (src/index.d.ts)"] --> T["src/app.test.ts"]\n```'
    )
    known = {"src/index.d.ts", "src/app.test.ts"}
    assert fix_diagram_paths(diagram, tmp_path, known) == diagram


def test_endpoint_family_about_a_glossary_stays_api_reference() -> None:
    bucket = _bucket("Glossary API Endpoints", "endpoint")
    assert "## Authentication" in get_prompt_for_bucket(bucket, has_endpoints=True)


def test_rewriting_a_page_that_does_not_fit_is_announced(tmp_path, capsys) -> None:
    page = "# Orders\n\n" + "Orders are priced here. " * 60
    engine, bucket, prompts = _engine(tmp_path, [page, page])
    engine._generate_one(bucket, ("", ""))
    path = engine.output_dir / "orders.md"
    path.write_text(path.read_text() + "word " * 200_000)
    engine.revise_published = True
    result = engine._generate_one(bucket, ("", ""))
    assert result.error is None
    assert "<published_page>" not in prompts[-1]
    assert "written again from scratch" in " ".join(capsys.readouterr().out.split())


def test_diagram_labels_are_never_emptied(tmp_path) -> None:
    known = {"src/a.py", "api/views.py"}
    diagram = (
        "```mermaid\nflowchart LR\n"
        "  A[src/missing/x.py] -->|src/gone/y.py| B((src/no/z.py))\n"
        '  B --> C["GET api/v1/users.json"] --> D["Load (src/no/z.py)"]\n'
        '  D --> E["lib/other.js"]\n```'
    )
    fixed = fix_diagram_paths(diagram, tmp_path, known)
    assert "A[x.py] -->|y.py| B((z.py))" in fixed
    assert '"GET api/v1/users.json"' in fixed
    assert 'D["Load"]' in fixed
    assert '"lib/other.js"' in fixed


def test_length_follows_the_corrected_template() -> None:
    setup = _bucket("Getting Started", "training", "setup")
    assert length_range(setup) == (300, 600)
    command = _bucket("CLI Reference", "endpoint")
    assert length_range(command, has_endpoints=False) == (400, 800)


def test_planned_section_names_become_headings(tmp_path) -> None:
    page = "# Orders\n\n## order_history\n\n" + "Orders are priced here. " * 60
    page += "\n\n## parse_args\n\nParses.\n"
    engine, bucket, prompts = _engine(tmp_path, [page])
    bucket.required_sections = ["order_history"]
    content = engine._generate_one(bucket, ("", "")).content
    assert "## Order history" in content
    assert "## parse_args" in content  # a function name in someone's code
    assert "order_history" not in prompts[0]
