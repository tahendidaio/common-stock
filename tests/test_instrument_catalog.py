from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from common_stock.cli import main
from common_stock.instrument_catalog import (
    InstrumentAlreadyExistsError,
    InstrumentCatalog,
    InstrumentCatalogError,
    SCHEMA_VERSION,
)


ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples" / "sample_ohlcv.csv"


class InstrumentCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "common-stock.sqlite3"
        self.catalog = InstrumentCatalog(self.database)

    def test_initializes_versioned_schema_and_enforces_joint_unique_key(self) -> None:
        self.assertEqual(self.catalog.initialize(), SCHEMA_VERSION)
        entry = self.catalog.create("XNYS", "ACME", "Acme", "USD")
        self.assertEqual(entry.source, "manual")

        with self.assertRaisesRegex(
            InstrumentAlreadyExistsError, "instrument already exists"
        ):
            self.catalog.create("XNYS", "ACME", "Other", "USD")

        with sqlite3.connect(self.database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            tables = {
                row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertTrue(
                {
                    "drive_sync_runs", "drive_sync_files",
                    "data_import_runs", "data_import_files",
                    "python_factor_definitions",
                }.issubset(tables)
            )
            self.assertIn(
                "enabled",
                {
                    row[1] for row in connection.execute(
                        "PRAGMA table_info(strategy_configs)"
                    )
                },
            )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    """
                    INSERT INTO instruments (
                        market, symbol, name, currency, source,
                        created_at, updated_at
                    ) VALUES ('XNYS', 'ACME', 'Direct', 'USD', 'manual', 'x', 'x')
                    """
                )

    def test_same_symbol_is_isolated_by_market(self) -> None:
        self.catalog.create("XSHG", "ACME", "Shanghai Acme", "CNY")
        self.catalog.create("XNYS", "ACME", "US Acme", "USD")

        entries = self.catalog.list_entries()
        self.assertEqual(
            [(entry.market, entry.symbol) for entry in entries],
            [("XNYS", "ACME"), ("XSHG", "ACME")],
        )

    def test_initialized_reads_do_not_compete_for_a_writer_lock(self) -> None:
        self.catalog.create("XNYS", "ACME", "US Acme", "USD")
        writer = sqlite3.connect(self.database, timeout=0.1)
        try:
            writer.execute("BEGIN IMMEDIATE")
            self.assertEqual(self.catalog.count_entries(market="XNYS"), 1)
            self.assertEqual(len(self.catalog.list_entries(market="XNYS")), 1)
        finally:
            writer.rollback()
            writer.close()

    def test_strictly_rejects_invalid_identity_and_metadata(self) -> None:
        cases = (
            ("xnys", "ACME", "Acme", "USD", "manual"),
            ("XNYS", "bad symbol", "Acme", "USD", "manual"),
            ("XNYS", "ACME", "Acme", "usd", "manual"),
            ("XNYS", "ACME", " Acme", "USD", "manual"),
            ("XNYS", "ACME", "Acme", "USD", "Bad Source"),
        )
        for market, symbol, name, currency, source in cases:
            with self.subTest((market, symbol, name, currency, source)):
                with self.assertRaises(ValueError):
                    self.catalog.create(
                        market, symbol, name, currency, source=source
                    )

    def test_rejects_newer_unknown_schema_version(self) -> None:
        with sqlite3.connect(self.database) as connection:
            connection.execute("PRAGMA user_version = 99")
        with self.assertRaisesRegex(InstrumentCatalogError, "newer than supported"):
            self.catalog.initialize()

    def test_v17_strategy_migration_preserves_existing_strategy_as_enabled(self) -> None:
        self.catalog.initialize()
        with sqlite3.connect(self.database) as connection:
            connection.execute("PRAGMA foreign_keys=OFF")
            connection.execute("DROP TABLE strategy_configs")
            connection.execute(
                """CREATE TABLE strategy_configs (
                    id INTEGER PRIMARY KEY, market TEXT NOT NULL,
                    pool_id INTEGER NOT NULL, name TEXT NOT NULL,
                    description TEXT, version INTEGER NOT NULL DEFAULT 1,
                    config_json TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    UNIQUE(market,name)
                )"""
            )
            connection.execute(
                """INSERT INTO manual_stock_pools
                   (id,market,name,description,created_at,updated_at)
                   VALUES (1,'CN_A','旧池',NULL,'x','x')"""
            )
            connection.execute(
                """INSERT INTO strategy_configs
                   (id,market,pool_id,name,description,version,config_json,
                    created_at,updated_at)
                   VALUES (1,'CN_A',1,'旧策略',NULL,1,'{}','x','x')"""
            )
            connection.execute("PRAGMA user_version=17")

        migrated = InstrumentCatalog(self.database)
        self.assertEqual(migrated.initialize(), SCHEMA_VERSION)
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(connection.execute(
                "SELECT enabled FROM strategy_configs WHERE id=1"
            ).fetchone()[0], 1)

    def test_startup_recreates_missing_drive_ledger_table(self) -> None:
        self.catalog.initialize()
        with sqlite3.connect(self.database) as connection:
            connection.execute("DROP TABLE drive_sync_files")
            self.assertEqual(
                connection.execute("PRAGMA user_version").fetchone()[0],
                SCHEMA_VERSION,
            )

        self.assertEqual(self.catalog.initialize(), SCHEMA_VERSION)
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM sqlite_master "
                    "WHERE type='table' AND name='drive_sync_files'"
                ).fetchone()[0],
                1,
            )

    def test_startup_recreates_missing_python_factor_table(self) -> None:
        self.catalog.initialize()
        with sqlite3.connect(self.database) as connection:
            connection.execute("DROP TABLE python_factor_definitions")
            self.assertEqual(
                connection.execute("PRAGMA user_version").fetchone()[0],
                SCHEMA_VERSION,
            )

        self.assertEqual(self.catalog.initialize(), SCHEMA_VERSION)
        with sqlite3.connect(self.database) as connection:
            columns = {
                row[1] for row in connection.execute(
                    "PRAGMA table_info(python_factor_definitions)"
                )
            }
        self.assertTrue({
            "market", "factor_id", "version", "source_code",
            "definition_json", "source_sha256", "enabled",
        }.issubset(columns))


