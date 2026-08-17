from __future__ import annotations

from datetime import datetime, timezone
from contextlib import contextmanager
from collections.abc import Iterator
from pathlib import Path
import sqlite3

from .domain import Instrument
from .instrument_catalog import InstrumentCatalog


class StockPoolError(ValueError):
    """Invalid manual stock-pool input or operation."""


class ManualStockPoolStore:
    def __init__(self, database_path: Path | str, market: str) -> None:
        self.database_path = Path(database_path)
        self.market = market
        Instrument(market, "X", "USD")
        InstrumentCatalog(self.database_path).initialize()

    def list_pools(self) -> tuple[dict[str, object], ...]:
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT p.id, p.market, p.name, p.description,
                          p.created_at, p.updated_at, COUNT(m.instrument_id) member_count
                   FROM manual_stock_pools p
                   LEFT JOIN manual_stock_pool_members m ON m.pool_id = p.id
                   WHERE p.market = ?
                   GROUP BY p.id
                   ORDER BY p.updated_at DESC, p.id DESC""",
                (self.market,),
            ).fetchall()
        return tuple(dict(row) for row in rows)

    def create_pool(self, name: object, description: object = None) -> dict[str, object]:
        clean_name = self._name(name)
        clean_description = self._description(description)
        now = self._timestamp()
        try:
            with self._connection() as connection:
                cursor = connection.execute(
                    """INSERT INTO manual_stock_pools
                       (market, name, description, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (self.market, clean_name, clean_description, now, now),
                )
                pool_id = int(cursor.lastrowid)
        except sqlite3.IntegrityError:
            raise StockPoolError("当前市场已存在同名股票池") from None
        return self.require_pool(pool_id)

    def require_pool(self, pool_id: object) -> dict[str, object]:
        clean_id = self._id(pool_id)
        with self._connection() as connection:
            row = connection.execute(
                """SELECT p.id, p.market, p.name, p.description,
                          p.created_at, p.updated_at, COUNT(m.instrument_id) member_count
                   FROM manual_stock_pools p
                   LEFT JOIN manual_stock_pool_members m ON m.pool_id = p.id
                   WHERE p.id = ? AND p.market = ? GROUP BY p.id""",
                (clean_id, self.market),
            ).fetchone()
        if row is None:
            raise StockPoolError("当前市场没有这个股票池")
        return dict(row)

    def delete_pool(self, pool_id: object) -> None:
        clean_id = self._id(pool_id)
        with self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM manual_stock_pools WHERE id = ? AND market = ?",
                (clean_id, self.market),
            )
            if cursor.rowcount != 1:
                raise StockPoolError("当前市场没有这个股票池")

    def pool_view(
        self, pool_id: object, search: object = "", *,
        limit: int = 100, offset: int = 0,
    ) -> dict[str, object]:
        pool = self.require_pool(pool_id)
        query = self._search(search)
        if (
            not isinstance(limit, int) or isinstance(limit, bool)
            or not 1 <= limit <= 200
            or not isinstance(offset, int) or isinstance(offset, bool)
            or offset < 0
        ):
            raise StockPoolError("股票池成员分页参数无效")
        with self._connection() as connection:
            member_total = int(connection.execute(
                "SELECT COUNT(*) FROM manual_stock_pool_members WHERE pool_id=?",
                (pool["id"],),
            ).fetchone()[0])
            members = tuple(dict(row) for row in connection.execute(
                """SELECT i.id instrument_id, i.symbol, i.name, i.currency,
                          i.source, m.added_at
                   FROM manual_stock_pool_members m
                   JOIN instruments i ON i.id = m.instrument_id
                   JOIN manual_stock_pools p ON p.id = m.pool_id
                   WHERE m.pool_id = ? AND p.market = ? AND i.market = ?
                   ORDER BY i.symbol LIMIT ? OFFSET ?""",
                (pool["id"], self.market, self.market, limit, offset),
            ))
            candidates: tuple[dict[str, object], ...] = ()
            if query:
                needle = f"%{query.casefold()}%"
                candidates = tuple(dict(row) for row in connection.execute(
                    """SELECT i.id instrument_id, i.symbol, i.name, i.currency, i.source,
                              CASE WHEN m.instrument_id IS NULL THEN 0 ELSE 1 END in_pool
                       FROM instruments i
                       LEFT JOIN manual_stock_pool_members m
                         ON m.pool_id = ? AND m.instrument_id = i.id
                       WHERE i.market = ?
                         AND (lower(i.symbol) LIKE ? OR lower(i.name) LIKE ?)
                       ORDER BY i.symbol LIMIT 50""",
                    (pool["id"], self.market, needle, needle),
                ))
        return {
            "pool": pool,
            "members": members,
            "member_total": member_total,
            "member_limit": limit,
            "member_offset": offset,
            "member_has_more": offset + len(members) < member_total,
            "candidates": candidates,
            "q": query,
        }

    def add_member(self, pool_id: object, symbol: object) -> dict[str, object]:
        clean_id = self._id(pool_id)
        clean_symbol = self._symbol(symbol)
        now = self._timestamp()
        with self._connection() as connection:
            pool = connection.execute(
                "SELECT id FROM manual_stock_pools WHERE id=? AND market=?",
                (clean_id, self.market),
            ).fetchone()
            if pool is None:
                raise StockPoolError("当前市场没有这个股票池")
            instrument = connection.execute(
                "SELECT id FROM instruments WHERE market=? AND symbol=?",
                (self.market, clean_symbol),
            ).fetchone()
            if instrument is None:
                raise StockPoolError("当前市场目录没有这个标的")
            try:
                connection.execute(
                    """INSERT INTO manual_stock_pool_members
                       (pool_id, instrument_id, added_at) VALUES (?, ?, ?)""",
                    (clean_id, instrument["id"], now),
                )
            except sqlite3.IntegrityError:
                raise StockPoolError("这个标的已经在股票池中") from None
            connection.execute(
                "UPDATE manual_stock_pools SET updated_at=? WHERE id=? AND market=?",
                (now, clean_id, self.market),
            )
        return self.pool_view(clean_id)

    def ensure_all_market_members(self, pool_id: object) -> dict[str, int]:
        """Idempotently add every current-market instrument with one SQLite writer."""
        clean_id = self._id(pool_id)
        now = self._timestamp()
        with self._connection() as connection:
            if connection.execute(
                "SELECT 1 FROM manual_stock_pools WHERE id=? AND market=?",
                (clean_id, self.market),
            ).fetchone() is None:
                raise StockPoolError("当前市场没有这个股票池")
            before = int(connection.execute(
                "SELECT COUNT(*) FROM manual_stock_pool_members WHERE pool_id=?",
                (clean_id,),
            ).fetchone()[0])
            connection.execute(
                """INSERT OR IGNORE INTO manual_stock_pool_members
                       (pool_id,instrument_id,added_at)
                   SELECT ?,id,? FROM instruments WHERE market=?""",
                (clean_id, now, self.market),
            )
            after = int(connection.execute(
                "SELECT COUNT(*) FROM manual_stock_pool_members WHERE pool_id=?",
                (clean_id,),
            ).fetchone()[0])
            if after != before:
                connection.execute(
                    "UPDATE manual_stock_pools SET updated_at=? WHERE id=? AND market=?",
                    (now, clean_id, self.market),
                )
        return {"added": after - before, "total": after}

    def remove_member(self, pool_id: object, symbol: object) -> None:
        clean_id = self._id(pool_id)
        clean_symbol = self._symbol(symbol)
        now = self._timestamp()
        with self._connection() as connection:
            cursor = connection.execute(
                """DELETE FROM manual_stock_pool_members
                   WHERE pool_id = ? AND instrument_id = (
                       SELECT id FROM instruments WHERE market=? AND symbol=?
                   ) AND EXISTS (
                       SELECT 1 FROM manual_stock_pools
                       WHERE id=? AND market=?
                   )""",
                (clean_id, self.market, clean_symbol, clean_id, self.market),
            )
            if cursor.rowcount != 1:
                raise StockPoolError("股票池中没有这个标的")
            connection.execute(
                "UPDATE manual_stock_pools SET updated_at=? WHERE id=? AND market=?",
                (now, clean_id, self.market),
            )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(str(self.database_path), timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _id(value: object) -> int:
        if isinstance(value, bool):
            raise StockPoolError("股票池 id 必须是正整数")
        try:
            result = int(value)
        except (TypeError, ValueError):
            raise StockPoolError("股票池 id 必须是正整数") from None
        if result < 1 or str(result) != str(value):
            raise StockPoolError("股票池 id 必须是正整数")
        return result

    @staticmethod
    def _name(value: object) -> str:
        if not isinstance(value, str) or value != value.strip() or not 1 <= len(value) <= 80:
            raise StockPoolError("股票池名称须为 1–80 个字符且首尾无空格")
        if any(ord(character) < 32 for character in value):
            raise StockPoolError("股票池名称不能包含控制字符")
        return value

    @staticmethod
    def _description(value: object) -> str | None:
        if value is None or value == "":
            return None
        if not isinstance(value, str) or value != value.strip() or len(value) > 500:
            raise StockPoolError("说明最多 500 个字符且首尾无空格")
        return value

    @staticmethod
    def _search(value: object) -> str:
        if not isinstance(value, str) or len(value) > 100:
            raise StockPoolError("搜索内容不能超过 100 个字符")
        return value.strip()

    @staticmethod
    def _symbol(value: object) -> str:
        if not isinstance(value, str):
            raise StockPoolError("symbol 必须是字符串")
        clean = value.strip().upper()
        if not clean or len(clean) > 32:
            raise StockPoolError("symbol 格式无效")
        return clean

    @staticmethod
    def _timestamp() -> str:
        return datetime.now(timezone.utc).isoformat()
