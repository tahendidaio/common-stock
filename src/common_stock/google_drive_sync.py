"""Public Drive source chain, cache, ledger, and CN_A sync runner."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from threading import Lock
from typing import Callable, Mapping, Protocol, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
import uuid
import zipfile

from .config import APPLICATION_SUPPORT_DIR, PROJECT_ROOT, market_config
from .data_sync import DataSourceDescriptor, DataSyncJob
from .instrument_catalog import InstrumentCatalog
from .import_history import ImportHistoryStore
from .snapshot_import import (
    FILE_PATTERN,
    SnapshotImportError,
    import_snapshot_directory,
    inspect_snapshot_directory,
)


LOCAL_PUBLIC_DATA_CONFIG_FILE = PROJECT_ROOT / "config/public-data.local.json"
RAW_FULL_FOLDER_ID = "1i_qpW1gBnGSZ6UI8HhQ3vFUPuy-dfv-Y"
RAW_UPDATE_FOLDER_ID = "1cSpl_0ItM1J68_W7hjQQYHRyh3yjaVwa"
ZIP_NAME_PATTERN = re.compile(r"stock-trading-data-\d{4}-\d{2}-\d{2}\.zip")
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
ZIP_METADATA_FILES = frozenset({"timestamp.txt"})


class DriveSyncError(RuntimeError):
    """Safe reader-side Drive, cache, continuity, or ledger failure."""


@dataclass(frozen=True)
class DriveReaderConfig:
    cache_dir: Path
    public_manifest_url: str | None = None

    @classmethod
    def from_environment(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        config_file: Path | None = None,
    ) -> "DriveReaderConfig":
        values = os.environ if environ is None else environ
        cache = values.get("COMMON_STOCK_CN_A_CACHE_DIR", "").strip()
        configured_url = market_config("CN_A").data_source.public_manifest_url
        public_manifest_url = configured_url.strip() or None if configured_url else None
        selected_config = config_file or (
            LOCAL_PUBLIC_DATA_CONFIG_FILE
            if LOCAL_PUBLIC_DATA_CONFIG_FILE.is_file()
            else None
        )
        if selected_config is not None:
            public_manifest_url = _load_public_manifest_url(selected_config)
        if public_manifest_url is not None:
            _validate_public_drive_url(public_manifest_url)
        return cls(
            (
                Path(cache).expanduser()
                if cache
                else APPLICATION_SUPPORT_DIR / "cache/cn-a-google-drive"
            ),
            public_manifest_url,
        )

    @property
    def configured(self) -> bool:
        return self.public_manifest_url is not None

    @property
    def access_mode(self) -> str | None:
        if self.public_manifest_url is not None:
            return "public"
        return None


@dataclass(frozen=True)
class DriveSourceFile:
    file_type: str
    source_content_date: date
    data_start_date: date
    data_end_date: date
    drive_file_id: str
    drive_folder_id: str
    filename: str
    size_bytes: int
    sha256: str
    ordinal: int

    @property
    def identity(self) -> str:
        return self.drive_file_id + ":" + self.sha256


@dataclass(frozen=True)
class DriveSourceChain:
    chain_id: str
    full: DriveSourceFile
    updates: tuple[DriveSourceFile, ...]

    @property
    def files(self) -> tuple[DriveSourceFile, ...]:
        return (self.full, *self.updates)

    @property
    def latest_data_end_date(self) -> date:
        return self.files[-1].data_end_date


class DriveReader(Protocol):
    def fetch_manifest(self) -> Mapping[str, object]: ...

    def download(
        self,
        source: DriveSourceFile,
        destination: Path,
        progress: Callable[[int, int], None] | None = None,
    ) -> None: ...


class PublicDriveReader:
    """Anonymous HTTPS reader for the explicitly public Drive publication."""

    def __init__(self, manifest_url: str, *, timeout: float = 60.0) -> None:
        _validate_public_drive_url(manifest_url)
        self.manifest_url = manifest_url
        self.timeout = timeout

    def fetch_manifest(self) -> Mapping[str, object]:
        request = Request(
            self.manifest_url,
            method="GET",
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "User-Agent": "common-stock/0.1",
            },
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                if response.status != 200:
                    raise DriveSyncError("public latest.json request failed")
                raw = response.read(1024 * 1024 + 1)
        except (HTTPError, URLError, TimeoutError, OSError) as error:
            raise DriveSyncError("public latest.json request failed") from error
        if not raw or len(raw) > 1024 * 1024:
            raise DriveSyncError("public latest.json size is invalid")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as error:
            raise DriveSyncError("public latest.json is invalid JSON") from error
        if not isinstance(payload, dict):
            raise DriveSyncError("public latest.json root is invalid")
        return payload

    def download(
        self,
        source: DriveSourceFile,
        destination: Path,
        progress: Callable[[int, int], None] | None = None,
    ) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        destination.parent.chmod(0o700)
        part = destination.with_name("." + destination.name + ".part")
        if part.exists() and (
            not part.is_file() or part.stat().st_size > source.size_bytes
        ):
            part.unlink()
        offset = part.stat().st_size if part.exists() else 0
        if progress:
            progress(offset, source.size_bytes)
        if offset == source.size_bytes:
            part.replace(destination)
            destination.chmod(0o600)
            return
        headers = {
            "Accept-Encoding": "identity",
            "User-Agent": "common-stock/0.1",
        }
        if offset:
            headers["Range"] = "bytes=" + str(offset) + "-"
        request = Request(
            public_drive_download_url(source.drive_file_id),
            method="GET",
            headers=headers,
        )
        try:
            response = urlopen(request, timeout=self.timeout)
        except (HTTPError, URLError, TimeoutError, OSError) as error:
            raise DriveSyncError("public Drive ZIP download failed") from error
        with response:
            if offset and response.status == 206:
                mode = "ab"
            elif response.status == 200:
                offset = 0
                mode = "wb"
            else:
                raise DriveSyncError("public Drive ZIP range response is invalid")
            written = offset
            with part.open(mode) as handle:
                while True:
                    chunk = response.read(8 * 1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > source.size_bytes:
                        raise DriveSyncError(
                            "public Drive ZIP exceeded expected size"
                        )
                    handle.write(chunk)
                    if progress:
                        progress(written, source.size_bytes)
                handle.flush()
                os.fsync(handle.fileno())
        if written != source.size_bytes:
            raise DriveSyncError("public Drive ZIP download is incomplete")
        part.replace(destination)
        destination.chmod(0o600)


def public_drive_download_url(file_id: str) -> str:
    if not isinstance(file_id, str) or not file_id or len(file_id) > 200:
        raise DriveSyncError("public Drive file id is invalid")
    return "https://drive.usercontent.google.com/download?" + urlencode({
        "id": file_id,
        "export": "download",
        "confirm": "t",
    })


def _load_public_manifest_url(config_file: Path) -> str | None:
    if not config_file.is_file():
        return None
    try:
        raw = config_file.read_bytes()
    except OSError as error:
        raise DriveSyncError("cannot read public data configuration") from error
    if len(raw) > 16 * 1024:
        raise DriveSyncError("public data configuration is too large")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise DriveSyncError("public data configuration is invalid JSON") from error
    if not isinstance(payload, dict) or set(payload) != {"public_manifest_url"}:
        raise DriveSyncError("public data configuration fields are invalid")
    value = payload["public_manifest_url"]
    if not isinstance(value, str):
        raise DriveSyncError("public manifest URL must be a string")
    return value.strip() or None


def _validate_public_drive_url(value: str) -> None:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.hostname not in {
            "drive.google.com",
            "drive.usercontent.google.com",
        }
    ):
        raise DriveSyncError("public manifest URL must be a Google Drive HTTPS URL")


def parse_source_chain(manifest: Mapping[str, object]) -> DriveSourceChain:
    version = manifest.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool) or version != 1:
        raise DriveSyncError("unsupported latest.json schema")
    if manifest.get("product") != "cn_a_stock_daily":
        raise DriveSyncError("latest.json product does not match CN_A daily data")
    value = manifest.get("source_chain")
    if not isinstance(value, dict):
        raise DriveSyncError("latest.json source_chain is missing")
    full_payload = _object(value.get("full"), "source_chain.full")
    updates_payload = value.get("updates")
    if not isinstance(updates_payload, list) or not all(
        isinstance(item, dict) for item in updates_payload
    ):
        raise DriveSyncError("latest.json source_chain updates are invalid")
    update_count = value.get("update_count")
    if (
        not isinstance(update_count, int)
        or isinstance(update_count, bool)
        or update_count != len(updates_payload)
    ):
        raise DriveSyncError("latest.json update count does not match")
    if value.get("available_file_count") != 1 + len(updates_payload):
        raise DriveSyncError("latest.json available file count does not match")
    if value.get("unavailable_file_count") != 0:
        raise DriveSyncError("latest.json source chain contains unavailable files")
    if (
        value.get("continuity_status") != "not_assessed"
        or value.get("continuity_assessed_by") != "reader_service"
    ):
        raise DriveSyncError("latest.json continuity ownership is invalid")
    chain_id = _text(value, "chain_id")
    identity = {
        "full": _source_identity(full_payload),
        "updates": [_source_identity(item) for item in updates_payload],
    }
    canonical = json.dumps(
        identity, ensure_ascii=True, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    if hashlib.sha256(canonical).hexdigest() != chain_id:
        raise DriveSyncError("latest.json source chain checksum does not match")
    full = _source_file(full_payload, "full", 0)
    updates = tuple(
        _source_file(payload, "update", index)
        for index, payload in enumerate(updates_payload, start=1)
    )
    previous_content = full.source_content_date
    previous_end = full.data_end_date
    for update in updates:
        if update.source_content_date <= previous_content:
            raise DriveSyncError("source chain updates are not strictly ordered")
        if update.data_start_date > previous_end or update.data_end_date <= previous_end:
            raise DriveSyncError("source chain has a missing or non-advancing data range")
        previous_content = update.source_content_date
        previous_end = update.data_end_date
    if value.get("latest_data_end_date") != previous_end.isoformat():
        raise DriveSyncError("latest.json latest data date does not match source chain")
    return DriveSourceChain(chain_id, full, updates)


class DriveSyncLedger:
    def __init__(self, database_path: Path | str) -> None:
        self.database_path = Path(database_path).expanduser()
        InstrumentCatalog(self.database_path).initialize()

    def latest_successful_data_end(self) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT MAX(data_end_date) FROM drive_sync_files
                   WHERE market='CN_A' AND status='success'"""
            ).fetchone()
        return None if row is None else row[0]

    def latest_database_date(self) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT MAX(trade_date) FROM adjusted_daily_bars
                   WHERE market='CN_A'"""
            ).fetchone()
        return None if row is None else row[0]

    def successful_prefix_count(self, chain: DriveSourceChain) -> int:
        with self._connect() as connection:
            statuses = []
            for source in chain.files:
                row = connection.execute(
                    """SELECT status FROM drive_sync_files
                       WHERE market='CN_A' AND drive_file_id=? AND sha256=?""",
                    (source.drive_file_id, source.sha256),
                ).fetchone()
                statuses.append(None if row is None else str(row[0]))
        count = 0
        missing_seen = False
        for status_value in statuses:
            if status_value == "success":
                if missing_seen:
                    raise DriveSyncError(
                        "local Drive sync ledger is not a successful chain prefix"
                    )
                count += 1
            else:
                missing_seen = True
        return count

    def prepare_run(
        self, chain: DriveSourceChain
    ) -> tuple[int, tuple[DriveSourceFile, ...], int]:
        now = _now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """UPDATE drive_sync_runs
                   SET status='failed', failure_code='interrupted', finished_at=?
                   WHERE market='CN_A' AND status='running'""",
                (now,),
            )
            connection.execute(
                """UPDATE drive_sync_files
                   SET status='failed', failure_code='interrupted', updated_at=?
                   WHERE market='CN_A'
                     AND status IN ('downloading','cached','importing')""",
                (now,),
            )
            existing: dict[str, str] = {}
            for source in chain.files:
                row = connection.execute(
                    """SELECT status FROM drive_sync_files
                       WHERE market='CN_A' AND drive_file_id=? AND sha256=?""",
                    (source.drive_file_id, source.sha256),
                ).fetchone()
                if row is not None:
                    existing[source.identity] = str(row[0])
            if existing.get(chain.full.identity) == "success":
                local_row = connection.execute(
                    """SELECT MAX(data_end_date) FROM drive_sync_files
                       WHERE market='CN_A' AND status='success'"""
                ).fetchone()
                local_end = None if local_row is None else local_row[0]
                if (
                    local_end is not None
                    and date.fromisoformat(str(local_end)) > chain.latest_data_end_date
                ):
                    raise DriveSyncError(
                        "Google Drive source chain moved behind the local ledger"
                    )
            pending: list[DriveSourceFile] = []
            skipped = 0
            missing_seen = False
            for source in chain.files:
                successful = existing.get(source.identity) == "success"
                if successful and missing_seen:
                    raise DriveSyncError(
                        "local Drive sync ledger is not a successful chain prefix"
                    )
                if successful:
                    skipped += 1
                else:
                    missing_seen = True
                    pending.append(source)
                status_value = "success" if successful else "pending"
                connection.execute(
                    """INSERT INTO drive_sync_files (
                           market,file_type,source_content_date,data_start_date,
                           data_end_date,drive_file_id,drive_folder_id,filename,
                           size_bytes,sha256,chain_id,chain_ordinal,status,
                           created_at,updated_at
                       ) VALUES (
                           'CN_A',?,?,?,?,?,?,?,?,?,?,?,?,?,?
                       )
                       ON CONFLICT(market,drive_file_id,sha256) DO UPDATE SET
                           file_type=excluded.file_type,
                           source_content_date=excluded.source_content_date,
                           data_start_date=excluded.data_start_date,
                           data_end_date=excluded.data_end_date,
                           drive_folder_id=excluded.drive_folder_id,
                           filename=excluded.filename,
                           size_bytes=excluded.size_bytes,
                           chain_id=excluded.chain_id,
                           chain_ordinal=excluded.chain_ordinal,
                           status=excluded.status,
                           failure_code=NULL,
                           updated_at=excluded.updated_at""",
                    (
                        source.file_type,
                        source.source_content_date.isoformat(),
                        source.data_start_date.isoformat(),
                        source.data_end_date.isoformat(),
                        source.drive_file_id,
                        source.drive_folder_id,
                        source.filename,
                        source.size_bytes,
                        source.sha256,
                        chain.chain_id,
                        source.ordinal,
                        status_value,
                        now,
                        now,
                    ),
                )
            cursor = connection.execute(
                """INSERT INTO drive_sync_runs (
                       market,chain_id,status,remote_data_end_date,
                       pending_file_count,skipped_file_count,started_at
                   ) VALUES ('CN_A',?,'running',?,?,?,?)""",
                (
                    chain.chain_id,
                    chain.latest_data_end_date.isoformat(),
                    len(pending),
                    skipped,
                    now,
                ),
            )
            run_id = int(cursor.lastrowid)
            for source in chain.files:
                connection.execute(
                    """UPDATE drive_sync_files SET last_run_id=?
                       WHERE market='CN_A' AND drive_file_id=? AND sha256=?""",
                    (run_id, source.drive_file_id, source.sha256),
                )
        return run_id, tuple(pending), skipped

    def mark_file(
        self,
        source: DriveSourceFile,
        status_value: str,
        *,
        local_zip_path: Path | None = None,
        local_extract_path: Path | None = None,
        metrics: Mapping[str, object] | None = None,
        failure_code: str | None = None,
    ) -> None:
        if status_value not in {
            "downloading", "cached", "importing", "success", "failed"
        }:
            raise DriveSyncError("invalid Drive sync file status")
        now = _now()
        with self._connect() as connection:
            connection.execute(
                """UPDATE drive_sync_files
                   SET status=?, local_zip_path=COALESCE(?,local_zip_path),
                       local_extract_path=COALESCE(?,local_extract_path),
                       metrics_json=COALESCE(?,metrics_json), failure_code=?,
                       updated_at=?, finished_at=?
                   WHERE market='CN_A' AND drive_file_id=? AND sha256=?""",
                (
                    status_value,
                    str(local_zip_path) if local_zip_path else None,
                    str(local_extract_path) if local_extract_path else None,
                    (
                        json.dumps(metrics, ensure_ascii=False, sort_keys=True)
                        if metrics is not None
                        else None
                    ),
                    failure_code,
                    now,
                    now if status_value in {"success", "failed"} else None,
                    source.drive_file_id,
                    source.sha256,
                ),
            )

    def complete_run(self, run_id: int, imported: int, skipped: int) -> None:
        with self._connect() as connection:
            connection.execute(
                """UPDATE drive_sync_runs
                   SET status='success', imported_file_count=?,
                       skipped_file_count=?, failure_code=NULL, finished_at=?
                   WHERE id=? AND status='running'""",
                (imported, skipped, _now(), run_id),
            )

    def fail_run(self, run_id: int, failure_code: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """UPDATE drive_sync_runs
                   SET status='failed', failure_code=?, finished_at=?
                   WHERE id=? AND status='running'""",
                (failure_code, _now(), run_id),
            )

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(str(self.database_path), timeout=30.0)
        try:
            with connection:
                yield connection
        finally:
            connection.close()


@dataclass(frozen=True)
class CachedDrivePackage:
    zip_path: Path
    extract_dir: Path


class DrivePackageCache:
    def __init__(self, root: Path) -> None:
        self.root = root.expanduser().resolve()

    def materialize(
        self,
        reader: DriveReader,
        source: DriveSourceFile,
        *,
        download_progress: Callable[[int, int], None] | None = None,
        phase: Callable[[str], None] | None = None,
    ) -> CachedDrivePackage:
        if ZIP_NAME_PATTERN.fullmatch(source.filename) is None:
            raise DriveSyncError("Drive source ZIP filename is invalid")
        zip_dir = self.root / "zip"
        extract_root = self.root / "extracted"
        zip_path = zip_dir / (source.sha256[:16] + "-" + source.filename)
        extract_dir = extract_root / source.sha256
        zip_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        extract_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        zip_dir.chmod(0o700)
        extract_root.chmod(0o700)
        if zip_path.exists() and not _file_matches(
            zip_path, source.size_bytes, source.sha256
        ):
            zip_path.unlink()
        if not zip_path.exists():
            if phase:
                phase("downloading")
            reader.download(source, zip_path, download_progress)
        elif download_progress:
            download_progress(source.size_bytes, source.size_bytes)
        if not _file_matches(zip_path, source.size_bytes, source.sha256):
            zip_path.unlink(missing_ok=True)
            raise DriveSyncError("downloaded Drive ZIP checksum does not match")
        if not self._valid_extraction(extract_dir, source.sha256):
            if phase:
                phase("extracting")
            self._remove_cache_directory(extract_dir)
            self._extract(zip_path, extract_dir, source.sha256)
        elif phase:
            phase("cached")
        return CachedDrivePackage(zip_path, extract_dir)

    @staticmethod
    def _valid_extraction(path: Path, sha256: str) -> bool:
        marker = path / ".complete.json"
        if not path.is_dir() or not marker.is_file():
            return False
        try:
            payload = json.loads(marker.read_text(encoding="utf-8"))
            expected_count = int(payload["file_count"])
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
            return False
        files = tuple(item for item in path.iterdir() if FILE_PATTERN.fullmatch(item.name))
        return payload.get("sha256") == sha256 and len(files) == expected_count

    def _extract(self, zip_path: Path, destination: Path, sha256: str) -> None:
        temporary = destination.with_name("." + destination.name + "." + uuid.uuid4().hex)
        temporary.mkdir(parents=True, mode=0o700)
        count = 0
        total_size = 0
        names: set[str] = set()
        try:
            with zipfile.ZipFile(zip_path) as archive:
                entries = archive.infolist()
                if not entries or len(entries) > 10_000:
                    raise DriveSyncError("Drive ZIP file count is invalid")
                for entry in entries:
                    if (
                        entry.is_dir()
                        or entry.filename != Path(entry.filename).name
                        or entry.filename in names
                        or entry.flag_bits & 0x1
                        or entry.file_size <= 0
                        or entry.file_size > 512 * 1024 * 1024
                    ):
                        raise DriveSyncError("Drive ZIP contains an invalid member")
                    names.add(entry.filename)
                    total_size += entry.file_size
                    if total_size > 8 * 1024 * 1024 * 1024:
                        raise DriveSyncError("Drive ZIP expands beyond the safe limit")
                    if entry.filename in ZIP_METADATA_FILES:
                        if entry.file_size > 64 * 1024:
                            raise DriveSyncError("Drive ZIP metadata is too large")
                        continue
                    if FILE_PATTERN.fullmatch(entry.filename) is None:
                        raise DriveSyncError("Drive ZIP contains an invalid member")
                    target = temporary / entry.filename
                    with archive.open(entry) as source_handle, target.open("xb") as target_handle:
                        shutil.copyfileobj(source_handle, target_handle, 1024 * 1024)
                    target.chmod(0o600)
                    count += 1
            marker = temporary / ".complete.json"
            marker.write_text(
                json.dumps(
                    {"sha256": sha256, "file_count": count},
                    ensure_ascii=True,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
            marker.chmod(0o600)
            temporary.replace(destination)
        except (OSError, zipfile.BadZipFile, RuntimeError) as error:
            raise DriveSyncError("Drive ZIP cannot be safely extracted") from error
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)

    def _remove_cache_directory(self, path: Path) -> None:
        if not path.exists():
            return
        resolved = path.resolve()
        expected_parent = (self.root / "extracted").resolve()
        if resolved.parent != expected_parent or SHA256_PATTERN.fullmatch(resolved.name) is None:
            raise DriveSyncError("refusing to remove an unexpected cache directory")
        shutil.rmtree(resolved)


class CnAGoogleDriveDataSource:
    source_key = "cn_a_google_drive"
    source_type = "google_drive"

    def __init__(
        self,
        database_path: Path | str,
        config: DriveReaderConfig | None = None,
        *,
        reader: DriveReader | None = None,
    ) -> None:
        self.database_path = Path(database_path).expanduser()
        self.config = config or DriveReaderConfig.from_environment()
        self._reader = reader
        self._reader_injected = reader is not None
        self.ledger = DriveSyncLedger(self.database_path)
        self.cache = DrivePackageCache(self.config.cache_dir)
        self._status_lock = Lock()
        self._fallback_directory: Path | None = None
        self._fallback_active = False
        self._remote_status: dict[str, object] = {
            "remote_check_status": (
                "checking" if reader is not None or self.config.configured
                else "missing_credentials"
            ),
            "remote_data_end_date": None,
            "continuity_status": "not_checked",
            "pending_packages": None,
            "collector_status": None,
            "quota_remaining": None,
            "anomaly_codes": [],
            "remote_checked_at": None,
        }

    @property
    def descriptor(self) -> DataSourceDescriptor:
        with self._status_lock:
            remote_status = dict(self._remote_status)
            fallback_directory = self._fallback_directory
            fallback_active = self._fallback_active
        drive_configured = self._reader is not None or self.config.configured
        configured = drive_configured or fallback_directory is not None
        local_date = self.ledger.latest_database_date()
        remote_date = remote_status.get("remote_data_end_date")
        pending_packages = remote_status.get("pending_packages")
        return DataSourceDescriptor(
            self.source_key,
            type(self).__name__,
            self.source_type,
            "Google Drive A 股数据链",
            False,
            configured,
            {
                "configuration_status": (
                    "local_fallback" if fallback_active else
                    "ready" if drive_configured else
                    "local_available" if fallback_directory else
                    "missing_credentials"
                ),
                "remote_access_mode": (
                    "injected" if self._reader_injected
                    else self.config.access_mode
                ),
                "local_data_end_date": local_date,
                **remote_status,
                "sync_needed": (
                    remote_date is not None
                    and (
                        local_date != remote_date
                        or (
                            isinstance(pending_packages, int)
                            and pending_packages > 0
                        )
                    )
                ),
                "fallback_available": True,
                "fallback_configured": fallback_directory is not None,
                "fallback_active": fallback_active,
                "fallback_directory": (
                    str(fallback_directory) if fallback_directory else None
                ),
                "current_file": None,
            },
        )

    def probe_remote(self) -> DataSourceDescriptor:
        if self._reader is None and not self.config.configured:
            self._set_remote_status({
                "remote_check_status": "missing_credentials",
                "remote_checked_at": _now(),
            })
            return self.descriptor
        try:
            payload = self.reader().fetch_manifest()
            chain = parse_source_chain(payload)
            self._record_remote_manifest(payload, chain)
        except Exception as error:
            self._set_remote_status({
                "remote_check_status": "unavailable",
                "continuity_status": "not_checked",
                "pending_packages": None,
                "remote_error_type": type(error).__name__,
                "remote_checked_at": _now(),
            })
        return self.descriptor

    def begin_remote_probe(self) -> None:
        self._set_remote_status({
            "remote_check_status": "checking",
            "remote_error_type": None,
        })

    def configure_fallback(self, path: Path | str) -> None:
        summary = inspect_snapshot_directory(Path(path))
        if (
            self.ledger.latest_database_date() is None
            and summary.get("detected_mode") != "full"
        ):
            raise DriveSyncError(
                "空数据库必须使用完整本地快照初始化"
            )
        with self._status_lock:
            self._fallback_directory = Path(
                str(summary["source_directory"])
            )
            self._fallback_active = True

    def use_remote(self) -> None:
        if self._reader is None and not self.config.configured:
            raise DriveSyncError("未配置公开数据地址，不能从远端同步")
        with self._status_lock:
            self._fallback_active = False

    def use_local(self) -> None:
        with self._status_lock:
            if self._fallback_directory is None:
                raise DriveSyncError("请先选择本地数据文件夹")
            self._fallback_active = True

    @property
    def fallback_directory(self) -> Path | None:
        with self._status_lock:
            return self._fallback_directory if self._fallback_active else None

    def _record_remote_manifest(
        self, payload: Mapping[str, object], chain: DriveSourceChain
    ) -> None:
        overall = payload.get("overall_status")
        if overall not in {"healthy", "warning", "error"}:
            raise DriveSyncError("latest.json overall status is invalid")
        quota = payload.get("quota")
        remaining = quota.get("remaining") if isinstance(quota, dict) else None
        if remaining is not None and (
            not isinstance(remaining, int) or isinstance(remaining, bool) or remaining < 0
        ):
            raise DriveSyncError("latest.json quota summary is invalid")
        anomalies = payload.get("anomalies", [])
        if not isinstance(anomalies, list):
            raise DriveSyncError("latest.json anomalies are invalid")
        anomaly_codes = []
        for item in anomalies:
            code = item.get("code") if isinstance(item, dict) else None
            if not isinstance(code, str) or not code or len(code) > 100:
                raise DriveSyncError("latest.json anomaly code is invalid")
            anomaly_codes.append(code)
        prefix = self.ledger.successful_prefix_count(chain)
        self._set_remote_status({
            "remote_check_status": "ready",
            "remote_data_end_date": chain.latest_data_end_date.isoformat(),
            "continuity_status": "continuous",
            "pending_packages": len(chain.files) - prefix,
            "collector_status": overall,
            "quota_remaining": remaining,
            "anomaly_codes": anomaly_codes,
            "remote_error_type": None,
            "remote_checked_at": _now(),
        })

    def _set_remote_status(self, values: Mapping[str, object]) -> None:
        with self._status_lock:
            self._remote_status.update(values)

    def reader(self) -> DriveReader:
        if self._reader is not None:
            return self._reader
        if not self.config.configured:
            raise DriveSyncError("Google Drive remote source is not configured")
        self._reader = PublicDriveReader(self.config.public_manifest_url or "")
        return self._reader


class CnAGoogleDriveOrchestrator:
    def __init__(self, source: CnAGoogleDriveDataSource) -> None:
        self.source = source

    def run(
        self,
        *,
        symbols: Sequence[str] | None = None,
        progress: Callable[[dict[str, object]], None] | None = None,
        workers: int | None = None,
    ) -> dict[str, object]:
        if symbols:
            raise DriveSyncError("Google Drive chain sync does not accept symbol filters")
        fallback = self.source.fallback_directory
        if fallback is not None:
            result = import_snapshot_directory(
                self.source.database_path,
                fallback,
                workers=workers,
                source_name="local_fallback",
                progress=progress,
            )
            remote_status = self.source.descriptor.status
            return {
                **result,
                "source_key": self.source.source_key,
                "source_implementation": type(self.source).__name__,
                "source_type": "local_snapshot",
                "source_label": "本地 A 股数据包",
                "source_name": str(fallback),
                "configuration_status": "local_fallback",
                "fallback_active": True,
                "fallback_configured": True,
                "fallback_directory": str(fallback),
                "remote_check_status": remote_status.get("remote_check_status"),
                "remote_data_end_date": remote_status.get("remote_data_end_date"),
                "collector_status": remote_status.get("collector_status"),
                "quota_remaining": remote_status.get("quota_remaining"),
                "local_data_end_date": self.source.ledger.latest_database_date(),
                "continuity_status": "not_checked",
                "pending_packages": None,
            }
        reader = self.source.reader()
        manifest_payload = reader.fetch_manifest()
        chain = parse_source_chain(manifest_payload)
        self.source._record_remote_manifest(manifest_payload, chain)
        run_id, pending, skipped = self.source.ledger.prepare_run(chain)
        summary: dict[str, object] = {
            "source_key": self.source.source_key,
            "source_implementation": type(self.source).__name__,
            "source_type": self.source.source_type,
            "source_label": "Google Drive A 股数据链",
            "configuration_status": "ready",
            "run_id": "drive:" + chain.chain_id,
            "drive_ledger_run_id": run_id,
            "chain_id": chain.chain_id,
            "continuity_status": "continuous",
            "remote_data_end_date": chain.latest_data_end_date.isoformat(),
            "local_data_end_date": self.source.ledger.latest_database_date(),
            "sync_needed": (
                self.source.ledger.latest_database_date()
                != chain.latest_data_end_date.isoformat()
            ),
            "pending_packages": len(pending),
            "phase": "preparing",
            "total": len(pending),
            "current": 0,
            "current_file": None,
            "current_csv": None,
            "package_current": 0,
            "package_total": 0,
            "download_bytes": 0,
            "download_total_bytes": 0,
            "download_percent": 0,
            "imported": 0,
            "skipped": skipped,
            "failed": 0,
            "new_rows": 0,
            "new_data_start_date": None,
            "new_data_end_date": None,
            "revised_rows": 0,
            "unchanged_rows": 0,
            "qfq_rebuilt": 0,
            "qfq_appended": 0,
            "qfq_appended_rows": 0,
            "failures": [],
            "history_files": [
                {
                    "filename": item.filename,
                    "file_type": item.file_type,
                    "data_start_date": item.data_start_date.isoformat(),
                    "data_end_date": item.data_end_date.isoformat(),
                    "status": (
                        "skipped" if item not in pending else "pending"
                    ),
                }
                for item in chain.files
            ],
        }
        if progress:
            progress(dict(summary))
        try:
            for index, source_file in enumerate(pending, start=1):
                summary["current"] = index
                summary["current_file"] = source_file.filename
                summary["current_csv"] = None
                summary["package_current"] = 0
                summary["package_total"] = 0
                summary["download_bytes"] = 0
                summary["download_total_bytes"] = source_file.size_bytes
                summary["download_percent"] = 0
                self.source.ledger.mark_file(source_file, "downloading")
                if progress:
                    progress(dict(summary))

                def publish_phase(value: str) -> None:
                    summary["phase"] = value
                    if progress:
                        progress(dict(summary))

                def publish_download(downloaded: int, total: int) -> None:
                    summary["phase"] = "downloading"
                    summary["download_bytes"] = downloaded
                    summary["download_total_bytes"] = total
                    summary["download_percent"] = (
                        min(100, int(downloaded * 100 / total)) if total else 0
                    )
                    if progress:
                        progress(dict(summary))

                package = self.source.cache.materialize(
                    reader,
                    source_file,
                    download_progress=publish_download,
                    phase=publish_phase,
                )
                self.source.ledger.mark_file(
                    source_file,
                    "cached",
                    local_zip_path=package.zip_path,
                    local_extract_path=package.extract_dir,
                )
                self.source.ledger.mark_file(source_file, "importing")
                summary["phase"] = "importing"
                metric_names = (
                    "new_rows", "revised_rows", "unchanged_rows",
                    "qfq_rebuilt", "qfq_appended", "qfq_appended_rows",
                )
                metric_base = {
                    key: int(summary.get(key, 0)) for key in metric_names
                }

                def publish_import(values: dict[str, object]) -> None:
                    summary["phase"] = "importing"
                    summary["package_current"] = int(values.get("current", 0))
                    summary["package_total"] = int(values.get("total", 0))
                    summary["current_csv"] = (
                        values.get("current_file") or values.get("current_item")
                    )
                    for key in metric_names:
                        summary[key] = metric_base[key] + int(values.get(key, 0))
                    if progress:
                        progress(dict(summary))

                package_summary = import_snapshot_directory(
                    self.source.database_path,
                    package.extract_dir,
                    workers=workers,
                    run_id=(
                        "drive:"
                        + source_file.file_type
                        + ":"
                        + source_file.source_content_date.isoformat()
                        + ":"
                        + source_file.sha256
                    ),
                    source_name="google_drive_snapshot",
                    progress=publish_import,
                )
                if int(package_summary.get("failed", 0)):
                    raise DriveSyncError("one or more CSV files failed validation")
                metrics = {
                    key: package_summary.get(key)
                    for key in (
                        "imported", "skipped", "new_rows", "revised_rows",
                        "unchanged_rows", "qfq_rebuilt", "qfq_appended",
                        "qfq_appended_rows", "full_files", "incremental_files",
                        "new_data_start_date", "new_data_end_date",
                    )
                }
                self.source.ledger.mark_file(
                    source_file,
                    "success",
                    local_zip_path=package.zip_path,
                    local_extract_path=package.extract_dir,
                    metrics=metrics,
                )
                summary["imported"] = int(summary["imported"]) + 1
                summary["history_files"][source_file.ordinal]["status"] = "completed"
                for key in metric_names:
                    summary[key] = metric_base[key] + int(package_summary.get(key, 0))
                package_start = package_summary.get("new_data_start_date")
                package_end = package_summary.get("new_data_end_date")
                if package_start:
                    current_start = summary.get("new_data_start_date")
                    summary["new_data_start_date"] = (
                        min(str(current_start), str(package_start))
                        if current_start else str(package_start)
                    )
                if package_end:
                    current_end = summary.get("new_data_end_date")
                    summary["new_data_end_date"] = (
                        max(str(current_end), str(package_end))
                        if current_end else str(package_end)
                    )
                summary["local_data_end_date"] = source_file.data_end_date.isoformat()
                summary["pending_packages"] = len(pending) - index
                if progress:
                    progress(dict(summary))
        except Exception as error:
            summary["failed"] = 1
            current = pending[int(summary["current"]) - 1] if summary["current"] else None
            failure_code = _failure_code(error)
            if current is not None:
                summary["history_files"][current.ordinal]["status"] = "failed"
                self.source.ledger.mark_file(
                    current, "failed", failure_code=failure_code
                )
            self.source.ledger.fail_run(run_id, failure_code)
            summary["phase"] = "failed"
            raise DriveSyncError("Google Drive A 股数据同步失败") from error
        self.source.ledger.complete_run(run_id, int(summary["imported"]), skipped)
        summary["local_data_end_date"] = self.source.ledger.latest_database_date()
        summary["pending_packages"] = 0
        summary["sync_needed"] = (
            summary["local_data_end_date"] != summary["remote_data_end_date"]
        )
        summary["phase"] = "completed"
        self.source._set_remote_status({"pending_packages": 0})
        return summary


def create_cn_a_google_drive_sync_job(
    database_path: Path | str,
    config: DriveReaderConfig | None = None,
    *,
    reader: DriveReader | None = None,
) -> DataSyncJob:
    source = CnAGoogleDriveDataSource(database_path, config, reader=reader)
    return DataSyncJob(
        CnAGoogleDriveOrchestrator(source),
        ImportHistoryStore(database_path, "CN_A"),
    )


def _source_file(
    payload: Mapping[str, object], expected_type: str, ordinal: int
) -> DriveSourceFile:
    if payload.get("available") is not True or payload.get("file_type") != expected_type:
        raise DriveSyncError("source chain contains an unavailable or mistyped file")
    content = _date(payload, "source_content_date")
    data_start = _date(payload, "data_start_date")
    data_end = _date(payload, "data_end_date")
    if data_start > data_end or data_end > content:
        raise DriveSyncError("source chain contains invalid dates")
    folder = _text(payload, "drive_folder_id")
    expected_folder = RAW_FULL_FOLDER_ID if expected_type == "full" else RAW_UPDATE_FOLDER_ID
    if folder != expected_folder:
        raise DriveSyncError("source chain file is outside its configured Drive folder")
    filename = _text(payload, "filename")
    if ZIP_NAME_PATTERN.fullmatch(filename) is None:
        raise DriveSyncError("source chain ZIP filename is invalid")
    size = payload.get("size_bytes")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise DriveSyncError("source chain ZIP size is invalid")
    sha256 = _text(payload, "sha256")
    if SHA256_PATTERN.fullmatch(sha256) is None:
        raise DriveSyncError("source chain ZIP checksum is invalid")
    return DriveSourceFile(
        expected_type,
        content,
        data_start,
        data_end,
        _text(payload, "drive_file_id"),
        folder,
        filename,
        size,
        sha256,
        ordinal,
    )


def _source_identity(payload: Mapping[str, object]) -> dict[str, object]:
    return {
        "file_type": payload.get("file_type"),
        "source_content_date": payload.get("source_content_date"),
        "drive_file_id": payload.get("drive_file_id"),
        "data_start_date": payload.get("data_start_date"),
        "data_end_date": payload.get("data_end_date"),
        "size_bytes": payload.get("size_bytes"),
        "sha256": payload.get("sha256"),
    }


def _object(value: object, field: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise DriveSyncError("latest.json field " + field + " is invalid")
    return value


def _text(payload: Mapping[str, object], field: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value or len(value) > 500:
        raise DriveSyncError("latest.json field " + field + " is invalid")
    return value


def _date(payload: Mapping[str, object], field: str) -> date:
    try:
        return date.fromisoformat(_text(payload, field))
    except ValueError as error:
        raise DriveSyncError("latest.json field " + field + " is invalid") from error


def _file_matches(path: Path, expected_size: int, expected_sha256: str) -> bool:
    if not path.is_file() or path.stat().st_size != expected_size:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest() == expected_sha256


def _failure_code(error: BaseException) -> str:
    if isinstance(error, DriveSyncError):
        return "drive_sync_failed"
    if isinstance(error, SnapshotImportError):
        return "snapshot_import_failed"
    if isinstance(error, OSError):
        return "local_io_failed"
    return "unexpected_failure"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
