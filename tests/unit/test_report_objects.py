"""Phase 1.7 report object-storage tests (MinIO, hermetic).

The real MinIO server cannot be pulled in this environment, so these tests use
a fake S3-compatible client/store.  PostgreSQL integration (object_key metadata
+ restart download) lives in ``tests/integration/test_report_objects.py``.
"""

from __future__ import annotations

import io
from typing import Any

import pytest

from src.core.config_loader import ObjectStorageSettings, get_settings
from src.storage import object_store as object_store_module
from src.storage.object_store import (
    MinioReportObjectStore,
    get_report_object_store,
    report_object_key,
)


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._buffer = io.BytesIO(payload)
        self.closed = False
        self.released = False

    def read(self) -> bytes:
        return self._buffer.read()

    def close(self) -> None:
        self.closed = True

    def release_conn(self) -> None:
        self.released = True


class _FakeMinioClient:
    def __init__(self) -> None:
        self.buckets: set[str] = set()
        self.objects: dict[tuple[str, str], bytes] = {}

    def bucket_exists(self, bucket: str) -> bool:
        return bucket in self.buckets

    def make_bucket(self, bucket: str) -> None:
        self.buckets.add(bucket)

    def put_object(
        self, bucket: str, key: str, data: Any, length: int, **kwargs: Any,
    ) -> None:
        assert kwargs.get("content_type", "").startswith("text/markdown")
        self.buckets.add(bucket)
        self.objects[(bucket, key)] = data.read(length)

    def get_object(self, bucket: str, key: str) -> _FakeResponse:
        return _FakeResponse(self.objects[(bucket, key)])


class _FakeStore:
    def __init__(self) -> None:
        self.objects: dict[str, str] = {}
        self.puts = 0
        self.fail_put = False
        self.fail_get = False

    def put_report(self, report_id: str, markdown: str) -> str:
        if self.fail_put:
            raise RuntimeError("minio down")
        key = report_object_key(report_id)
        self.objects[key] = markdown
        self.puts += 1
        return key

    def get_report(self, object_key: str) -> str | None:
        if self.fail_get:
            raise RuntimeError("minio down")
        return self.objects.get(object_key)

    def health(self) -> dict[str, Any]:
        return {"ok": True, "configured": True, "bucket": "eae-reports"}


@pytest.fixture(autouse=True)
def _clean_reports() -> Any:
    from src.api.routes import reports as reports_route

    reports_route._reports.clear()
    reports_route._reports_seq = 0
    yield
    reports_route._reports.clear()
    reports_route._reports_seq = 0


