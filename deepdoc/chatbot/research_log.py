"""The passages a research session has read, with one ID each for the whole session."""

from __future__ import annotations

from collections.abc import Callable
import re
from typing import Any


class ResearchLog:
    """Numbers source passages E1, E2, ... and documents D1, D2, ...

    The findings, the final answer and the source cards all use these IDs, so the
    evidence shown is the evidence the answer was written from.
    """

    def __init__(
        self,
        archive: dict[str, str] | None = None,
        is_source: Callable[[dict[str, Any]], bool] | None = None,
    ):
        self._archive = archive or {}
        self._is_source = is_source or (
            lambda row: bool(row["file_path"]) and row["kind"] != "relationship"
        )
        self._passages: list[dict[str, Any]] = []
        self._documents: dict[str, str] = {}
        # What was shown of each document, by its ID.
        self.document_texts: dict[str, str] = {}
        self._hits: list[tuple[Any, str]] = []
        self._shown: set[str] = set()
        self._ids: dict[tuple[str, int, int], str] = {}

    def mark_shown(self, prompt: str) -> None:
        """Remember what is in a prompt. The rest did not fit, so it proves nothing."""
        self._shown.update(re.findall(r"^\[([ED]\d+)\] ", prompt, re.MULTILINE))

    @property
    def passages(self) -> list[dict[str, Any]]:
        return [p for p in self._passages if p["evidence_id"] in self._shown]

    @property
    def documents(self) -> dict[str, str]:
        return {
            p: label for p, label in self._documents.items() if label in self._shown
        }

    @property
    def hits(self) -> list[Any]:
        return [hit for hit, label in self._hits if not label or label in self._shown]

    def show_hit(self, hit: Any, max_chars: int = 0) -> str:
        """Text of a search result for the prompt, with its ID and location."""
        text = self._text_of(hit, max_chars)
        label = re.match(r"\[([ED]\d+)\] ", text)
        if not any(seen is hit for seen, _ in self._hits):
            self._hits.append((hit, label[1] if label else ""))
        return text

    def _text_of(self, hit: Any, max_chars: int) -> str:
        record = getattr(hit, "record", hit)
        path = str(getattr(record, "file_path", "") or "")
        text = str(getattr(record, "text", "") or "")
        start = int(getattr(record, "start_line", 0) or 0)
        end = int(getattr(record, "end_line", 0) or 0)
        row = {
            "kind": str(getattr(record, "kind", "") or "code"),
            "file_path": path,
            "start_line": start,
            "end_line": end,
            "text": text,
            "symbol_names": list(getattr(record, "symbol_names", []) or []),
            "source_kind": str(getattr(record, "source_kind", "") or ""),
            "artifact_type": str(getattr(record, "artifact_type", "") or ""),
            "score": float(getattr(hit, "score", 0.0) or 0.0),
        }
        if start > 0 and end >= start and self._is_source(row):
            return self.show_lines(path, start, end, max_chars, row)
        text = text[:max_chars] if max_chars else text
        document = str(getattr(record, "doc_path", "") or "")
        if not document and row["kind"] != "relationship":
            document = path  # Prose in the code index, such as a README.
        if document:
            return self._show_document(document, text)
        return f"From `{path or 'unknown'}` (no ID, so do not cite it):\n{text}"

    def _show_document(self, path: str, text: str) -> str:
        label = self._documents.setdefault(path, f"D{len(self._documents) + 1}")
        before = self.document_texts.get(label, "")
        if text not in before:
            self.document_texts[label] = f"{before}\n{text}".strip()
        return f"[{label}] document {path}\n{text}"

    def show_lines(
        self,
        path: str,
        start: int,
        end: int,
        max_chars: int = 0,
        row: dict[str, Any] | None = None,
    ) -> str:
        """Lines of a file with an ID that covers exactly what is shown."""
        lines = self._archive.get(path, "").splitlines()[start - 1 : end]
        if not lines:
            text = str((row or {}).get("text", ""))
            if text.startswith("File: "):
                # Indexed text starts with a description that is not in the file.
                text = text.partition("\n\n")[2]
            lines = text.splitlines()
        if max_chars:
            size, kept = 0, 0
            for line in lines:
                size += len(line) + 1
                if kept and size > max_chars:
                    break
                kept += 1
            lines = lines[:kept]
        end = start + max(len(lines), 1) - 1
        if row is None and not self._is_source(
            {"kind": "code", "file_path": path, "source_kind": "", "artifact_type": ""}
        ):
            return self._show_document(path, "\n".join(lines))
        key = (path, start, end)
        if key not in self._ids:
            self._ids[key] = f"E{len(self._passages) + 1}"
            self._passages.append(
                {
                    "kind": "code",
                    "score": 1.0,
                    "reason": "research_step",
                    **(row or {}),
                    "file_path": path,
                    "start_line": start,
                    "end_line": end,
                    "text": "\n".join(lines),
                    "evidence_id": self._ids[key],
                }
            )
        return f"[{self._ids[key]}] {path}:{start}-{end}\n" + "\n".join(lines)


__all__ = ["ResearchLog"]
