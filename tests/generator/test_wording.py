"""Sentences about the prompt's evidence never reach a reader."""

import pytest

from deepdoc.generator.wording import drop_evidence_talk


@pytest.mark.parametrize(
    "sentence",
    [
        "The exact payload schema is not shown here.",
        "The handler is not fully shown, so the success payload is uncertain.",
        "The product path is directly grounded.",
        "The method body is not implemented in the snippet.",
        "No endpoints are visible in the available source for this feature.",
        "The visible code shows user creation, but not the response shape.",
        "This is related only by the page contract's required sibling link.",
    ],
)
def test_talk_about_the_evidence_is_dropped(sentence) -> None:
    assert drop_evidence_talk(f"Orders are saved. {sentence} Then a mail is sent.") == (
        "Orders are saved. Then a mail is sent."
    )
    assert drop_evidence_talk(f"- First\n- {sentence}\n- Last") == "- First\n- Last"


@pytest.mark.parametrize(
    "sentence",
    [
        "The button is not visible to guests.",
        "The return type is inferred from the arguments.",
        "The command compiles the provided source file.",
        "Deleted orders are not shown in the list.",
        "Evidence files are stored for 30 days.",
        "Pass a snippet to `render()`.",
    ],
)
def test_facts_about_the_product_stay(sentence) -> None:
    assert drop_evidence_talk(sentence) == sentence


def test_code_tables_and_empty_callouts() -> None:
    code = "```python\n# not shown here\n```\n| a | not shown here |"
    assert drop_evidence_talk(code) == code
    note = "Text.\n\n> [!NOTE]\n> The exact value is not visible here.\n\nEnd."
    assert drop_evidence_talk(note) == "Text.\n\nEnd."
    assert (
        drop_evidence_talk("`on_post()` (`app/a.py:??`)") == "`on_post()` (`app/a.py`)"
    )
