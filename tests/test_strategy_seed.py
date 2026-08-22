from __future__ import annotations

from datetime import date
from pathlib import Path
import sqlite3
import tempfile
import unittest

from common_stock.database_factors import DatabaseFactorStore
from common_stock.factor_seed import register_seed_factors
from common_stock.factors import FACTOR_REGISTRY
from common_stock.instrument_catalog import InstrumentCatalog
from common_stock.stock_pool import ManualStockPoolStore
from common_stock.strategies.runtime import StrategyRuntime, StrategyRuntimeError
from common_stock.strategy_seed import (
    EXAMPLE_POOL_NAME,
    EXAMPLE_STRATEGY_NAME,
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
        factor_store = DatabaseFactorStore(
            self.database, "CN_A", FACTOR_REGISTRY
        )
        register_seed_factors(factor_store)
        self.runtime = StrategyRuntime(
            self.database, "CN_A", registry=factor_store
        )

    def test_empty_market_gets_one_disabled_idempotent_example(self) -> None:
        first = ensure_example_strategy(self.pools, self.runtime)
        second = ensure_example_strategy(self.pools, self.runtime)
        strategies = self.runtime.list_configs()
        pools = self.pools.list_pools()

        self.assertTrue(first.created)
        self.assertFalse(second.created)
        self.assertEqual(len(strategies), 1)
        self.assertEqual(strategies[0]["name"], EXAMPLE_STRATEGY_NAME)
        self.assertFalse(strategies[0]["enabled"])
        self.assertEqual(len(pools), 1)
        self.assertEqual(pools[0]["name"], EXAMPLE_POOL_NAME)
        self.assertEqual(pools[0]["member_count"], 2)
        with self.assertRaisesRegex(StrategyRuntimeError, "尚未启用"):
            self.runtime.run_formal(strategies[0]["id"], date(2026, 1, 2))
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

        self.assertFalse(result.created)
        self.assertIn(EXAMPLE_POOL_NAME, pools)
        self.assertEqual(pools[EXAMPLE_POOL_NAME]["member_count"], 2)
        self.assertEqual(len(self.runtime.list_configs()), 1)


if __name__ == "__main__":
    unittest.main()
