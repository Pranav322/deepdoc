from __future__ import annotations


class _FakeEmbedClient:
    def embed(self, texts):
        return [[1.0, 0.0] for _ in texts]


class _FakeChatClient:
    """Handles answer, expansion, and reranking prompts."""

    def complete(self, system: str, user: str) -> str:
        if "alternative search queries" in system:
            return "authentication login\nauth middleware handler"
        if "relevance scorer" in system.lower() or "Rate each chunk" in user:
            # Return one score per line — count the numbered items
            lines = [
                line
                for line in user.splitlines()
                if line.strip() and line.strip()[0].isdigit()
            ]
            return "\n".join("8" for _ in lines) if lines else "8"
        return "Grounded answer [E1]"


class _UnexpectedChatClient:
    def complete(self, system: str, user: str) -> str:
        raise AssertionError(
            "chat model should not be called without retrieved context"
        )


class _CodeDeepChatClient:
    def complete(self, system: str, user: str) -> str:
        if "alternative search queries" in system:
            return "auth middleware\nauth flow"
        if "relevance scorer" in system.lower() or "Rate each chunk" in user:
            lines = [line for line in user.splitlines() if line.strip()[:1].isdigit()]
            return "\n".join("8" for _ in lines) if lines else "8"
        if "Break the given question into 2–4 focused sub-questions" in system:
            return '["Where is auth defined?", "Which middleware applies?"]'
        if "agent answering a specific sub-question" in system:
            return "Auth flows through `src/auth.py` and `src/auth_middleware.py`."
        if "synthesising research findings" in system:
            return "Final code-aware answer from `src/auth.py` and `src/auth_middleware.py`."
        return "Grounded answer [E1]"
