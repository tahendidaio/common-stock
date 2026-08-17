"""SQLite storage boundary for raw and qfq A-share daily bars."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import sqlite3

from .instrument_catalog import InstrumentCatalog


class DailyBarStore:
    def __init__(self, database_path: Path | str) -> None:
        self.database_path = Path(database_path)
        InstrumentCatalog(self.database_path).initialize()

    def query_qfq(
        self,
        market: str,
        symbol: str,
        start: date | None = None,
        end: date | None = None,
    ) -> tuple[dict[str, object], ...]:
        clauses = ["market = ?", "symbol = ?"]
        parameters: list[object] = [market, symbol]
        if start is not None:
            clauses.append("trade_date >= ?")
            parameters.append(start.isoformat())
        if end is not None:
            clauses.append("trade_date <= ?")
            parameters.append(end.isoformat())
        connection = sqlite3.connect(str(self.database_path), timeout=5.0)
        connection.row_factory = sqlite3.Row
        try:
            rows = connection.execute(
                "SELECT trade_date, open, high, low, close, volume, volume_basis, "
                "amount, turnover_rate, adjustment_factor, source, adjustment, "
                "snapshot_id, fetched_at "
                "FROM adjusted_daily_bars WHERE " + " AND ".join(clauses) + " ORDER BY trade_date",
                parameters,
            ).fetchall()
        finally:
            connection.close()
        return tuple(dict(row) for row in rows)

    def query_qfq_page(
        self,
        market: str,
        symbol: str,
        start: date | None = None,
        end: date | None = None,
        *,
        limit: int,
        offset: int,
        order: str = "asc",
    ) -> tuple[tuple[dict[str, object], ...], int]:
        if order not in {"asc", "desc"}:
            raise ValueError("daily bar order must be asc or desc")
        clauses = ["market = ?", "symbol = ?"]
        parameters: list[object] = [market, symbol]
        if start is not None:
            clauses.append("trade_date >= ?")
            parameters.append(start.isoformat())
        if end is not None:
            clauses.append("trade_date <= ?")
            parameters.append(end.isoformat())
        where = " AND ".join(clauses)
        connection = sqlite3.connect(str(self.database_path), timeout=5.0)
        connection.row_factory = sqlite3.Row
        try:
            total = int(connection.execute(
                "SELECT COUNT(*) FROM adjusted_daily_bars WHERE " + where,
                parameters,
            ).fetchone()[0])
            rows = connection.execute(
                "SELECT trade_date, open, high, low, close, volume, volume_basis, "
                "amount, turnover_rate, adjustment_factor, source, adjustment, "
                "snapshot_id, fetched_at FROM adjusted_daily_bars WHERE " + where
                + f" ORDER BY trade_date {order.upper()} LIMIT ? OFFSET ?",
                [*parameters, limit, offset],
            ).fetchall()
        finally:
            connection.close()
        return tuple(dict(row) for row in rows), total

    def latest_qfq_date(self, market: str) -> str | None:
        connection = sqlite3.connect(str(self.database_path), timeout=5.0)
        try:
            row = connection.execute(
                """SELECT MAX((
                       SELECT a.trade_date FROM adjusted_daily_bars a
                       WHERE a.market = i.market AND a.symbol = i.symbol
                       ORDER BY a.trade_date DESC LIMIT 1
                   )) FROM instruments i WHERE i.market = ?""",
                (market,),
            ).fetchone()
            return None if row is None else row[0]
        finally:
            connection.close()
