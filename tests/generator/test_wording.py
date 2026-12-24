"""Sentences about the prompt's evidence never reach a reader."""

import pytest

from deepdoc.generator.wording import drop_evidence_talk


@pytest.mark.parametrize(
    "sentence",
    [
        "The method body is not implemented in the provided snippet.",
        "The response shape isn't shown in the given excerpt.",
        "No endpoints are visible in the available source for this feature.",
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
        "The exact amount is not shown to the customer until checkout.",
        "The model is grounded in the retrieved documents.",
        "Claims are not accepted by the evidence store unless signed.",
        "The tool reads the page contract before rendering.",
        "The match is not shown in the snippet when it is too long.",
    ],
)
def test_facts_about_the_product_stay(sentence) -> None:
    assert drop_evidence_talk(sentence) == sentence


def test_code_tables_and_empty_callouts() -> None:
    talk = "not shown in the provided code"
    code = f"```bash\n# {talk}\n\n\n${{API_KEY:? Missing API_KEY}}\n```\n| a | {talk} |"
    assert drop_evidence_talk(code) == code
    note = (
        "Text.\n\n> [!NOTE]\n> The value is not visible in the provided code.\n\nEnd."
    )
    assert drop_evidence_talk(note) == "Text.\n\n\nEnd."
    assert (
        drop_evidence_talk("`on_post()` (`app/a.py:??`)") == "`on_post()` (`app/a.py`)"
    )
