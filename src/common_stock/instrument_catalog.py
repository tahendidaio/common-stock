from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3
from threading import RLock
from typing import Union

from .domain import DataSnapshot, Instrument


SCHEMA_VERSION = 19


class InstrumentCatalogError(ValueError):
    """Invalid catalog input, schema, or operation."""


class InstrumentAlreadyExistsError(InstrumentCatalogError):
    """The canonical market/symbol identity is already registered."""


@dataclass(frozen=True)
class InstrumentEntry:
    market: str
    symbol: str
    name: str
    currency: str
    source: str
    created_at: datetime
    updated_at: datetime
    latest_float_market_cap: float | None = None
    latest_total_market_cap: float | None = None

    @property
    def instrument(self) -> Instrument:
        return Instrument(self.market, self.symbol, self.currency)

    def to_dict(self) -> dict[str, object]:
        return {
            "market": self.market,
            "symbol": self.symbol,
            "name": self.name,
            "currency": self.currency,
            "source": self.source,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "latest_float_market_cap": self.latest_float_market_cap,
            "latest_total_market_cap": self.latest_total_market_cap,
        }


@dataclass(frozen=True)
class CatalogSyncResult:
    created: int
    updated: int

    def to_dict(self) -> dict[str, int]:
        return {"created": self.created, "updated": self.updated}


