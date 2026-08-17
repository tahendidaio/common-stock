"""Persistent, source-neutral audit trail for market-data imports."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Mapping, Sequence

from .instrument_catalog import InstrumentCatalog


class ImportHistoryStore:
    """Record one row per import attempt and package-level source details."""

    def __init__(self, database_path: Path | str, market: str) -> None:
        self.database_path = Path(database_path).expanduser()
        self.market = market
        InstrumentCatalog(self.database_path).initialize()
        self.backfill_drive_runs()

    def begin_run(
        self,
        *,
        trigger_type: str,
        source_type: str,
        source_label: str,
        source_name: str | None,
    ) -> int:
        if trigger_type not in {"manual", "automatic"}:
            raise ValueError("trigger_type must be manual or automatic")
        normalized_source = source_type if source_type in {
            "google_drive", "local_snapshot", "api"
        } else "api"
        with self._connect() as connection:
            cursor = connection.execute(
                """INSERT INTO data_import_runs (
                       market,trigger_type,source_type,source_label,source_name,
                       status,started_at
                   ) VALUES (?,?,?,?,?,'running',?)""",
                (
                    self.market,
                    trigger_type,
                    normalized_source,
                    source_label,
                    source_name,
                    _now(),
                ),
            )
            return int(cursor.lastrowid)

    def finish_run(
        self,
        run_id: int,
        *,
        status: str,
        result: Mapping[str, object],
        failure_code: str | None = None,
    ) -> None:
        if status not in {"completed", "partial", "failed"}:
            raise ValueError("invalid import history status")
        files = _history_files(result, status)
        start_date = _optional_text(result.get("new_data_start_date"))
        end_date = _optional_text(result.get("new_data_end_date"))
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """UPDATE data_import_runs SET
                       status=?, data_start_date=?, data_end_date=?,
                       total_file_count=?, imported_file_count=?,
                       skipped_file_count=?, failed_file_count=?,
                       new_rows=?, revised_rows=?, unchanged_rows=?,
                       qfq_rebuilt=?, qfq_appended=?, qfq_appended_rows=?,
                       failure_code=?, drive_run_id=?, finished_at=?
                   WHERE id=? AND market=?""",
                (
                    status,
                    start_date,
                    end_date,
                    len(files) or _metric(result, "total"),
                    _metric(result, "imported"),
                    _metric(result, "skipped"),
                    _metric(result, "failed"),
                    _metric(result, "new_rows"),
                    _metric(result, "revised_rows"),
                    _metric(result, "unchanged_rows"),
                    _metric(result, "qfq_rebuilt"),
                    _metric(result, "qfq_appended"),
                    _metric(result, "qfq_appended_rows"),
                    failure_code,
                    _optional_int(result.get("drive_ledger_run_id")),
                    _now(),
                    run_id,
                    self.market,
                ),
            )
            connection.execute("DELETE FROM data_import_files WHERE run_id=?", (run_id,))
            connection.executemany(
                """INSERT INTO data_import_files (
                       run_id,ordinal,filename,file_type,data_start_date,
                       data_end_date,status
                   ) VALUES (?,?,?,?,?,?,?)""",
                [
                    (
                        run_id,
                        index,
                        str(item.get("filename") or "数据包"),
                        str(item.get("file_type") or "snapshot"),
                        _optional_text(item.get("data_start_date")),
                        _optional_text(item.get("data_end_date")),
                        _file_status(item.get("status"), status),
                    )
                    for index, item in enumerate(files)
                ],
            )

    def list_runs(self, *, limit: int = 20) -> list[dict[str, object]]:
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        with self._connect() as connection:
            runs = connection.execute(
                """SELECT * FROM data_import_runs
                   WHERE market=? ORDER BY started_at DESC,id DESC LIMIT ?""",
                (self.market, limit),
            ).fetchall()
            payload: list[dict[str, object]] = []
            for run in runs:
                files = connection.execute(
                    """SELECT filename,file_type,data_start_date,data_end_date,status
                       FROM data_import_files WHERE run_id=? ORDER BY ordinal""",
                    (run["id"],),
                ).fetchall()
                item = dict(run)
                item["files"] = [dict(file) for file in files]
                payload.append(item)
            return payload

    def backfill_drive_runs(self) -> None:
        """Make pre-v17 Drive ledger rows visible in the unified history."""
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT r.* FROM drive_sync_runs r
                   LEFT JOIN data_import_runs i ON i.drive_run_id=r.id
                   WHERE r.market=? AND i.id IS NULL
                   ORDER BY r.id""",
                (self.market,),
            ).fetchall()
            for run in rows:
                files = connection.execute(
                    """SELECT * FROM drive_sync_files
                       WHERE last_run_id=? ORDER BY chain_ordinal""",
                    (run["id"],),
                ).fetchall()
                metrics = _sum_drive_metrics(files)
                status = "completed" if run["status"] == "success" else "failed"
                cursor = connection.execute(
                    """INSERT INTO data_import_runs (
                           market,trigger_type,source_type,source_label,source_name,
                           status,data_start_date,data_end_date,total_file_count,
                           imported_file_count,skipped_file_count,failed_file_count,
                           new_rows,revised_rows,unchanged_rows,qfq_rebuilt,
                           qfq_appended,qfq_appended_rows,failure_code,drive_run_id,
                           started_at,finished_at
                       ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        self.market,
                        "manual",
                        "google_drive",
                        "Google Drive A 股数据链",
                        "latest.json source_chain",
                        status,
                        metrics["new_data_start_date"],
                        metrics["new_data_end_date"],
                        len(files),
                        int(run["imported_file_count"]),
                        int(run["skipped_file_count"]),
                        int(run["status"] == "failed"),
                        metrics["new_rows"],
                        metrics["revised_rows"],
                        metrics["unchanged_rows"],
                        metrics["qfq_rebuilt"],
                        metrics["qfq_appended"],
                        metrics["qfq_appended_rows"],
                        run["failure_code"],
                        run["id"],
                        run["started_at"],
                        run["finished_at"],
                    ),
                )
                history_id = int(cursor.lastrowid)
                connection.executemany(
                    """INSERT INTO data_import_files (
                           run_id,ordinal,filename,file_type,data_start_date,
                           data_end_date,status
                       ) VALUES (?,?,?,?,?,?,?)""",
                    [
                        (
                            history_id,
                            index,
                            file["filename"],
                            file["file_type"],
                            file["data_start_date"],
                            file["data_end_date"],
                            "completed" if file["status"] == "success" else "failed",
                        )
                        for index, file in enumerate(files)
                    ],
                )

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(str(self.database_path), timeout=30.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()


def _history_files(result: Mapping[str, object], status: str) -> list[Mapping[str, object]]:
    raw = result.get("history_files")
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        return [item for item in raw if isinstance(item, Mapping)]
    source_name = result.get("source_name") or result.get("source_directory") or result.get("fallback_directory")
    if not source_name:
        return []
    return [{
        "filename": Path(str(source_name)).name or "本地数据包",
        "file_type": str(result.get("mode") or "snapshot"),
        "data_start_date": result.get("data_start_date"),
        "data_end_date": result.get("data_end_date") or result.get("local_data_end_date"),
        "status": "failed" if status == "failed" else "completed",
    }]


def _sum_drive_metrics(files: Sequence[sqlite3.Row]) -> dict[str, object]:
    totals: dict[str, object] = {key: 0 for key in (
        "new_rows", "revised_rows", "unchanged_rows", "qfq_rebuilt",
        "qfq_appended", "qfq_appended_rows",
    )}
    starts: list[str] = []
    ends: list[str] = []
    for file in files:
        try:
            metrics = json.loads(file["metrics_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            metrics = {}
        if not isinstance(metrics, dict):
            continue
        for key in totals:
            if key in {"new_data_start_date", "new_data_end_date"}:
                continue
            totals[key] = int(totals[key]) + (_optional_int(metrics.get(key)) or 0)
        start = _optional_text(metrics.get("new_data_start_date"))
        end = _optional_text(metrics.get("new_data_end_date"))
        if start:
            starts.append(start)
        if end:
            ends.append(end)
    totals["new_data_start_date"] = min(starts, default=None)
    totals["new_data_end_date"] = max(ends, default=None)
    return totals


def _metric(result: Mapping[str, object], name: str) -> int:
    return max(0, _optional_int(result.get(name)) or 0)


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional_text(value: object) -> str | None:
    return None if value is None or value == "" else str(value)


def _file_status(value: object, run_status: str) -> str:
    if value in {"pending", "completed", "skipped", "failed"}:
        return str(value)
    return "failed" if run_status == "failed" else "completed"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