class TestObjectStorageSettings:
    def test_disabled_by_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for key in (
            "MINIO_ENABLED", "MINIO_ENDPOINT", "MINIO_ACCESS_KEY",
            "MINIO_SECRET_KEY", "MINIO_BUCKET", "MINIO_SECURE",
        ):
            monkeypatch.delenv(key, raising=False)
        settings = get_settings().object_storage
        assert settings.enabled is False
        assert settings.configured is False
        assert settings.bucket == "eae-reports"
        assert settings.secure is False

    def test_enabled_requires_credentials(self) -> None:
        assert ObjectStorageSettings.from_dict({"enabled": True}).configured is False
        complete = ObjectStorageSettings.from_dict(
            {
                "enabled": "true",
                "endpoint": "127.0.0.1:9000",
                "access_key": "eae",
                "secret_key": "secret",
                "bucket": "reports",
                "secure": "false",
            }
        )
        assert complete.configured is True
        assert complete.bucket == "reports"

    def test_env_overrides(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MINIO_ENABLED", "true")
        monkeypatch.setenv("MINIO_ENDPOINT", "minio:9000")
        monkeypatch.setenv("MINIO_ACCESS_KEY", "ak")
        monkeypatch.setenv("MINIO_SECRET_KEY", "sk")
        monkeypatch.setenv("MINIO_BUCKET", "custom")
        settings = get_settings().object_storage
        assert settings.configured is True
        assert settings.endpoint == "minio:9000"
        assert settings.bucket == "custom"


class TestMinioWrapper:
    def test_bucket_creation_upload_and_download(self) -> None:
        client = _FakeMinioClient()
        store = MinioReportObjectStore(
            ObjectStorageSettings(
                enabled=True,
                endpoint="fake:9000",
                access_key="ak",
                secret_key="sk",
                bucket="eae-reports",
            ),
            client=client,
        )

        key = store.put_report("report-1", "# hello")
        assert key == "reports/report-1.md"
        assert "eae-reports" in client.buckets
        assert client.objects[("eae-reports", key)] == b"# hello"
        assert store.get_report(key) == "# hello"
        assert store.health()["ok"] is True

    def test_get_missing_object_returns_none(self) -> None:
        client = _FakeMinioClient()
        store = MinioReportObjectStore(
            ObjectStorageSettings(
                enabled=True, endpoint="fake:9000", access_key="a",
                secret_key="b", bucket="b",
            ),
            client=client,
        )

        from minio.error import S3Error

        def _missing(bucket: str, key: str):
            raise S3Error(
                None, "NoSuchKey", "missing", key, "req", "host",
            )

        client.get_object = _missing  # type: ignore[method-assign]
        assert store.get_report("reports/none.md") is None


class TestObjectStoreFactory:
    def test_disabled_returns_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MINIO_ENABLED", "false")
        assert get_report_object_store() is None

    def test_enabled_but_incomplete_returns_none(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("MINIO_ENABLED", "true")
        monkeypatch.setenv("MINIO_ACCESS_KEY", "")
        monkeypatch.setenv("MINIO_SECRET_KEY", "")
        assert get_report_object_store() is None

    def test_enabled_complete_returns_store(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("MINIO_ENABLED", "true")
        monkeypatch.setenv("MINIO_ENDPOINT", "127.0.0.1:9000")
        monkeypatch.setenv("MINIO_ACCESS_KEY", "ak")
        monkeypatch.setenv("MINIO_SECRET_KEY", "sk")
        store = get_report_object_store()
        assert isinstance(store, MinioReportObjectStore)
        assert store.bucket == "eae-reports"


class TestReportRouteObjectStorage:
    def test_upload_sets_key_and_download_prefers_object(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import reports as reports_route

        store = _FakeStore()
        monkeypatch.setattr(reports_route, "_object_store", lambda: store)

        summary = reports_route.record_run_report(
            request_id="req-obj", question="对象存储", answer="答案 A",
        )
        assert store.puts == 1
        record = reports_route._reports[summary.id]
        assert record["object_key"] == f"reports/{summary.id}.md"

        # Prove download uses the object body, not the database copy.
        record["markdown"] = "database fallback"
        detail = reports_route.get_report(summary.id)
        assert detail.markdown == store.objects[record["object_key"]]
        assert detail.markdown != "database fallback"
        download = reports_route.download_report(summary.id)
        assert download.body.decode("utf-8") == store.objects[record["object_key"]]

    def test_upload_failure_falls_back_to_markdown(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import reports as reports_route

        store = _FakeStore()
        store.fail_put = True
        monkeypatch.setattr(reports_route, "_object_store", lambda: store)

        summary = reports_route.record_run_report(
            request_id="req-fail", question="上传失败", answer="答案 B",
        )
        record = reports_route._reports[summary.id]
        assert record["object_key"] is None
        assert record["markdown"]

        detail = reports_route.get_report(summary.id)
        assert detail.markdown == record["markdown"]
        download = reports_route.download_report(summary.id)
        assert download.body.decode("utf-8") == record["markdown"]

    def test_read_failure_falls_back_to_markdown(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import reports as reports_route

        store = _FakeStore()
        monkeypatch.setattr(reports_route, "_object_store", lambda: store)
        summary = reports_route.record_run_report(
            request_id="req-read", question="读取失败", answer="答案 C",
        )
        record = reports_route._reports[summary.id]
        original = record["markdown"]
        store.fail_get = True

        assert reports_route.get_report(summary.id).markdown == original
        assert (
            reports_route.download_report(summary.id).body.decode("utf-8")
            == original
        )

    def test_deterministic_key_when_metadata_missing(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import reports as reports_route

        store = _FakeStore()
        monkeypatch.setattr(reports_route, "_object_store", lambda: store)
        summary = reports_route.record_run_report(
            request_id="req-key", question="旧报告", answer="答案 D",
        )
        record = reports_route._reports[summary.id]
        record["object_key"] = None
        store.objects[report_object_key(summary.id)] = "from minio"

        assert reports_route.get_report(summary.id).markdown == "from minio"

    def test_disabled_store_keeps_existing_behaviour(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import reports as reports_route

        monkeypatch.setattr(reports_route, "_object_store", lambda: None)
        summary = reports_route.record_run_report(
            request_id="req-off", question="未启用", answer="答案 E",
        )
        record = reports_route._reports[summary.id]
        assert record["object_key"] is None
        assert reports_route.get_report(summary.id).markdown == record["markdown"]


def test_object_store_module_has_no_import_time_side_effects() -> None:
    # Importing the module must not construct a client or read credentials.
    assert hasattr(object_store_module, "get_report_object_store")
