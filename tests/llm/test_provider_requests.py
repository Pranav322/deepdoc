"""Requests that LiteLLM really builds, captured by a local HTTP server."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from deepdoc.chatbot.providers import LiteLLMChatClient, build_chat_client
from deepdoc.llm import (
    LLMClient,
    LLMOutputTruncatedError,
    is_retryable_llm_error,
)
from deepdoc.llm.litellm_compat import request_timeout


class _Provider:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict]] = []
        self.finish_reason = "stop"
        provider = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("content-length", 0))
                body = json.loads(self.rfile.read(length))
                provider.requests.append((self.path, body))
                payload, content_type = provider.reply(self.path, body)
                self.send_response(200)
                self.send_header("content-type", content_type)
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reply(self, path: str, body: dict) -> tuple[bytes, str]:
        message = {"role": "assistant", "content": "partial text"}
        if path.startswith("/api/"):
            chunk = {
                "model": "test",
                "message": message,
                "done": True,
                "done_reason": self.finish_reason,
                "prompt_eval_count": 1,
                "eval_count": 1,
            }
            return json.dumps(chunk).encode() + b"\n", "application/json"
        base = {"id": "x", "created": 1, "model": "test"}
        if body.get("stream"):
            chunks = [
                {"index": 0, "delta": message, "finish_reason": None},
                {"index": 0, "delta": {}, "finish_reason": self.finish_reason},
            ]
            lines = [
                "data: "
                + json.dumps(
                    {**base, "object": "chat.completion.chunk", "choices": [chunk]}
                )
                for chunk in chunks
            ]
            text = "\n\n".join([*lines, "data: [DONE]", ""])
            return text.encode(), "text/event-stream"
        choice = {"index": 0, "message": message, "finish_reason": self.finish_reason}
        return (
            json.dumps(
                {**base, "object": "chat.completion", "choices": [choice]}
            ).encode(),
            "application/json",
        )


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setenv("TEST_LLM_KEY", "test")
    server = _Provider()
    yield server
    server.server.shutdown()
    server.server.server_close()


def _service(provider: _Provider, model: str) -> dict:
    ollama = model.startswith("ollama")
    return {
        "provider": "ollama" if ollama else "openai",
        "model": model,
        "api_key_env": "" if ollama else "TEST_LLM_KEY",
        "base_url": provider.url if ollama else provider.url + "/v1",
        "context_window_tokens": 40000,
        "output_reserve_tokens": 8000,
    }


def _clients(provider: _Provider, model: str) -> list:
    service = _service(provider, model)
    return [LLMClient({"llm": service}), LiteLLMChatClient(service)]


def test_reasoning_model_drops_unsupported_temperature(provider) -> None:
    for client in _clients(provider, "o3"):
        assert client.complete("system", "user") == "partial text"

    assert len(provider.requests) == 2
    assert all("temperature" not in body for _, body in provider.requests)


def test_supported_temperature_is_still_sent(provider) -> None:
    for client in _clients(provider, "gpt-4o"):
        client.complete("system", "user")

    assert [body["temperature"] for _, body in provider.requests] == [0.2, 0.1]


@pytest.mark.parametrize("prefix", ["ollama", "ollama_chat"])
def test_ollama_receives_the_budgeted_context_window(provider, prefix) -> None:
    for client in _clients(provider, f"{prefix}/test"):
        client.complete("system", "user")

    chats = [body for path, body in provider.requests if path == "/api/chat"]
    assert [body["options"]["num_ctx"] for body in chats] == [40000, 40000]


@pytest.mark.parametrize("model", ["gpt-4o", "ollama/test"])
@pytest.mark.parametrize("stream", [False, True])
def test_truncated_output_raises(provider, model, stream) -> None:
    provider.finish_reason = "length"
    for client in _clients(provider, model):
        with pytest.raises(LLMOutputTruncatedError, match="max_tokens"):
            if stream:
                list(client.complete_stream("system", "user"))
            else:
                client.complete("system", "user")


@pytest.mark.parametrize(
    ("model", "field", "expected"),
    [
        ("gpt-4o", "response_format", {"type": "json_object"}),
        ("ollama/test", "format", "json"),
    ],
)
def test_json_mode_reaches_the_provider(provider, model, field, expected) -> None:
    client = LLMClient({"llm": _service(provider, model)})
    client.complete_json("Return JSON.", "user")
    client.complete("Return JSON.", "user")

    # Other requests are model lookups that LiteLLM sends to Ollama.
    with_json, plain = [body for _, body in provider.requests if "messages" in body]
    assert with_json[field] == expected
    assert field not in plain


def test_every_request_has_a_timeout(provider, monkeypatch) -> None:
    import litellm

    seen = []
    original = litellm.completion

    def completion(**kwargs):
        seen.append(kwargs["timeout"])
        return original(**kwargs)

    monkeypatch.setattr(litellm, "completion", completion)
    service = _service(provider, "gpt-4o")
    for config in (service, {**service, "request_timeout_seconds": 45}):
        LLMClient({"llm": config}).complete("system", "user")
        LiteLLMChatClient(config).complete("system", "user")
    assert seen == [180.0, 180.0, 45.0, 45.0]

    # Without its own answer settings, the chatbot uses those of `llm`.
    inherited = {"llm": {**service, "request_timeout_seconds": 45}, "chatbot": {}}
    build_chat_client(inherited).complete("system", "user")
    assert seen[-1] == 45.0


def test_silent_server_gets_one_request_per_attempt(provider, monkeypatch) -> None:
    monkeypatch.setattr(provider, "reply", lambda *_: time.sleep(1.5) or (b"", "x"))
    service = {**_service(provider, "gpt-4o"), "request_timeout_seconds": 0.3}
    with pytest.raises(RuntimeError) as error:
        LLMClient({"llm": service}).complete("system", "user")
    assert is_retryable_llm_error(error.value)
    assert len(provider.requests) == 1


def test_local_models_get_more_time() -> None:
    assert request_timeout({"model": "ollama/llama3"}) == 600.0
    assert request_timeout({"model": "gpt-4o"}) == 180.0
