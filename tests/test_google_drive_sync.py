from __future__ import annotations

from io import BytesIO
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from common_stock.google_drive_sync import (
    CnAGoogleDriveDataSource,
    CnAGoogleDriveOrchestrator,
    DriveReaderConfig,
    DriveSyncError,
    PublicDriveReader,
    RAW_FULL_FOLDER_ID,
    RAW_UPDATE_FOLDER_ID,
    create_cn_a_google_drive_sync_job,
    parse_source_chain,
)


HEADER = (
    "股票代码,股票名称,交易日期,开盘价,最高价,最低价,收盘价,"
    "前收盘价,成交量,成交额,流通市值,总市值"
)
TEST_PUBLIC_MANIFEST_URL = (
    "https://drive.usercontent.google.com/download?id=test-manifest&export=download"
)


def csv_payload(rows: list[str], *, full: bool) -> bytes:
    lines = (["数据说明"] if full else []) + [HEADER] + rows
    return ("\n".join(lines) + "\n").encode("gb18030")


def zip_payload(csv_bytes: bytes, name: str = "sh600001.csv") -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, csv_bytes)
        archive.writestr("timestamp.txt", "2026-01-06,2026-01-06 21:15:20")
    return buffer.getvalue()


def source_payload(
    *, file_type: str, content_date: str, start_date: str,
    end_date: str, file_id: str, payload: bytes,
) -> dict[str, object]:
    return {
        "available": True,
        "file_type": file_type,
        "source_content_date": content_date,
        "data_start_date": start_date,
        "data_end_date": end_date,
        "drive_file_id": file_id,
        "drive_folder_id": (
            RAW_FULL_FOLDER_ID if file_type == "full" else RAW_UPDATE_FOLDER_ID
        ),
        "filename": f"stock-trading-data-{content_date}.zip",
        "size_bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def manifest(
    full: dict[str, object], updates: list[dict[str, object]]
) -> dict[str, object]:
    identity_fields = (
        "file_type", "source_content_date", "drive_file_id", "data_start_date",
        "data_end_date", "size_bytes", "sha256",
    )

    def identity(item: dict[str, object]) -> dict[str, object]:
        return {key: item[key] for key in identity_fields}

    identity_payload = {
        "full": identity(full),
        "updates": [identity(item) for item in updates],
    }
    chain_id = hashlib.sha256(json.dumps(
        identity_payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True,
    ).encode("utf-8")).hexdigest()
    return {
        "schema_version": 1,
        "product": "cn_a_stock_daily",
        "overall_status": "healthy",
        "source_chain": {
            "chain_id": chain_id,
            "full": full,
            "updates": updates,
            "update_count": len(updates),
            "available_file_count": 1 + len(updates),
            "unavailable_file_count": 0,
            "latest_data_end_date": (updates[-1] if updates else full)["data_end_date"],
            "continuity_status": "not_assessed",
            "continuity_assessed_by": "reader_service",
        },
    }


class FakeDriveReader:
    def __init__(self, manifest_payload, files):
        self.manifest_payload = manifest_payload
        self.files = files
        self.downloads: list[str] = []

    def fetch_manifest(self):
        return self.manifest_payload

    def download(self, source, destination, progress=None):
        self.downloads.append(source.drive_file_id)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(self.files[source.drive_file_id])
        if progress:
            progress(len(self.files[source.drive_file_id]), source.size_bytes)


class OfflineDriveReader:
    def fetch_manifest(self):
        raise DriveSyncError("offline fixture")

    def download(self, source, destination, progress=None):
        raise AssertionError("offline reader must not download")


class FakeHttpResponse:
    def __init__(self, payload: bytes, status: int = 200) -> None:
        self.payload = payload
        self.status = status
        self.offset = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, size: int = -1) -> bytes:
        if self.offset >= len(self.payload):
            return b""
        end = len(self.payload) if size < 0 else min(len(self.payload), self.offset + size)
        result = self.payload[self.offset:end]
        self.offset = end
        return result


class GoogleDriveSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.root = root
        self.database = root / "common-stock.sqlite"
        self.config = DriveReaderConfig(root / "cache", None)

    def test_configuration_file_controls_public_manifest_without_credentials(self) -> None:
        configured_file = self.root / "public-data.json"
        configured_file.write_text(json.dumps({
            "public_manifest_url": TEST_PUBLIC_MANIFEST_URL,
        }))
        config = DriveReaderConfig.from_environment({}, config_file=configured_file)

        self.assertTrue(config.configured)
        self.assertEqual(config.access_mode, "public")
        self.assertEqual(config.public_manifest_url, TEST_PUBLIC_MANIFEST_URL)
        configured_file.write_text(json.dumps({"public_manifest_url": ""}))
        disabled = DriveReaderConfig.from_environment({}, config_file=configured_file)
        self.assertFalse(disabled.configured)

    def test_lazy_public_reader_keeps_public_access_mode(self) -> None:
        config = DriveReaderConfig(self.root / "cache", TEST_PUBLIC_MANIFEST_URL)
        source = CnAGoogleDriveDataSource(self.database, config)

        source.reader()

        self.assertEqual(source.descriptor.status["remote_access_mode"], "public")

    def test_public_reader_fetches_manifest_and_streams_expected_zip(self) -> None:
        full_bytes, _, full, _ = self.fixtures()
        manifest_bytes = json.dumps(manifest(full, [])).encode("utf-8")
        responses = [FakeHttpResponse(manifest_bytes), FakeHttpResponse(full_bytes)]
        reader = PublicDriveReader(TEST_PUBLIC_MANIFEST_URL)
        source = parse_source_chain(manifest(full, [])).full
        destination = Path(self.temporary.name) / "downloaded.zip"

        with patch(
            "common_stock.google_drive_sync.urlopen",
            side_effect=lambda *_args, **_kwargs: responses.pop(0),
        ):
            payload = reader.fetch_manifest()
            reader.download(source, destination)

        self.assertEqual(payload["product"], "cn_a_stock_daily")
        self.assertEqual(destination.read_bytes(), full_bytes)
        self.assertEqual(destination.stat().st_mode & 0o777, 0o600)

    def fixtures(self):
        full_bytes = zip_payload(csv_payload([
            "sh600001,测试股份,2026-01-02,9,10,8,10,9,100,1000,10000,20000",
            "sh600001,测试股份,2026-01-05,10,12,10,11,10,110,1100,11000,21000",
        ], full=True))
        update_bytes = zip_payload(csv_payload([
            "sh600001,测试股份,2026-01-05,10,12,10,11,10,110,1100,11000,21000",
            "sh600001,测试股份,2026-01-06,11,13,11,12,11,120,1200,12000,22000",
        ], full=False))
        full = source_payload(
            file_type="full", content_date="2026-01-05",
            start_date="2026-01-02", end_date="2026-01-05",
            file_id="full-file-id", payload=full_bytes,
        )
        update = source_payload(
            file_type="update", content_date="2026-01-06",
            start_date="2026-01-05", end_date="2026-01-06",
            file_id="update-file-id", payload=update_bytes,
        )
        return full_bytes, update_bytes, full, update

    def test_full_then_updates_are_cached_recorded_and_idempotent(self) -> None:
        full_bytes, update_bytes, full, update = self.fixtures()
        reader = FakeDriveReader(
            manifest(full, [update]),
            {"full-file-id": full_bytes, "update-file-id": update_bytes},
        )
        job = create_cn_a_google_drive_sync_job(
            self.database, self.config, reader=reader
        )
        progress_updates: list[dict[str, object]] = []

        first = job.orchestrator.run(workers=2, progress=progress_updates.append)
        second = job.orchestrator.run(workers=2)

        self.assertEqual(first["imported"], 2)
        self.assertEqual(first["local_data_end_date"], "2026-01-06")
        self.assertEqual(first["new_data_start_date"], "2026-01-02")
        self.assertEqual(first["new_data_end_date"], "2026-01-06")
        self.assertFalse(first["sync_needed"])
        self.assertEqual(first["continuity_status"], "continuous")
        self.assertEqual((second["imported"], second["skipped"]), (0, 2))
        self.assertIsNone(second["new_data_start_date"])
        self.assertIsNone(second["new_data_end_date"])
        self.assertEqual(reader.downloads, ["full-file-id", "update-file-id"])
        self.assertTrue(any(
            update.get("phase") == "downloading"
            and update.get("download_percent") == 100
            and update.get("current_file") == full["filename"]
            for update in progress_updates
        ))
        self.assertTrue(any(
            update.get("phase") == "importing"
            and int(update.get("package_current", 0)) >= 1
            and int(update.get("new_rows", 0)) >= 1
            and int(update.get("qfq_rebuilt", 0)) >= 1
            for update in progress_updates
        ))
        self.assertEqual(first["phase"], "completed")
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM raw_daily_bars WHERE symbol='600001.SH'"
            ).fetchone()[0], 3)
            self.assertEqual(connection.execute(
                "SELECT source FROM instruments WHERE symbol='600001.SH'"
            ).fetchone()[0], "google_drive_snapshot")
            self.assertEqual(connection.execute(
                "SELECT status FROM drive_sync_files ORDER BY chain_ordinal"
            ).fetchall(), [("success",), ("success",)])
            self.assertEqual(connection.execute(
                "SELECT status FROM drive_sync_runs ORDER BY id"
            ).fetchall(), [("success",), ("success",)])

    def test_read_only_probe_exposes_remote_local_quota_and_pending_status(self) -> None:
        full_bytes, update_bytes, full, update = self.fixtures()
        payload = manifest(full, [update])
        payload["overall_status"] = "warning"
        payload["quota"] = {"remaining": 3}
        payload["anomalies"] = [{"code": "quota_low"}]
        source = CnAGoogleDriveDataSource(
            self.database,
            self.config,
            reader=FakeDriveReader(payload, {
                "full-file-id": full_bytes,
                "update-file-id": update_bytes,
            }),
        )

        descriptor = source.probe_remote()

        self.assertEqual(descriptor.status["remote_check_status"], "ready")
        self.assertEqual(descriptor.status["remote_data_end_date"], "2026-01-06")
        self.assertIsNone(descriptor.status["local_data_end_date"])
        self.assertEqual(descriptor.status["pending_packages"], 2)
        self.assertEqual(descriptor.status["collector_status"], "warning")
        self.assertEqual(descriptor.status["quota_remaining"], 3)
        self.assertEqual(descriptor.status["anomaly_codes"], ["quota_low"])
        self.assertTrue(descriptor.status["sync_needed"])

        fallback = Path(self.temporary.name) / "unused-fallback"
        fallback.mkdir()
        (fallback / "sh600001.csv").write_bytes(csv_payload([
            "sh600001,测试股份,2026-01-02,9,10,8,10,9,100,1000,10000,20000",
        ], full=True))
        source.configure_fallback(fallback)
        self.assertTrue(source.descriptor.status["fallback_active"])
        source.probe_remote()
        self.assertTrue(source.descriptor.status["fallback_active"])
        source.use_remote()
        self.assertFalse(source.descriptor.status["fallback_active"])

    def test_offline_drive_can_explicitly_import_a_local_fallback(self) -> None:
        fallback = Path(self.temporary.name) / "fallback"
        fallback.mkdir()
        (fallback / "sh600001.csv").write_bytes(csv_payload([
            "sh600001,测试股份,2026-01-02,9,10,8,10,9,100,1000,10000,20000",
        ], full=True))
        source = CnAGoogleDriveDataSource(
            self.database, self.config, reader=OfflineDriveReader()
        )
        unavailable = source.probe_remote()
        self.assertEqual(unavailable.status["remote_check_status"], "unavailable")
        self.assertTrue(unavailable.status["fallback_available"])

        source.configure_fallback(fallback)
        result = CnAGoogleDriveOrchestrator(source).run(workers=1)

        self.assertTrue(result["fallback_active"])
        self.assertEqual(result["local_data_end_date"], "2026-01-02")
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(connection.execute(
                "SELECT source FROM instruments WHERE symbol='600001.SH'"
            ).fetchone()[0], "local_fallback")
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM drive_sync_runs"
            ).fetchone()[0], 0)

    def test_empty_database_rejects_incremental_only_local_fallback(self) -> None:
        fallback = Path(self.temporary.name) / "incremental-fallback"
        fallback.mkdir()
        (fallback / "sh600001.csv").write_bytes(csv_payload([
            "sh600001,测试股份,2026-01-06,11,13,11,12,11,120,1200,12000,22000",
        ], full=False))
        source = CnAGoogleDriveDataSource(
            self.database, self.config, reader=OfflineDriveReader()
        )
        source.probe_remote()

        with self.assertRaisesRegex(DriveSyncError, "空数据库"):
            source.configure_fallback(fallback)

    def test_range_gap_is_rejected_before_download_or_database_write(self) -> None:
        full_bytes, update_bytes, full, update = self.fixtures()
        update["data_start_date"] = "2026-01-06"
        payload = manifest(full, [update])
        reader = FakeDriveReader(
            payload,
            {"full-file-id": full_bytes, "update-file-id": update_bytes},
        )
        job = create_cn_a_google_drive_sync_job(
            self.database, self.config, reader=reader
        )

        with self.assertRaisesRegex(DriveSyncError, "missing"):
            job.orchestrator.run()
        self.assertEqual(reader.downloads, [])
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM drive_sync_runs"
            ).fetchone()[0], 0)

    def test_bad_update_stops_chain_and_records_failure(self) -> None:
        full_bytes, _, full, _ = self.fixtures()
        invalid_update = zip_payload(b"not,a,valid,csv\n")
        update = source_payload(
            file_type="update", content_date="2026-01-06",
            start_date="2026-01-05", end_date="2026-01-06",
            file_id="bad-update-id", payload=invalid_update,
        )
        reader = FakeDriveReader(
            manifest(full, [update]),
            {"full-file-id": full_bytes, "bad-update-id": invalid_update},
        )
        job = create_cn_a_google_drive_sync_job(
            self.database, self.config, reader=reader
        )

        with self.assertRaisesRegex(DriveSyncError, "数据同步失败"):
            job.orchestrator.run(workers=1)
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(connection.execute(
                "SELECT status FROM drive_sync_files ORDER BY chain_ordinal"
            ).fetchall(), [("success",), ("failed",)])
            self.assertEqual(connection.execute(
                "SELECT status,failure_code FROM drive_sync_runs"
            ).fetchone(), ("failed", "drive_sync_failed"))
            self.assertEqual(connection.execute(
                "SELECT MAX(trade_date) FROM raw_daily_bars"
            ).fetchone()[0], "2026-01-05")

    def test_manifest_rollback_is_rejected_for_the_same_full_checkpoint(self) -> None:
        full_bytes, update_bytes, full, update = self.fixtures()
        reader = FakeDriveReader(
            manifest(full, [update]),
            {"full-file-id": full_bytes, "update-file-id": update_bytes},
        )
        job = create_cn_a_google_drive_sync_job(
            self.database, self.config, reader=reader
        )
        job.orchestrator.run(workers=1)
        reader.manifest_payload = manifest(full, [])

        with self.assertRaisesRegex(DriveSyncError, "moved behind"):
            job.orchestrator.run(workers=1)
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM drive_sync_runs"
            ).fetchone()[0], 1)
            self.assertEqual(connection.execute(
                "SELECT MAX(trade_date) FROM raw_daily_bars"
            ).fetchone()[0], "2026-01-06")

    def test_parser_rejects_non_integer_schema_and_tampered_chain(self) -> None:
        _, _, full, update = self.fixtures()
        payload = manifest(full, [update])
        payload["schema_version"] = True
        with self.assertRaises(DriveSyncError):
            parse_source_chain(payload)

        payload = manifest(full, [update])
        payload["source_chain"]["chain_id"] = "0" * 64
        with self.assertRaises(DriveSyncError):
            parse_source_chain(payload)


if __name__ == "__main__":
    unittest.main()
