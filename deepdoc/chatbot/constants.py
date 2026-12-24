"""Shared constants for the chatbot module."""

from __future__ import annotations

from ..parser.registry import supported_extensions

STOPWORD_TOKENS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "any",
        "are",
        "can",
        "does",
        "first",
        "for",
        "from",
        "handle",
        "handled",
        "how",
        "in",
        "is",
        "it",
        "its",
        "of",
        "or",
        "repo",
        "repository",
        "show",
        "that",
        "the",
        "this",
        "to",
        "use",
        "what",
        "went",
        "where",
        "who",
        "which",
        "with",
        "work",
    }
)

DOC_SUFFIXES: frozenset[str] = frozenset(
    {".md", ".mdx", ".txt", ".rst", ".adoc", ".ipynb"}
)

CODE_WORKSPACE_SUFFIXES = frozenset(supported_extensions()) | {
    ".rb",
    ".svelte",
    ".html",
    ".css",
    ".scss",
    ".sass",
}

CODE_WORKSPACE_CONFIG_NAMES: frozenset[str] = frozenset(
    {
        ".env",
        ".env.example",
        "docker-compose.yml",
        "docker-compose.yaml",
        "package.json",
        "pyproject.toml",
        "requirements.txt",
        "composer.json",
        "go.mod",
        "cargo.toml",
        "gemfile",
    }
)

CODE_WORKSPACE_CONFIG_SUFFIXES: frozenset[str] = frozenset(
    {
        ".json",
        ".toml",
        ".yaml",
        ".yml",
        ".ini",
        ".cfg",
    }
)

# Both answer validation and citation hydration recognize the same file names.
_REFERENCE_SUFFIXES = (
    CODE_WORKSPACE_SUFFIXES
    | CODE_WORKSPACE_CONFIG_SUFFIXES
    | {".md", ".mdx", ".txt", ".csv"}
)
REFERENCE_PATH_PATTERN = (
    r"(?<![\w/.-])((?:[A-Za-z0-9_./-]+\.(?:"
    + "|".join(sorted((s[1:] for s in _REFERENCE_SUFFIXES), key=len, reverse=True))
    + r"|dockerfile))(?![A-Za-z0-9_])"
    # "Dockerfile" alone is a plain word. With a suffix, folder or line it is a file.
    + r"|(?:[A-Za-z0-9_.-]+/)*Dockerfile[._-][A-Za-z0-9_.-]*[A-Za-z0-9]"
    + r"|(?:[A-Za-z0-9_.-]+/)+Dockerfile\b|Dockerfile(?=:\d))"
)
