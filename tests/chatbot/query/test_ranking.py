"""Search results in a small made-up shop: matches first, and what they depend on."""

from __future__ import annotations

import re
from unittest.mock import patch

import pytest

from deepdoc.chatbot import ranking
from deepdoc.chatbot.deep_research import _in_order
from deepdoc.chatbot.persistence import save_corpus, save_source_archive
from deepdoc.chatbot.retrieval_mixin import _calls_in, _imported_names
from deepdoc.chatbot.service import ChatbotQueryService
from deepdoc.chatbot.types import ChunkRecord, RetrievedChunk

SYMBOLS = {
    ("shop/price.py", "build_price", 1): (
        "def build_price(regular, special):\n"
        "    regular, special = PriceGuard.check(regular, special)\n"
        "    return {'price': regular, 'special': special}"
    ),
    ("shop/guards.py", "PriceGuard", 1): "class PriceGuard:\n" + "    x = 1\n" * 9,
    ("shop/guards.py", "check", 3): (
        "def check(regular, special):\n"
        "    return regular, special if special < regular else 0"
    ),
    ("shop/stock.py", "check", 1): "def check(item):\n    return item.stock > 0",
    ("shop/mail.py", "send_mail", 1): "def send_mail(order):\n    post(order)",
    ("shop/cart.py", "add", 1): "def add(cart, item):\n    cart.append(item)",
    ("shop/cart.py", "drop_bundle", 9): "def drop_bundle(cart):\n    cart.clear()",
    ("shop/export.py", "export_orders", 1): "def export_orders():\n    return csv()",
    ("tests/test_cart.py", "test_missing_part", 1): (
        "def test_missing_part():\n"
        "    # a bundle with a missing part is removed, unrelated items stay\n"
        "    assert cart(bundle(part=None), other) == [other]"
    ),
    ("tests/test_price.py", "test_build_price", 1): (
        "def test_build_price():\n    assert build_price(100, 90)['special'] == 90"
    ),
}
WORDS = sorted({w for t in SYMBOLS.values() for w in re.findall(r"[a-z]{3,}", t)})


class _WordClient:
    """Similar when they share words, which is enough to rank a small shop."""

    def embed(self, texts):
        return [
            [float(w in re.findall(r"[a-z]{3,}", t.lower())) for w in WORDS] + [0.1]
            for t in texts
        ]


def _record(key, text):
    path, name, start = key
    return ChunkRecord(
        chunk_id=f"{path}:{name}",
        kind="code",
        source_key=path,
        text=text,
        chunk_hash=f"{path}:{name}",
        file_path=path,
        start_line=start,
        end_line=start + text.count("\n"),
        symbol_names=[name],
        language="python",
        metadata={
            "symbol_kind": "class"
            if text.startswith("class")
            else "method"
            if path == "shop/guards.py"
            else "function"
        },
    )


@pytest.fixture
def service(tmp_path):
    records = [_record(*item) for item in SYMBOLS.items()]
    index = tmp_path / ".deepdoc" / "chatbot"
    client = _WordClient()
    save_corpus(index, "code", [], [])
    save_corpus(index, "symbol", records, client.embed([r.text for r in records]))
    save_source_archive(index, {"shop/price.py": "x = 1\n"})
    with (
        patch("deepdoc.chatbot.service.build_embedding_client", return_value=client),
        patch("deepdoc.chatbot.service.build_chat_client", return_value=None),
    ):
        yield ChatbotQueryService(tmp_path, {"chatbot": {"enabled": True}})


def _names(service, question, history=None):
    hits = service.retrieve_context(question, history, mode="fast")["code_hits"]
    return [f"{h.record.file_path}:{h.record.symbol_names[0]}" for h in hits]


def test_code_comes_before_its_tests(service) -> None:
    names = _names(service, "How does build_price treat the special price?")
    assert names[0] == "shop/price.py:build_price"
    assert "tests/test_price.py:test_build_price" in names


@pytest.mark.parametrize(
    ("question", "asked"),
    [
        ("Which special price is the latest?", False),
        ("Does test_missing_part pass?", True),
        ("Which tests cover it?", True),
        ("Is there an example?", True),
    ],
)
def test_asking_about_tests_needs_the_whole_word(service, question, asked) -> None:
    profile = service._question_support_profile(question)
    assert profile["supporting_requested"] is asked


