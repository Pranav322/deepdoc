"""Post-generation cross-bucket consistency pass.

After all pages are generated independently, makes a single LLM call to
identify cross-linking gaps — pages that discuss concepts documented
elsewhere but don't link to them — and injects a "See also" callout.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from rich.console import Console

from ..output_safety import write_generated_page
from ..llm import LLMClient
from ..plan_contract import bucket_output_path, bucket_site_path
from .generation import GenerationResult

console = Console()

CONSISTENCY_SYSTEM = (
    "You are a documentation reviewer. "
    "Your job is to identify cross-linking gaps between independently generated "
    "documentation pages. A gap exists when page A discusses concepts that are clearly "
    "documented on page B but contains no link to page B. "
    "Return only valid JSON — no prose, no markdown fences."
)

_LINK_TARGET_RE = re.compile(r"\]\(([^)#?\s]+)")
_H2_RE = re.compile(r"^## (.+)", re.MULTILINE)


class CrossBucketConsistencyPass:
    """Single post-generation LLM pass to detect and patch cross-link gaps."""

    def __init__(
        self, llm: LLMClient, repo_root: Path, output_dir: Path, cfg: dict[str, Any]
    ) -> None:
        self.llm = llm
        self.repo_root = repo_root
        self.output_dir = output_dir
        self.cfg = cfg

    def run(self, results: list[GenerationResult]) -> int:
        """Detect cross-link gaps and inject 'See also' callouts.

        Returns the number of pages patched (0 if nothing to do or LLM fails).
        """
        if not self.cfg.get("consistency_pass", True):
            return 0

        successful = [r for r in results if r.content and not r.error]
        if len(successful) < 2:
            return 0

        slug_to_title = {r.bucket.slug: r.bucket.title for r in successful}
        buckets = {r.bucket.slug: r.bucket for r in successful}

        page_summaries = self._build_summaries(successful)
        user_prompt = self._build_prompt(page_summaries)

        try:
            response = self.llm.complete(CONSISTENCY_SYSTEM, user_prompt)
        except Exception as exc:
            console.print(
                f"[dim yellow]  consistency pass: LLM call failed ({exc})[/dim yellow]"
            )
            return 0

        cross_links = self._parse_response(response)
        if cross_links is None:
            return 0

        patched = 0
        for item in cross_links:
            from_slug = item.get("from_slug", "")
            to_slug = item.get("to_slug", "")
            reason = item.get("reason", "")
            if not from_slug or not to_slug or from_slug == to_slug:
                continue
            if to_slug not in buckets or from_slug not in buckets:
                continue
            page_path = self.output_dir / bucket_output_path(buckets[from_slug])
            if not page_path.exists():
                continue
            content = page_path.read_text(encoding="utf-8")
            to_url = bucket_site_path(buckets[to_slug])
            if self._links_to(content, {to_slug, to_url}):
                continue
            to_title = slug_to_title[to_slug]
            callout = (
                f"\n\n> [!NOTE]\n> **See also:** [{to_title}]({to_url}) — "
                f"{' '.join(str(reason).split())}\n"
            )
            write_generated_page(
                self.repo_root, self.output_dir, page_path, content.rstrip() + callout
            )
            patched += 1

        return patched

    @staticmethod
    def _links_to(content: str, destinations: set[str]) -> bool:
        """True when a link reaches one of the pages, in URL or ``.md`` form."""
        wanted = {destination.strip("/") for destination in destinations}
        return any(
            target.removeprefix("./").removesuffix(".md").strip("/") in wanted
            for target in _LINK_TARGET_RE.findall(content)
        )

    # ── helpers ──────────────────────────────────────────────────────────

    def _build_summaries(self, results: list[GenerationResult]) -> str:
        lines: list[str] = []
        for r in results:
            headings = _H2_RE.findall(r.content or "")[:6]
            heading_str = ", ".join(headings) if headings else "(no sections)"
            lines.append(
                f"- slug={r.bucket.slug} | title={r.bucket.title} "
                f"| type={r.bucket.bucket_type} | sections=[{heading_str}]"
            )
        return "\n".join(lines)

    def _build_prompt(self, page_summaries: str) -> str:
        return (
            f"You have the following documentation pages ({page_summaries.count(chr(10)) + 1} total).\n"
            "Identify pairs where page A discusses concepts clearly documented on page B "
            "but has no link to it.\n\n"
            f"Pages:\n{page_summaries}\n\n"
            'Return JSON: {"cross_links": [{"from_slug": "...", "to_slug": "...", "reason": "..."}]}\n\n'
            "Rules:\n"
            "- Write each reason for the reader of page A, in under 12 words: what page B "
            "tells them. Example: 'how prices are rounded'. Never comment on the pages\n"
            "- Only suggest links genuinely useful to a developer reading page A\n"
            "- Do not suggest obvious/redundant links (e.g. intro → everything)\n"
            "- At most one suggestion per page, and 20 in total"
        )

    def _parse_response(self, response: str) -> list[dict[str, str]] | None:
        text = response.strip()
        if text.startswith("```"):
            lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
            text = "\n".join(lines).strip()
        try:
            data = json.loads(text)
            return data.get("cross_links", [])
        except Exception:
            console.print(
                "[dim yellow]  consistency pass: could not parse LLM response[/dim yellow]"
            )
            return None
