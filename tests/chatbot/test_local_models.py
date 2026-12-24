"""The fast local model is the default, and a run says how to get the accurate one."""

from __future__ import annotations

import sys
from types import SimpleNamespace

from click.testing import CliRunner
import pytest
import yaml

from deepdoc.chatbot.indexer import ChatbotIndexer
from deepdoc.chatbot.local_models import local_model_notice, score_bands
from deepdoc.chatbot.persistence import corpus_paths, load_corpus, save_corpus
from deepdoc.chatbot.providers import StaticEmbeddingClient, build_embedding_client
from deepdoc.chatbot.service import ChatbotQueryService
from deepdoc.chatbot.settings import get_chatbot_cfg, service_model_identity
from deepdoc.chatbot.types import ChunkRecord
from deepdoc.cli import main
from deepdoc.config import DEFAULT_CONFIG, load_config

_CFG = {"chatbot": {"enabled": True}}
_ACCURATE = {"chatbot": {"enabled": True, "embeddings": {"backend": "fastembed"}}}


def _record(text: str) -> ChunkRecord:
    return ChunkRecord(
        chunk_id=text, kind="code", source_key=text, text=text, chunk_hash=text * 8
    )


class _Counting:
    def __init__(self):
        self.seen: list[str] = []

    def embed(self, texts):
        self.seen.extend(texts)
        return [[float(len(text)), 1.0] for text in texts]


def _indexer(root, cfg=_CFG):
    indexer = ChatbotIndexer(root, cfg)
    indexer.embedding_client = _Counting()
    return indexer


def test_fast_model_is_the_default() -> None:
    assert isinstance(build_embedding_client(_CFG), StaticEmbeddingClient)
    assert DEFAULT_CONFIG["chatbot"]["embeddings"]["backend"] == "model2vec"
    identity = service_model_identity(get_chatbot_cfg(_CFG)["embeddings"])
    assert "minishlab/blink-code-16M-int8" in identity


def test_model_is_loaded_once_and_not_downloaded_again(monkeypatch) -> None:
    loads = []

    class _Model:
        @classmethod
        def from_pretrained(cls, name, **options):
            loads.append((name, options))
            return cls()

        def encode(self, texts, max_length):
            assert max_length is None
            return [[3.0, 4.0] for _ in texts]

    monkeypatch.setitem(sys.modules, "model2vec", SimpleNamespace(StaticModel=_Model))
    monkeypatch.setattr("deepdoc.chatbot.embeddings._static_model_cache", {})
    client = build_embedding_client(_CFG)
    assert client.embed(["a"])[0] == pytest.approx([0.6, 0.8])
    client.embed(["b"])
    assert loads == [("minishlab/blink-code-16M-int8", {"force_download": False})]


def test_missing_package_names_the_install_command(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "model2vec", None)
    monkeypatch.setattr("deepdoc.chatbot.embeddings._static_model_cache", {})
    with pytest.raises(RuntimeError, match=r"deepdoc\[chatbot\]"):
        build_embedding_client(_CFG).embed(["a"])


def test_notice_names_the_other_model_the_command_and_the_wait() -> None:
    fast = local_model_notice({"backend": "model2vec"}, 12_300_000)
    assert "more accurate" in fast and "about 3 hours" in fast
    assert "deepdoc config set chatbot.embeddings.backend fastembed" in fast
    slow = local_model_notice({"backend": "fastembed"}, 2_000_000)
    assert slow.startswith("⚠") and "about 35 minutes" in slow
    assert "deepdoc config set chatbot.embeddings.backend model2vec" in slow
    assert local_model_notice({"backend": "litellm"}, 10) == ""


def test_run_shows_the_notice_before_it_embeds(tmp_path, capsys) -> None:
    _indexer(tmp_path)._announce_model([_record("a")])
    shown = " ".join(capsys.readouterr().out.split())
    assert "chatbot.embeddings.backend fastembed" in shown


def test_unchanged_texts_are_not_embedded_again(tmp_path) -> None:
    first = _indexer(tmp_path)
    first._save_records("code", [_record("a"), _record("bb")])
    second = _indexer(tmp_path)
    second._save_records("code", [_record("bb"), _record("ccc"), _record("ccc")])
    assert second.embedding_client.seen == ["ccc"]
    records, vectors = load_corpus(second.index_dir, "code")
    assert [r.text for r in records] == ["bb", "ccc", "ccc"]
    assert [row[0] for row in vectors] == [2.0, 3.0, 3.0]


def test_vectors_of_another_model_are_never_reused(tmp_path) -> None:
    _indexer(tmp_path)._save_records("code", [_record("a")])
    other = _indexer(tmp_path, _ACCURATE)
    other._save_records("code", [_record("a")])
    assert other.embedding_client.seen == ["a"]


