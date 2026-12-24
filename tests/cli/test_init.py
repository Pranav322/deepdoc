"""`deepdoc init`: one question, and correct settings for every provider."""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner
import pytest
import yaml

from deepdoc import cli
from deepdoc.setup_wizard import qualify_model, suggested_model


@pytest.fixture(autouse=True)
def repository(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    for name in ("ANTHROPIC", "OPENAI", "GEMINI", "GOOGLE", "AZURE", "GROQ"):
        monkeypatch.delenv(f"{name}_API_KEY", raising=False)
    for name in ("AZURE_API_BASE", "AZURE_API_VERSION", "OLLAMA_API_BASE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli, "check_connection", lambda cfg: "")
    return tmp_path


def _init(*args: str, answers: str | None = None, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setattr(cli, "_is_interactive", lambda: True)
    result = CliRunner().invoke(cli.main, ["init", *args], input=answers)
    path = Path(".deepdoc.yaml")
    llm = yaml.safe_load(path.read_text())["llm"] if path.exists() else {}
    return result, llm


@pytest.mark.parametrize(
    ("args", "provider", "model", "key"),
    [
        (["--model", "claude-sonnet-5-5"], "anthropic", None, "ANTHROPIC_API_KEY"),
        (["--model", "gpt-5.4-mini"], "openai", None, "OPENAI_API_KEY"),
        (["--model", "gemini/gemini-2.5-flash"], "gemini", None, "GEMINI_API_KEY"),
        (
            ["--provider", "google", "--model", "gemini-2.5-flash"],
            "gemini",
            "gemini/gemini-2.5-flash",
            "GEMINI_API_KEY",
        ),
        (
            ["--model", "groq/llama-3.3-70b-versatile"],
            "groq",
            None,
            "GROQ_API_KEY",
        ),
        (
            ["--provider", "groq", "--model", "llama-3.3-70b-versatile"],
            "groq",
            "groq/llama-3.3-70b-versatile",
            "GROQ_API_KEY",
        ),
        (["--model", "ollama/llama3.2"], "ollama", None, ""),
        (["--model", "ollama_chat/llama3.2"], "ollama_chat", None, ""),
        (
            ["--provider", "azure", "--model", "my-docs"],
            "azure",
            "azure/my-docs",
            "AZURE_API_KEY",
        ),
        (["--model", "bedrock/converse/some-model"], "bedrock", None, ""),
    ],
)
def test_scripts_only_name_the_model(args, provider, model, key) -> None:
    result, llm = _init(*args)
    assert result.exit_code == 0, result.output
    assert llm["provider"] == provider
    assert llm["model"] == (model or args[-1])
    assert (llm["api_key_env"] or "") == key


def test_scripts_must_name_a_model() -> None:
    for args in ([], ["--provider", "anthropic"], ["--provider", "mistral"]):
        result, llm = _init(*args)
        assert result.exit_code == 2
        assert "--model is required" in result.output
        assert llm == {}


def test_unknown_provider_is_refused_instead_of_saved() -> None:
    result, llm = _init("--model", "some-model-nobody-knows")
    assert result.exit_code == 2
    assert "provider/model" in result.output
    assert llm == {}


def test_a_known_model_needs_a_single_answer(monkeypatch) -> None:
    result, llm = _init(answers="claude-sonnet-5-5\n", monkeypatch=monkeypatch)
    assert result.exit_code == 0, result.output
    assert llm["provider"] == "anthropic"
    # Not written down, so that a later change of model is picked up.
    assert llm["context_window_tokens"] is None
    assert "1,000,000 tokens" in result.output
    assert "export ANTHROPIC_API_KEY=..." in result.output


def test_a_typo_is_asked_again(monkeypatch) -> None:
    result, llm = _init(answers="nonsense\ngpt-5.4-mini\n", monkeypatch=monkeypatch)
    assert result.exit_code == 0, result.output
    assert "provider/model" in result.output
    assert llm["model"] == "gpt-5.4-mini"


def test_suggestion_follows_the_key_that_is_set(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    result, llm = _init(answers="\n\n", monkeypatch=monkeypatch)
    assert result.exit_code == 0, result.output
    assert llm["model"] == suggested_model("gemini")
    assert "GEMINI_API_KEY (found)" in result.output
    assert "The model answered" in result.output


def test_azure_asks_for_the_deployment_the_endpoint_and_the_real_model(
    monkeypatch,
) -> None:
    result, llm = _init(
        "--provider",
        "azure",
        answers="my-docs\nhttps://acme.openai.azure.com\ngpt-5.4-mini\n",
        monkeypatch=monkeypatch,
    )
    assert result.exit_code == 0, result.output
    assert llm["model"] == "azure/my-docs"
    assert llm["base_url"] == "https://acme.openai.azure.com"
    assert llm["base_model"] == "gpt-5.4-mini"
    assert llm["api_version"]
    assert llm["context_window_tokens"] is None
    assert "400,000 tokens" in result.output


def test_azure_deployment_of_a_reasoning_model_sends_no_temperature() -> None:
    result, llm = _init("--model", "azure/my-docs", "--base-model", "o3")
    assert result.exit_code == 0, result.output
    assert llm["temperature"] is None
    Path(".deepdoc.yaml").unlink()
    _, llm = _init("--model", "azure/my-docs", "--base-model", "gpt-4o")
    assert llm["temperature"] == 0.2


@pytest.mark.parametrize(
    ("model", "temperature"),
    [("o3", None), ("openai/o3", None), ("gpt-4o", 0.2), ("ollama/llama3.2", 0.2)],
)
def test_temperature_is_only_saved_for_models_that_accept_it(
    model, temperature
) -> None:
    result, llm = _init("--model", model)
    assert result.exit_code == 0, result.output
    assert llm["temperature"] == temperature
    assert "OLLAMA_API_BASE" not in result.output


def test_unknown_model_asks_for_its_size(monkeypatch) -> None:
    result, llm = _init(
        "--model", "openai/private", answers="64000\n", monkeypatch=monkeypatch
    )
    assert result.exit_code == 0, result.output
    assert llm["context_window_tokens"] == 64000


def test_failed_check_keeps_the_settings_and_says_why(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    monkeypatch.setattr(cli, "check_connection", lambda cfg: "invalid key [401]")
    result, llm = _init(
        "--model", "gpt-5.4-mini", answers="y\n", monkeypatch=monkeypatch
    )
    assert result.exit_code == 0
    assert "invalid key [401]" in result.output
    assert llm["model"] == "gpt-5.4-mini"


def test_existing_config_is_not_overwritten_by_a_script() -> None:
    Path(".deepdoc.yaml").write_text("project_name: mine\n")
    result = CliRunner().invoke(cli.main, ["init", "--model", "gpt-5.4-mini"])
    assert result.exit_code == 1
    assert Path(".deepdoc.yaml").read_text() == "project_name: mine\n"


def test_generate_offers_the_setup_in_a_new_repository(monkeypatch) -> None:
    monkeypatch.setattr(cli, "_is_interactive", lambda: True)
    result = CliRunner().invoke(cli.main, ["generate"], input="gpt-5.4-mini\n")
    assert "Generate the docs now?" not in result.output  # There is no key yet.
    assert result.exit_code == 0, result.output
    assert "not set up yet" in result.output
    assert yaml.safe_load(Path(".deepdoc.yaml").read_text())["llm"]["provider"] == (
        "openai"
    )


def test_every_suggestion_belongs_to_its_provider() -> None:
    for provider in ("anthropic", "openai", "gemini", "ollama"):
        assert qualify_model(suggested_model(provider))[0] == provider
    assert suggested_model("groq") == ""
