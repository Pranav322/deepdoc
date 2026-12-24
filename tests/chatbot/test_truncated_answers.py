from __future__ import annotations

import pytest

from deepdoc.chatbot.answer_mixin import TRUNCATED_ANSWER_NOTICE, AnswerMixin
from deepdoc.llm import LLMOutputTruncatedError


class _Client:
    def __init__(self, *replies: tuple[str, bool]) -> None:
        self.replies = list(replies)

    def complete(self, system: str, user: str) -> str:
        text, truncated = self.replies.pop(0)
        if truncated:
            raise LLMOutputTruncatedError("truncated", text)
        return text

    def complete_stream(self, system: str, user: str):
        text, truncated = self.replies.pop(0)
        yield text
        if truncated:
            raise LLMOutputTruncatedError("truncated", text)


def _answer(client: _Client, *, retries: int = 2, callback=None) -> str:
    service = AnswerMixin()
    service.chat_client = client
    service.chat_cfg = {"answer": {"continuation_retries": retries}}
    return service._complete_with_continuation("system", "user", callback)


@pytest.mark.parametrize("streamed", [False, True])
def test_short_truncated_answer_is_continued(streamed) -> None:
    client = _Client(("The router loads", True), ("the handlers from disk.", False))
    tokens: list[str] = []

    answer = _answer(client, callback=tokens.append if streamed else None)

    assert "The router loads" in answer
    assert "the handlers from disk." in answer
    assert TRUNCATED_ANSWER_NOTICE not in answer
    assert client.replies == []
    assert tokens == (["The router loads"] if streamed else [])


def test_answer_still_truncated_after_retries_says_so() -> None:
    client = _Client(("First part", True), ("second part", True))

    answer = _answer(client, retries=1)

    assert "second part" in answer
    assert answer.endswith(TRUNCATED_ANSWER_NOTICE)


def test_failed_continuation_keeps_the_partial_answer() -> None:
    answer = _answer(_Client(("First part", True), ("", True)))

    assert answer == "First part" + TRUNCATED_ANSWER_NOTICE


@pytest.mark.parametrize("streamed", [False, True])
def test_truncated_empty_answer_is_an_error(streamed) -> None:
    with pytest.raises(LLMOutputTruncatedError):
        _answer(_Client(("", True)), callback=(lambda _: None) if streamed else None)
