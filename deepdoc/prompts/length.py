"""How long a page should be, by what it is for."""

from __future__ import annotations

from .selectors import page_style

# Words of finished page, without frontmatter.
_RANGES = {
    "introduction": (400, 700),
    "endpoint_ref": (200, 450),
    "endpoint": (400, 1000),
    "supporting": (150, 350),
    "research_context": (200, 400),
    "domain_glossary": (250, 600),
    "start_here_setup": (300, 600),
    "start_here_index": (400, 700),
    "debug_runbook": (350, 700),
    "database": (400, 1000),
    "database_overview": (250, 600),
    "database_group": (400, 1000),
}
_DEFAULT_RANGE = (400, 800)
_MAX_API_WORDS = 2200
# A page this far past its target is rewritten once.
_TOLERANCE = 1.8


def length_range(
    bucket, source_lines: int = 0, *, has_endpoints: bool = True, routes: int = 0
) -> tuple[int, int]:
    """Target word range. Pages that cover a lot of code may be longer."""
    style = page_style(bucket, has_endpoints=has_endpoints)
    low, high = _RANGES.get(style, _DEFAULT_RANGE)
    if (low, high) == _DEFAULT_RANGE and source_lines > 3000:
        high = 1200
    if style == "endpoint":
        # Room for the routes that matter. The page decides which ones do.
        high = min(_MAX_API_WORDS, high + 40 * max(0, routes - 10))
    return low, high


def word_limit(
    bucket, source_lines: int = 0, *, has_endpoints: bool = True, routes: int = 0
) -> int:
    high = length_range(
        bucket, source_lines, has_endpoints=has_endpoints, routes=routes
    )[1]
    return int(high * _TOLERANCE)


def length_instruction(
    bucket, source_lines: int = 0, *, has_endpoints: bool = True, routes: int = 0
) -> str:
    low, high = length_range(
        bucket, source_lines, has_endpoints=has_endpoints, routes=routes
    )
    return f"""

## Length and focus
Write {low}-{high} words. Shorter is better when nothing important is lost.
- Open with 1-3 sentences: what this is, and when a reader needs it. No heading before them except the title.
- Put what most readers came for first: how to use it, or what happens. Internals come after.
- The outline above is a menu. Leave out every section that would have little specific to say, and never write that a section does not apply.
- Say each thing once. Do not follow a table with prose that repeats it.
- Describe the behavior and the few branches that would surprise a reader. Do not walk through the code line by line.
- Cite the source file where you introduce something, not on every mention.
- Never mention "the evidence", "the provided source" or these instructions. State what the code does. If something is unknown, leave it out.
"""


__all__ = ["length_instruction", "length_range", "word_limit"]
