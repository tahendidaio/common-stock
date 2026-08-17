from __future__ import annotations

import tempfile
from pathlib import Path
import unittest

from common_stock.instrument_catalog import InstrumentCatalog
from common_stock.stock_pool import ManualStockPoolStore, StockPoolError


class ManualStockPoolStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "catalog.sqlite"
        self.catalog = InstrumentCatalog(self.database)
        self.catalog.initialize()
        self.catalog.create("CN_A", "600001.SH", "甲公司", "CNY")
        self.catalog.create("CN_A", "600002.SH", "乙公司", "CNY")
        self.catalog.create("US", "USONLY", "US only", "USD")
        self.store = ManualStockPoolStore(self.database, "CN_A")

    def test_member_crud_is_market_scoped_and_preserves_instruments(self) -> None:
        pool = self.store.create_pool("观察池", "只属于当前 A 股实例")
        view = self.store.add_member(pool["id"], "600001.sh")

        self.assertEqual([item["symbol"] for item in view["members"]], ["600001.SH"])
        self.assertEqual(view["pool"]["member_count"], 1)
        self.assertEqual(
            [item["symbol"] for item in self.store.pool_view(pool["id"], "乙")["candidates"]],
            ["600002.SH"],
        )
        with self.assertRaisesRegex(StockPoolError, "已经在股票池"):
            self.store.add_member(pool["id"], "600001.SH")
        with self.assertRaisesRegex(StockPoolError, "当前市场目录"):
            self.store.add_member(pool["id"], "USONLY")

        self.store.remove_member(pool["id"], "600001.SH")
        self.store.delete_pool(pool["id"])
        self.assertIsNotNone(self.catalog.get("CN_A", "600001.SH"))
        self.assertEqual(self.store.list_pools(), ())

    def test_ensure_all_market_members_is_idempotent(self) -> None:
        pool = self.store.create_pool("全市场")

        self.assertEqual(
            self.store.ensure_all_market_members(pool["id"]),
            {"added": 2, "total": 2},
        )
        self.assertEqual(
            self.store.ensure_all_market_members(pool["id"]),
            {"added": 0, "total": 2},
        )
        symbols = {
            item["symbol"] for item in self.store.pool_view(pool["id"])["members"]
        }
        self.assertEqual(symbols, {"600001.SH", "600002.SH"})

    def test_pool_members_are_paginated_with_total_and_boundaries(self) -> None:
        pool = self.store.create_pool("分页池")
        self.store.ensure_all_market_members(pool["id"])

        first = self.store.pool_view(pool["id"], limit=1, offset=0)
        second = self.store.pool_view(pool["id"], limit=1, offset=1)

        self.assertEqual(first["member_total"], 2)
        self.assertEqual(first["member_limit"], 1)
        self.assertEqual(first["member_offset"], 0)
        self.assertTrue(first["member_has_more"])
        self.assertEqual([item["symbol"] for item in first["members"]], ["600001.SH"])
        self.assertEqual(second["member_offset"], 1)
        self.assertFalse(second["member_has_more"])
        self.assertEqual([item["symbol"] for item in second["members"]], ["600002.SH"])

        with self.assertRaisesRegex(StockPoolError, "分页参数无效"):
            self.store.pool_view(pool["id"], limit=0)


if __name__ == "__main__":
    unittest.main()