class InstrumentCatalog:
    """Versioned SQLite boundary for the authoritative instrument directory."""

    def __init__(
        self,
        database_path: Union[str, Path],
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.database_path = Path(database_path)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._initialized = False
        self._initialization_lock = RLock()

    def initialize(self) -> int:
        with self._initialization_lock, self._connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("BEGIN IMMEDIATE")
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version > SCHEMA_VERSION:
                raise InstrumentCatalogError(
                    f"database schema version {version} is newer than supported {SCHEMA_VERSION}"
                )
            if version < 1:
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS instruments (
                        id INTEGER PRIMARY KEY,
                        market TEXT NOT NULL,
                        symbol TEXT NOT NULL,
                        name TEXT NOT NULL,
                        currency TEXT NOT NULL,
                        source TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        CONSTRAINT uq_instruments_market_symbol UNIQUE (market, symbol),
                        CONSTRAINT ck_instruments_market CHECK (
                            length(market) BETWEEN 2 AND 16
                            AND market = upper(market)
                            AND market = trim(market)
                            AND market NOT GLOB '*[^A-Z0-9._-]*'
                            AND substr(market, 1, 1) GLOB '[A-Z]'
                        ),
                        CONSTRAINT ck_instruments_symbol CHECK (
                            length(symbol) BETWEEN 1 AND 32
                            AND symbol = upper(symbol)
                            AND symbol = trim(symbol)
                            AND symbol NOT GLOB '*[^A-Z0-9._-]*'
                            AND substr(symbol, 1, 1) GLOB '[A-Z0-9]'
                        ),
                        CONSTRAINT ck_instruments_name CHECK (
                            length(name) BETWEEN 1 AND 200 AND name = trim(name)
                        ),
                        CONSTRAINT ck_instruments_currency CHECK (
                            length(currency) = 3
                            AND currency = upper(currency)
                            AND currency = trim(currency)
                            AND currency NOT GLOB '*[^A-Z]*'
                        ),
                        CONSTRAINT ck_instruments_source CHECK (
                            length(source) BETWEEN 1 AND 32
                            AND source = trim(source)
                            AND source NOT GLOB '*[^a-z0-9._-]*'
                            AND substr(source, 1, 1) GLOB '[a-z]'
                        )
                    )
                    """
                )
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            if version < 2:
                for table, adjustment in (
                    ("raw_daily_bars", "raw"),
                    ("adjusted_daily_bars", "qfq"),
                ):
                    connection.execute(
                        f"""
                        CREATE TABLE IF NOT EXISTS {table} (
                            id INTEGER PRIMARY KEY,
                            market TEXT NOT NULL,
                            symbol TEXT NOT NULL,
                            trade_date TEXT NOT NULL,
                            open REAL NOT NULL,
                            high REAL NOT NULL,
                            low REAL NOT NULL,
                            close REAL NOT NULL,
                            volume REAL NOT NULL,
                            source TEXT NOT NULL,
                            adjustment TEXT NOT NULL CHECK (adjustment = '{adjustment}'),
                            snapshot_id TEXT NOT NULL,
                            fetched_at TEXT NOT NULL,
                            UNIQUE (market, symbol, trade_date)
                        )
                        """
                    )
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            if version < 3:
                for table in ("raw_daily_bars", "adjusted_daily_bars"):
                    connection.execute(
                        f"ALTER TABLE {table} ADD COLUMN volume_basis TEXT NOT NULL "
                        "DEFAULT 'raw_shares' CHECK (volume_basis = 'raw_shares')"
                    )
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN amount REAL")
                    connection.execute(
                        f"ALTER TABLE {table} ADD COLUMN turnover_rate REAL"
                    )
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            if version < 4:
                connection.execute(
                    "ALTER TABLE adjusted_daily_bars "
                    "ADD COLUMN adjustment_factor REAL"
                )
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            if version < 5:
                raw_columns = {
                    row["name"]
                    for row in connection.execute("PRAGMA table_info(raw_daily_bars)")
                }
                for column, declaration in (
                    ("pre_close", "REAL"),
                    ("float_market_cap", "REAL"),
                    ("total_market_cap", "REAL"),
                    ("imported_at", "TEXT"),
                ):
                    if column not in raw_columns:
                        connection.execute(
                            f"ALTER TABLE raw_daily_bars ADD COLUMN {column} {declaration}"
                        )
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            if version < 6:
                raw_info = {
                    row["name"]: row for row in connection.execute(
                        "PRAGMA table_info(raw_daily_bars)"
                    )
                }
                if any(raw_info[name]["notnull"] for name in ("open", "high", "low", "close")):
                    connection.execute(
                        """CREATE TABLE raw_daily_bars_v6 (
                            id INTEGER PRIMARY KEY,
                            market TEXT NOT NULL, symbol TEXT NOT NULL,
                            trade_date TEXT NOT NULL,
                            open REAL, high REAL, low REAL, close REAL,
                            volume REAL NOT NULL, source TEXT NOT NULL,
                            adjustment TEXT NOT NULL CHECK (adjustment = 'raw'),
                            snapshot_id TEXT NOT NULL, fetched_at TEXT NOT NULL,
                            volume_basis TEXT NOT NULL DEFAULT 'raw_shares'
                                CHECK (volume_basis = 'raw_shares'),
                            amount REAL, turnover_rate REAL, pre_close REAL,
                            float_market_cap REAL, total_market_cap REAL,
                            imported_at TEXT,
                            UNIQUE (market, symbol, trade_date)
                        )"""
                    )
                    connection.execute(
                        """INSERT INTO raw_daily_bars_v6
                           SELECT id, market, symbol, trade_date, open, high, low,
                                  close, volume, source, adjustment, snapshot_id,
                                  fetched_at, volume_basis, amount, turnover_rate,
                                  pre_close, float_market_cap, total_market_cap,
                                  imported_at
                           FROM raw_daily_bars"""
                    )
                    connection.execute("DROP TABLE raw_daily_bars")
                    connection.execute(
                        "ALTER TABLE raw_daily_bars_v6 RENAME TO raw_daily_bars"
                    )
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            if version < 7:
                for table, adjustment, include_factor in (
                    ("raw_daily_bars", "raw", False),
                    ("adjusted_daily_bars", "qfq", True),
                ):
                    info = {
                        row["name"]: row
                        for row in connection.execute(f"PRAGMA table_info({table})")
                    }
                    if not info["volume"]["notnull"]:
                        continue
                    replacement = f"{table}_v7"
                    raw_columns = (
                        ", pre_close, float_market_cap, total_market_cap, imported_at"
                        if not include_factor else ", adjustment_factor"
                    )
                    connection.execute(
                        f"""CREATE TABLE {replacement} (
                            id INTEGER PRIMARY KEY,
                            market TEXT NOT NULL, symbol TEXT NOT NULL,
                            trade_date TEXT NOT NULL,
                            open REAL{' ' if not include_factor else ' NOT NULL'},
                            high REAL{' ' if not include_factor else ' NOT NULL'},
                            low REAL{' ' if not include_factor else ' NOT NULL'},
                            close REAL{' ' if not include_factor else ' NOT NULL'},
                            volume REAL, source TEXT NOT NULL,
                            adjustment TEXT NOT NULL CHECK (adjustment = '{adjustment}'),
                            snapshot_id TEXT NOT NULL, fetched_at TEXT NOT NULL,
                            volume_basis TEXT NOT NULL DEFAULT 'raw_shares'
                                CHECK (volume_basis = 'raw_shares'),
                            amount REAL, turnover_rate REAL{raw_columns},
                            UNIQUE (market, symbol, trade_date)
                        )"""
                    )
                    selected = (
                        "pre_close, float_market_cap, total_market_cap, imported_at"
                        if not include_factor else "adjustment_factor"
                    )
                    connection.execute(
                        f"""INSERT INTO {replacement}
                           SELECT id, market, symbol, trade_date, open, high, low,
                                  close, volume, source, adjustment, snapshot_id,
                                  fetched_at, volume_basis, amount, turnover_rate,
                                  {selected}
                           FROM {table}"""
                    )
                    connection.execute(f"DROP TABLE {table}")
                    connection.execute(
                        f"ALTER TABLE {replacement} RENAME TO {table}"
                    )
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            if version < 8:
                instrument_columns = {
                    row["name"]
                    for row in connection.execute("PRAGMA table_info(instruments)")
                }
                for column in (
                    "latest_float_market_cap", "latest_total_market_cap"
                ):
                    if column not in instrument_columns:
                        connection.execute(
                            f"ALTER TABLE instruments ADD COLUMN {column} REAL"
                        )
                # Each field independently uses its latest non-NULL raw observation.
                # The unique market/symbol/date index makes this 2 x instrument-count
                # reverse lookups rather than a Python scan of the daily warehouse.
                connection.execute(
                    """UPDATE instruments
                       SET latest_float_market_cap = (
                               SELECT r.float_market_cap
                               FROM raw_daily_bars r
                               WHERE r.market = instruments.market
                                 AND r.symbol = instruments.symbol
                                 AND r.float_market_cap IS NOT NULL
                               ORDER BY r.trade_date DESC LIMIT 1
                           ),
                           latest_total_market_cap = (
                               SELECT r.total_market_cap
                               FROM raw_daily_bars r
                               WHERE r.market = instruments.market
                                 AND r.symbol = instruments.symbol
                                 AND r.total_market_cap IS NOT NULL
                               ORDER BY r.trade_date DESC LIMIT 1
                           )
                       WHERE market = 'CN_A'"""
                )
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            if version < 9:
                instrument_columns = {
                    row["name"]
                    for row in connection.execute("PRAGMA table_info(instruments)")
                }
                if "enabled" in instrument_columns:
                    explicit_indexes = tuple(
                        row["sql"] for row in connection.execute(
                            "SELECT sql FROM sqlite_master "
                            "WHERE type='index' AND tbl_name='instruments' "
                            "AND sql IS NOT NULL"
                        )
                    )
                    connection.execute(
                        """CREATE TABLE instruments_v9 (
                            id INTEGER PRIMARY KEY,
                            market TEXT NOT NULL,
                            symbol TEXT NOT NULL,
                            name TEXT NOT NULL,
                            currency TEXT NOT NULL,
                            source TEXT NOT NULL,
                            created_at TEXT NOT NULL,
                            updated_at TEXT NOT NULL,
                            latest_float_market_cap REAL,
                            latest_total_market_cap REAL,
                            CONSTRAINT uq_instruments_market_symbol
                                UNIQUE (market, symbol),
                            CONSTRAINT ck_instruments_market CHECK (
                                length(market) BETWEEN 2 AND 16
                                AND market = upper(market)
                                AND market = trim(market)
                                AND market NOT GLOB '*[^A-Z0-9._-]*'
                                AND substr(market, 1, 1) GLOB '[A-Z]'
                            ),
                            CONSTRAINT ck_instruments_symbol CHECK (
                                length(symbol) BETWEEN 1 AND 32
                                AND symbol = upper(symbol)
                                AND symbol = trim(symbol)
                                AND symbol NOT GLOB '*[^A-Z0-9._-]*'
                                AND substr(symbol, 1, 1) GLOB '[A-Z0-9]'
                            ),
                            CONSTRAINT ck_instruments_name CHECK (
                                length(name) BETWEEN 1 AND 200 AND name = trim(name)
                            ),
                            CONSTRAINT ck_instruments_currency CHECK (
                                length(currency) = 3
                                AND currency = upper(currency)
                                AND currency = trim(currency)
                                AND currency NOT GLOB '*[^A-Z]*'
                            ),
                            CONSTRAINT ck_instruments_source CHECK (
                                length(source) BETWEEN 1 AND 32
                                AND source = trim(source)
                                AND source NOT GLOB '*[^a-z0-9._-]*'
                                AND substr(source, 1, 1) GLOB '[a-z]'
                            )
                        )"""
                    )
                    connection.execute(
                        """INSERT INTO instruments_v9 (
                               id, market, symbol, name, currency, source,
                               created_at, updated_at, latest_float_market_cap,
                               latest_total_market_cap)
                           SELECT id, market, symbol, name, currency, source,
                                  created_at, updated_at, latest_float_market_cap,
                                  latest_total_market_cap
                           FROM instruments"""
                    )
                    connection.execute("DROP TABLE instruments")
                    connection.execute("ALTER TABLE instruments_v9 RENAME TO instruments")
                    for statement in explicit_indexes:
                        connection.execute(statement)
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            if version < 10:
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS manual_stock_pools (
                        id INTEGER PRIMARY KEY,
                        market TEXT NOT NULL,
                        name TEXT NOT NULL,
                        description TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        UNIQUE (market, name),
                        CHECK (length(name) BETWEEN 1 AND 80 AND name = trim(name)),
                        CHECK (description IS NULL OR (
                            length(description) BETWEEN 1 AND 500
                            AND description = trim(description)
                        ))
                    )"""
                )
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS manual_stock_pool_members (
                        pool_id INTEGER NOT NULL,
                        instrument_id INTEGER NOT NULL,
                        added_at TEXT NOT NULL,
                        PRIMARY KEY (pool_id, instrument_id),
                        FOREIGN KEY (pool_id) REFERENCES manual_stock_pools(id)
                            ON DELETE CASCADE,
                        FOREIGN KEY (instrument_id) REFERENCES instruments(id)
                            ON DELETE CASCADE
                    )"""
                )
                connection.execute(
                    """CREATE INDEX IF NOT EXISTS ix_manual_pool_members_instrument
                       ON manual_stock_pool_members(instrument_id)"""
                )
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            if version < 11:
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS strategy_configs (
                        id INTEGER PRIMARY KEY, market TEXT NOT NULL,
                        pool_id INTEGER NOT NULL, name TEXT NOT NULL,
                        description TEXT, version INTEGER NOT NULL DEFAULT 1,
                        enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
                        config_json TEXT NOT NULL,
                        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                        UNIQUE(market,name),
                        FOREIGN KEY(pool_id) REFERENCES manual_stock_pools(id) ON DELETE RESTRICT,
                        CHECK(version >= 1)
                    )"""
                )
                connection.execute("PRAGMA user_version = 11")
            if version < 12:
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS strategy_runs (
                        id INTEGER PRIMARY KEY, market TEXT NOT NULL,
                        strategy_id INTEGER, pool_id INTEGER NOT NULL,
                        run_kind TEXT NOT NULL CHECK(run_kind IN ('formal','test')),
                        decision_date TEXT NOT NULL, config_json TEXT NOT NULL,
                        config_hash TEXT NOT NULL, initial_count INTEGER NOT NULL,
                        eligible_count INTEGER NOT NULL, passed_count INTEGER NOT NULL,
                        selected_count INTEGER NOT NULL, created_at TEXT NOT NULL,
                        FOREIGN KEY(strategy_id) REFERENCES strategy_configs(id) ON DELETE SET NULL,
                        FOREIGN KEY(pool_id) REFERENCES manual_stock_pools(id) ON DELETE RESTRICT
                    )"""
                )
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS strategy_run_candidates (
                        run_id INTEGER NOT NULL, instrument_id INTEGER NOT NULL,
                        symbol TEXT NOT NULL, factor_values_json TEXT NOT NULL,
                        filter_results_json TEXT NOT NULL, passed INTEGER NOT NULL,
                        score REAL, final_rank INTEGER, selected INTEGER NOT NULL,
                        decision_close REAL,
                        PRIMARY KEY(run_id,instrument_id),
                        FOREIGN KEY(run_id) REFERENCES strategy_runs(id) ON DELETE CASCADE,
                        FOREIGN KEY(instrument_id) REFERENCES instruments(id) ON DELETE RESTRICT
                    )"""
                )
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS strategy_validations (
                        id INTEGER PRIMARY KEY, market TEXT NOT NULL,
                        strategy_id INTEGER, pool_id INTEGER NOT NULL,
                        config_json TEXT NOT NULL, config_hash TEXT NOT NULL,
                        decision_dates_json TEXT NOT NULL, holding_period INTEGER NOT NULL,
                        observation_count INTEGER NOT NULL, mean_return REAL,
                        median_return REAL, hit_rate REAL, created_at TEXT NOT NULL,
                        FOREIGN KEY(strategy_id) REFERENCES strategy_configs(id) ON DELETE SET NULL,
                        FOREIGN KEY(pool_id) REFERENCES manual_stock_pools(id) ON DELETE RESTRICT
                    )"""
                )
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS strategy_validation_observations (
                        validation_id INTEGER NOT NULL, decision_date TEXT NOT NULL,
                        instrument_id INTEGER NOT NULL, symbol TEXT NOT NULL,
                        entry_close REAL NOT NULL, exit_date TEXT NOT NULL,
                        exit_close REAL NOT NULL, future_return REAL NOT NULL,
                        PRIMARY KEY(validation_id,decision_date,instrument_id),
                        FOREIGN KEY(validation_id) REFERENCES strategy_validations(id) ON DELETE CASCADE,
                        FOREIGN KEY(instrument_id) REFERENCES instruments(id) ON DELETE RESTRICT
                    )"""
                )
                connection.execute("CREATE INDEX IF NOT EXISTS ix_strategy_runs_market_created ON strategy_runs(market,created_at)")
                connection.execute("PRAGMA user_version = 12")
            if version < 13:
                run_columns = {
                    row["name"] for row in connection.execute(
                        "PRAGMA table_info(strategy_runs)"
                    )
                }
                if "strategy_version" not in run_columns:
                    connection.execute(
                        "ALTER TABLE strategy_runs ADD COLUMN strategy_version INTEGER"
                    )
                if "data_as_of" not in run_columns:
                    connection.execute(
                        "ALTER TABLE strategy_runs ADD COLUMN data_as_of TEXT"
                    )
                    connection.execute(
                        "UPDATE strategy_runs SET data_as_of=decision_date WHERE data_as_of IS NULL"
                    )
                connection.execute("PRAGMA user_version = 13")
            if version < 14:
                validation_columns = {
                    row["name"] for row in connection.execute(
                        "PRAGMA table_info(strategy_validations)"
                    )
                }
                if "daily_results_json" not in validation_columns:
                    connection.execute(
                        "ALTER TABLE strategy_validations ADD COLUMN daily_results_json TEXT"
                    )
                connection.execute("PRAGMA user_version = 14")
            if version < 15:
                validation_columns = {
                    row["name"] for row in connection.execute(
                        "PRAGMA table_info(strategy_validations)"
                    )
                }
                if "holding_periods_json" not in validation_columns:
                    connection.execute(
                        "ALTER TABLE strategy_validations ADD COLUMN holding_periods_json TEXT"
                    )
                if "period_stats_json" not in validation_columns:
                    connection.execute(
                        "ALTER TABLE strategy_validations ADD COLUMN period_stats_json TEXT"
                    )
                observation_columns = {
                    row["name"] for row in connection.execute(
                        "PRAGMA table_info(strategy_validation_observations)"
                    )
                }
                if "returns_json" not in observation_columns:
                    connection.execute(
                        "ALTER TABLE strategy_validation_observations ADD COLUMN returns_json TEXT"
                    )
                if "factor_values_json" not in observation_columns:
                    connection.execute(
                        "ALTER TABLE strategy_validation_observations ADD COLUMN factor_values_json TEXT"
                    )
                connection.execute(
                    """UPDATE strategy_validations
                       SET holding_periods_json='[' || holding_period || ']'
                       WHERE holding_periods_json IS NULL"""
                )
                connection.execute("PRAGMA user_version = 15")
            # These are runtime-critical ledger tables. CREATE IF NOT EXISTS is
            # deliberately checked on every startup as well as during v16 migration.
            self._ensure_drive_sync_schema(connection)
            self._ensure_import_history_schema(connection)
            if version < 16:
                connection.execute("PRAGMA user_version = 16")
            if version < 17:
                connection.execute("PRAGMA user_version = 17")
            if version < 18:
                strategy_columns = {
                    row["name"] for row in connection.execute(
                        "PRAGMA table_info(strategy_configs)"
                    )
                }
                if "enabled" not in strategy_columns:
                    connection.execute(
                        "ALTER TABLE strategy_configs ADD COLUMN enabled "
                        "INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1))"
                    )
                connection.execute("PRAGMA user_version = 18")
            # Database-defined Python factors are runtime configuration, so the
            # table is also repaired on every startup if a user removed it.
            self._ensure_python_factor_schema(connection)
            if version < 19:
                connection.execute("PRAGMA user_version = 19")
            self._verify_schema(connection)
            self._initialized = True
            return SCHEMA_VERSION

    def _ensure_initialized(self) -> None:
        with self._initialization_lock:
            if not self._initialized:
                self.initialize()

    def create(
        self,
        market: str,
        symbol: str,
        name: str,
        currency: str,
        *,
        source: str = "manual",
    ) -> InstrumentEntry:
        instrument = Instrument(market, symbol, currency)
        clean_name = self._name(name)
        clean_source = self._source(source)
        now = self._timestamp()
        self._ensure_initialized()
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    INSERT INTO instruments (
                        market, symbol, name, currency, source, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        instrument.market,
                        instrument.symbol,
                        clean_name,
                        instrument.currency,
                        clean_source,
                        now,
                        now,
                    ),
                )
        except sqlite3.IntegrityError as error:
            if "UNIQUE constraint failed" in str(error):
                raise InstrumentAlreadyExistsError(
                    f"instrument already exists: {instrument.key}"
                ) from None
            raise InstrumentCatalogError(f"failed to create instrument: {error}") from None
        return self.require(instrument.market, instrument.symbol)

    def get(self, market: str, symbol: str) -> InstrumentEntry | None:
        self._identity(market, symbol)
        self._ensure_initialized()
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT market, symbol, name, currency, source, created_at, updated_at,
                       latest_float_market_cap, latest_total_market_cap
                FROM instruments WHERE market = ? AND symbol = ?
                """,
                (market, symbol),
            ).fetchone()
        return None if row is None else self._entry(row)

    def require(self, market: str, symbol: str) -> InstrumentEntry:
        entry = self.get(market, symbol)
        if entry is None:
            raise InstrumentCatalogError(f"instrument not found: {market}:{symbol}")
        return entry

    def list_entries(self, *, market: str | None = None) -> tuple[InstrumentEntry, ...]:
        if market is not None:
            self._market(market)
        self._ensure_initialized()
        clauses: list[str] = []
        parameters: list[object] = []
        if market is not None:
            clauses.append("market = ?")
            parameters.append(market)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT market, symbol, name, currency, source, created_at, updated_at,
                       latest_float_market_cap, latest_total_market_cap
                FROM instruments
                """
                + where
                + " ORDER BY market, symbol",
                parameters,
            ).fetchall()
        return tuple(self._entry(row) for row in rows)

    def count_entries(self, *, market: str | None = None) -> int:
        if market is not None:
            self._market(market)
        self._ensure_initialized()
        with self._connection() as connection:
            if market is None:
                row = connection.execute("SELECT COUNT(*) FROM instruments").fetchone()
            else:
                row = connection.execute(
                    "SELECT COUNT(*) FROM instruments WHERE market = ?",
                    (market,),
                ).fetchone()
        return int(row[0])

    def complete_pending_metadata(
        self,
        market: str,
        symbol: str,
        name: str,
        currency: str,
        *,
        source: str,
    ) -> bool:
        """Complete a pending record without overwriting later manual maintenance."""
        instrument = Instrument(market, symbol, currency)
        clean_name = self._name(name)
        clean_source = self._source(source)
        self._ensure_initialized()
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE instruments
                SET name = ?, currency = ?, source = ?, updated_at = ?
                WHERE market = ? AND symbol = ?
                  AND (source = 'seed_pending' OR name LIKE '%基础信息待补全%')
                """,
                (
                    clean_name,
                    instrument.currency,
                    clean_source,
                    self._timestamp(),
                    instrument.market,
                    instrument.symbol,
                ),
            )
            return cursor.rowcount == 1

    def delete(self, market: str, symbol: str) -> bool:
        self._identity(market, symbol)
        self._ensure_initialized()
        with self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM instruments WHERE market = ? AND symbol = ?",
                (market, symbol),
            )
            return cursor.rowcount == 1

    def sync_snapshot(
        self,
        snapshot: DataSnapshot,
        *,
        source: str,
        names: Mapping[tuple[str, str], str] | None = None,
    ) -> CatalogSyncResult:
        clean_source = self._source(source)
        supplied_names = {} if names is None else dict(names)
        prepared = [
            (
                instrument,
                self._name(
                    supplied_names.get(
                        (instrument.market, instrument.symbol), instrument.symbol
                    )
                ),
            )
            for instrument in snapshot.instruments
        ]
        self._ensure_initialized()
        created = 0
        updated = 0
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            for instrument, proposed_name in prepared:
                existing = connection.execute(
                    """
                    SELECT name, currency FROM instruments
                    WHERE market = ? AND symbol = ?
                    """,
                    (instrument.market, instrument.symbol),
                ).fetchone()
                now = self._timestamp()
                if existing is None:
                    connection.execute(
                        """
                        INSERT INTO instruments (
                            market, symbol, name, currency, source,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            instrument.market,
                            instrument.symbol,
                            proposed_name,
                            instrument.currency,
                            clean_source,
                            now,
                            now,
                        ),
                    )
                    created += 1
                    continue
                if existing["currency"] != instrument.currency:
                    raise InstrumentCatalogError(
                        f"currency conflict for {instrument.key}: "
                        f"catalog has {existing['currency']}, import has {instrument.currency}"
                    )
                # Preserve explicit names. A later import can improve
                # a symbol-only placeholder but cannot silently undo manual curation.
                name = (
                    proposed_name
                    if existing["name"] == instrument.symbol
                    else existing["name"]
                )
                connection.execute(
                    """
                    UPDATE instruments SET name = ?, source = ?, updated_at = ?
                    WHERE market = ? AND symbol = ?
                    """,
                    (name, clean_source, now, instrument.market, instrument.symbol),
                )
                updated += 1
        return CatalogSyncResult(created=created, updated=updated)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        parent = self.database_path.parent
        if not parent.exists() or not parent.is_dir():
            raise InstrumentCatalogError(
                f"database parent directory does not exist: {parent}"
            )
        if self.database_path.exists() and not self.database_path.is_file():
            raise InstrumentCatalogError(
                f"database path is not a file: {self.database_path}"
            )
        try:
            connection = sqlite3.connect(str(self.database_path), timeout=5.0)
        except sqlite3.Error as error:
            raise InstrumentCatalogError(f"cannot open database: {error}") from None
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        except sqlite3.IntegrityError:
            raise
        except sqlite3.Error as error:
            raise InstrumentCatalogError(f"database operation failed: {error}") from None
        finally:
            connection.close()

    def _timestamp(self) -> str:
        value = self._clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise InstrumentCatalogError("catalog clock must return a timezone-aware datetime")
        return value.astimezone(timezone.utc).isoformat()

    @staticmethod
    def _ensure_python_factor_schema(connection: sqlite3.Connection) -> None:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS python_factor_definitions (
                id INTEGER PRIMARY KEY,
                market TEXT NOT NULL,
                factor_id TEXT NOT NULL,
                version INTEGER NOT NULL CHECK(version >= 1),
                name TEXT NOT NULL,
                description TEXT,
                source_code TEXT NOT NULL,
                definition_json TEXT NOT NULL,
                source_sha256 TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
                created_at TEXT NOT NULL,
                UNIQUE(market,factor_id,version),
                CHECK(length(factor_id) BETWEEN 1 AND 128),
                CHECK(length(name) BETWEEN 1 AND 80),
                CHECK(length(source_code) BETWEEN 1 AND 65536),
                CHECK(length(source_sha256) = 64)
            )"""
        )
        connection.execute(
            """CREATE INDEX IF NOT EXISTS ix_python_factors_market_name
               ON python_factor_definitions(market,name,version DESC)"""
        )

    @staticmethod
    def _ensure_drive_sync_schema(connection: sqlite3.Connection) -> None:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS drive_sync_runs (
                id INTEGER PRIMARY KEY,
                market TEXT NOT NULL,
                chain_id TEXT NOT NULL,
                status TEXT NOT NULL CHECK (
                    status IN ('running','success','failed')
                ),
                remote_data_end_date TEXT NOT NULL,
                pending_file_count INTEGER NOT NULL CHECK (pending_file_count >= 0),
                imported_file_count INTEGER NOT NULL DEFAULT 0 CHECK (
                    imported_file_count >= 0
                ),
                skipped_file_count INTEGER NOT NULL DEFAULT 0 CHECK (
                    skipped_file_count >= 0
                ),
                failure_code TEXT,
                started_at TEXT NOT NULL,
                finished_at TEXT
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS drive_sync_files (
                id INTEGER PRIMARY KEY,
                market TEXT NOT NULL,
                file_type TEXT NOT NULL CHECK (file_type IN ('full','update')),
                source_content_date TEXT NOT NULL,
                data_start_date TEXT NOT NULL,
                data_end_date TEXT NOT NULL,
                drive_file_id TEXT NOT NULL,
                drive_folder_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                size_bytes INTEGER NOT NULL CHECK (size_bytes > 0),
                sha256 TEXT NOT NULL,
                chain_id TEXT NOT NULL,
                chain_ordinal INTEGER NOT NULL CHECK (chain_ordinal >= 0),
                status TEXT NOT NULL CHECK (
                    status IN (
                        'pending','downloading','cached','importing','success','failed'
                    )
                ),
                local_zip_path TEXT,
                local_extract_path TEXT,
                metrics_json TEXT,
                failure_code TEXT,
                last_run_id INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT,
                UNIQUE (market, drive_file_id, sha256),
                FOREIGN KEY (last_run_id) REFERENCES drive_sync_runs(id)
                    ON DELETE SET NULL
            )"""
        )
        connection.execute(
            """CREATE INDEX IF NOT EXISTS ix_drive_sync_files_chain
               ON drive_sync_files(market,chain_id,chain_ordinal)"""
        )
        connection.execute(
            """CREATE INDEX IF NOT EXISTS ix_drive_sync_files_status
               ON drive_sync_files(market,status,source_content_date)"""
        )
        connection.execute(
            """CREATE INDEX IF NOT EXISTS ix_drive_sync_runs_started
               ON drive_sync_runs(market,started_at DESC)"""
        )

    @staticmethod
    def _ensure_import_history_schema(connection: sqlite3.Connection) -> None:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS data_import_runs (
                id INTEGER PRIMARY KEY,
                market TEXT NOT NULL,
                trigger_type TEXT NOT NULL CHECK (
                    trigger_type IN ('manual','automatic')
                ),
                source_type TEXT NOT NULL CHECK (
                    source_type IN ('google_drive','local_snapshot','api')
                ),
                source_label TEXT NOT NULL,
                source_name TEXT,
                status TEXT NOT NULL CHECK (
                    status IN ('running','completed','partial','failed')
                ),
                data_start_date TEXT,
                data_end_date TEXT,
                total_file_count INTEGER NOT NULL DEFAULT 0 CHECK (total_file_count >= 0),
                imported_file_count INTEGER NOT NULL DEFAULT 0 CHECK (imported_file_count >= 0),
                skipped_file_count INTEGER NOT NULL DEFAULT 0 CHECK (skipped_file_count >= 0),
                failed_file_count INTEGER NOT NULL DEFAULT 0 CHECK (failed_file_count >= 0),
                new_rows INTEGER NOT NULL DEFAULT 0 CHECK (new_rows >= 0),
                revised_rows INTEGER NOT NULL DEFAULT 0 CHECK (revised_rows >= 0),
                unchanged_rows INTEGER NOT NULL DEFAULT 0 CHECK (unchanged_rows >= 0),
                qfq_rebuilt INTEGER NOT NULL DEFAULT 0 CHECK (qfq_rebuilt >= 0),
                qfq_appended INTEGER NOT NULL DEFAULT 0 CHECK (qfq_appended >= 0),
                qfq_appended_rows INTEGER NOT NULL DEFAULT 0 CHECK (qfq_appended_rows >= 0),
                failure_code TEXT,
                drive_run_id INTEGER UNIQUE,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                FOREIGN KEY (drive_run_id) REFERENCES drive_sync_runs(id)
                    ON DELETE SET NULL
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS data_import_files (
                id INTEGER PRIMARY KEY,
                run_id INTEGER NOT NULL,
                ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
                filename TEXT NOT NULL,
                file_type TEXT NOT NULL,
                data_start_date TEXT,
                data_end_date TEXT,
                status TEXT NOT NULL CHECK (
                    status IN ('pending','completed','skipped','failed')
                ),
                UNIQUE (run_id, ordinal),
                FOREIGN KEY (run_id) REFERENCES data_import_runs(id)
                    ON DELETE CASCADE
            )"""
        )
        connection.execute(
            """CREATE INDEX IF NOT EXISTS ix_data_import_runs_started
               ON data_import_runs(market,started_at DESC)"""
        )
        connection.execute(
            """CREATE INDEX IF NOT EXISTS ix_data_import_files_run
               ON data_import_files(run_id,ordinal)"""
        )

    @staticmethod
    def _verify_schema(connection: sqlite3.Connection) -> None:
        required = {
            "market",
            "symbol",
            "name",
            "currency",
            "source",
            "created_at",
            "updated_at",
            "latest_float_market_cap",
            "latest_total_market_cap",
        }
        columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(instruments)")
        }
        if not required.issubset(columns):
            raise InstrumentCatalogError("instruments table schema is incomplete")
        unique_identities = []
        for index in connection.execute("PRAGMA index_list(instruments)"):
            if not index["unique"]:
                continue
            escaped_name = str(index["name"]).replace("'", "''")
            fields = tuple(
                row["name"]
                for row in connection.execute(
                    f"PRAGMA index_info('{escaped_name}')"
                )
            )
            unique_identities.append(fields)
        if ("market", "symbol") not in unique_identities:
            raise InstrumentCatalogError(
                "instruments table lacks UNIQUE(market, symbol)"
            )
        strategy_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(strategy_configs)")
        }
        if "enabled" not in strategy_columns:
            raise InstrumentCatalogError(
                "strategy_configs table schema is incomplete"
            )
        required_sync_tables = {
            "python_factor_definitions": {
                "market", "factor_id", "version", "name", "description",
                "source_code", "definition_json", "source_sha256", "enabled",
                "created_at",
            },
            "drive_sync_runs": {
                "market", "chain_id", "status", "remote_data_end_date",
                "pending_file_count", "imported_file_count",
                "skipped_file_count", "failure_code", "started_at",
                "finished_at",
            },
            "drive_sync_files": {
                "market", "file_type", "source_content_date",
                "data_start_date", "data_end_date", "drive_file_id",
                "drive_folder_id", "filename", "size_bytes", "sha256",
                "chain_id", "chain_ordinal", "status", "local_zip_path",
                "local_extract_path", "metrics_json", "failure_code",
                "last_run_id", "created_at", "updated_at", "finished_at",
            },
            "data_import_runs": {
                "market", "trigger_type", "source_type", "source_label",
                "source_name", "status", "data_start_date", "data_end_date",
                "total_file_count", "imported_file_count",
                "skipped_file_count", "failed_file_count", "new_rows",
                "revised_rows", "unchanged_rows", "qfq_rebuilt",
                "qfq_appended", "qfq_appended_rows", "failure_code",
                "drive_run_id", "started_at", "finished_at",
            },
            "data_import_files": {
                "run_id", "ordinal", "filename", "file_type",
                "data_start_date", "data_end_date", "status",
            },
        }
        for table, expected_columns in required_sync_tables.items():
            actual_columns = {
                row["name"]
                for row in connection.execute(f"PRAGMA table_info({table})")
            }
            if not expected_columns.issubset(actual_columns):
                raise InstrumentCatalogError(f"{table} table schema is incomplete")

    @staticmethod
    def _entry(row: sqlite3.Row) -> InstrumentEntry:
        return InstrumentEntry(
            market=row["market"],
            symbol=row["symbol"],
            name=row["name"],
            currency=row["currency"],
            source=row["source"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            latest_float_market_cap=row["latest_float_market_cap"],
            latest_total_market_cap=row["latest_total_market_cap"],
        )

    @staticmethod
    def _identity(market: str, symbol: str) -> None:
        Instrument(market, symbol, "USD")

    @staticmethod
    def _market(market: str) -> None:
        Instrument(market, "X", "USD")

    @staticmethod
    def _name(name: str) -> str:
        if not isinstance(name, str) or name != name.strip() or not 1 <= len(name) <= 200:
            raise InstrumentCatalogError(
                "name must be 1-200 characters without surrounding whitespace"
            )
        if any(ord(character) < 32 for character in name):
            raise InstrumentCatalogError("name cannot contain control characters")
        return name

    @staticmethod
    def _source(source: str) -> str:
        if not isinstance(source, str) or not re.fullmatch(
            r"[a-z][a-z0-9._-]{0,31}", source
        ):
            raise InstrumentCatalogError(
                "source must be a 1-32 character lowercase identifier"
            )
        return source
