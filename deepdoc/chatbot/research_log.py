"""The passages a research session has read, with one ID each for the whole session."""

from __future__ import annotations

from collections.abc import Callable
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
        self.passages: list[dict[str, Any]] = []
        self.documents: dict[str, str] = {}
        self.hits: list[Any] = []
        self._ids: dict[tuple[str, int, int], str] = {}

    def show_hit(self, hit: Any, max_chars: int = 0) -> str:
        """Text of a search result for the prompt, with its ID and location."""
        record = getattr(hit, "record", hit)
        path = str(getattr(record, "file_path", "") or "")
        text = str(getattr(record, "text", "") or "")
        start = int(getattr(record, "start_line", 0) or 0)
        end = int(getattr(record, "end_line", 0) or 0)
        if not any(seen is hit for seen in self.hits):
            self.hits.append(hit)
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
        label = self.documents.setdefault(path, f"D{len(self.documents) + 1}")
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
            self._ids[key] = f"E{len(self.passages) + 1}"
            self.passages.append(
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
