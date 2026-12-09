from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import saas.storage as storage_module
from saas.storage import ObjectStore


class FakeS3:
    def __init__(self):
        self.calls = []
        self.healthy = True

    def head_bucket(self, **kwargs):
        self.calls.append(("head_bucket", kwargs))
        if not self.healthy:
            raise storage_module.ClientError({"Error": {"Code": "AccessDenied"}}, "HeadBucket")

    def put_object(self, **kwargs):
        self.calls.append(("put_object", kwargs))

    def upload_file(self, *args, **kwargs):
        self.calls.append(("upload_file", args, kwargs))


def _store(monkeypatch) -> tuple[ObjectStore, FakeS3]:
    client = FakeS3()
    monkeypatch.setattr(storage_module.boto3, "client", lambda *_args, **_kwargs: client)
    cfg = SimpleNamespace(r2_bucket="tesda-test", r2_endpoint="https://example.r2.cloudflarestorage.com",
                          r2_access_key="test-access-key", r2_secret_key="test-secret-key")
    return ObjectStore(cfg), client


def test_health_checks_the_bucket_and_reports_permission_failures(monkeypatch):
    store, client = _store(monkeypatch)
    assert store.health()
    client.healthy = False
    assert not store.health()


def test_r2_uploads_do_not_send_unsupported_server_side_encryption_headers(monkeypatch, tmp_path):
    store, client = _store(monkeypatch)
    store.put_bytes("users/1/test.docx", b"synthetic", "application/octet-stream")
    source = tmp_path / "result.zip"
    source.write_bytes(b"synthetic")
    store.upload("users/1/result.zip", source, "application/zip")

    put = next(call[1] for call in client.calls if call[0] == "put_object")
    uploaded = next(call[2]["ExtraArgs"] for call in client.calls if call[0] == "upload_file")
    assert "ServerSideEncryption" not in put
    assert "ServerSideEncryption" not in uploaded
