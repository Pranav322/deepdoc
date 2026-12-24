from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from deepdoc.changelog_writer import _build_md, _page_urls
from deepdoc.generator.site_links import (
    dead_links_in_handwritten_pages,
    repair_site_links,
)
from deepdoc.persistence_v2 import save_plan
from tests.conftest import make_bucket, make_plan


def _site(tmp_path: Path, body: str) -> tuple[Path, object]:
    docs = tmp_path / "docs"
    (docs / "api").mkdir(parents=True)
    (docs / "index.md").write_text("# Home\n")
    (docs / "billing.md").write_text("# Billing\n")
    (docs / "handwritten.md").write_text("[gone](/missing)\n")
    (docs / "api" / "orders.md").write_text(body)
    plan = make_plan(
        [
            make_bucket(
                "Intro",
                "project-overview",
                [],
                generation_hints={"is_introduction_page": True},
            ),
            make_bucket("Billing", "billing", []),
            make_bucket(
                "Orders", "api/orders", ["src/a/tax.py", "src/a/x.py", "src/b/x.py"]
            ),
            make_bucket("Failed Page", "failed", []),
        ]
    )
    return docs, plan


def _repair(tmp_path: Path, body: str) -> str:
    docs, plan = _site(tmp_path, body)
    repair_site_links(tmp_path, docs, plan)
    return (docs / "api" / "orders.md").read_text()


def test_links_to_renamed_introduction_point_home(tmp_path) -> None:
    assert _repair(tmp_path, "[Intro](/project-overview#start)") == "[Intro](/#start)"


def test_markdown_file_links_become_site_urls(tmp_path) -> None:
    body = "[a](billing.md#x) [b](../billing.md) [c](orders.md) [d](/billing/)"
    assert _repair(tmp_path, body) == (
        "[a](/billing#x) [b](/billing) [c](/api/orders) [d](/billing)"
    )


def test_links_without_a_page_keep_only_their_text(tmp_path) -> None:
    body = "[Failed Page](/failed) and [`x`](nope.md)"
    assert _repair(tmp_path, body) == "Failed Page and `x`"


def test_endpoint_links_drop_the_unpublished_api_prefix(tmp_path) -> None:
    assert _repair(tmp_path, "[pay](/api/billing)") == "[pay](/billing)"


def test_external_asset_anchor_and_code_links_are_untouched(tmp_path) -> None:
    body = (
        "[x](https://a.dev/b.md) [y](#here) [z](/logo.png) `[c](/gone)`\n"
        "```md\n[d](/gone)\n```\n![i](/gone)"
    )
    assert _repair(tmp_path, body) == body


def test_relative_links_without_an_extension_reach_pages(tmp_path) -> None:
    assert _repair(tmp_path, "[b](billing) [gone](nowhere)") == "[b](/billing) gone"


def test_shorter_fences_do_not_end_a_longer_code_block(tmp_path) -> None:
    block = "````md\n```\n[a](billing.md)\n```\n[b](billing.md)\n````\n"
    assert _repair(tmp_path, block + "[c](billing.md)") == block + "[c](/billing)"


def test_repair_reports_the_pages_it_changed(tmp_path) -> None:
    docs, plan = _site(tmp_path, "[b](billing.md)")
    assert repair_site_links(tmp_path, docs, plan) == ["api/orders"]
    assert repair_site_links(tmp_path, docs, plan) == []


def test_handwritten_pages_are_never_modified(tmp_path) -> None:
    docs, plan = _site(tmp_path, "")
    repair_site_links(tmp_path, docs, plan)
    assert (docs / "handwritten.md").read_text() == "[gone](/missing)\n"


def test_changelog_links_only_existing_pages(tmp_path) -> None:
    docs, plan = _site(tmp_path, "")
    save_plan(plan, tmp_path)
    entry = {"pages_updated": ["project-overview", "api/orders", "failed"]}
    markdown = _build_md([entry], _page_urls(tmp_path, docs))
    assert "](/)" in markdown
    assert "](/api/orders)" in markdown
    assert "/failed" not in markdown


@pytest.fixture
def source_repo(tmp_path: Path) -> Path:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("x = 1\n")
    (tmp_path / "README.md").write_text("# Readme\n")
    return tmp_path


def _git_repo(root: Path):
    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        return subprocess.check_output(["git", *identity, *args], cwd=root, text=True)

    git("init", "-q")
    git("remote", "add", "origin", "https://github.com/acme/shop.git")
    return git


def test_source_links_use_the_commit_each_page_documents(source_repo) -> None:
    git = _git_repo(source_repo)
    git("add", "pkg")
    git("commit", "-qm", "one")
    first = git("rev-parse", "--short", "HEAD").strip()
    git("add", "README.md")
    git("commit", "-qm", "two")
    page = f'---\ndeepdoc_generated_commit: "{first}"\n---\n'

    repaired = _repair(source_repo, page + "[init](pkg/__init__.py) [r](README.md)")

    # README.md is not part of the documented commit, so its URL would be a 404.
    url = f"https://github.com/acme/shop/blob/{first}/pkg/__init__.py"
    assert repaired == page + f"[init]({url}) r"


def test_source_links_open_on_github_at_the_documented_commit(source_repo) -> None:
    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        return subprocess.check_output(
            ["git", *identity, *args], cwd=source_repo, text=True
        ).strip()

    git("init", "-q")
    git("add", "pkg", "README.md")
    git("commit", "-qm", "init")
    git("remote", "add", "origin", "git@github.com:acme/shop.git")
    base = f"https://github.com/acme/shop/blob/{git('rev-parse', '--short', 'HEAD')}"

    body = "[pkg/__init__.py](pkg/__init__.py) [init](pkg/__init__.py:1) [r](README.md)"

    assert _repair(source_repo, body) == (
        f"[`pkg/__init__.py`]({base}/pkg/__init__.py) "
        f"[init]({base}/pkg/__init__.py#L1) [r]({base}/README.md)"
    )


def test_source_links_without_a_remote_become_code(source_repo) -> None:
    body = "- [pkg/__init__.py](pkg/__init__.py)\n- [out](../../etc/passwd)"
    assert _repair(source_repo, body) == ("- `pkg/__init__.py`\n- out")


def test_bare_file_names_resolve_only_when_unambiguous(tmp_path) -> None:
    assert _repair(tmp_path, "[tax.py](tax.py) [the x file](x.py)") == (
        "`tax.py` the x file"
    )


def test_dead_links_in_handwritten_pages_are_reported(tmp_path) -> None:
    docs, _ = _site(tmp_path, "")
    (docs / "guide.md").write_text(
        "[ok](/billing) [md](billing.md) [web](https://a.dev)\n"
        "````md\n```\n[x](/gone)\n```\n[y](/gone)\n````\n[bad](/old-page)\n"
    )
    generated = {docs / "index.md", docs / "billing.md", docs / "api/orders.md"}
    assert dead_links_in_handwritten_pages(docs, generated) == {
        "guide.md": ["/old-page"],
        "handwritten.md": ["/missing"],
    }
