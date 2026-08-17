from __future__ import annotations

from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from common_stock.csv_adapter import CSVDataAdapter, CSVDataError


ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples" / "sample_ohlcv.csv"
HEADER = "market,symbol,currency,timestamp,open,high,low,close,volume\n"


def load_text(text: str):
    return CSVDataAdapter().load_stream(
        StringIO(text), source_name="memory.csv", snapshot_id="test"
    )


class CSVAdapterTests(unittest.TestCase):
    def test_imports_sample_csv(self) -> None:
        snapshot = CSVDataAdapter().load(SAMPLE, snapshot_id="sample")

        self.assertEqual(len(snapshot.instruments), 2)
        self.assertEqual(sum(len(item.bars) for item in snapshot.series.values()), 44)
        self.assertEqual(
            {(item.market, item.symbol) for item in snapshot.instruments},
            {("XSHG", "600000"), ("XNYS", "ACME")},
        )

    def test_same_symbol_in_different_markets_is_isolated(self) -> None:
        snapshot = load_text(
            HEADER
            + "XSHG,ACME,CNY,2026-01-05T15:00:00+08:00,10,11,9,10,100\n"
            + "XNYS,ACME,USD,2026-01-05T16:00:00-05:00,20,21,19,20,200\n"
        )

        self.assertEqual(len(snapshot.instruments), 2)
        closes = {item.market: snapshot.series[item].bars[0].close for item in snapshot.instruments}
        self.assertEqual(closes, {"XSHG": 10.0, "XNYS": 20.0})

    def test_rejects_bad_rows_with_line_context(self) -> None:
        cases = {
            "invalid market": (
                HEADER
                + "xnys,ACME,USD,2026-01-05T16:00:00-05:00,20,21,19,20,200\n",
                "market must",
            ),
            "naive timestamp": (
                HEADER + "XNYS,ACME,USD,2026-01-05T16:00:00,20,21,19,20,200\n",
                "UTC offset",
            ),
            "bad OHLC": (
                HEADER
                + "XNYS,ACME,USD,2026-01-05T16:00:00-05:00,20,19,18,20,200\n",
                "OHLC",
            ),
            "negative volume": (
                HEADER
                + "XNYS,ACME,USD,2026-01-05T16:00:00-05:00,20,21,19,20,-1\n",
                "volume",
            ),
            "non-finite price": (
                HEADER
                + "XNYS,ACME,USD,2026-01-05T16:00:00-05:00,20,nan,19,20,200\n",
                "high must be finite",
            ),
            "duplicate timestamp": (
                HEADER
                + "XNYS,ACME,USD,2026-01-05T16:00:00-05:00,20,21,19,20,200\n"
                + "XNYS,ACME,USD,2026-01-05T16:00:00-05:00,20,21,19,20,200\n",
                "duplicate",
            ),
            "out of order": (
                HEADER
                + "XNYS,ACME,USD,2026-01-06T16:00:00-05:00,20,21,19,20,200\n"
                + "XNYS,ACME,USD,2026-01-05T16:00:00-05:00,20,21,19,20,200\n",
                "out of order",
            ),
            "conflicting currency": (
                HEADER
                + "XNYS,ACME,USD,2026-01-05T16:00:00-05:00,20,21,19,20,200\n"
                + "XNYS,ACME,CNY,2026-01-06T16:00:00-05:00,20,21,19,20,200\n",
                "currency conflicts",
            ),
            "extra row field": (
                HEADER
                + "XNYS,ACME,USD,2026-01-05T16:00:00-05:00,20,21,19,20,200,extra\n",
                "more fields",
            ),
        }
        for name, (text, expected) in cases.items():
            with self.subTest(name=name):
                with self.assertRaisesRegex(CSVDataError, f"row [23].*{expected}"):
                    load_text(text)

    def test_rejects_missing_or_unexpected_columns(self) -> None:
        with self.assertRaisesRegex(CSVDataError, "missing columns: volume"):
            load_text("market,symbol,currency,timestamp,open,high,low,close\n")
        with self.assertRaisesRegex(CSVDataError, "unexpected columns: note"):
            load_text(HEADER.rstrip() + ",note\n")


class CLITests(unittest.TestCase):
    def run_cli(self, *arguments: str) -> dict[str, object]:
        environment = os.environ.copy()
        existing = environment.get("PYTHONPATH")
        environment["PYTHONPATH"] = str(ROOT / "src") + (
            os.pathsep + existing if existing else ""
        )
        completed = subprocess.run(
            [sys.executable, "-m", "common_stock.cli", *arguments],
            cwd=ROOT,
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )
        return json.loads(completed.stdout)

    def test_import_view_and_run_end_to_end(self) -> None:
        imported = self.run_cli("import", str(SAMPLE), "--snapshot-id", "cli-sample")
        self.assertEqual(imported["instrument_count"], 2)
        self.assertEqual(imported["bar_count"], 44)

        viewed = self.run_cli(
            "view",
            str(SAMPLE),
            "--market",
            "XNYS",
            "--symbol",
            "ACME",
            "--currency",
            "USD",
            "--start",
            "2026-02-02T00:00:00Z",
            "--end",
            "2026-02-04T00:00:00Z",
        )
        self.assertEqual(viewed["bar_count"], 2)
        self.assertEqual([bar["close"] for bar in viewed["bars"]], [19.8, 20.6])

        result = self.run_cli(
            "run",
            str(SAMPLE),
            "--snapshot-id",
            "cli-sample",
            "--as-of",
            "2026-01-30T21:00:00Z",
            "--future-periods",
            "2",
            "--top-n",
            "2",
            "--filter-mode",
            "percentile_rank",
            "--filter-min",
            "0",
        )
        self.assertEqual(len(result["candidates"]), 2)
        self.assertEqual(result["validation"]["stats"]["observed_count"], 2)


if __name__ == "__main__":
    unittest.main()
