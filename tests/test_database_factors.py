from __future__ import annotations

from datetime import date
from pathlib import Path
import sqlite3
import tempfile
import unittest

from common_stock.database_factors import DatabaseFactorError, DatabaseFactorStore
from common_stock.factor_seed import (
    AMOUNT_RATIO_SEED,
    AMOUNT_RATIO_SOURCE,
    register_seed_factors,
)
from common_stock.factors import FACTOR_REGISTRY
from common_stock.instrument_catalog import InstrumentCatalog
from common_stock.stock_pool import ManualStockPoolStore
from common_stock.strategies.runtime import StrategyRuntime


SOURCE = '''def lookback(params):
    return int(params["period"])


def compute(bars, params):
    period = int(params["period"])
    if len(bars) < period:
        return None
    return sum(float(bar["close"]) for bar in bars[-period:]) / period
'''


def definition_payload(
    *, factor_id: str = "cn_a.database_mean", source_code: str = SOURCE
) -> dict[str, object]:
    return {
        "factor_id": factor_id,
        "display_name": "数据库均价",
        "description": "页面发布的 Python 因子",
        "source_code": source_code,
        "parameters": [{
            "name": "period",
            "type": "integer",
            "display_name": "周期",
            "description": "最近交易日数量",
            "required": False,
            "default": 2,
            "minimum": 1,
            "maximum": 500,
        }],
        "lookback": "最近 period 个交易日",
        "input_fields": ["adjusted_daily_bars.close[qfq]"],
        "output": {
            "type": "number",
            "unit": "CNY",
            "higher_is_better": True,
            "frequency": "daily",
        },
        "available_at": "session_close",
        "logic_template": "最近 {period} 个交易日收盘均价",
        "output_description": "输出窗口均价。",
        "output_example": "period=2 时输出两日均价。",
    }


class DatabaseFactorStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "factors.sqlite"
        catalog = InstrumentCatalog(self.database)
        catalog.initialize()
        catalog.create("CN_A", "600001.SH", "甲公司", "CNY")
        catalog.create("CN_A", "600002.SH", "乙公司", "CNY")
        pools = ManualStockPoolStore(self.database, "CN_A")
        self.pool = pools.create_pool("研究池")
        pools.ensure_all_market_members(self.pool["id"])
        self._insert_bars("600001.SH", (10.0, 12.0, 16.0))
        self._insert_bars("600002.SH", (20.0, 20.0, 20.0))
        self.store = DatabaseFactorStore(
            self.database, "CN_A", FACTOR_REGISTRY
        )
        register_seed_factors(self.store)

    def _insert_bars(self, symbol: str, closes: tuple[float, ...]) -> None:
        dates = ("2026-01-02", "2026-01-05", "2026-01-06")
        with sqlite3.connect(self.database) as connection:
            connection.executemany(
                """INSERT INTO adjusted_daily_bars
                   (market,symbol,trade_date,open,high,low,close,volume,
                    source,adjustment,snapshot_id,fetched_at,volume_basis,
                    amount,turnover_rate,adjustment_factor)
                   VALUES ('CN_A',?,?,?,?,?,?,1000,'fixture','qfq','fixture',
                           '2026-01-10T00:00:00+00:00','raw_shares',100,NULL,1)""",
                [
                    (symbol, day, close, close, close, close)
                    for day, close in zip(dates, closes)
                ],
            )

    def test_publish_creates_immutable_versions_and_resolves_immediately(self) -> None:
        first = self.store.publish(definition_payload())
        second_payload = definition_payload()
        second_payload["display_name"] = "数据库均价 V2"
        second = self.store.publish(second_payload)

        self.assertEqual((first["version"], second["version"]), (1, 2))
        self.assertEqual(
            self.store.require_record("cn_a.database_mean", 1)["source_code"],
            SOURCE,
        )
        definitions = {
            (item.factor_id, item.version): item
            for item in self.store.definitions_for_market("CN_A")
        }
        self.assertIn(("cn_a.amount_ratio", 1), definitions)
        self.assertTrue(
            self.store.resolve("cn_a.amount_ratio", 1).database_defined
        )
        self.assertEqual(
            definitions[("cn_a.database_mean", 2)].output.label,
            "数据库均价 V2",
        )
        factor = self.store.resolve("cn_a.database_mean", 1)()
        self.assertEqual(
            factor.compute(({"close": 10}, {"close": 14}), {"period": 2}),
            12.0,
        )

    def test_seed_registration_is_idempotent_and_versions_remain_immutable(self) -> None:
        first = self.store.register_seed(AMOUNT_RATIO_SEED, version=1)
        second = self.store.register_seed(AMOUNT_RATIO_SEED, version=1)
        saved = self.store.publish(
            definition_payload(factor_id="cn_a.amount_ratio")
        )

        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["source_code"], AMOUNT_RATIO_SOURCE)
        self.assertEqual(saved["version"], 2)
        self.assertTrue(
            self.store.resolve("cn_a.amount_ratio", 1).database_defined
        )
        self.assertTrue(
            self.store.resolve("cn_a.amount_ratio", 2).database_defined
        )

    def test_seed_factor_uses_database_source_and_is_market_scoped(self) -> None:
        factor = self.store.resolve("cn_a.amount_ratio", 1)()
        value = factor.compute(
            ({"amount": 100.0}, {"amount": 300.0}), {"period": 2}
        )
        us_store = DatabaseFactorStore(self.database, "US", FACTOR_REGISTRY)

        self.assertEqual(value, 1.5)
        self.assertEqual(register_seed_factors(us_store), ())
        with self.assertRaisesRegex(ValueError, "unknown factor"):
            us_store.resolve("cn_a.amount_ratio", 1)

    def test_preview_uses_real_bars_and_parameter_defaults(self) -> None:
        result = self.store.preview(
            definition_payload(),
            symbol="600001.SH",
            decision_date="2026-01-06",
            params={},
        )

        self.assertEqual(result["lookback"], 2)
        self.assertEqual(result["bars_loaded"], 2)
        self.assertEqual(result["params"], {"period": 2})
        self.assertEqual(result["value"], 14.0)

    def test_strategy_can_use_published_factor_without_restart(self) -> None:
        record = self.store.publish(definition_payload())
        runtime = StrategyRuntime(
            self.database, "CN_A", registry=self.store
        )
        config = {
            "pool_id": self.pool["id"],
            "name": "数据库因子策略",
            "description": None,
            "filters": [{
                "factor": {
                    "factor_id": record["factor_id"],
                    "factor_version": record["version"],
                    "params": {"period": 2},
                },
                "method": "raw",
                "operator": "<",
                "threshold": 18,
                "ascending": True,
                "scope": "initial_pool",
            }],
            "scoring": [],
            "selection": {
                "method": "all_matches",
                "count": None,
                "tie_breaker": "symbol_asc",
            },
        }

        saved = runtime.save_config(config)
        result = runtime.run_test(config, date(2026, 1, 6), persist=False)

        self.assertEqual(saved["config"]["filters"][0]["factor"]["factor_id"],
                         "cn_a.database_mean")
        self.assertEqual(
            [item["symbol"] for item in result["candidates"] if item["selected"]],
            ["600001.SH"],
        )

    def test_invalid_source_and_results_are_rejected(self) -> None:
        with self.assertRaisesRegex(DatabaseFactorError, "无法加载"):
            self.store.publish(definition_payload(source_code="def broken("))
        with self.assertRaisesRegex(DatabaseFactorError, "必须定义"):
            self.store.publish(definition_payload(source_code="value = 1"))
        with self.assertRaisesRegex(DatabaseFactorError, "1-2000"):
            self.store.publish(definition_payload(
                source_code="def lookback(params):\n    return 2001\n\ndef compute(bars, params):\n    return 1\n"
            ))
        with self.assertRaisesRegex(DatabaseFactorError, "数字或 None"):
            self.store.preview(
                definition_payload(source_code=(
                    "def lookback(params):\n    return 1\n\n"
                    "def compute(bars, params):\n    return 'bad'\n"
                )),
                symbol="600001.SH",
                decision_date="2026-01-06",
                params={"period": 1},
            )
        non_numeric_range = definition_payload()
        non_numeric_range["parameters"] = [{
            "name": "label", "type": "string", "display_name": "标签",
            "description": "文本参数", "required": False, "default": "A",
            "minimum": 1, "maximum": 3,
        }]
        with self.assertRaisesRegex(DatabaseFactorError, "只有数字参数"):
            self.store.publish(non_numeric_range)

    def test_runtime_exception_only_excludes_that_candidate(self) -> None:
        source = (
            "def lookback(params):\n    return 1\n\n"
            "def compute(bars, params):\n"
            "    if bars[-1]['close'] < 18:\n        raise RuntimeError('bad')\n"
            "    return bars[-1]['close']\n"
        )
        record = self.store.publish(
            definition_payload(source_code=source)
        )
        factor = self.store.resolve(record["factor_id"], record["version"])()

        self.assertIsNone(factor.compute(({"close": 16},), {"period": 1}))
        self.assertEqual(factor.compute(({"close": 20},), {"period": 1}), 20.0)


if __name__ == "__main__":
    unittest.main()
