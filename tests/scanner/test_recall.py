from pathlib import Path

import pytest

from deepdoc.parser import parse_file
from deepdoc.scanner import discover_database_schema
from deepdoc.scanner.integrations import _collect_integration_candidates


def _parse(files):
    parsed = {path: parse_file(Path(path), source) for path, source in files.items()}
    assert all(parsed.values())
    return parsed


@pytest.mark.parametrize(
    "import_line, base",
    [
        ("from django.contrib.auth.models import AbstractUser", "AbstractUser"),
        ("from django.contrib.gis.db import models", "models.Model"),
    ],
)
def test_django_models_include_auth_and_gis_bases(import_line, base):
    files = {
        "config/settings/django.py": "DEBUG = True",
        "app/models.py": f"{import_line}\nclass Entity({base}): pass",
    }
    scan = discover_database_schema(_parse(files), files, {}, Path("."))
    assert [(f.file_path, f.model_names) for f in scan.model_files] == [
        ("app/models.py", ["Entity"])
    ]


@pytest.mark.parametrize(
    "base_import",
    ["from shop.base import TimeStamped", "from .base import TimeStamped"],
)
def test_django_follows_imported_abstract_base(base_import):
    files = {
        "src/shop/base.py": (
            "from django.db import models\nclass TimeStamped(models.Model):\n"
            "    class Meta:\n        abstract = True\n"
        ),
        "src/shop/orders.py": f"{base_import}\nclass Order(TimeStamped): pass",
    }
    scan = discover_database_schema(_parse(files), files, {}, Path("."))
    assert {f.file_path: f.model_names for f in scan.model_files} == {
        "src/shop/base.py": ["TimeStamped"],
        "src/shop/orders.py": ["Order"],
    }


def test_external_django_base_needs_executable_field_corroboration():
    files = {
        "app/models.py": (
            "from vendor.models import ExternalBase\nfrom django.db import models\n"
            "class Order(ExternalBase):\n    number = models.CharField(max_length=20)\n"
            "class Helper(ExternalBase):\n    # number = models.CharField(max_length=20)\n    pass\n"
        )
    }
    scan = discover_database_schema(_parse(files), files, {}, Path("."))
    assert scan.model_files[0].model_names == ["Order"]


@pytest.mark.parametrize(
    "source, name, confidence",
    [
        (
            "import requests\nrequests.get('https://api.stripe.com/charges')",
            "api",
            0.6,
        ),
        (
            "import requests\nprint 'legacy'\n"
            "# requests.get('https://phantom.example.com/')\n"
            "'requests.get(\\\"https://phantom.example.com/\\\")'\n"
            "requests.get('https://github.example.com/')",
            "github",
            0.4,
        ),
        (
            "def send():\n    try:\n        import requests\n"
            "        return requests.get('https://hooks.example.com/')\n"
            "    except ImportError:\n        return None",
            "hooks",
            0.6,
        ),
        (
            "import requests\ndef send(urls):\n"
            "    return [requests.get(url) for url in urls]",
            "unknown_http",
            0.6,
        ),
        (
            "import requests\ndef outer():\n    def inner():\n"
            "        return requests.get('https://nested.example.com/')\n"
            "    return inner()",
            "nested",
            0.6,
        ),
        (
            "def outer():\n    import requests as r\n    def inner():\n"
            "        return r.get('https://closure.example.com/')\n"
            "    return inner()",
            "closure",
            0.6,
        ),
        (
            "x = " + " + ".join(["'a'"] * 5000) + "\nimport requests\n"
            "requests.get('https://deep.example.com/')",
            "deep",
            0.4,
        ),
        (
            "import requests\nrequests.get(f'https://ifsc.example.com/{code}')",
            "ifsc",
            0.6,
        ),
    ],
)
def test_http_recall_on_realistic_python(source, name, confidence):
    files = {"orders/requests.py": "class OrderRequest: pass", "svc/client.py": source}
    found = _collect_integration_candidates(_parse(files), files, [], Path("."))
    assert [
        (c.name_hint, c.confidence) for c in found if c.signal_type == "http_client"
    ] == [(name, confidence)]


def test_comprehension_target_shadows_import_only_inside_the_comprehension():
    files = {
        "app.py": (
            "import requests\n"
            "[requests.get('https://wrong.example.com/') for requests in clients]\n"
            "requests.get('https://right.example.com/')\n"
        )
    }
    found = _collect_integration_candidates(_parse(files), files, [], Path("."))
    assert [c.name_hint for c in found if c.signal_type == "http_client"] == ["right"]


@pytest.mark.parametrize(
    "exports, expected",
    [("helper = 1", ["right"]), ("requests = 1", []), ("__all__ = names", [])],
)
def test_repo_wildcards_preserve_only_unshadowed_http_bindings(exports, expected):
    files = {
        "app/client.py": (
            "import requests\nfrom .helpers import *\ndef send():\n"
            "    requests.get('https://right.example.com/')"
        ),
        "app/helpers.py": exports,
    }
    found = _collect_integration_candidates(_parse(files), files, [], Path("."))
    assert [c.name_hint for c in found if c.signal_type == "http_client"] == expected
