"""Mask source comments while preserving offsets for route evidence."""

from __future__ import annotations


def mask_comments(source: str, *, hash_comments: bool = False) -> str:
    """Blank out ``//``, ``/* */`` (and optionally ``#``) comments.

    Every masked character becomes a space except newlines, so offsets and line
    numbers are unchanged. Comment markers inside quoted strings (``"http://x"``)
    are left alone. ``#[`` is a PHP attribute, not a comment.
    """
    out = list(source)
    index = 0
    quote = ""
    length = len(source)
    while index < length:
        char = source[index]
        next_char = source[index + 1] if index + 1 < length else ""
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in {"'", '"', "`"}:
            quote = char
            index += 1
            continue
        if char == "/" and next_char == "/":
            end = source.find("\n", index)
            end = length if end < 0 else end
        elif hash_comments and char == "#" and next_char != "[":
            end = source.find("\n", index)
            end = length if end < 0 else end
        elif char == "/" and next_char == "*":
            close = source.find("*/", index + 2)
            end = length if close < 0 else close + 2
        else:
            index += 1
            continue
        for cursor in range(index, end):
            if out[cursor] != "\n":
                out[cursor] = " "
        index = end
    return "".join(out)
