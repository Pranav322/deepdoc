"""Source fixtures for deterministic database and HTTP scanner accuracy."""

from pathlib import Path

import pytest

from deepdoc.parser import parse_file
from deepdoc.parser.base import ParsedFile
from deepdoc.scanner import discover_database_schema, discover_integrations

_FIXTURE_ROOT = Path(__file__).parents[1] / "fixtures" / "scanner_accuracy"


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
            id="commented-http",
        ),
        pytest.param(
            "app/http_aliased.py",
            [("shipping", ["app/http_aliased.py"])],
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


@pytest.mark.parametrize(
    "source, expected",
    [
        (
            "from httpx import get as send\nsend(url='https://direct.example.com/')",
            ["direct"],
        ),
        (
            "import requests as r\nr.get('https://first.example.com/')\n"
            "r = other\nr.get('https://second.example.com/')",
            ["first"],
        ),
        (
            "import requests as r\ndef run(r):\n    r.get('https://false.example.com/')",
            [],
        ),
        (
            "import requests as r\ndef run():\n"
            "    r.get('https://false.example.com/')\n    r = other",
            [],
        ),
        (
            "import requests as r\nr.get = custom\nr.get('https://false.example.com/')",
            [],
        ),
        (
            "if enabled:\n    import requests as r\nr.get('https://false.example.com/')",
            [],
        ),
        (
            "from .requests import get as send\nsend('https://false.example.com/')",
            [],
        ),
        (
            "import requests as r\nr.get(url)\nr.get('https://neighbor.example.com/')",
            ["neighbor"],
        ),
        ("import requests as r\nr.get('https://false.example.com/')\nif :", []),
        (
            "# padding\n" * 1300
            + "import requests\nrequests.get('https://tail.example.com/')",
            ["tail"],
        ),
    ],
)
def test_python_http_targets_follow_proven_bindings(source, expected):
    path = "app/client.py"
    parsed = parse_file(Path(path), source)
    assert parsed is not None

    found = discover_integrations({path: parsed}, {path: source}, [], _FIXTURE_ROOT)

    assert [item.name for item in found] == expected


def test_django_uses_proven_bases_and_same_file_inheritance():
    path = "app/domain.py"
    source = (
        "from django.db.models import Model as Base\n"
        "class Shipment(Base): pass\n"
        "class Package(Shipment): pass\n"
        "Base = object\n"
        "class Helper(Base): pass\n"
    )
    parsed = parse_file(Path(path), source)
    assert parsed is not None

    scan = discover_database_schema({path: parsed}, {path: source}, {}, _FIXTURE_ROOT)

    assert scan.model_files[0].model_names == ["Shipment", "Package"]


def test_local_module_collision_does_not_claim_external_integration():
    path = "app/client.py"
    source = "import requests\nrequests.get('https://false.example.com/')"
    parsed = parse_file(Path(path), source)
    assert parsed is not None

    found = discover_integrations(
        {path: parsed}, {path: source, "src/requests.py": ""}, [], _FIXTURE_ROOT
    )

    assert found == []


def test_scan_feeds_corrected_http_identity_to_generation(tmp_path):
    from deepdoc.generator.evidence import EvidenceAssembler
    from deepdoc.planner import DocBucket, DocPlan, run_phase2_scans, scan_repo

    (tmp_path / "outbound.py").write_text(
        "import requests as r\nr.get('https://shipping.example.com/')\n"
        "# requests.get('https://phantom.example.com/')\n",
        encoding="utf-8",
    )
    scan = scan_repo(tmp_path, {"scan": {"persistent_index": False}})
    run_phase2_scans(scan, {}, None, tmp_path)
    bucket = DocBucket(
        bucket_type="integration",
        title="Shipping",
        slug="shipping",
        section="Integrations",
        description="Outbound shipping requests",
        owned_files=["outbound.py"],
        generation_hints={"include_integration_detail": True},
    )
    plan = DocPlan(buckets=[bucket], nav_structure={}, skipped_files=[])
    evidence = EvidenceAssembler(tmp_path, scan, plan, {}).assemble(bucket)

    assert "Integration: Shipping" in evidence.integration_context
    assert "phantom" not in evidence.integration_context