class InstrumentCatalogCLITests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "catalog.sqlite3"

    def run_cli(self, *arguments: str, expected: int = 0) -> dict[str, object]:
        stdout = StringIO()
        stderr = StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            exit_code = main(list(arguments))
        self.assertEqual(exit_code, expected)
        stream = stdout if expected == 0 else stderr
        return json.loads(stream.getvalue())

    def test_csv_import_creates_then_updates(self) -> None:
        first = self.run_cli(
            "import", str(SAMPLE), "--catalog-db", str(self.database)
        )
        self.assertEqual(first["catalog_sync"], {"created": 2, "updated": 0})

        catalog = InstrumentCatalog(self.database)
        second = self.run_cli(
            "import", str(SAMPLE), "--catalog-db", str(self.database)
        )

        self.assertEqual(second["catalog_sync"], {"created": 0, "updated": 2})
        self.assertEqual(catalog.require("XNYS", "ACME").name, "ACME")
        self.assertEqual(catalog.require("XSHG", "600000").source, "csv")

    def test_catalog_cli_lists_and_requires_delete_confirmation(self) -> None:
        self.run_cli("instruments", "init", "--db", str(self.database))
        added = self.run_cli(
            "instruments",
            "add",
            "--db",
            str(self.database),
            "--market",
            "XNYS",
            "--symbol",
            "ACME",
            "--name",
            "Acme",
            "--currency",
            "USD",
        )
        self.assertNotIn("enabled", added["instrument"])
        listed = self.run_cli(
            "instruments",
            "list",
            "--db",
            str(self.database),
        )
        self.assertEqual(listed["count"], 1)

        error = self.run_cli(
            "instruments",
            "delete",
            "--db",
            str(self.database),
            "--market",
            "XNYS",
            "--symbol",
            "ACME",
            expected=2,
        )
        self.assertIn("requires --yes", error["error"])
        deleted = self.run_cli(
            "instruments",
            "delete",
            "--db",
            str(self.database),
            "--market",
            "XNYS",
            "--symbol",
            "ACME",
            "--yes",
        )
        self.assertTrue(deleted["deleted"])

    def test_import_currency_conflict_is_rejected_atomically(self) -> None:
        catalog = InstrumentCatalog(self.database)
        catalog.create("XSHG", "600000", "Wrong currency", "USD")

        error = self.run_cli(
            "import",
            str(SAMPLE),
            "--catalog-db",
            str(self.database),
            expected=2,
        )

        self.assertIn("currency conflict", error["error"])
        self.assertIsNone(catalog.get("XNYS", "ACME"))
        self.assertEqual(catalog.require("XSHG", "600000").currency, "USD")


if __name__ == "__main__":
    unittest.main()
