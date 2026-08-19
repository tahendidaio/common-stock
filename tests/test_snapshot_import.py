from __future__ import annotations

from datetime import date
from pathlib import Path
import sqlite3
import tempfile
import unittest

from common_stock.instrument_catalog import InstrumentCatalog
from common_stock.snapshot_import import (
    EXPECTED_HEADER,
    SnapshotBar,
    SnapshotFile,
    SnapshotImporter,
    SnapshotImportError,
    inspect_snapshot_directory,
    load_snapshot_file,
)


def bar(
    day: str,
    close: float,
    pre_close: float,
    *,
    volume: float = 100.0,
    amount: float = 1_000.0,
    float_cap: float = 10_000.0,
    total_cap: float = 20_000.0,
) -> SnapshotBar:
    return SnapshotBar(
        date.fromisoformat(day), close - 0.2, close + 0.3, close - 0.4,
        close, pre_close, volume, amount, float_cap, total_cap,
    )


def snapshot(
    symbol: str,
    bars: tuple[SnapshotBar, ...],
    *,
    mode: str = "full",
    name: str = "测试公司",
) -> SnapshotFile:
    return SnapshotFile(symbol, name, bars, Path(f"fixture-{symbol}.csv"), mode)


class SnapshotImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "market.sqlite"
        self.importer = SnapshotImporter(self.database)

    def rows(self, table: str, symbol: str) -> list[sqlite3.Row]:
        connection = sqlite3.connect(self.database)
        connection.row_factory = sqlite3.Row
        try:
            return connection.execute(
                f"SELECT * FROM {table} WHERE market='CN_A' AND symbol=? "
                "ORDER BY trade_date",
                (symbol,),
            ).fetchall()
        finally:
            connection.close()

    def test_full_import_builds_qfq_catalog_metadata_and_is_idempotent(self) -> None:
        item = snapshot(
            "600001.SH",
            (
                bar("2026-01-02", 10.0, 9.5),
                bar(
                    "2026-01-05", 11.0, 10.0,
                    float_cap=12_000.0, total_cap=22_000.0,
                ),
            ),
        )

        outcome = self.importer.import_snapshot(item, snapshot_id="full-1")
        repeated = self.importer.import_snapshot(item, snapshot_id="full-2")

        self.assertEqual((outcome.status, outcome.new_rows), ("imported", 2))
        self.assertEqual(outcome.new_data_start_date, date(2026, 1, 2))
        self.assertEqual(outcome.new_data_end_date, date(2026, 1, 5))
        self.assertTrue(outcome.qfq_rebuilt)
        self.assertEqual(repeated.status, "skipped")
        self.assertEqual(len(self.rows("raw_daily_bars", item.symbol)), 2)
        adjusted = self.rows("adjusted_daily_bars", item.symbol)
        self.assertEqual(len(adjusted), 2)
        self.assertAlmostEqual(adjusted[-1]["close"], 11.0)
        self.assertEqual(adjusted[-1]["amount"], 1_000.0)
        entry = InstrumentCatalog(self.database).require("CN_A", item.symbol)
        self.assertEqual(entry.name, "测试公司")
        self.assertEqual(entry.source, "local_snapshot")
        self.assertEqual(entry.latest_float_market_cap, 12_000.0)
        self.assertEqual(entry.latest_total_market_cap, 22_000.0)

    def test_connected_increment_appends_qfq_without_rebuilding_history(self) -> None:
        initial = snapshot(
            "600001.SH",
            (bar("2026-01-02", 10.0, 9.5), bar("2026-01-05", 11.0, 10.0)),
        )
        self.importer.import_snapshot(initial, snapshot_id="full")
        before = self.rows("adjusted_daily_bars", initial.symbol)
        increment = snapshot(
            initial.symbol,
            (bar("2026-01-06", 12.0, 11.0),),
            mode="incremental",
        )

        outcome = self.importer.import_snapshot(increment, snapshot_id="increment")

        self.assertFalse(outcome.qfq_rebuilt)
        self.assertEqual(outcome.qfq_appended_rows, 1)
        self.assertEqual(outcome.new_data_start_date, date(2026, 1, 6))
        self.assertEqual(outcome.new_data_end_date, date(2026, 1, 6))
        adjusted = self.rows("adjusted_daily_bars", initial.symbol)
        self.assertEqual([row["trade_date"] for row in adjusted], [
            "2026-01-02", "2026-01-05", "2026-01-06",
        ])
        self.assertEqual(adjusted[0]["snapshot_id"], before[0]["snapshot_id"])
        self.assertAlmostEqual(adjusted[-1]["close"], 12.0)

    def test_suspension_gap_and_price_break_rebuilds_qfq(self) -> None:
        target = snapshot(
            "600001.SH",
            (bar("2026-01-02", 10.0, 9.5), bar("2026-01-05", 11.0, 10.0)),
        )
        calendar_proxy = snapshot(
            "000001.SZ",
            (bar("2026-01-02", 8.0, 7.9), bar("2026-01-06", 8.1, 8.0)),
        )
        self.importer.import_snapshot(target, snapshot_id="target-full")
        self.importer.import_snapshot(calendar_proxy, snapshot_id="calendar-full")
        broken = snapshot(
            target.symbol,
            (bar("2026-01-07", 12.0, 10.97),),
            mode="incremental",
        )

        outcome = self.importer.import_snapshot(broken, snapshot_id="resumed")

        self.assertTrue(outcome.qfq_rebuilt)
        self.assertEqual(outcome.qfq_appended_rows, 0)
        self.assertEqual(outcome.new_rows, 1)
        self.assertEqual(
            [row["trade_date"] for row in self.rows("raw_daily_bars", target.symbol)],
            ["2026-01-02", "2026-01-05", "2026-01-07"],
        )
        adjusted = self.rows("adjusted_daily_bars", target.symbol)
        self.assertEqual(len(adjusted), 3)
        self.assertEqual(adjusted[-1]["snapshot_id"], "resumed")
        self.assertAlmostEqual(adjusted[-1]["close"], 12.0)

    def test_directory_inspection_and_parser_detect_incremental_bj_file(self) -> None:
        source = Path(self.temporary.name) / "snapshot"
        source.mkdir()
        path = source / "bj430001.csv"
        row = [
            "BJ430001", "北交测试", "2026-01-05", "10", "11", "9", "10.5",
            "10", "1000", "20000", "30000", "40000",
        ]
        path.write_text(
            ",".join(EXPECTED_HEADER) + "\n" + ",".join(row) + "\n",
            encoding="gb18030",
        )

        summary = inspect_snapshot_directory(source)
        loaded = load_snapshot_file(path)

        self.assertEqual(summary["file_count"], 1)
        self.assertEqual(summary["detected_mode"], "incremental")
        self.assertEqual((loaded.symbol, loaded.name, loaded.mode), (
            "430001.BJ", "北交测试", "incremental",
        ))


if __name__ == "__main__":
    unittest.main()
