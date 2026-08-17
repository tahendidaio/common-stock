from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import unittest

from common_stock.import_history import ImportHistoryStore
from common_stock.instrument_catalog import InstrumentCatalog


class ImportHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "common-stock.sqlite"
        InstrumentCatalog(self.database).initialize()

    def test_records_trigger_source_files_range_and_metrics(self) -> None:
        store = ImportHistoryStore(self.database, "CN_A")
        run_id = store.begin_run(
            trigger_type="automatic",
            source_type="google_drive",
            source_label="Google Drive A 股数据链",
            source_name="latest.json source_chain",
        )
        store.finish_run(
            run_id,
            status="completed",
            result={
                "imported": 2,
                "new_rows": 21,
                "revised_rows": 3,
                "new_data_start_date": "2026-08-11",
                "new_data_end_date": "2026-08-14",
                "history_files": [
                    {
                        "filename": "full.zip", "file_type": "full",
                        "data_start_date": "2005-01-04",
                        "data_end_date": "2026-08-07", "status": "completed",
                    },
                    {
                        "filename": "update.zip", "file_type": "update",
                        "data_start_date": "2026-08-08",
                        "data_end_date": "2026-08-14", "status": "completed",
                    },
                ],
            },
        )

        item = store.list_runs(limit=1)[0]
        self.assertEqual(item["trigger_type"], "automatic")
        self.assertEqual(item["source_type"], "google_drive")
        self.assertEqual(item["data_start_date"], "2026-08-11")
        self.assertEqual(item["data_end_date"], "2026-08-14")
        self.assertEqual(item["new_rows"], 21)
        self.assertEqual(
            [file["filename"] for file in item["files"]],
            ["full.zip", "update.zip"],
        )

    def test_run_range_uses_new_rows_not_skipped_chain_or_update_window(self) -> None:
        store = ImportHistoryStore(self.database, "CN_A")
        run_id = store.begin_run(
            trigger_type="manual",
            source_type="google_drive",
            source_label="Google Drive A 股数据链",
            source_name="latest.json source_chain",
        )
        store.finish_run(
            run_id,
            status="completed",
            result={
                "imported": 1,
                "skipped": 2,
                "new_rows": 5539,
                "new_data_start_date": "2026-08-17",
                "new_data_end_date": "2026-08-17",
                "history_files": [
                    {
                        "filename": "full.zip", "file_type": "full",
                        "data_start_date": "1990-12-19",
                        "data_end_date": "2026-08-07", "status": "skipped",
                    },
                    {
                        "filename": "old-update.zip", "file_type": "update",
                        "data_start_date": "2026-08-06",
                        "data_end_date": "2026-08-14", "status": "skipped",
                    },
                    {
                        "filename": "new-update.zip", "file_type": "update",
                        "data_start_date": "2026-08-07",
                        "data_end_date": "2026-08-17", "status": "completed",
                    },
                ],
            },
        )

        item = store.list_runs(limit=1)[0]
        self.assertEqual(item["data_start_date"], "2026-08-17")
        self.assertEqual(item["data_end_date"], "2026-08-17")
        self.assertEqual(
            [file["data_start_date"] for file in item["files"]],
            ["1990-12-19", "2026-08-06", "2026-08-07"],
        )

    def test_backfills_pre_v17_drive_ledger_once(self) -> None:
        with sqlite3.connect(self.database) as connection:
            cursor = connection.execute(
                """INSERT INTO drive_sync_runs (
                       market,chain_id,status,remote_data_end_date,
                       pending_file_count,imported_file_count,skipped_file_count,
                       started_at,finished_at
                   ) VALUES ('CN_A','chain','success','2026-08-14',1,1,0,'a','b')"""
            )
            drive_run_id = int(cursor.lastrowid)
            connection.execute(
                """INSERT INTO drive_sync_files (
                       market,file_type,source_content_date,data_start_date,
                       data_end_date,drive_file_id,drive_folder_id,filename,
                       size_bytes,sha256,chain_id,chain_ordinal,status,
                       metrics_json,last_run_id,created_at,updated_at,finished_at
                   ) VALUES (
                       'CN_A','update','2026-08-14','2026-08-08','2026-08-14',
                       'file','folder','update.zip',1,?,'chain',1,'success',?,?,'a','b','b'
                   )""",
                ("a" * 64, '{"new_rows": 9}', drive_run_id),
            )

        first = ImportHistoryStore(self.database, "CN_A")
        second = ImportHistoryStore(self.database, "CN_A")
        self.assertEqual(len(first.list_runs()), 1)
        self.assertEqual(len(second.list_runs()), 1)
        self.assertEqual(second.list_runs()[0]["new_rows"], 9)
        self.assertEqual(second.list_runs()[0]["trigger_type"], "manual")


if __name__ == "__main__":
    unittest.main()
