from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.factor_api.store import StoreError, S3ObjectBackend

ROOT = Path(__file__).resolve().parents[1]


def test_openapi_document_declares_required_v1_contract_paths():
    spec = json.loads((ROOT / "docs/api/factor_results_api_v1.openapi.json").read_text(encoding="utf-8"))
    assert spec["openapi"] == "3.1.0"
    paths = spec["paths"]
    assert "/v1/factors" in paths
    assert "/v1/factors/{factor_id}/latest" in paths
    assert "/v1/factors/{factor_id}/snapshots/{snapshot_id}" in paths
    assert "/v1/factors/{factor_id}/history" in paths
    assert "/health" in paths
    latest_params = {
        item["name"] for item in paths["/v1/factors/{factor_id}/latest"]["get"]["parameters"]
    }
    assert {"version", "pool", "symbol", "allow_stale"}.issubset(latest_params)
    history_params = {
        item["name"] for item in paths["/v1/factors/{factor_id}/history"]["get"]["parameters"]
    }
    assert {"version", "pool", "start", "end", "symbol", "known_at", "limit", "offset"}.issubset(history_params)
    assert "bearerAuth" in spec["components"]["securitySchemes"]
    assert spec["components"]["schemas"]["SnapshotResponse"]["properties"]["research_only"]["const"] is True
    assert spec["components"]["schemas"]["SnapshotResponse"]["properties"]["trade_ready"]["const"] is False


class _FakeS3Client:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def put_object(self, *, Bucket, Key, Body, IfNoneMatch=None):
        if IfNoneMatch == "*" and Key in self.objects:
            exc = Exception("precondition failed")
            exc.response = {"Error": {"Code": "PreconditionFailed"}}  # type: ignore[attr-defined]
            raise exc
        self.objects[Key] = bytes(Body)

    def get_object(self, *, Bucket, Key):
        if Key not in self.objects:
            exc = Exception("missing")
            exc.response = {"Error": {"Code": "NoSuchKey"}}  # type: ignore[attr-defined]
            raise exc
        return {"Body": type("Body", (), {"read": lambda self: _FakeS3Client._objects[Key]})()}

    def head_object(self, *, Bucket, Key):
        if Key not in self.objects:
            exc = Exception("missing")
            exc.response = {"Error": {"Code": "404"}}  # type: ignore[attr-defined]
            raise exc
        return {}

    def delete_object(self, *, Bucket, Key):
        self.objects.pop(Key, None)

    def list_objects_v2(self, *, Bucket, Prefix, ContinuationToken=None):
        keys = [{"Key": key} for key in sorted(self.objects) if key.startswith(Prefix)]
        return {"Contents": keys, "IsTruncated": False}


def test_s3_backend_adapter_uses_conditional_writes_prefixes_and_missing_errors(monkeypatch):
    client = _FakeS3Client()
    backend = S3ObjectBackend(bucket="private-bucket", prefix="factor_results/v1", client=client)
    original_read = client.get_object

    def bound_read(*, Bucket, Key):
        original_read(Bucket=Bucket, Key=Key)  # raises NoSuchKey when absent
        return {"Body": type("Body", (), {"read": lambda self: client.objects[Key]})()}

    client.get_object = bound_read  # type: ignore[method-assign]
    assert backend.write_if_absent("objects/a.json", b"one") is True
    assert backend.write_if_absent("objects/a.json", b"two") is False
    assert client.objects["factor_results/v1/objects/a.json"] == b"one"
    assert backend.read_bytes("objects/a.json") == b"one"
    assert backend.exists("objects/a.json") is True
    assert backend.exists("objects/missing.json") is False
    with pytest.raises(Exception):
        backend.read_bytes("objects/missing.json")
    backend.replace("latest/a.json", b"pointer")
    assert backend.read_bytes("latest/a.json") == b"pointer"
    backend.write_if_absent("objects/b.json", b"two")
    assert backend.list_keys("objects/") == ["objects/a.json", "objects/b.json"]
    backend.delete("objects/a.json")
    assert backend.exists("objects/a.json") is False


def test_s3_backend_requires_bucket_and_reports_missing_boto3(monkeypatch):
    with pytest.raises(StoreError, match="bucket"):
        S3ObjectBackend(bucket="", client=_FakeS3Client())
    monkeypatch.setenv("FACTOR_API_S3_BUCKET", "")
    with pytest.raises(StoreError, match="bucket"):
        S3ObjectBackend.from_env()