def test_slow_model_reports_progress(tmp_path, capsys) -> None:
    indexer = _indexer(tmp_path, _ACCURATE)
    indexer._save_records("code", [_record(f"t{n}") for n in range(130)])
    out = capsys.readouterr().out
    assert "64 of 130 (49%)" in out and "130 of 130 (100%)" in out


def test_serving_an_index_of_another_model_says_what_to_do(tmp_path) -> None:
    old = service_model_identity(get_chatbot_cfg(_ACCURATE)["embeddings"])
    index = tmp_path / ".deepdoc" / "chatbot"
    save_corpus(index, "code", [_record("a")], [[1.0]], meta={"embedding_model": old})
    cfg = {**_CFG, "llm": {"provider": "openai", "model": "gpt-4o"}}
    with pytest.raises(RuntimeError, match="deepdoc update"):
        ChatbotQueryService(tmp_path, cfg, llm=object())


def test_each_model_has_its_own_score_range() -> None:
    assert score_bands({"backend": "model2vec"}).out_of_scope == 0.18
    for backend in ("fastembed", "litellm"):
        assert score_bands({"backend": backend}).out_of_scope == 0.35


def _old_config(root, **embeddings):
    values = {
        "backend": "fastembed",
        "fastembed_model": "nomic-ai/nomic-embed-text-v1.5",
        "fastembed_batch_size": 4,
        **embeddings,
    }
    path = root / ".deepdoc.yaml"
    path.write_text(yaml.dump({"chatbot": {"enabled": False, "embeddings": values}}))
    return path


def _set(root, monkeypatch, key, value):
    monkeypatch.chdir(root)
    result = CliRunner().invoke(main, ["config", "set", key, value])
    assert result.exit_code == 0, result.output


def test_untouched_old_default_moves_to_the_fast_model(tmp_path, monkeypatch) -> None:
    path = _old_config(tmp_path)
    _set(tmp_path, monkeypatch, "chatbot.enabled", "true")
    chatbot = load_config(path)["chatbot"]
    assert chatbot["enabled"] is True
    assert chatbot["embeddings"]["backend"] == "model2vec"


def test_choosing_the_accurate_model_in_an_old_config_sticks(
    tmp_path, monkeypatch
) -> None:
    path = _old_config(tmp_path)
    _set(tmp_path, monkeypatch, "chatbot.embeddings.backend", "fastembed")
    assert load_config(path)["chatbot"]["embeddings"]["backend"] == "fastembed"


def test_other_choices_and_existing_indexes_are_kept(tmp_path) -> None:
    path = _old_config(tmp_path, fastembed_model="BAAI/bge-m3")
    assert load_config(path)["chatbot"]["embeddings"]["backend"] == "fastembed"
    path = _old_config(tmp_path)
    _indexer(tmp_path, _ACCURATE)._save_records("code", [_record("a")])
    assert load_config(path)["chatbot"]["embeddings"]["backend"] == "fastembed"


def test_old_config_stays_on_the_fast_model_after_the_first_index(tmp_path) -> None:
    path = _old_config(tmp_path)
    for expected in (["a"], [], []):
        cfg = load_config(path)
        assert cfg["chatbot"]["embeddings"]["backend"] == "model2vec"
        indexer = _indexer(tmp_path, cfg)
        indexer._save_records("code", [_record("a")])
        assert indexer.embedding_client.seen == expected


def test_interrupted_save_never_leaves_a_wrong_vector(tmp_path, monkeypatch) -> None:
    _indexer(tmp_path)._save_records("code", [_record("a")])
    with monkeypatch.context() as patch:

        def stop(*_):
            raise KeyboardInterrupt

        patch.setattr("deepdoc.chatbot.persistence.write_vector_index", stop)
        with pytest.raises(KeyboardInterrupt):
            _indexer(tmp_path)._save_records("code", [_record("bb")])
    retry = _indexer(tmp_path)
    assert retry._corpus_needs_rebuild("code")
    retry._save_records("code", [_record("bb")])
    assert load_corpus(retry.index_dir, "code")[1][0][0] == 2.0


@pytest.mark.parametrize("broken", ["other model", "no metadata"])
def test_every_part_of_the_index_must_fit(tmp_path, broken) -> None:
    index = tmp_path / ".deepdoc" / "chatbot"
    names = [
        service_model_identity(get_chatbot_cfg(cfg)["embeddings"])
        for cfg in (_CFG, _ACCURATE)
    ]
    save_corpus(index, "code", [_record("a")], [[1.0]], {"embedding_model": names[0]})
    save_corpus(index, "symbol", [_record("a")], [[1.0]], {"embedding_model": names[1]})
    if broken == "no metadata":
        corpus_paths(index, "symbol")["meta"].unlink()
    cfg = {**_CFG, "llm": {"provider": "openai", "model": "gpt-4o"}}
    with pytest.raises(RuntimeError, match="deepdoc update"):
        ChatbotQueryService(tmp_path, cfg, llm=object())
