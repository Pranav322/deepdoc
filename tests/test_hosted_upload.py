"""Hosted uploads only change the live pointer after every file is stored."""

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hosted-runner"))

SITE = "__deepdoc_sites/acme/widgets/"
LIVE = SITE + "live"
NEW = SITE + "builds/newjob/"
OLD = SITE + "builds/oldjob/"


class FakeR2:
    def __init__(self, fail_key=None):
        self.objects = {LIVE: b"oldjob", OLD + "index.html": b"old"}
        self.put_order = []
        self.fail_key = fail_key

    def put_object(self, Bucket, Key, Body, ContentType):
        if Key == self.fail_key:
            raise RuntimeError("R2 write failed")
        self.objects[Key] = Body
        self.put_order.append(Key)


@pytest.fixture
def site(tmp_path):
    (tmp_path / "index.html").write_text("new")
    (tmp_path / "styles.css").write_text("body{}")
    return tmp_path


def upload(monkeypatch, client, site):
    import pipeline

    monkeypatch.setattr(pipeline, "_r2_client", lambda: client)
    pipeline.upload_site_to_r2("Acme", "Widgets", "newjob", site, [])


def test_publish_switches_after_all_files(monkeypatch, site):
    client = FakeR2()
    upload(monkeypatch, client, site)

    assert client.put_order[-1] == LIVE
    assert set(client.put_order[:-1]) == {NEW + "index.html", NEW + "styles.css"}
    assert client.objects[LIVE] == b"newjob"
    assert client.objects[OLD + "index.html"] == b"old"


@pytest.mark.parametrize("fail_key", [NEW + "styles.css", LIVE])
def test_upload_failure_preserves_live_build(monkeypatch, site, fail_key):
    client = FakeR2(fail_key)
    with pytest.raises(RuntimeError, match="R2 write failed"):
        upload(monkeypatch, client, site)

    assert client.objects[LIVE] == b"oldjob"
    assert client.objects[OLD + "index.html"] == b"old"