def test_an_answer_that_only_a_test_has_is_found(service) -> None:
    names = _names(service, "What happens to a bundle with a missing part?")
    assert "tests/test_cart.py:test_missing_part" in names


def test_called_functions_are_added_by_qualified_name(service) -> None:
    price = service.symbol_records[0]
    hits = service._place_code_hits(
        "Which special price?",
        [RetrievedChunk(price, 0.9)],
        service._retrieval_profile("fast"),
    )
    # "check" exists twice, and the call names the class.
    assert [h.record.chunk_id for h in hits] == [
        "shop/price.py:build_price",
        "shop/guards.py:check",
    ]


@pytest.mark.parametrize(
    ("call", "path"),
    [
        ("PriceGuard.check(1)", "shop/guards.py"),
        ("price_guard.check(1)", "shop/guards.py"),
        ("check(item)", "shop/stock.py"),  # a bare call is never the method
        ("stock.check(item)", "shop/stock.py"),
        ("mail.send_mail(order)", "shop/mail.py"),
        ("client.check(item)", None),
        ("client.send_mail(order)", None),
        ("load().send_mail(order)", None),
        ("self.send_mail(order)", None),
        ("post(order)", None),
        ("def send_mail(order)", None),
    ],
)
def test_a_call_is_followed_only_when_certain(service, call, path) -> None:
    caller = service.symbol_records[0]
    service._imports[caller.file_path] = {
        "stock": "shop",
        "mail": "shop",
        "check": "shop.stock",
    }
    found = [service._definition_of(*c, caller) for c in _calls_in(call)]
    paths = [service.symbol_records[i].file_path for i in found if i is not None]
    assert paths == ([path] if path else [])


def test_imports_decide_which_function_is_meant(service) -> None:
    caller = _hit("x", path="shop/app.py").record
    caller.language = "python"

    def found(source, owner, name):
        service._imports["shop/app.py"] = _imported_names(source)
        return service._definition_of(owner, name, caller)

    assert (
        found("from shop.mail import (\n    send_mail,\n)", "", "send_mail") is not None
    )
    assert found("from shop import mail", "mail", "send_mail") is not None
    assert found("import shop.mail as mail", "mail", "send_mail") is not None
    assert found("from . import mail", "mail", "send_mail") is not None
    assert found("from other import send_mail", "", "send_mail") is None
    assert found("cart = []", "cart", "add") is None


def test_web_imports_are_read() -> None:
    names = _imported_names(
        "import React, { a as b } from './lib/tools.ts';\n"
        "const { c, d: e } = require('../util/index.js');"
    )
    assert names == {
        "React": "./lib/tools",
        "b": "./lib/tools",
        "c": "../util",
        "e": "../util",
    }


def test_a_call_stays_in_its_language(service) -> None:
    caller = _hit("x", path="web/app.ts").record
    assert service._definition_of("", "send_mail", caller) is None


def test_a_short_follow_up_searches_the_previous_topic(service) -> None:
    def history(question):
        return [
            {"role": "user", "content": question},
            {"role": "assistant", "content": "..."},
        ]

    follow_up = "And what happens then?"
    mail = _names(service, follow_up, history("How do we send mail for an order?"))
    export = _names(service, follow_up, history("How do we export orders?"))
    assert mail[0] == "shop/mail.py:send_mail"
    assert export[0] == "shop/export.py:export_orders"
    # One that names its own topic is not led by the last one.
    past = history("How do we send mail for an order?")
    for question, first in {
        "Explain the cart module": "shop/cart.py",
        "Is there a cart?": "shop/cart.py",
        "Then how are orders exported?": "shop/export.py",
        "How is export done?": "shop/export.py",
    }.items():
        assert _names(service, question, past)[0].startswith(first), question
    assert _names(service, "Which calls it?", past)[0] == "shop/mail.py:send_mail"
    assert not service._previous_topic(
        "How does build_price treat the special price?", history("Who sends mail?")
    )


def _hit(name, score=0.5, path="a.py", start=0, end=0, kind="product"):
    record = ChunkRecord(name, "code", path, name, name, file_path=path)
    record.start_line, record.end_line, record.source_kind = start, end, kind
    return RetrievedChunk(record, score)


