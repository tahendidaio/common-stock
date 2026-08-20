from __future__ import annotations

from datetime import date
from pathlib import Path
import sqlite3
import tempfile
import unittest

from common_stock.instrument_catalog import InstrumentCatalog
from common_stock.stock_pool import ManualStockPoolStore
from common_stock.strategies.runtime import StrategyRuntime, StrategyRuntimeError
from common_stock.strategy_seed import (
    EXAMPLE_POOL_NAME,
    EXAMPLE_STRATEGY_NAME,
    VOLUME_GAP_STRATEGY_NAME,
    VOLUME_LOW_STRATEGY_NAME,
    ensure_example_strategy,
)


class StrategySeedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "seed.sqlite"
        catalog = InstrumentCatalog(self.database)
        catalog.initialize()
        catalog.create("CN_A", "600001.SH", "甲公司", "CNY")
        catalog.create("CN_A", "600002.SH", "乙公司", "CNY")
        self.pools = ManualStockPoolStore(self.database, "CN_A")
        self.runtime = StrategyRuntime(self.database, "CN_A")

    def test_empty_market_gets_three_idempotent_starter_strategies(self) -> None:
        first = ensure_example_strategy(self.pools, self.runtime)
        second = ensure_example_strategy(self.pools, self.runtime)
        strategies = self.runtime.list_configs()
        pools = self.pools.list_pools()

        self.assertTrue(first.created)
        self.assertFalse(second.created)
        self.assertEqual(len(strategies), 3)
        by_name = {item["name"]: item for item in strategies}
        self.assertEqual(set(by_name), {
            EXAMPLE_STRATEGY_NAME,
            VOLUME_GAP_STRATEGY_NAME,
            VOLUME_LOW_STRATEGY_NAME,
        })
        self.assertFalse(by_name[EXAMPLE_STRATEGY_NAME]["enabled"])
        self.assertTrue(by_name[VOLUME_GAP_STRATEGY_NAME]["enabled"])
        self.assertTrue(by_name[VOLUME_LOW_STRATEGY_NAME]["enabled"])
        gap = by_name[VOLUME_GAP_STRATEGY_NAME]["config"]
        self.assertEqual(gap["selection"]["count"], 100)
        self.assertEqual(
            [(item["factor"]["factor_id"], item["operator"], item["threshold"])
             for item in gap["filters"]],
            [
                ("cn_a.gap_return", ">=", 0.01),
                ("cn_a.volume_ratio", ">=", 2.5),
                ("cn_a.intraday_return", ">=", 0.02),
            ],
        )
        low = by_name[VOLUME_LOW_STRATEGY_NAME]["config"]
        self.assertEqual(low["selection"]["count"], 100)
        self.assertEqual(
            [(item["factor"]["factor_id"], item["operator"], item["threshold"])
             for item in low["filters"]],
            [
                ("cn_a.volume_ratio", ">=", 1.3),
                ("cn_a.price_range_position", "<", 0.5),
                ("cn_a.intraday_close_position", ">=", 0.7),
                ("cn_a.intraday_return", ">=", 0.02),
            ],
        )
        self.assertEqual(
            low["scoring"][0]["factor"]["factor_id"],
            "cn_a.average_total_market_cap",
        )
        self.assertFalse(low["scoring"][0]["ascending"])
        self.assertEqual(len(pools), 1)
        self.assertEqual(pools[0]["name"], EXAMPLE_POOL_NAME)
        self.assertEqual(pools[0]["member_count"], 2)
        with self.assertRaisesRegex(StrategyRuntimeError, "尚未启用"):
            self.runtime.run_formal(
                by_name[EXAMPLE_STRATEGY_NAME]["id"], date(2026, 1, 2)
            )
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM strategy_runs"
            ).fetchone()[0], 0)

    def test_existing_strategy_still_gets_the_default_full_market_pool(self) -> None:
        custom_pool = self.pools.create_pool("自定义池")
        self.pools.add_member(custom_pool["id"], "600001.SH")
        self.runtime.save_config({
            "pool_id": custom_pool["id"],
            "name": "已有策略",
            "description": None,
            "filters": [],
            "scoring": [],
            "selection": {
                "method": "all_matches",
                "count": None,
                "tie_breaker": "symbol_asc",
            },
        })

        result = ensure_example_strategy(self.pools, self.runtime)
        pools = {item["name"]: item for item in self.pools.list_pools()}

        self.assertTrue(result.created)
        self.assertIn(EXAMPLE_POOL_NAME, pools)
        self.assertEqual(pools[EXAMPLE_POOL_NAME]["member_count"], 2)
        strategies = self.runtime.list_configs()
        self.assertEqual(len(strategies), 3)
        self.assertEqual(
            {item["name"] for item in strategies},
            {"已有策略", VOLUME_GAP_STRATEGY_NAME, VOLUME_LOW_STRATEGY_NAME},
        )

    def test_existing_migrated_strategy_is_never_overwritten(self) -> None:
        pool = self.pools.create_pool("已有池")
        self.pools.add_member(pool["id"], "600001.SH")
        existing = self.runtime.save_config({
            "enabled": False,
            "pool_id": pool["id"],
            "name": VOLUME_GAP_STRATEGY_NAME,
            "description": "用户已经修改",
            "filters": [],
            "scoring": [],
            "selection": {
                "method": "all_matches",
                "count": None,
                "tie_breaker": "symbol_asc",
            },
        })

        ensure_example_strategy(self.pools, self.runtime)
        loaded = self.runtime.get_config(existing["id"])

        self.assertEqual(loaded["description"], "用户已经修改")
        self.assertFalse(loaded["enabled"])
        self.assertEqual(loaded["config"]["filters"], [])
        self.assertIn(
            VOLUME_LOW_STRATEGY_NAME,
            {item["name"] for item in self.runtime.list_configs()},
        )


if __name__ == "__main__":
    unittest.main()
