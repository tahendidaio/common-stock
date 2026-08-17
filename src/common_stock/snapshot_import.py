"""Strict import of the local CN_A CSV snapshot and local qfq reconstruction."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, timezone
import math
from pathlib import Path
import re
import sqlite3
from typing import Any, Callable, Sequence

from .data_sync import (
    DataSourceDescriptor,
    DataSyncJob,
    DataSyncOrchestrator,
    ProcessedBatch,
    RawDataBatch,
)
from .instrument_catalog import InstrumentCatalog, InstrumentCatalogError
from .import_history import ImportHistoryStore


class SnapshotImportError(ValueError):
    """Safe validation or import error."""


@dataclass(frozen=True)
class SnapshotBar:
    trade_date: date
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    pre_close: float | None
    volume: float | None
    amount: float | None
    float_market_cap: float
    total_market_cap: float


@dataclass(frozen=True)
class SnapshotFile:
    symbol: str
    name: str | None
    bars: tuple[SnapshotBar, ...]
    path: Path
    mode: str


@dataclass(frozen=True)
class SnapshotImportOutcome:
    status: str
    mode: str
    new_rows: int
    revised_rows: int
    unchanged_rows: int
    qfq_rebuilt: bool
    qfq_appended_rows: int = 0
    new_data_start_date: date | None = None
    new_data_end_date: date | None = None


@dataclass(frozen=True)
class DerivedQfqBar:
    trade_date: date
    open: float
    high: float
    low: float
    close: float
    volume: float | None
    amount: float | None
    adjustment_factor: float


EXPECTED_HEADER = (
    "股票代码", "股票名称", "交易日期", "开盘价", "最高价", "最低价", "收盘价",
    "前收盘价", "成交量", "成交额", "流通市值", "总市值",
)
FILE_PATTERN = re.compile(r"^(sh|sz|bj)(\d{6})\.csv$", re.IGNORECASE)
SUFFIX = {"sh": "SH", "sz": "SZ", "bj": "BJ"}


def discover_snapshot_files(source_dir: Path) -> tuple[Path, ...]:
    source_dir = source_dir.expanduser()
    if not source_dir.is_dir():
        raise SnapshotImportError("本地快照目录不存在或不可读取")
    try:
        return tuple(
            sorted(
                path for path in source_dir.iterdir()
                if FILE_PATTERN.fullmatch(path.name)
            )
        )
    except OSError:
        raise SnapshotImportError(
            "服务进程无权读取快照目录；请将目录配置到 Application Support 等可访问位置"
        ) from None


def inspect_snapshot_directory(source_dir: Path) -> dict[str, object]:
    """Validate a directory without importing it and summarize its format."""
    resolved = source_dir.expanduser().resolve()
    files = discover_snapshot_files(resolved)
    if not files:
        raise SnapshotImportError("所选文件夹中没有 sh/sz/bj 加六位代码的 CSV 文件")
    sample_indexes = sorted({0, len(files) // 2, len(files) - 1})
    modes = {load_snapshot_file(files[index]).mode for index in sample_indexes}
    mode = next(iter(modes)) if len(modes) == 1 else "mixed"
    return {
        "source_directory": str(resolved),
        "file_count": len(files),
        "detected_mode": mode,
    }


def load_snapshot_file(path: Path) -> SnapshotFile:
    match = FILE_PATTERN.fullmatch(path.name)
    if match is None:
        raise SnapshotImportError("快照文件名必须是 sh/sz/bj 加六位代码")
    expected_symbol = f"{match.group(2)}.{SUFFIX[match.group(1).lower()]}"
    try:
        handle = path.open("r", encoding="gb18030", newline="")
    except (OSError, UnicodeError):
        raise SnapshotImportError("快照文件无法按 GB18030 读取") from None
    with handle:
        reader = csv.reader(handle)
        try:
            first_row = tuple(cell.strip() for cell in next(reader))
        except StopIteration:
            raise SnapshotImportError("快照文件缺少表头") from None
        if first_row == EXPECTED_HEADER:
            mode = "incremental"
            header = first_row
            first_data_line = 2
        else:
            try:
                header = tuple(cell.strip() for cell in next(reader))
            except StopIteration:
                raise SnapshotImportError("完整快照文件缺少中文表头") from None
            mode = "full"
            first_data_line = 3
        if header != EXPECTED_HEADER:
            raise SnapshotImportError("快照文件表头不符合约定")
        bars: list[SnapshotBar] = []
        name: str | None = None
        previous_date: date | None = None
        for line_number, row in enumerate(reader, start=first_data_line):
            if not row or all(not cell.strip() for cell in row):
                continue
            if len(row) != len(EXPECTED_HEADER):
                raise SnapshotImportError(f"第 {line_number} 行字段数量不正确")
            code, current_name = row[0].strip(), row[1].strip()
            if _normalize_code(code) != expected_symbol:
                raise SnapshotImportError(f"第 {line_number} 行代码与文件名不一致")
            # Historical names can legitimately change; the newest non-empty name
            # is canonical. Empty supplier cells never erase catalog metadata.
            if current_name:
                name = current_name
            try:
                trade_date = date.fromisoformat(row[2].strip())
            except ValueError:
                raise SnapshotImportError(f"第 {line_number} 行交易日期无效") from None
            if previous_date is not None and trade_date <= previous_date:
                raise SnapshotImportError(f"第 {line_number} 行交易日期未严格递增")
            previous_date = trade_date
            prices = [_optional_number(row[index], line_number, EXPECTED_HEADER[index]) for index in range(3, 8)]
            open_, high, low, close, pre_close = prices
            volume = _optional_number(row[8], line_number, "成交量")
            amount = _optional_number(row[9], line_number, "成交额")
            float_cap = _number(row[10], line_number, "流通市值")
            total_cap = _number(row[11], line_number, "总市值")
            # A zero pre-close is a known historical placeholder, not a price.
            if pre_close == 0:
                pre_close = None
            if any(value is not None and value <= 0 for value in (open_, high, low, close)):
                raise SnapshotImportError(f"第 {line_number} 行非空价格必须大于零")
            if high is not None and low is not None and high < low:
                raise SnapshotImportError(f"第 {line_number} 行最高价不能低于最低价")
            if ((volume is not None and volume < 0)
                    or (amount is not None and amount < 0)
                    or min(float_cap, total_cap) < 0):
                raise SnapshotImportError(f"第 {line_number} 行数量或市值不能为负")
            bars.append(SnapshotBar(trade_date, open_, high, low, close, pre_close, volume, amount, float_cap, total_cap))
    if not bars:
        raise SnapshotImportError("快照文件没有日线记录")
    return SnapshotFile(expected_symbol, name, tuple(bars), path, mode)


def _normalize_code(value: str) -> str:
    clean = value.strip().upper()
    match = re.fullmatch(r"(?:SH|SZ|BJ)?(\d{6})(?:\.(SH|SZ|BJ))?", clean)
    if match is None:
        raise SnapshotImportError("股票代码格式无效")
    prefix = clean[:2].lower() if clean[:2].lower() in SUFFIX else None
    suffix = match.group(2) or (SUFFIX[prefix] if prefix else None)
    if suffix is None:
        raise SnapshotImportError("股票代码缺少交易所")
    return f"{match.group(1)}.{suffix}"


def _number(value: str, line: int, field: str) -> float:
    try:
        result = float(value.strip().replace(",", ""))
    except ValueError:
        raise SnapshotImportError(f"第 {line} 行{field}不是数字") from None
    if not math.isfinite(result):
        raise SnapshotImportError(f"第 {line} 行{field}必须是有限数值")
    return result


def _optional_number(value: str, line: int, field: str) -> float | None:
    if not value.strip():
        return None
    return _number(value, line, field)


def _raw_tuple(bar: SnapshotBar) -> tuple[object, ...]:
    return (
        bar.trade_date.isoformat(), bar.open, bar.high, bar.low, bar.close,
        bar.pre_close, bar.volume, bar.amount, bar.float_market_cap,
        bar.total_market_cap,
    )


def _bar_from_row(row: sqlite3.Row) -> SnapshotBar:
    return SnapshotBar(
        date.fromisoformat(row["trade_date"]), row["open"], row["high"], row["low"],
        row["close"], row["pre_close"], row["volume"], row["amount"],
        row["float_market_cap"], row["total_market_cap"],
    )


class SnapshotImporter:
    def __init__(
        self,
        database_path: Path | str,
        *,
        source_name: str = "local_snapshot",
    ) -> None:
        if re.fullmatch(r"[a-z][a-z0-9._-]{0,31}", source_name) is None:
            raise SnapshotImportError("快照来源标识无效")
        self.database_path = Path(database_path)
        self.source_name = source_name
        InstrumentCatalog(self.database_path).initialize()

    def import_file(self, path: Path, *, snapshot_id: str) -> SnapshotImportOutcome:
        return self.import_snapshot(load_snapshot_file(path), snapshot_id=snapshot_id)

    def import_snapshot(
        self,
        item: SnapshotFile,
        *,
        snapshot_id: str,
        qfq_builder: Callable[[SnapshotFile], tuple[DerivedQfqBar, ...]] | None = None,
    ) -> SnapshotImportOutcome:
        imported_at = datetime.now(timezone.utc).isoformat()
        connection = sqlite3.connect(str(self.database_path), timeout=30.0)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                existing = connection.execute(
                    """SELECT trade_date, open, high, low, close, pre_close, volume,
                              amount, float_market_cap, total_market_cap
                       FROM raw_daily_bars WHERE market='CN_A' AND symbol=?
                       ORDER BY trade_date""", (item.symbol,),
                ).fetchall()
                existing_rows = [tuple(row) for row in existing]
                incoming = [_raw_tuple(bar) for bar in item.bars]
                existing_by_date = {row[0]: row for row in existing_rows}
                incoming_by_date = {row[0]: row for row in incoming}
                new_rows = sum(day not in existing_by_date for day in incoming_by_date)
                new_dates = [
                    date.fromisoformat(day)
                    for day in incoming_by_date
                    if day not in existing_by_date
                ]
                new_data_start_date = min(new_dates, default=None)
                new_data_end_date = max(new_dates, default=None)
                revised_dates = {
                    day for day, row in incoming_by_date.items()
                    if day in existing_by_date and existing_by_date[day] != row
                }
                unchanged_rows = sum(
                    existing_by_date.get(day) == row
                    for day, row in incoming_by_date.items()
                )

                if item.mode == "full":
                    if existing_rows == incoming:
                        self._upsert_instrument(
                            connection, item, imported_at, self.source_name
                        )
                        return SnapshotImportOutcome(
                            "skipped", item.mode, 0, 0, len(incoming), False
                        )
                    connection.execute(
                        "DELETE FROM raw_daily_bars WHERE market='CN_A' AND symbol=?",
                        (item.symbol,),
                    )
                    self._write_raw_rows(
                        connection, item.symbol, incoming, snapshot_id, imported_at,
                        self.source_name,
                    )
                    self._upsert_instrument(
                        connection, item, imported_at, self.source_name
                    )
                    qfq = _derive_qfq(item) if qfq_builder is None else qfq_builder(item)
                    self._replace_qfq(connection, item.symbol, qfq, snapshot_id, imported_at)
                    return SnapshotImportOutcome(
                        "imported", item.mode, new_rows, len(revised_dates),
                        unchanged_rows, True,
                        new_data_start_date=new_data_start_date,
                        new_data_end_date=new_data_end_date,
                    )

                if item.mode != "incremental":
                    raise SnapshotImportError("未知快照模式")
                changed = [
                    row for row in incoming
                    if row[0] not in existing_by_date or row[0] in revised_dates
                ]
                if not changed:
                    self._upsert_instrument_from_history(
                        connection, item, imported_at, self.source_name
                    )
                    return SnapshotImportOutcome(
                        "skipped", item.mode, 0, 0, unchanged_rows, False
                    )
                self._write_raw_rows(
                    connection, item.symbol, changed, snapshot_id, imported_at,
                    self.source_name,
                    upsert=True,
                )
                self._upsert_instrument_from_history(
                    connection, item, imported_at, self.source_name
                )
                new_price_rows = [
                    row for row in changed if row[0] not in existing_by_date
                ]
                historical_price_revised = any(
                    row[0] in revised_dates
                    and existing_by_date[row[0]][1:6] != row[1:6]
                    for row in changed
                )
                qfq_action = self._qfq_increment_action(
                    connection, item.symbol, existing_rows, new_price_rows
                ) if new_price_rows else "none"
                rebuild_qfq = historical_price_revised or qfq_action == "rebuild"
                qfq_appended_rows = 0
                if rebuild_qfq:
                    merged_rows = connection.execute(
                        """SELECT trade_date, open, high, low, close, pre_close, volume,
                                  amount, float_market_cap, total_market_cap
                           FROM raw_daily_bars WHERE market='CN_A' AND symbol=?
                           ORDER BY trade_date""",
                        (item.symbol,),
                    ).fetchall()
                    merged = SnapshotFile(
                        item.symbol, item.name,
                        tuple(_bar_from_row(row) for row in merged_rows),
                        item.path, "full",
                    )
                    qfq = _derive_qfq(merged) if qfq_builder is None else qfq_builder(merged)
                    self._replace_qfq(connection, item.symbol, qfq, snapshot_id, imported_at)
                else:
                    # Existing dates may still carry volume/amount revisions.
                    connection.executemany(
                        """UPDATE adjusted_daily_bars
                           SET volume=?, amount=?, snapshot_id=?, fetched_at=?
                           WHERE market='CN_A' AND symbol=? AND trade_date=?""",
                        [
                            (row[6], row[7], snapshot_id, imported_at,
                             item.symbol, row[0])
                            for row in changed if row[0] in existing_by_date
                        ],
                    )
                    if new_price_rows:
                        self._append_qfq(
                            connection,
                            item.symbol,
                            tuple(
                                self._raw_row_as_unadjusted_qfq(row)
                                for row in new_price_rows
                            ),
                            snapshot_id,
                            imported_at,
                        )
                        qfq_appended_rows = len(new_price_rows)
                return SnapshotImportOutcome(
                    "imported", item.mode, new_rows, len(revised_dates),
                    unchanged_rows, rebuild_qfq, qfq_appended_rows,
                    new_data_start_date, new_data_end_date,
                )
        except sqlite3.Error as error:
            raise SnapshotImportError("SQLite 导入失败") from None
        finally:
            connection.close()

    @staticmethod
    def _upsert_instrument(
        connection: sqlite3.Connection,
        item: SnapshotFile,
        now: str,
        source_name: str,
    ) -> None:
        latest_float_cap = next(
            (bar.float_market_cap for bar in reversed(item.bars)
             if bar.float_market_cap is not None), None
        )
        latest_total_cap = next(
            (bar.total_market_cap for bar in reversed(item.bars)
             if bar.total_market_cap is not None), None
        )
        existing = connection.execute(
            "SELECT name, source, created_at FROM instruments WHERE market='CN_A' AND symbol=?",
            (item.symbol,),
        ).fetchone()
        if existing is None:
            name = item.name or f"{item.symbol}（基础信息待补全）"
            source = source_name if item.name else "seed_pending"
            connection.execute(
                """INSERT INTO instruments
                   (market,symbol,name,currency,source,created_at,updated_at,
                    latest_float_market_cap,latest_total_market_cap)
                   VALUES ('CN_A',?,?, 'CNY',?,?,?,?,?)""",
                (item.symbol, name, source, now, now, latest_float_cap, latest_total_cap),
            )
        else:
            if item.name:
                connection.execute(
                    """UPDATE instruments SET name=?, currency='CNY', source=?,
                       updated_at=?, latest_float_market_cap=?, latest_total_market_cap=?
                       WHERE market='CN_A' AND symbol=?""",
                    (
                        item.name, source_name, now, latest_float_cap,
                        latest_total_cap, item.symbol,
                    ),
                )
            else:
                connection.execute(
                    """UPDATE instruments SET currency='CNY', updated_at=?,
                       latest_float_market_cap=?, latest_total_market_cap=?
                       WHERE market='CN_A' AND symbol=?""",
                    (now, latest_float_cap, latest_total_cap, item.symbol),
                )

    @staticmethod
    def _upsert_instrument_from_history(
        connection: sqlite3.Connection,
        item: SnapshotFile,
        now: str,
        source_name: str,
    ) -> None:
        SnapshotImporter._upsert_instrument(connection, item, now, source_name)
        caps = connection.execute(
            """SELECT
                 (SELECT float_market_cap FROM raw_daily_bars
                  WHERE market='CN_A' AND symbol=? AND float_market_cap IS NOT NULL
                  ORDER BY trade_date DESC LIMIT 1),
                 (SELECT total_market_cap FROM raw_daily_bars
                  WHERE market='CN_A' AND symbol=? AND total_market_cap IS NOT NULL
                  ORDER BY trade_date DESC LIMIT 1)""",
            (item.symbol, item.symbol),
        ).fetchone()
        connection.execute(
            """UPDATE instruments
               SET latest_float_market_cap=?, latest_total_market_cap=?
               WHERE market='CN_A' AND symbol=?""",
            (caps[0], caps[1], item.symbol),
        )

    @staticmethod
    def _write_raw_rows(
        connection: sqlite3.Connection,
        symbol: str,
        rows: Sequence[tuple[object, ...]],
        snapshot_id: str,
        imported_at: str,
        source_name: str,
        *,
        upsert: bool = False,
    ) -> None:
        conflict = """
          ON CONFLICT(market,symbol,trade_date) DO UPDATE SET
            open=excluded.open, high=excluded.high, low=excluded.low,
            close=excluded.close, volume=excluded.volume,
            volume_basis=excluded.volume_basis, amount=excluded.amount,
            source=excluded.source, adjustment=excluded.adjustment,
            snapshot_id=excluded.snapshot_id, fetched_at=excluded.fetched_at,
            pre_close=excluded.pre_close,
            float_market_cap=excluded.float_market_cap,
            total_market_cap=excluded.total_market_cap,
            imported_at=excluded.imported_at
        """ if upsert else ""
        connection.executemany(
            """INSERT INTO raw_daily_bars
               (market,symbol,trade_date,open,high,low,close,volume,volume_basis,
                amount,turnover_rate,source,adjustment,snapshot_id,fetched_at,
                pre_close,float_market_cap,total_market_cap,imported_at)
               VALUES ('CN_A',?,?,?,?,?,?,?,'raw_shares',?,NULL,?,
                       'raw',?,?,?,?,?,?)""" + conflict,
            [
                (
                    symbol, *row[:5], row[6], row[7], source_name,
                    snapshot_id, imported_at, row[5], row[8], row[9], imported_at,
                )
                for row in rows
            ],
        )

    @staticmethod
    def _append_qfq(
        connection: sqlite3.Connection,
        symbol: str,
        bars: tuple[DerivedQfqBar, ...],
        snapshot_id: str,
        imported_at: str,
    ) -> None:
        connection.executemany(
            """INSERT INTO adjusted_daily_bars
               (market,symbol,trade_date,open,high,low,close,volume,volume_basis,amount,
                turnover_rate,source,adjustment,snapshot_id,fetched_at,adjustment_factor)
               VALUES ('CN_A',?,?,?,?,?,?,?,'raw_shares',?,NULL,
                       'local_preclose_derived','qfq',?,?,?)""",
            [
                (symbol, bar.trade_date.isoformat(), bar.open, bar.high, bar.low,
                 bar.close, bar.volume, bar.amount, snapshot_id, imported_at,
                 bar.adjustment_factor)
                for bar in bars
            ],
        )

    @staticmethod
    def _raw_row_as_unadjusted_qfq(row: tuple[object, ...]) -> DerivedQfqBar:
        trade_day, open_, high, low, close, _pre_close, volume, amount, *_ = row
        if any(value is None for value in (open_, high, low, close)):
            raise SnapshotImportError("新增日线价格不完整，不能直接追加前复权数据")
        return DerivedQfqBar(
            date.fromisoformat(str(trade_day)),
            float(open_), float(high), float(low), float(close),
            None if volume is None else float(volume),
            None if amount is None else float(amount),
            1.0,
        )

    @staticmethod
    def _qfq_increment_action(
        connection: sqlite3.Connection,
        symbol: str,
        existing_rows: Sequence[tuple[object, ...]],
        new_rows: Sequence[tuple[object, ...]],
    ) -> str:
        """Choose append/rebuild after proving the new tail can connect.

        A local market-calendar proxy distinguishes ordinary adjacent sessions
        from a span containing sessions on which this instrument has no bar.
        Such a span is accepted as a suspension only when the price chain is
        continuous. A simultaneous session gap and price break is ambiguous,
        so the caller's transaction must fail instead of rebuilding from a
        potentially incomplete raw history.
        """
        if not existing_rows or not new_rows:
            return "rebuild"
        last_existing_day = str(existing_rows[-1][0])
        ordered_new = sorted(new_rows, key=lambda row: str(row[0]))
        if any(str(row[0]) <= last_existing_day for row in ordered_new):
            return "rebuild"
        previous_close = next(
            (float(row[4]) for row in reversed(existing_rows) if row[4] is not None),
            None,
        )
        if previous_close is None:
            return "rebuild"
        latest_qfq = connection.execute(
            """SELECT trade_date, close FROM adjusted_daily_bars
               WHERE market='CN_A' AND symbol=?
               ORDER BY trade_date DESC LIMIT 1""",
            (symbol,),
        ).fetchone()
        if (
            latest_qfq is None
            or latest_qfq[0] != last_existing_day
            or latest_qfq[1] is None
            or not math.isclose(
                float(latest_qfq[1]), previous_close,
                rel_tol=1e-9, abs_tol=1e-8,
            )
        ):
            return "rebuild"
        previous_day = last_existing_day
        for row in ordered_new:
            open_, high, low, close, pre_close = row[1:6]
            if any(value is None for value in (open_, high, low, close, pre_close)):
                return "rebuild"
            price_continuous = math.isclose(
                float(pre_close), previous_close,
                rel_tol=1e-9, abs_tol=1e-8,
            )
            current_day = str(row[0])
            if (
                not price_continuous
                and SnapshotImporter._has_market_sessions_between(
                    connection, symbol, previous_day, current_day
                )
            ):
                raise SnapshotImportError(
                    "增量日线存在交易日缺口且价格无法连接；请使用完整快照补齐该标的"
                )
            if not price_continuous:
                return "rebuild"
            previous_close = float(close)
            previous_day = current_day
        return "append"

    @staticmethod
    def _has_market_sessions_between(
        connection: sqlite3.Connection,
        symbol: str,
        start_day: str,
        end_day: str,
    ) -> bool:
        """Use liquid local symbols as an index-friendly CN_A calendar proxy."""
        for calendar_symbol in ("000001.SZ", "600519.SH"):
            if calendar_symbol == symbol:
                continue
            exists = connection.execute(
                """SELECT 1 FROM raw_daily_bars
                   WHERE market='CN_A' AND symbol=?
                     AND trade_date>? AND trade_date<?
                   LIMIT 1""",
                (calendar_symbol, start_day, end_day),
            ).fetchone()
            if exists is not None:
                return True
        return False
    @staticmethod
    def _replace_qfq(
        connection: sqlite3.Connection,
        symbol: str,
        bars: tuple[DerivedQfqBar, ...],
        snapshot_id: str,
        imported_at: str,
    ) -> None:
        connection.execute(
            "DELETE FROM adjusted_daily_bars WHERE market='CN_A' AND symbol=?",
            (symbol,),
        )
        connection.executemany(
            """INSERT INTO adjusted_daily_bars
               (market,symbol,trade_date,open,high,low,close,volume,volume_basis,amount,
                turnover_rate,source,adjustment,snapshot_id,fetched_at,adjustment_factor)
               VALUES ('CN_A',?,?,?,?,?,?,?,'raw_shares',?,NULL,
                       'local_preclose_derived','qfq',?,?,?)""",
            [
                (symbol, bar.trade_date.isoformat(), bar.open, bar.high, bar.low,
                 bar.close, bar.volume, bar.amount, snapshot_id, imported_at,
                 bar.adjustment_factor)
                for bar in bars
            ],
        )


class CnADailyBarRepository(SnapshotImporter):
    """Single-writer SQLite repository for CN_A raw and derived daily bars."""


def _derive_qfq(item: SnapshotFile) -> tuple[DerivedQfqBar, ...]:
    cumulative: list[float] = []
    effective: list[tuple[float, float, float, float]] = []
    factor = 1.0
    previous_valid_close: float | None = None
    for bar in item.bars:
        calculation_close = bar.close if bar.close is not None else previous_valid_close
        calculation_pre_close = (
            bar.pre_close if bar.pre_close is not None else previous_valid_close
        )
        if calculation_close is None or calculation_pre_close is None:
            raise SnapshotImportError("首个有效收盘价之前存在无法派生的价格缺失")
        calculation_open = bar.open if bar.open is not None else calculation_close
        calculation_high = bar.high if bar.high is not None else calculation_close
        calculation_low = bar.low if bar.low is not None else calculation_close
        if calculation_high < calculation_low:
            raise SnapshotImportError("用于复权的最高价低于最低价")
        factor *= calculation_close / calculation_pre_close
        if not math.isfinite(factor) or factor <= 0:
            raise SnapshotImportError("本地复权因子无法计算")
        cumulative.append(factor)
        effective.append(
            (calculation_open, calculation_high, calculation_low, calculation_close)
        )
        if bar.close is not None:
            previous_valid_close = bar.close
    if previous_valid_close is None:
        raise SnapshotImportError("快照没有有效收盘价")
    anchor = previous_valid_close / cumulative[-1]
    return tuple(
        DerivedQfqBar(
            bar.trade_date,
            calculated[0] * scale,
            calculated[1] * scale,
            calculated[2] * scale,
            calculated[3] * scale,
            bar.volume,
            bar.amount,
            scale,
        )
        for bar, cumulative_factor, calculated in zip(
            item.bars, cumulative, effective
        )
        for scale in (anchor * cumulative_factor / calculated[3],)
    )


class CnALocalSnapshotDataSource:
    """CN_A local file source; CSV semantics remain outside the generic layer."""

    source_type = "local_snapshot"
    source_key = "cn_a_local_snapshot"

    def __init__(
        self,
        source_dir: Path | None = None,
        *,
        run_id_override: str | None = None,
    ) -> None:
        self.source_dir = source_dir.expanduser() if source_dir else None
        self.run_id_override = run_id_override
        self.file_count: int | None = None
        self.detected_mode = "detecting"

    @property
    def descriptor(self) -> DataSourceDescriptor:
        return DataSourceDescriptor(
            source_key=self.source_key,
            implementation=type(self).__name__,
            source_type=self.source_type,
            label="本地 A 股快照",
            requires_file_selection=True,
            configured=self.source_dir is not None,
            status={
                "source_directory": str(self.source_dir) if self.source_dir else None,
                "source_file_count": self.file_count,
                "mode": self.detected_mode,
                "qfq_rebuilt": 0,
                "full_files": 0,
                "incremental_files": 0,
                "new_rows": 0,
                "revised_rows": 0,
                "unchanged_rows": 0,
                "current_file": None,
            },
        )

    def configure(self, source_dir: Path | str) -> None:
        summary = inspect_snapshot_directory(Path(source_dir))
        self.source_dir = Path(str(summary["source_directory"]))
        self.file_count = int(summary["file_count"])
        self.detected_mode = str(summary["detected_mode"])

    def items(self, symbols: Sequence[str] | None = None) -> Sequence[object]:
        if self.source_dir is None:
            raise SnapshotImportError("请先选择本地 A 股快照文件夹")
        files = discover_snapshot_files(self.source_dir)
        if symbols:
            wanted = {symbol.upper() for symbol in symbols}
            files = tuple(
                path for path in files if _normalize_code(path.stem) in wanted
            )
            if len(files) != len(wanted):
                raise SnapshotImportError("指定标的在快照目录中不存在")
        self.file_count = len(files)
        return files

    def read(self, item: object) -> RawDataBatch:
        if not isinstance(item, Path):
            raise SnapshotImportError("本地快照数据项无效")
        snapshot = load_snapshot_file(item)
        return RawDataBatch(
            "CN_A", self.source_key, self.source_type, item.name, snapshot
        )

    def run_id(self) -> str:
        if self.run_id_override is not None:
            return self.run_id_override
        name = self.source_dir.name if self.source_dir else "unconfigured"
        return f"local:{name}:{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"


class CnAMarketDataProcessor:
    """CN_A price/qfq policy; intentionally not reusable across markets."""

    def process(
        self,
        batch: RawDataBatch,
        repository: object,
        run_id: str,
        compute: Callable[[Callable[[Any], Any], Any], Any],
    ) -> ProcessedBatch:
        if (
            batch.market != "CN_A"
            or batch.source_key != "cn_a_local_snapshot"
            or batch.source_type != "local_snapshot"
        ):
            raise SnapshotImportError("CN_A 处理器收到不兼容的数据批次")
        if not isinstance(repository, SnapshotImporter):
            raise SnapshotImportError("CN_A 日线 Repository 未配置")
        if not isinstance(batch.payload, SnapshotFile):
            raise SnapshotImportError("CN_A 原始数据批次无效")
        outcome = repository.import_snapshot(
            batch.payload,
            snapshot_id=run_id,
            qfq_builder=lambda item: compute(_derive_qfq, item),
        )
        return ProcessedBatch(
            outcome.status,
            {
                f"{outcome.mode}_files": 1,
                "new_rows": outcome.new_rows,
                "revised_rows": outcome.revised_rows,
                "unchanged_rows": outcome.unchanged_rows,
                "qfq_rebuilt": int(outcome.qfq_rebuilt),
                "qfq_appended": int(outcome.qfq_appended_rows > 0),
                "qfq_appended_rows": outcome.qfq_appended_rows,
            },
            outcome.new_data_start_date,
            outcome.new_data_end_date,
        )

    def finalize(self, summary: dict[str, object]) -> None:
        full = int(summary.get("full_files", 0))
        incremental = int(summary.get("incremental_files", 0))
        summary["mode"] = (
            "mixed" if full and incremental
            else "incremental" if incremental
            else "full" if full else "detecting"
        )
        summary["market"] = "CN_A"
        summary["source"] = "local_snapshot"
        summary["snapshot_id"] = summary.get("run_id")
        summary["current_file"] = summary.get("current_item")


def create_cn_a_data_sync_job(
    database_path: Path | str, source_dir: Path | None = None
) -> DataSyncJob:
    source = CnALocalSnapshotDataSource(source_dir)
    repository = CnADailyBarRepository(database_path)
    orchestrator = DataSyncOrchestrator(
        source,
        CnAMarketDataProcessor(),
        repository,
        safe_batch_errors=(
            SnapshotImportError,
            InstrumentCatalogError,
            UnicodeError,
            OSError,
            csv.Error,
        ),
    )
    return DataSyncJob(orchestrator, ImportHistoryStore(database_path, "CN_A"))


def import_snapshot_directory(
    database_path: Path | str,
    source_dir: Path,
    *,
    symbols: Sequence[str] | None = None,
    progress: Callable[[dict[str, object]], None] | None = None,
    workers: int | None = None,
    run_id: str | None = None,
    source_name: str = "local_snapshot",
) -> dict[str, object]:
    """Compatibility CLI facade over the unified source-driven orchestrator."""
    source = CnALocalSnapshotDataSource(
        source_dir, run_id_override=run_id
    )
    orchestrator = DataSyncOrchestrator(
        source,
        CnAMarketDataProcessor(),
        CnADailyBarRepository(database_path, source_name=source_name),
        safe_batch_errors=(
            SnapshotImportError,
            InstrumentCatalogError,
            UnicodeError,
            OSError,
            csv.Error,
        ),
    )
    return orchestrator.run(symbols=symbols, progress=progress, workers=workers)


class SnapshotImportJob(DataSyncJob):
    """Compatibility name for callers migrating to the unified DataSyncJob."""

    def __init__(
        self, database_path: Path | str, source_dir: Path | None, runtime_market: str
    ) -> None:
        if runtime_market != "CN_A":
            raise SnapshotImportError("本地快照数据源仅支持 CN_A")
        job = create_cn_a_data_sync_job(database_path, source_dir)
        super().__init__(job.orchestrator)

    def configure_source(self, source_dir: Path | str) -> dict[str, object]:
        source = self.source
        if not isinstance(source, CnALocalSnapshotDataSource):
            raise SnapshotImportError("当前数据源不支持文件夹配置")
        return super().configure_source(
            lambda: source.configure(source_dir),
            "文件夹已就绪，等待手动同步",
        )


# Compatibility import name; market configuration binds the concrete class above.
LocalSnapshotDataSource = CnALocalSnapshotDataSource
