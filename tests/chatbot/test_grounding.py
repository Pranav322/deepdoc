"""An answer is checked against the passages that the model was shown."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from deepdoc.chatbot import grounding
from deepdoc.chatbot.answer_mixin import AnswerMixin
from deepdoc.chatbot.answer_prompts import asks_for_result
from deepdoc.chatbot.chunker import is_artifact_file_path
from deepdoc.chatbot.persistence import save_corpus, save_source_archive
from deepdoc.chatbot.service import ChatbotQueryService
from deepdoc.chatbot.research_log import ResearchLog
from deepdoc.chatbot.types import ChunkRecord, EvidenceItem, RetrievedChunk

EVIDENCE = [
    {"id": "E1", "file_path": "shop/cart.py", "start_line": 1, "end_line": 20},
    {"id": "E2", "file_path": "shop/tax.py", "start_line": 5, "end_line": 9},
    {"id": "E3", "file_path": "shop/cart.py", "start_line": 40, "end_line": 60},
]


@pytest.mark.parametrize(
    ("answer", "wrong"),
    [
        ("The limit is 5 (`shop/cart.py:3-9` [E1]).", ""),
        ("The limit is 5 `cart.py:3` [E1].", ""),
        ("It is 5 [E1] (`shop/cart.py:3-9`), then taxed `shop/tax.py:6` [E2].", ""),
        ("Both `shop/cart.py` [E1, E2] matter.", ""),
        ("See [E1]. `shop/tax.py` adds tax.", ""),
        ("- Limit is 5 [E1]\n- `shop/tax.py` sets the rate [E2]", ""),
        ("Limit is 5 [E1] - `shop/tax.py` sets the rate [E2].", ""),
        ("1. Limit is 5 [E1]\n2. `shop/tax.py`\n[E1] is the cart", ""),
        ("The limit is 5 [E1]: `shop/tax.py:6`", "E1=shop/tax.py:6-6"),
        ("Set in [E2] `shop/tax.py:6`, [E1] `shop/cart.py:3`.", ""),
        (
            "Set in [E3] `shop/tax.py:6`, [E1] `shop/cart.py:3`.",
            "E1/E3=shop/tax.py:6-6",
        ),
        ("The limit is 5 [E1] (`shop/tax.py:99999`).", "E1=shop/tax.py:99999-99999"),
        ("The limit is 5 `shop/tax.py` [E1].", "E1=shop/tax.py"),
        ("The limit is 5 `shop/cart.py:45` [E1].", "E1=shop/cart.py:45-45"),
    ],
)
def test_id_file_and_lines_must_agree(answer, wrong) -> None:
    errors = grounding.citation_errors(answer, EVIDENCE, {})
    assert errors == ([f"answer_citation_mismatch:{wrong}"] if wrong else [])


def test_miscounted_lines_get_those_of_the_passage() -> None:
    answer = "Tax is added in `shop/tax.py:300-310` [E2]."
    assert grounding.correct_line_numbers(answer, EVIDENCE) == (
        "Tax is added in `shop/tax.py:5-9` [E2]."
    )
    # These lines are another passage, so the ID can be the mistake.
    answer = "See `shop/cart.py:45` [E1]."
    assert grounding.correct_line_numbers(answer, EVIDENCE) == answer


def test_lines_after_the_end_of_a_file_do_not_exist() -> None:
    errors = grounding.citation_errors("See `shop/tax.py:80`.", [], {"shop/tax.py": 9})
    assert errors == ["answer_cites_missing_lines:shop/tax.py:80"]


@pytest.mark.parametrize(
    ("answer", "values"),
    [
        ("The limit is 9000.", ["9000"]),
        ("It calls `make_invoice()`.", ["make_invoice()"]),
        ("The limit is 1,500 and uses `Cart.add`.", []),
        ("Doubled, the limit is 3000 [E1].\n\nSo it is 3000.", []),
        ("1. First\n2. Second\n\n## Step 12\n\n```\nx = 777\n```", []),
        ("Look at `shop/cart.py:400`.", []),
    ],
)
def test_uncited_values_must_be_in_the_sources(answer, values) -> None:
    shown = "class Cart:\n    LIMIT = 1500\n    def add(self): ..."
    assert grounding.unsupported_values(answer, shown) == values


@pytest.mark.parametrize(
    ("answer", "declines"),
    [
        ("The provided context does not contain the office hours.", True),
        ("I couldn't find any mention of office hours.", True),
        ("I can’t determine the closing time from this context.", True),
        ("This is not documented in the retrieved sources.", True),
        ("Orders are saved [E1]. The sources do not show who reads them.", False),
        ("The sources do not say when it closes. They cover orders [E1][E2].", False),
        ("No, the codebase does not include discounts. It is a sum [E1].", False),
        ("No, the codebase does not include discounts.", False),
        ("The limit is not read from the config files. It is fixed.", False),
        ("Files are not deleted in this repository.", False),
        ("I don't see anything in the provided context about a cafeteria.", True),
        ("The repository contains no information about opening hours.", True),
        ("It isn't documented anywhere in the docs.", True),
        ("The sources do not show who calls it. `pay()` is in [E1].", False),
        ("The function does not include tax.", False),
        ("No tax is added for exports.", False),
    ],
)
def test_declining_is_about_the_whole_answer(answer, declines) -> None:
    assert grounding.abstains(answer) is declines


@pytest.mark.parametrize(
    "answer",
    [
        "The factor is 0.5 and it lasts 3600 seconds.",
        "It answers with 404 and `null`, never `True` or `False`.",
        "It adds up [E1].\n\n`total([10, 20])` gives 30.",
    ],
)
def test_true_values_in_another_notation_are_accepted(answer) -> None:
    shown = "FACTOR = .5\ntimedelta(hours=1)\nraise NotFound()\ndef total(items): ..."
    assert grounding.unsupported_values(answer, shown) == []
    for claim in ("`total([10])` gives 9000.", "Sum [E1].\n\n`total([1, 2])` is 9000."):
        assert grounding.unsupported_values(claim, shown) == ["9000"]


def test_small_talk_and_questions_need_no_source() -> None:
    for text in ("hello", "Hey there!", "ok, thanks a lot", "What can you do?"):
        assert not grounding.needs_sources(text, "Hi! Ask me about the code.")
    for text in (
        "Hey, what is the cart limit?",
        "ok and what is the timeout?",
        "Help me fix the login error",
    ):
        assert grounding.needs_sources(text, "The limit is 9000.")
    assert grounding.needs_sources("Which?", "It is 9000. Do you want to see the code?")
    assert not grounding.needs_sources("How is it done?", "Which order do you mean?")
    assert grounding.needs_sources("Is it cached?", "Yes, for an hour.")


@pytest.mark.parametrize(
    ("path", "known"),
    [
        ("Dockerfile", True),
        ("deploy/Dockerfile", True),
        ("Dockerfile_worker", True),
        ("Dockerfile.prod", True),
        ("api.dockerfile", True),
        ("dockerfile_parser.py", False),
        ("Dockerfile.md", False),
    ],
)
def test_dockerfile_variants_are_config(path, known) -> None:
    assert is_artifact_file_path(path) is known
    if known:
        assert AnswerMixin._is_code_workspace_path(path, allow_config=True)
        assert AnswerMixin._answer_file_references(f"Set in `{path}:3`.") == {path}
    assert AnswerMixin._answer_file_references("The Dockerfile sets it.") == set()


FILES = {
    "shop/cart.py": "LIMIT = 1500\n\n\ndef total(items):\n    return sum(items)\n",
    "shop/mail.py": "def send(order):\n    return order.address\n",
    "shop/tax.py": "RATE = 19\n",
    ".github/workflows/test.yml": "run: pytest\n",
    "Makefile": "test:\n\tpytest\n",
    "requirements-dev.txt": "pytest\n",
    "LICENSE": "MIT\n",
    "README.md": "Run `make dev`. CI is in .github/workflows/test.yml.\n",
    "Dockerfile_worker": "FROM python\nHEALTHCHECK --timeout=30s CMD true\n",
}
FILES |= {f"shop/part{number}.py": FILES["shop/cart.py"] for number in range(10)}


class _Chat:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts: list[str] = []

    def complete(self, system, user):
        self.prompts.append(user)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _hit(path, score=0.9, kind="code"):
    text = FILES[path]
    return RetrievedChunk(
        ChunkRecord(
            chunk_id=path,
            kind=kind,
            source_key=path,
            text=text,
            chunk_hash=path,
            file_path=path,
            start_line=1,
            end_line=len(text.splitlines()),
        ),
        score,
    )


def _service(tmp_path, chat, code=(), artifacts=(), docs=()):
    index = tmp_path / ".deepdoc" / "chatbot"
    save_corpus(index, "code", [h.record for h in code], [[1.0, 0.0] for _ in code])
    save_source_archive(index, FILES)
    embed = SimpleNamespace(embed=lambda texts: [[1.0, 0.0] for _ in texts])
    with (
        patch("deepdoc.chatbot.service.build_embedding_client", return_value=embed),
        patch("deepdoc.chatbot.service.build_chat_client", return_value=chat),
    ):
        service = ChatbotQueryService(tmp_path, {"chatbot": {"enabled": True}})
    service.retrieve_context = lambda *a, **k: {
        "code_hits": list(code),
        "artifact_hits": list(artifacts),
        "doc_hits": list(docs),
        "relationship_hits": [],
        "max_raw_semantic_score": 0.9,
    }
    return service


def test_ids_stay_when_a_weak_passage_is_hidden(tmp_path) -> None:
    chat = _Chat("Tax is in `shop/tax.py:1` [E3].")
    code = [_hit("shop/cart.py"), _hit("shop/mail.py", 0.01), _hit("shop/tax.py")]
    result = _service(tmp_path, chat, code).query("Which rate applies?")
    assert "[E3] shop/tax.py:1-1" in chat.prompts[0]
    shown = {item["id"]: item["file_path"] for item in result["evidence"]}
    assert shown == {"E1": "shop/cart.py", "E3": "shop/tax.py"}
    assert "prompt_evidence" not in result and "document_ids" not in result


def test_a_cited_weak_passage_is_shown(tmp_path) -> None:
    chat = _Chat("Mail goes to the address [E2].")
    code = [_hit("shop/cart.py"), _hit("shop/mail.py", 0.01)]
    result = _service(tmp_path, chat, code).query("Who gets it?")
    assert [item["id"] for item in result["evidence"]] == ["E1", "E2"]


def test_config_gets_an_id_after_many_code_hits(tmp_path) -> None:
    code = []
    for number in range(10):
        hit = _hit("shop/cart.py")
        hit.record.chunk_id, hit.record.start_line = f"c{number}", 1 + number % 5
        hit.record.file_path = f"shop/part{number}.py"
        code.append(hit)
    chat = _Chat("It is 30s: `Dockerfile_worker:2` [E11].")
    docker = _hit("Dockerfile_worker", kind="artifact")
    service = _service(tmp_path, chat, code, [docker])
    result = service.query("Which health check timeout is set?")
    assert result["answer"] == "It is 30s: `Dockerfile_worker:2` [E11]."
    config = next(item for item in result["evidence"] if item["id"] == "E11")
    assert (config["file_path"], config["kind"]) == ("Dockerfile_worker", "config")


@pytest.mark.parametrize("second", ["", RuntimeError("down"), "Still 9000 [E99]."])
def test_a_failed_correction_never_ships_the_draft(tmp_path, second) -> None:
    chat = _Chat("The limit is 9000 [E99].", second)
    result = _service(tmp_path, chat, [_hit("shop/cart.py")]).query("What LIMIT?")
    assert "9000" not in result["answer"]
    assert "`shop/cart.py:1-5` [E1]" in result["answer"]
    assert result["diagnostics"]["validation_failed_closed"] is True


def test_an_uncited_claim_is_corrected(tmp_path) -> None:
    chat = _Chat("The limit is 9000.", "The limit is 1500 `shop/cart.py:1` [E1].")
    result = _service(tmp_path, chat, [_hit("shop/cart.py")]).query("What LIMIT?")
    assert result["answer"] == "The limit is 1500 `shop/cart.py:1` [E1]."
    assert "in none of the sources: 9000" in chat.prompts[1]


def test_an_answer_from_a_document_is_accepted(tmp_path) -> None:
    record = ChunkRecord(
        chunk_id="d",
        kind="repo_doc",
        source_key="README.md",
        text="Run `make dev` to start.",
        chunk_hash="d",
        doc_path="README.md",
    )
    chat = _Chat("Run `make dev` [D1].")
    service = _service(
        tmp_path, chat, [_hit("shop/cart.py")], docs=[RetrievedChunk(record, 0.9)]
    )
    result = service.query("How do I start it?")
    assert result["answer"] == "Run `make dev` [D1]."
    assert [(r["id"], r["path"]) for r in result["references"]] == [("D1", "README.md")]
    assert result["diagnostics"]["validation_errors"] == []


def test_shown_files_are_not_reported_as_missing(tmp_path) -> None:
    hit = _hit("shop/cart.py")
    readme = _hit("README.md", 0.01)
    chat = _Chat(
        "`total()` [E1] is tested in `.github/workflows/test.yml`, and "
        "`README.md` [D1] shows `make dev`."
    )
    service = _service(tmp_path, chat, [hit, readme])
    result = service.query("How is `test.yml` used?")
    assert "[D1] document README.md\nRun `make dev`" in chat.prompts[0]
    assert len(chat.prompts) == 1 and result["diagnostics"]["validation_errors"] == []
    assert [(r["id"], r["path"]) for r in result["references"]] == [("D1", "README.md")]


def test_every_file_in_the_prompt_can_be_cited(tmp_path) -> None:
    paths = {"Makefile": "E2", "requirements-dev.txt": "D1", "LICENSE": "D2"}
    chat = _Chat("Run `make test` [E2]. It needs pytest [D1] and is MIT [D2].")
    artifacts = [_hit(path, kind="artifact") for path in paths]
    service = _service(tmp_path, chat, [_hit("shop/cart.py")], artifacts)
    result = service.query("How are tests run?")
    for path, label in paths.items():
        assert f"[{label}] " in chat.prompts[0] and path in chat.prompts[0]
    assert "[E2] Makefile:1-2" in chat.prompts[0]
    assert result["diagnostics"]["validation_errors"] == []
    assert "Makefile" in [e["file_path"] for e in result["evidence"]]
    assert {r["path"] for r in result["references"]} == {
        "requirements-dev.txt",
        "LICENSE",
    }


def test_declining_shows_no_sources(tmp_path) -> None:
    chat = _Chat("The provided sources do not mention any office hours.")
    result = _service(tmp_path, chat, [_hit("shop/cart.py")]).query("Office hours?")
    assert result["answer"].startswith("The provided sources")
    assert result["evidence"] == [] and result["references"] == []
    assert len(chat.prompts) == 1


@pytest.mark.parametrize(
    ("question", "draft"),
    [
        ("Is it read?", "It is not read from the config files. It is fixed at 9000."),
        ("What LIMIT?", "The limit is 9000. Would you like to see the code?"),
        ("Hey, what is the LIMIT?", "The limit is 9000."),
        ("What LIMIT?", "The context does not say it. It is usually 9000."),
    ],
)
def test_a_wrong_value_is_checked_however_it_is_wrapped(tmp_path, question, draft):
    chat = _Chat(draft, "The limit is 1500 [E1].")
    result = _service(tmp_path, chat, [_hit("shop/cart.py")]).query(question)
    assert result["answer"] == "The limit is 1500 [E1]."


@pytest.mark.parametrize(
    ("text", "ids"),
    [
        ("It is 1500 [E1].", "E1"),
        ("It has items[E1].", "E1"),
        ("It is 1500[E1][E2].", "E1 E2"),
        ("Both [E1 and E2].", "E1 E2"),
        ("Both [E1, D2; e3].", "D2 E1 E3"),
        ("All [E1-E3].", "E1 E2 E3"),
        ("All [E1–E3] (E5).", "E1 E2 E3 E5"),
        ("See [E1: shop/cart.py:1-9].", "E1"),
        ("See [E1 `shop/cart.py:3`].", "E1"),
        ("See [shop/cart.py:3 E1].", "E1"),
        ("See [`E1`] and `shop/cart.py:3 [E2]`.", "E1 E2"),
        ("Cell D1 and `D1`, `cells[E4]`, [a link](E5.html).", ""),
        ("```\nD1 = x[E2]\n[E3]\n```", ""),
        ("See [notes/E7.md].", ""),
    ],
)
def test_ids_are_read_in_every_usual_format(text, ids) -> None:
    assert grounding.cited_ids(text) == set(ids.split())


@pytest.mark.parametrize(
    ("answer", "wrong"),
    [
        ("5 [E1: shop/cart.py:1-9].", ""),
        ("5 [E1 `shop/cart.py:3`] [E2].", ""),
        ("5 [E1: shop/cart.py:3; E2: shop/tax.py:6].", ""),
        ("`shop/tax.py` is not used [E1: shop/cart.py:3].", ""),
        ("5 [E1: shop/tax.py:6].", "E1=shop/tax.py:6-6"),
        ("5 [shop/tax.py:6 E1].", "E1=shop/tax.py:6-6"),
        ("5 [E1: shop/tax.py:6; E2: shop/tax.py:6].", "E1=shop/tax.py:6-6"),
        ("```\nshop/tax.py:6 [E1]\n```", ""),
        ("Start it with `run -- python foo.py` [E1].", ""),
        ("It is in `shop/tax.py:6 [E1]`.", "E1=shop/tax.py:6-6"),
        ("5 `shop/tax.py:6` [E1 and E3].", "E1/E3=shop/tax.py:6-6"),
    ],
)
def test_a_file_inside_the_brackets_is_checked_too(answer, wrong) -> None:
    errors = grounding.citation_errors(answer, EVIDENCE, {})
    assert errors == ([f"answer_citation_mismatch:{wrong}"] if wrong else [])


def test_lines_inside_the_brackets_are_corrected() -> None:
    assert grounding.correct_line_numbers("5 [E2: shop/tax.py:300].", EVIDENCE) == (
        "5 [E2: shop/tax.py:5-9]."
    )


@pytest.mark.parametrize(
    ("answer", "values"),
    [
        ("So `member == 90` and `special = 120`.", []),
        ("So `price = 100 > member = 90`, with `user=None`.", []),
        ("Then `price - 20 = 80`, since 100 - 20 is 80.", []),
        ("So `member == 95`.", ["member == 95"]),
        ("So `discount = 90`.", ["discount = 90"]),
        ("100 - 20 is 75.", ["75"]),
    ],
)
def test_expressions_of_known_names_and_values(answer, values) -> None:
    shown = (
        "price 100, special 120, member 90, 20?\ndef build(price, user, member): ..."
    )
    assert grounding.unsupported_values(answer, shown) == values


def test_a_part_of_a_number_is_not_the_number() -> None:
    assert grounding.unsupported_values("It is about 9k.", "LIMIT = 1500") == ["9"]
    assert grounding.unsupported_values("The limit is 15.", "LIMIT = 1500") == ["15"]


@pytest.mark.parametrize(
    "draft",
    [
        "The rate is set in `shop/tax.py`.",
        "The rate is set in `shop/tax.py` [E2].",
        "It sums [E1]. The rate is 19 in `shop/tax.py:1`.",
    ],
)
def test_an_answer_cannot_bring_its_own_source(tmp_path, draft) -> None:
    chat = _Chat(draft, draft)
    result = _service(tmp_path, chat, [_hit("shop/cart.py")]).query("Which rate?")
    assert draft not in result["answer"]
    assert [e["file_path"] for e in result["evidence"]] == ["shop/cart.py"]


def _readme():
    record = ChunkRecord(
        "d", "repo_doc", "README.md", "Run it", "d", doc_path="README.md"
    )
    return RetrievedChunk(record, 0.9)


@pytest.mark.parametrize(
    ("draft", "code"),
    [
        ("Run it as in `docs/fake.md` [D1].", ["shop/cart.py"]),
        ("Run it as in `docs/fake.md`.", ["shop/cart.py"]),
        ("Start it from the admin panel.", []),
    ],
)
def test_documents_are_checked_like_code(tmp_path, draft, code) -> None:
    hits = [_hit(path) for path in code]
    service = _service(tmp_path, _Chat(draft, draft), hits, docs=[_readme()])
    assert draft not in service.query("How do I start it?")["answer"]


_GUIDE = "Run `python -m unittest tests.test_mail` for `tests/test_mail.py`."


@pytest.mark.parametrize(
    ("answer", "shown"),
    [
        ("The tests in `tests/test_mail.py` [D1] run with unittest.", True),
        ("The tests in `tests/test_mail.py` run with unittest [D1].", True),
        ("The tests in `tests/test_fake.py` [D1] run with unittest.", False),
        # The other document names it, so this ID is wrong.
        ("The tests in `tests/test_mail.py` [D2] run with unittest.", False),
    ],
)
@pytest.mark.parametrize("mode", ["fast", "deep"])
def test_a_document_can_name_a_file(tmp_path, mode, answer, shown) -> None:
    docs = [_readme(), _readme()]
    docs[0].record.text = _GUIDE
    docs[1].record.doc_path, docs[1].record.chunk_id = "NOTES.md", "n"
    replies = [answer] * 2 if mode == "fast" else ["[]", *[answer] * 3]
    service = _service(tmp_path, _Chat(*replies), [_hit("shop/cart.py")], docs=docs)
    question = "How do I run the mail tests?"
    result = service.query(question) if mode == "fast" else service.deep(question)
    assert (result["answer"] == answer) is shown, result["diagnostics"]
    assert "document_texts" not in result


def test_deep_mode_forgets_what_did_not_fit(tmp_path) -> None:
    def fit(**kwargs):
        sections = dict(kwargs["required_sections"])
        for name, parts in kwargs["optional_sections"]:
            sections[name] = "" if "shop/tax.py" in parts[0] else parts[0]
        return SimpleNamespace(prompt=kwargs["render_prompt"](sections))

    draft = "The rate is 19 [E2]."
    chat = _Chat("[]", "It sums [E1].", draft, draft)
    chat.fit_prompt_sections = fit
    service = _service(tmp_path, chat, [_hit("shop/cart.py"), _hit("shop/tax.py")])
    result = service.deep("Which rate applies here?", max_rounds=1)
    assert "shop/tax.py" not in chat.prompts[1]
    assert draft not in result["answer"]
    assert [e["file_path"] for e in result["evidence"]] == ["shop/cart.py"]


def test_a_file_that_a_passage_names_can_be_named(tmp_path) -> None:
    answer = "`total` [E2]. CI is `.github/workflows/test.yml`, also `test.yml` [E1]."
    hits = [_hit("Makefile"), _hit("shop/cart.py")]
    hits[0].record.text = "test: # see .github/workflows/test.yml"
    service = _service(tmp_path, _Chat(answer), hits)
    service.source_archive = {}
    result = service.query("How is it tested?")
    assert result["answer"] == answer
    assert not grounding.names_file("see mytax.py and tax.pyc", "shop/tax.py")
    assert not grounding.names_file("shop/cart.py:1-9", "legacy/cart.py")
    state = 'Path(".state") / "ledger.json"'
    assert grounding.names_file(state, ".state/ledger.json")
    assert not grounding.names_file(state, "other/ledger.json")
    assert not grounding.names_file("uses cart.py", "payments/cart.py")
    assert grounding.names_file(
        "uses cart.py", "payments/cart.py", {"payments/cart.py"}
    )
    assert grounding.names_file("in /repo/shop/cart.py", "cart.py")


def test_an_unread_file_with_a_common_name_is_no_source(tmp_path) -> None:
    draft = "`total` sums the items [E1]. A copy in `legacy/cart.py` returns 0."
    result = _service(tmp_path, _Chat(draft, draft), [_hit("shop/cart.py")]).query(
        "How?"
    )
    assert draft not in result["answer"]


@pytest.mark.parametrize(
    "claim",
    [
        "Refunds live in `payments/cart.py`.",
        "Refunds live in `payments/cart.py` [E2].",
        "Refunds are explained in `guides/README.md`.",
        "Refunds are explained in `guides/README.md` [E2].",
    ],
)
def test_a_made_up_folder_is_not_accepted(tmp_path, claim) -> None:
    hits = [_hit("shop/cart.py"), _hit("shop/mail.py")]
    hits[1].record.text = "# see cart.py and README.md\ndef send(order): ..."
    draft = f"The cart sums its items [E1]. {claim}"
    service = _service(tmp_path, _Chat(draft, draft), hits)
    service.source_archive = {}
    assert claim not in service.query("Where are refunds?")["answer"]


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        ("Then run `python manage.py migrate`.", True),
        ("```bash\npython shop/mail.py\n```", True),
        ("Run `python -m build > dist/log.json`.", True),
        ("Run `python path/to/your_script.py`.", True),
        ("```bash\npython scripts/refund.py\n```", False),
        ("Run `python scripts/refund.py` to refund.", False),
        ("It is in `scripts/migrate.py`.", False),
        ("It is in `scripts/migrate.py:3 [E1]`.", False),
    ],
)
def test_a_command_is_not_a_source(tmp_path, command, shown) -> None:
    draft = f"`total` sums the items [E1].\n\n{command}"
    result = _service(tmp_path, _Chat(draft, draft), [_hit("shop/cart.py")]).query(
        "How?"
    )
    assert (command in result["answer"]) is shown


def test_a_refusal_after_correction_keeps_its_diagnostics(tmp_path) -> None:
    chat = _Chat("It is 9000.", "The sources do not mention it.")
    result = _service(tmp_path, chat, [_hit("shop/cart.py")]).query("What LIMIT?")
    assert result["evidence"] == []
    assert result["diagnostics"]["validation_retried"] is True


def test_a_cited_document_keeps_its_title_and_link(tmp_path) -> None:
    service = _service(tmp_path, _Chat())
    items = service._reference_items(
        {
            "answer": "See [D1] and [D2].",
            "document_ids": {"docs/auth.md": "D1", "README.md": "D2"},
            "doc_links": [
                {"doc_path": "docs/auth.md", "title": "Auth", "url": "/auth"}
            ],
        }
    )
    assert [(i.id, i.title, i.url) for i in items] == [
        ("D1", "Auth", "/auth"),
        ("D2", "README.md", ""),
    ]


def test_extra_evidence_respects_the_size_limit(tmp_path) -> None:
    service = _service(tmp_path, _Chat())
    evidence = [
        EvidenceItem(f"E{n}", "source", f"a{n}.py", 1, 2, "x" * 100)
        for n in range(1, 13)
    ]
    prompt = service._build_prompt(
        "q", [], [], [], [], [], {"max_prompt_chars": 1350}, evidence
    )
    assert "[E8]" in prompt and "[E9]" in prompt and "[E12]" not in prompt


def test_research_log_labels_what_it_shows() -> None:
    log = ResearchLog(
        {"README.md": "Run it\n", "a.py": "x = 1\ny = 2\n"},
        lambda row: row["file_path"].endswith(".py"),
    )
    assert log.show_lines("README.md", 1, 1).startswith("[D1] document README.md")
    assert log.show_lines("a.py", 1, 9) == "[E1] a.py:1-2\nx = 1\ny = 2"
    # Not in the archive: the description in the index is not part of the file.
    hit = _hit("shop/tax.py")
    hit.record.text = "File: shop/tax.py\nLines: 5-7\n\na = 1\nb = 2\nc = 3"
    hit.record.start_line, hit.record.end_line = 5, 7
    assert log.show_hit(hit, max_chars=8) == "[E2] shop/tax.py:5-5\na = 1"
    assert log.passages == [] and log.documents == {} and log.hits == []
    log.mark_shown("USER: x\n\n[E2] shop/tax.py:5-5\na = 1\n\n[D1] document README.md")
    assert [p["evidence_id"] for p in log.passages] == ["E2"]
    assert log.documents == {"README.md": "D1"} and log.hits == [hit]


def test_a_cited_no_keeps_its_sources(tmp_path) -> None:
    answer = "No, the codebase does not include discounts. It is a plain sum [E1]."
    result = _service(tmp_path, _Chat(answer), [_hit("shop/cart.py")]).query("Any?")
    assert result["answer"] == answer
    assert [e["id"] for e in result["evidence"]] == ["E1"]


def test_a_refusal_shows_only_what_it_cites(tmp_path) -> None:
    answer = "The sources do not say who reads it. `send` is related [E2]."
    code = [_hit("shop/cart.py"), _hit("shop/mail.py"), _hit("shop/tax.py")]
    result = _service(tmp_path, _Chat(answer), code).query("Who reads the mail?")
    assert result["answer"] == answer
    assert [e["id"] for e in result["evidence"]] == ["E2"]


def test_small_talk_shows_no_sources(tmp_path) -> None:
    chat = _Chat("Hi! Ask me about this project.")
    result = _service(tmp_path, chat, [_hit("shop/cart.py")]).query("hello")
    assert result["answer"].startswith("Hi!") and result["evidence"] == []


def test_deep_mode_works_a_result_out_before_stating_it(tmp_path) -> None:
    chat = _Chat("[]", "It is 30 [E1].", "It is 30 [E1].")
    service = _service(tmp_path, chat, [_hit("shop/cart.py")])
    service.deep("What does total return for 10 and 20?", max_rounds=1)
    assert ["## Steps" in prompt for prompt in chat.prompts] == [False, True, True]


def test_deep_mode_shows_what_the_research_read(tmp_path) -> None:
    chat = _Chat(
        '["What is the rate?"]',
        '{"action": "read_file", "path": "shop/tax.py", "start": 1, "end": 40}',
        "The rate is 19 `shop/tax.py:1-1` [E1].",
        '{"action": "grep", "pattern": "RATE"}',
        "RATE is 19 [E1].",
        "The rate is 19 `shop/tax.py:1-1` [E1].",
    )
    service = _service(tmp_path, chat, [_hit("shop/cart.py")])
    result = service.deep("What tax applies?")
    assert chat.answers == []  # No extra answer was written and thrown away.
    assert result["answer"] == "The rate is 19 `shop/tax.py:1-1` [E1]."
    cited = next(item for item in result["evidence"] if item["id"] == "E1")
    assert (cited["file_path"], cited["snippet"]) == ("shop/tax.py", "RATE = 19")
    assert result["diagnostics"]["validation_errors"] == []


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("With price 100 and discount 20, what total comes back?", True),
        ("What does total(3) return?", True),
        ("How does total work?", False),
        ("Which port does the API use?", False),
        ("What does shop/cart.py:10-20 return?", False),
        ("What does the v2 endpoint return?", False),
    ],
)
def test_results_are_worked_out_before_they_are_stated(question, expected) -> None:
    assert asks_for_result(question) is expected


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("It is 5. Sources: E1", "It is 5. Sources: [E1]"),
        ("It is 5. Source: E1 and E2.", "It is 5. Source: [E1, E2]."),
        ("It is 5 【E1】", "It is 5 [E1]"),
        ("It is 5 (source 1).", "It is 5 [E1]."),
        ("It is 5 [Evidence 2].", "It is 5 [E2]."),
        ("It is 5 (source 7).", "It is 5 (source 7)."),
        ("```\nsources: E1\n```", "```\nsources: E1\n```"),
    ],
)
def test_other_ways_to_name_a_source(answer, expected) -> None:
    assert grounding.standard_ids(answer, {"E1", "E2"}) == expected


@pytest.mark.parametrize(
    "answer",
    [
        "It does two things: (1) it loads the cart, (2) it sums the items.",
        "It takes two items (2).",
        "It retries two (2) times.",
        "Rated high (1) to low (2).",
        "The first element is [1].",
        "See section (2) and step [2] below.",
        "Error E2 is raised.",
        "`x[1]`, items[1] and [1](a.md)",
    ],
)
def test_a_number_is_never_turned_into_a_source(answer) -> None:
    assert grounding.standard_ids(answer, {"E1", "E2"}) == answer


@pytest.mark.parametrize(
    "draft",
    [
        "Sending does two things: (1) it encrypts the address, (2) it queues it.",
        "No. The total is cached in Redis and refreshed by a cron job.",
        "No, passwords are stored in plain text.",
    ],
)
def test_an_unproven_claim_is_not_shown(tmp_path, draft) -> None:
    code = [_hit("shop/cart.py"), _hit("shop/mail.py")]
    result = _service(tmp_path, _Chat(draft, draft), code).query("How does it work?")
    assert draft not in result["answer"]
    assert result["diagnostics"]["validation_failed_closed"] is True


def test_the_note_keeps_a_value_with_commas_whole(tmp_path) -> None:
    answer = "`total` sums the items [E1].\n\nThen `make_invoice(cart, 77)` runs."
    service = _service(tmp_path, _Chat(answer, answer), [_hit("shop/cart.py")])
    result = service.query("How is it summed?")
    assert result["answer"].endswith("sources: `make_invoice(cart, 77)`._")


@pytest.mark.parametrize(
    "text",
    [
        "Roughly 1.5k items fit.",
        "For example, items 10, 20 and 30 give 60.",
        "See `items[0]`.",
        "So `len(items) > LIMIT`.",
        "It raises `ValueError`.",
        "In Python 3.12 it works.",
    ],
)
def test_ordinary_explanation_needs_no_second_call(tmp_path, text) -> None:
    chat = _Chat(f"`total` sums the items [E1].\n\n{text}")
    result = _service(tmp_path, chat, [_hit("shop/cart.py")]).query("How is it summed?")
    assert result["answer"].endswith(text)


def test_an_open_value_is_named_and_the_answer_stays(tmp_path) -> None:
    answer = "`total` sums the items [E1].\n\nThe limit is 9000."
    service = _service(tmp_path, _Chat(answer, answer), [_hit("shop/cart.py")])
    result = service.query("How is it summed?")
    assert result["answer"] == f"{answer}\n\n_Not confirmed by the sources: `9000`._"
    assert result["diagnostics"]["validation_failed_closed"] is False


def test_a_no_without_a_source_is_an_answer(tmp_path) -> None:
    answer = "No, the cart has no discounts; `total` just sums the items."
    service = _service(tmp_path, _Chat(answer), [_hit("shop/cart.py")])
    assert service.query("Are there discounts?")["answer"] == answer
    wrong = "No, the limit is 9000."
    service = _service(tmp_path, _Chat(wrong, wrong), [_hit("shop/cart.py")])
    assert "9000" not in service.query("Is the limit 5?")["answer"]
