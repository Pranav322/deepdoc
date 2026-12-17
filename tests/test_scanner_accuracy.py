"""Source fixtures for deterministic database and HTTP scanner accuracy."""

from pathlib import Path

import pytest

from deepdoc.parser import parse_file
from deepdoc.parser.base import ParsedFile
from deepdoc.scanner import discover_database_schema, discover_integrations

_FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "scanner_accuracy"


def _parse_fixture(path: str) -> tuple[dict[str, ParsedFile], dict[str, str]]:
    source = (_FIXTURE_ROOT / path).read_text(encoding="utf-8")
    parsed = parse_file(Path(path), source)
    if parsed is None:
        pytest.fail(f"Could not parse scanner fixture {path}")
    return {path: parsed}, {path: source}


@pytest.mark.parametrize(
    "path, expected_models",
    [
        pytest.param(
            "app/django_commented.py",
            [],
            marks=pytest.mark.xfail(
                strict=True,
                raises=AssertionError,
                reason="Commented Django declarations classify an unrelated class as a model.",
            ),
            id="commented-django",
        ),
        pytest.param(
            "app/django_active.py",
            [("app/django_active.py", "django", ["Shipment"])],
            id="real-django",
        ),
    ],
)
def test_database_models_require_real_declarations(path, expected_models):
    parsed, contents = _parse_fixture(path)
    scan = discover_database_schema(parsed, contents, {}, _FIXTURE_ROOT)

    assert [
        (model.file_path, model.orm_framework, model.model_names)
        for model in scan.model_files
    ] == expected_models


@pytest.mark.parametrize(
    "path, expected_integrations",
    [
        pytest.param(
            "app/http_commented.py",
            [],
            marks=pytest.mark.xfail(
                strict=True,
                raises=AssertionError,
                reason="Commented requests.get calls produce an HTTP integration.",
            ),
            id="commented-http",
        ),
        pytest.param(
            "app/http_aliased.py",
            [("shipping", ["app/http_aliased.py"])],
            marks=pytest.mark.xfail(
                strict=True,
                raises=AssertionError,
                reason="HTTP detection misses calls made through a requests import alias.",
            ),
            id="aliased-http",
        ),
        pytest.param(
            "app/http_direct.py",
            [("shipping", ["app/http_direct.py"])],
            id="direct-http",
        ),
    ],
)
def test_http_integrations_require_real_calls_and_resolve_aliases(
    path, expected_integrations
):
    parsed, contents = _parse_fixture(path)
    integrations = discover_integrations(parsed, contents, [], _FIXTURE_ROOT)

    assert [(item.name, item.files) for item in integrations] == expected_integrations
