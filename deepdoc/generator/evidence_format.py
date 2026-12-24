"""Source rendering, owned symbol spans and compressed coverage cards."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass, field

from ..parser.base import ParsedFile, Symbol


@dataclass
class FileEvidenceCard:
    """Compressed coverage record for a tracked file."""

    file_path: str
    role: str
    summary: str
    key_symbols: list[str] = field(default_factory=list)
    key_routes: list[str] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)
    integration_signals: list[str] = field(default_factory=list)
    config_signals: list[str] = field(default_factory=list)
    database_signals: list[str] = field(default_factory=list)
    raw_source_included: bool = False
    targeted_snippet: str = ""


def _unowned_ratio(symbols: list[Symbol], owned: set[str]) -> float:
    """Fraction of file symbols not owned by the current bucket."""
    if not symbols:
        return 0.0
    return sum(1 for s in symbols if s.name not in owned) / len(symbols)


def format_compressed_cards(cards: list[FileEvidenceCard], target: int) -> str:
    """Render compressed evidence cards for files not included as raw source."""
    if not cards:
        return ""

    verbose_blocks: list[str] = []
    for card in cards:
        block = [
            f"### Card: `{card.file_path}`",
            f"- Role: {card.role}",
            f"- Summary: {card.summary}",
        ]
        if card.key_symbols:
            block.append(f"- Key symbols: {', '.join(card.key_symbols)}")
        if card.key_routes:
            block.append(f"- Key routes: {', '.join(card.key_routes)}")
        if card.imports:
            block.append(f"- Imports: {', '.join(card.imports)}")
        if card.integration_signals:
            block.append(
                f"- Integration signals: {', '.join(card.integration_signals)}"
            )
        if card.config_signals:
            block.append(f"- Config signals: {', '.join(card.config_signals)}")
        if card.database_signals:
            block.append(f"- Database signals: {', '.join(card.database_signals)}")
        if card.targeted_snippet:
            block.append("```")
            block.append(card.targeted_snippet)
            block.append("```")
        verbose_blocks.append("\n".join(block))

    verbose_context = "\n\n".join(verbose_blocks)
    if len(verbose_context) <= target and len(cards) <= 25:
        return verbose_context

    compact_lines = []
    for card in cards:
        details: list[str] = [card.role]
        if card.key_symbols:
            details.append(f"symbols={', '.join(card.key_symbols[:4])}")
        if card.key_routes:
            details.append(f"routes={', '.join(card.key_routes[:3])}")
        if card.integration_signals:
            details.append(f"integrations={', '.join(card.integration_signals[:2])}")
        if card.config_signals:
            details.append(f"signals={', '.join(card.config_signals[:2])}")
        if card.database_signals:
            details.append(f"database={', '.join(card.database_signals[:2])}")
        compact_lines.append(
            f"- `{card.file_path}`: {card.summary} [{' | '.join(details)}]"
        )
    return "\n".join(compact_lines)


@dataclass(frozen=True)
class SourceFormatter:
    """Format source tiers according to configured line thresholds."""

    large_file_lines: int
    giant_file_lines: int

    def render(
        self,
        src_file: str,
        content: str,
        line_count: int,
        parsed: ParsedFile | None,
        owned_symbols_set: set[str],
        handler_lines: Collection[int] = frozenset(),
    ) -> tuple[str, str]:
        # Build header block
        header = f"\n### File: `{src_file}` ({line_count} lines)\n"
        if parsed and parsed.symbols:
            header += "**Symbols:**\n"
            for s in parsed.symbols:
                # If we have owned_symbols, mark which ones are relevant
                marker = (
                    " ⭐" if owned_symbols_set and s.name in owned_symbols_set else ""
                )
                header += f"- {s.kind} `{s.name}` (line {s.start_line}){marker}"
                if s.docstring:
                    header += f": {s.docstring[:150]}"
                header += "\n"
            header += "\n"
        if parsed and parsed.imports:
            header += f"**Imports**: {', '.join(parsed.imports[:15])}\n\n"

        # Choose tier
        if line_count <= self.large_file_lines:
            if (
                owned_symbols_set
                and parsed
                and parsed.symbols
                and _unowned_ratio(parsed.symbols, owned_symbols_set) > 0.5
            ):
                code = self._extract_owned_symbol_bodies(
                    parsed, content, owned_symbols_set
                )
            else:
                code = content
        elif line_count <= self.giant_file_lines:
            code = self.extract_signatures(parsed, content)
        else:
            # Tier 3 — if giant file with clusters, focus on relevant symbols
            code = self._extract_key_sections(
                parsed, content, src_file, owned_symbols_set, handler_lines
            )

        return header, code

    def extract_signatures(self, parsed: ParsedFile | None, content: str) -> str:
        """Tier 2: signatures + deeper body excerpts, scaled from config thresholds."""
        if not parsed or not parsed.symbols:
            lines = content.splitlines()
            fallback_limit = max(150, min(300, self.large_file_lines // 2))
            return "\n".join(lines[:fallback_limit]) + (
                "\n... [truncated]" if len(lines) > fallback_limit else ""
            )

        content_lines = content.splitlines()
        result: list[str] = []
        seen: set[int] = set()
        excerpt_limit = max(30, min(80, self.large_file_lines // 10))
        full_body_limit = max(40, min(100, self.large_file_lines // 8))

        # Calculate actual end line for each symbol (next symbol's start or end of file)
        symbol_ends: list[int] = []
        for idx, symbol in enumerate(parsed.symbols):
            if idx + 1 < len(parsed.symbols):
                symbol_ends.append(parsed.symbols[idx + 1].start_line - 1)
            else:
                symbol_ends.append(len(content_lines))

        for idx, symbol in enumerate(parsed.symbols):
            start = max(0, symbol.start_line - 1)
            actual_end = symbol_ends[idx]
            body_length = actual_end - start

            # Include full short bodies; otherwise take a deeper excerpt.
            if body_length <= full_body_limit:
                end = actual_end
            else:
                end = min(start + excerpt_limit, len(content_lines))

            for i in range(start, end):
                if i not in seen:
                    result.append(content_lines[i])
                    seen.add(i)
            if end < actual_end and end not in seen:
                result.append(
                    f"    ... [{actual_end - end} more lines in {symbol.name}]"
                )

        return "\n".join(result)

    def _extract_key_sections(
        self,
        parsed: ParsedFile | None,
        content: str,
        file_path: str,
        owned_symbols: set[str],
        handler_lines: Collection[int] = frozenset(),
    ) -> str:
        """Tier 3: header + key symbol bodies, prioritizing owned symbols with full bodies."""
        lines = content.splitlines()
        header = "\n".join(lines[:30])

        if not parsed or not parsed.symbols:
            return header + "\n... [large file — see symbol list above]"

        def _symbol_end(idx: int) -> int:
            if idx + 1 < len(parsed.symbols):
                return parsed.symbols[idx + 1].start_line - 1
            return len(lines)

        # Fifty handlers called "on_post" say nothing about which one is meant.
        names = Counter(s.name for s in parsed.symbols)

        def _is_owned(symbol: Symbol) -> bool:
            if symbol.start_line in handler_lines:
                return True
            unclear = bool(handler_lines) and names[symbol.name] > 1
            return symbol.name in owned_symbols and not unclear

        # If we have owned_symbols AND this is a giant file with clusters,
        # prioritize showing those symbols
        if owned_symbols or handler_lines:
            priority = [(i, s) for i, s in enumerate(parsed.symbols) if _is_owned(s)]
            priority.sort(key=lambda item: item[1].start_line not in handler_lines)
            others = [(i, s) for i, s in enumerate(parsed.symbols) if not _is_owned(s)]
            # Show priority symbols first, then fill with others up to 40
            indexed_symbols = priority + others[: max(0, 40 - len(priority))]
        else:
            indexed_symbols = list(enumerate(parsed.symbols[:40]))

        sig_lines: list[str] = ["\n\n# [Key Symbol Bodies]"]
        owned_excerpt_limit = max(60, min(120, self.giant_file_lines // 25))
        secondary_excerpt_limit = max(20, min(40, self.giant_file_lines // 80))
        for orig_idx, symbol in indexed_symbols:
            start = max(0, symbol.start_line - 1)
            sym_end = _symbol_end(orig_idx)
            is_owned = _is_owned(symbol)

            if is_owned:
                max_body = owned_excerpt_limit
            else:
                max_body = secondary_excerpt_limit

            end = min(start + max_body, sym_end, len(lines))
            marker = " [OWNED — full body]" if is_owned else ""
            sig_lines.append(f"\n# {symbol.kind}: {symbol.name}{marker}")
            sig_lines.extend(lines[start:end])
            if end < sym_end:
                sig_lines.append(f"    ... [{sym_end - end} more lines]")

        return header + "\n".join(sig_lines)

    def _extract_owned_symbol_bodies(
        self,
        parsed: ParsedFile,
        content: str,
        owned_symbols: set[str],
    ) -> str:
        """Tier 0.5: file header + full bodies of owned symbols only.

        Activated for Tier 1 files when owned_symbols is set and more than half
        the file's symbols are unowned — avoids sending irrelevant functions to
        the LLM.
        """
        lines = content.splitlines()

        # File header: everything up to the first def/class/async def (≤60 lines)
        header_end = 0
        for i, line in enumerate(lines[:60]):
            stripped = line.strip()
            if stripped.startswith(("def ", "class ", "async def ")):
                header_end = i
                break
        header = "\n".join(lines[:header_end]) if header_end else ""

        # Precompute symbol end lines — prefer Symbol.end_line, fall back to
        # next symbol's start minus 1 (same pattern as _extract_key_sections).
        def _sym_end(idx: int) -> int:
            sym = parsed.symbols[idx]
            if sym.has_known_range():
                return sym.end_line
            if idx + 1 < len(parsed.symbols):
                return parsed.symbols[idx + 1].start_line - 1
            return len(lines)

        body_parts: list[str] = []
        for idx, sym in enumerate(parsed.symbols):
            if sym.name not in owned_symbols:
                continue
            start = max(0, sym.start_line - 1)
            end = _sym_end(idx)
            body_parts.append("\n".join(lines[start:end]))

        if not body_parts:
            # owned_symbols listed names that don't match any parsed symbol in
            # this file — include header + a safe leading chunk so the page
            # still has some source context.
            fallback = "\n".join(lines[: min(60, len(lines))])
            return f"{header}\n\n{fallback}" if header else fallback

        total = len(parsed.symbols)
        owned_count = len(body_parts)
        marker = f"# [Owned symbols only — {owned_count} of {total} in file]"
        joined = "\n\n".join(body_parts)
        return (
            f"{header}\n\n{marker}\n\n{joined}" if header else f"{marker}\n\n{joined}"
        )