def _ids(hits):
    return [hit.record.chunk_id for hit in hits]


def test_lists_are_combined_by_place_not_by_score() -> None:
    dense = [_hit("a", 0.6), _hit("b", 0.5), _hit("c", 0.4)]
    keyword = [_hit("d", 5.0), _hit("b", 4.0)]
    assert _ids(ranking.fuse_hits(dense, keyword)) == ["b", "a", "d", "c"]
    assert ranking.fuse_hits(dense, keyword)[0].score == 4.0


def test_found_through_others_never_comes_before_a_match() -> None:
    hits = ranking.append_hits([_hit("a", 0.2)], [_hit("a", 0.9), _hit("b", 0.9)])
    assert _ids(hits) == ["a", "b"]


def test_tests_move_back_unless_the_question_asks_for_them() -> None:
    hits = [_hit("t", kind="test"), *(_hit(f"p{n}") for n in range(12))]
    assert _ids(ranking.order_code(hits, {})).index("t") == 9
    assert _ids(ranking.order_code(hits, {"supporting_requested": True}))[0] == "t"
    # Symbol chunks carry no kind, only a path.
    assert ranking.is_low_trust(_hit("x", path="tests/test_a.py", kind="").record)


def test_one_file_does_not_fill_the_list() -> None:
    hits = [_hit(f"a{n}", start=n * 10 + 1, end=n * 10 + 9) for n in range(5)]
    hits.insert(1, _hit("inside", start=2, end=5))
    hits.append(_hit("b", path="b.py", start=1, end=9))
    assert _ids(ranking.spread_over_files(hits, 3)) == [
        "a0",
        "a1",
        "a2",
        "b",
        "a3",
        "a4",
    ]


def test_the_only_document_with_a_command_is_kept() -> None:
    def many(name, count):
        return [_hit(f"{name}{n}", 0.4) for n in range(count)]

    # Summaries and guides are in both of their lists, the command in one.
    pages = [*many("page", 5), _hit("command", 1.4)]
    kinds = [(many("sum", 12),) * 2, (many("other", 12), pages), (many("doc", 12),) * 2]
    ids = _ids(ranking.fuse_documents(kinds, 24))
    assert ids[0] == "command" and len(ids) == 24
    assert {"sum0", "page0", "other0", "doc0"} <= set(ids[:8])


def test_self_means_the_class_around_the_call(service) -> None:
    def symbol(name, kind, start, end):
        record = _hit(name, path="a.py", start=start, end=end).record
        record.symbol_names, record.metadata = [name], {"symbol_kind": kind}
        return record

    records = [
        symbol("Cart", "class", 1, 9),
        symbol("total", "method", 2, 5),
        symbol("add", "method", 6, 8),
        symbol("Tax", "class", 20, 30),
        symbol("rate", "method", 21, 24),
    ]
    service.symbol_records, service._definitions = records, None
    assert service._definition_of("self", "add", records[1]) == 2
    assert service._definition_of("self", "rate", records[1]) is None


def test_code_found_by_a_follow_up_search_gets_a_place(service) -> None:
    hits = [_hit(f"m{n}", path=f"m{n}.py", start=1, end=9) for n in range(30)]
    later = _hit("later", path="later.py", start=1, end=9)
    cfg = service._retrieval_profile("deep")
    ids = _ids(service._place_code_hits("q", hits, cfg, [later]))
    assert ids[:8] == [f"m{n}" for n in range(8)] and ids[8] == "later"


def test_deep_mode_keeps_the_order_of_the_search() -> None:
    code = [_hit(f"c{n}", 0.1 * n) for n in range(4)]
    docs = [_hit("d0", 9.0), _hit("d1", 8.0)]
    first = {"code_hits": code, "doc_hits": docs}
    ids = _ids(_in_order([first, {"code_hits": [_hit("c3", 0.3)]}, None]))
    assert ids == ["c3", "c0", "d0", "c1", "c2", "d1"]


def test_every_word_of_a_long_question_is_searched(service) -> None:
    question = "alpha beta gamma delta epsilon theta kappa lambda zebra"
    query = service._sqlite_match_query(service._query_signals([question]))
    assert '"zebra"' in query and '"alpha"' in query
