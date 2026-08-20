from __future__ import annotations

from copy import deepcopy
from datetime import date
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from common_stock.instrument_catalog import InstrumentCatalog
from common_stock.stock_pool import ManualStockPoolStore
from common_stock.strategies.runtime import StrategyRuntime, StrategyRuntimeError


class StrategyRuntimeTests(unittest.TestCase):
    dates = (
        "2026-01-02", "2026-01-05", "2026-01-06",
        "2026-01-07", "2026-01-08", "2026-01-09",
    )

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "strategy.sqlite"
        catalog = InstrumentCatalog(self.database)
        catalog.initialize()
        catalog.create("CN_A", "600001.SH", "甲公司", "CNY")
        catalog.create("CN_A", "600002.SH", "乙公司", "CNY")
        pools = ManualStockPoolStore(self.database, "CN_A")
        self.pool = pools.create_pool("研究池")
        pools.add_member(self.pool["id"], "600001.SH")
        pools.add_member(self.pool["id"], "600002.SH")
        self._insert_bars(
            "600001.SH",
            closes=(9.0, 9.5, 10.0, 11.0, 9.0, 12.0),
            amounts=(100.0, 100.0, 300.0, 100.0, 100.0, 100.0),
        )
        self._insert_bars(
            "600002.SH",
            closes=(20.0,) * 6,
            amounts=(100.0,) * 6,
        )
        self.runtime = StrategyRuntime(self.database, "CN_A")
        self.config = {
            "pool_id": self.pool["id"],
            "name": "成交额放量",
            "description": "测试 point-in-time 选股",
            "filters": [{
                "factor": {
                    "factor_id": "cn_a.amount_ratio",
                    "factor_version": 1,
                    "params": {"period": 2},
                },
                "method": "raw",
                "operator": ">",
                "threshold": 1.4,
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
        self.saved = self.runtime.save_config(self.config)

    def _insert_bars(
        self, symbol: str, *, closes: tuple[float, ...], amounts: tuple[float, ...]
    ) -> None:
        with sqlite3.connect(self.database) as connection:
            connection.executemany(
                """INSERT INTO adjusted_daily_bars
                   (market,symbol,trade_date,open,high,low,close,volume,
                    source,adjustment,snapshot_id,fetched_at,volume_basis,
                    amount,turnover_rate,adjustment_factor)
                   VALUES ('CN_A',?,?,?,?,?,?,1000,'fixture','qfq','fixture',
                           '2026-01-10T00:00:00+00:00','raw_shares',?,NULL,1)""",
                [
                    (symbol, day, close, close, close, close, amount)
                    for day, close, amount in zip(self.dates, closes, amounts)
                ],
            )

    def test_single_day_selection_is_point_in_time_and_can_be_ephemeral(self) -> None:
        decision_day = date(2026, 1, 6)
        first = self.runtime.run_test(self.config, decision_day, persist=False)
        with sqlite3.connect(self.database) as connection:
            connection.execute(
                """UPDATE adjusted_daily_bars SET amount=999999
                   WHERE market='CN_A' AND symbol='600002.SH'
                     AND trade_date>'2026-01-06'"""
            )
        second = self.runtime.run_test(self.config, decision_day, persist=False)

        selected = [
            item["symbol"] for item in first["candidates"] if item["selected"]
        ]
        self.assertEqual(selected, ["600001.SH"])
        self.assertEqual(first["funnel"], {
            "initial": 2, "eligible": 2, "passed": 1, "selected": 1,
        })
        self.assertIsNone(first["id"])
        self.assertEqual(first["candidates"], second["candidates"])
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM strategy_runs"
            ).fetchone()[0], 0)

    def test_migrated_cn_a_factors_read_one_history_and_rank_by_raw_market_cap(self) -> None:
        with sqlite3.connect(self.database) as connection:
            connection.executemany(
                """UPDATE adjusted_daily_bars
                   SET open=?,high=?,low=?,close=?,volume=?
                   WHERE market='CN_A' AND symbol=? AND trade_date=?""",
                [
                    (9.5, 12.0, 8.0, 9.5, 100.0, "600001.SH", "2026-01-05"),
                    (9.7, 10.0, 9.6, 9.9, 400.0, "600001.SH", "2026-01-06"),
                    (20.0, 50.0, 10.0, 20.0, 100.0, "600002.SH", "2026-01-05"),
                    (20.4, 21.0, 20.4, 20.9, 400.0, "600002.SH", "2026-01-06"),
                ],
            )
            connection.executemany(
                """INSERT INTO raw_daily_bars
                   (market,symbol,trade_date,open,high,low,close,volume,source,
                    adjustment,snapshot_id,fetched_at,volume_basis,total_market_cap)
                   VALUES ('CN_A',?,?,?,?,?,?,?,'fixture','raw','fixture',
                           '2026-01-10T00:00:00+00:00','raw_shares',?)""",
                [
                    ("600001.SH", "2026-01-05", 9.5, 12.0, 8.0, 9.5, 100.0, 2_000.0),
                    ("600001.SH", "2026-01-06", 9.7, 10.0, 9.6, 9.9, 400.0, 2_000.0),
                    ("600002.SH", "2026-01-05", 20.0, 50.0, 10.0, 20.0, 100.0, 1_000.0),
                    ("600002.SH", "2026-01-06", 20.4, 21.0, 20.4, 20.9, 400.0, 1_000.0),
                ],
            )
        config = {
            "pool_id": self.pool["id"],
            "name": "迁移策略综合因子",
            "description": None,
            "filters": [
                self._factor_filter("cn_a.gap_return", {}, ">=", 0.01),
                self._factor_filter(
                    "cn_a.volume_ratio", {"period": 2}, ">=", 1.3
                ),
                self._factor_filter(
                    "cn_a.price_range_position", {"period": 2}, "<", 0.5
                ),
                self._factor_filter(
                    "cn_a.intraday_close_position", {}, ">=", 0.7
                ),
                self._factor_filter(
                    "cn_a.intraday_return", {}, ">=", 0.02
                ),
            ],
            "scoring": [{
                "factor": {
                    "factor_id": "cn_a.average_total_market_cap",
                    "factor_version": 1,
                    "params": {"period": 2},
                },
                "weight": 1,
                "ascending": False,
                "scope": "post_filter",
            }],
            "selection": {
                "method": "fixed_count",
                "count": 1,
                "tie_breaker": "symbol_asc",
            },
        }

        result = self.runtime.run_test(
            config, date(2026, 1, 6), persist=False
        )

        self.assertEqual(result["funnel"], {
            "initial": 2, "eligible": 2, "passed": 2, "selected": 1,
        })
        self.assertEqual(
            [item["symbol"] for item in result["candidates"] if item["selected"]],
            ["600001.SH"],
        )

    @staticmethod
    def _factor_filter(
        factor_id: str, params: dict[str, object], operator: str, threshold: float
    ) -> dict[str, object]:
        return {
            "factor": {
                "factor_id": factor_id,
                "factor_version": 1,
                "params": params,
            },
            "method": "raw",
            "operator": operator,
            "threshold": threshold,
            "ascending": True,
            "scope": "initial_pool",
        }

    def test_multi_period_backrun_returns_local_future_bars_without_persisting(self) -> None:
        result = self.runtime.validate(
            decision_dates=(date(2026, 1, 6),),
            holding_period=2,
            holding_periods=(1, 2),
            strategy_id=self.saved["id"],
            persist=False,
        )

        self.assertIsNone(result["id"])
        self.assertFalse(result["persisted"])
        self.assertEqual(result["holding_periods"], [1, 2])
        self.assertEqual(result["period_stats"]["1"]["count"], 1)
        self.assertAlmostEqual(result["period_stats"]["1"]["mean"], 0.1)
        self.assertAlmostEqual(result["period_stats"]["2"]["mean"], -0.1)
        observation = result["observations"][0]
        self.assertEqual((observation["symbol"], observation["name"]), (
            "600001.SH", "甲公司",
        ))
        self.assertEqual(set(observation["returns"]), {"1", "2"})
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM strategy_validations"
            ).fetchone()[0], 0)

    def test_saved_backrun_round_trips_periods_factors_and_history(self) -> None:
        created = self.runtime.validate(
            decision_dates=(date(2026, 1, 6),),
            holding_period=2,
            holding_periods=(1, 2),
            strategy_id=self.saved["id"],
            persist=True,
        )
        loaded = self.runtime.get_validation(created["id"])
        history = self.runtime.validation_factor_history(
            created["id"], "600001.SH", date(2026, 1, 5), date(2026, 1, 7)
        )

        self.assertTrue(created["persisted"])
        self.assertEqual(loaded["holding_periods"], [1, 2])
        self.assertEqual(loaded["period_stats"], created["period_stats"])
        self.assertTrue(loaded["observations"][0]["factor_values"])
        self.assertEqual(history["symbol"], "600001.SH")
        self.assertEqual(len(history["factors"]), 1)
        self.assertEqual(set(history["values"]), {
            "2026-01-05", "2026-01-06", "2026-01-07",
        })

    def test_date_range_reserves_the_largest_future_period(self) -> None:
        dates = self.runtime.decision_dates_in_range(
            self.pool["id"], date(2026, 1, 2), date(2026, 1, 9), 2
        )

        self.assertEqual(dates, tuple(date.fromisoformat(value) for value in self.dates[:4]))

    def test_daily_selection_summary_only_reads_formal_runs(self) -> None:
        decision_day = date(2026, 1, 6)
        self.runtime.run_test(
            self.config, decision_day, persist=True,
            strategy_id=self.saved["id"],
        )
        formal = self.runtime.run_formal(self.saved["id"], decision_day)

        summary = self.runtime.daily_selection_summary(limit=1)

        self.assertEqual(summary["date"], "2026-01-06")
        self.assertEqual(summary["dates"], ["2026-01-06"])
        self.assertEqual(summary["run_id"], formal["id"])
        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["results"][0]["symbol"], "600001.SH")
        self.assertEqual(summary["results"][0]["name"], "甲公司")
        self.assertAlmostEqual(summary["results"][0]["change_pct"], 5.26315789)
        self.assertEqual(summary["strategies"][0]["selected_count"], 1)

    def test_daily_selection_dates_follow_the_selected_strategy_and_latest_run(self) -> None:
        earlier = self.runtime.run_formal(self.saved["id"], date(2026, 1, 5))
        self.runtime.run_formal(self.saved["id"], date(2026, 1, 6))
        latest = self.runtime.run_formal(self.saved["id"], date(2026, 1, 6))
        second_config = deepcopy(self.config)
        second_config["name"] = "第二个策略"
        second = self.runtime.save_config(second_config)
        self.runtime.run_formal(second["id"], date(2026, 1, 7))

        summary = self.runtime.daily_selection_summary(
            strategy_id=self.saved["id"], limit=1
        )
        older = self.runtime.daily_selection_summary(
            strategy_id=self.saved["id"], decision_date=date(2026, 1, 5), limit=1
        )

        self.assertEqual(summary["dates"], ["2026-01-06", "2026-01-05"])
        self.assertEqual(
            [item["date"] for item in summary["date_options"]],
            ["2026-01-06", "2026-01-05"],
        )
        self.assertEqual(summary["run_id"], latest["id"])
        self.assertEqual(older["run_id"], earlier["id"])
        self.assertEqual(older["total"], 0)

    def test_disabled_strategy_blocks_formal_run_but_allows_research(self) -> None:
        disabled_payload = deepcopy(self.config)
        disabled_payload["enabled"] = False
        disabled = self.runtime.save_config(disabled_payload, self.saved["id"])

        self.assertFalse(disabled["enabled"])
        with self.assertRaisesRegex(StrategyRuntimeError, "尚未启用"):
            self.runtime.run_formal(disabled["id"], date(2026, 1, 6))
        test_run = self.runtime.run_test(
            disabled["config"], date(2026, 1, 6), persist=False,
            strategy_id=disabled["id"],
        )
        self.assertEqual(test_run["funnel"]["selected"], 1)

        enabled_payload = deepcopy(disabled["config"])
        enabled_payload["enabled"] = True
        enabled = self.runtime.save_config(enabled_payload, disabled["id"])
        self.assertTrue(enabled["enabled"])
        self.assertIsNotNone(
            self.runtime.run_formal(enabled["id"], date(2026, 1, 6))["id"]
        )

    def test_enabled_state_can_toggle_without_rewriting_strategy_version(self) -> None:
        original_version = self.saved["version"]

        disabled = self.runtime.set_enabled(self.saved["id"], False)
        enabled = self.runtime.set_enabled(self.saved["id"], True)

        self.assertFalse(disabled["enabled"])
        self.assertEqual(disabled["version"], original_version)
        self.assertTrue(enabled["enabled"])
        self.assertEqual(enabled["version"], original_version)
        with self.assertRaisesRegex(StrategyRuntimeError, "没有这个策略"):
            self.runtime.set_enabled(999_999, True)

    def test_runtime_closes_each_sqlite_connection(self) -> None:
        real_connect = sqlite3.connect
        opened: list[sqlite3.Connection] = []

        def tracking_connect(*args, **kwargs):
            connection = real_connect(*args, **kwargs)
            opened.append(connection)
            return connection

        try:
            with patch(
                "common_stock.strategies.runtime.sqlite3.connect",
                side_effect=tracking_connect,
            ):
                self.runtime.list_configs()
            self.assertGreaterEqual(len(opened), 1)
            for connection in opened:
                with self.assertRaises(sqlite3.ProgrammingError):
                    connection.execute("SELECT 1")
        finally:
            for connection in opened:
                connection.close()


if __name__ == "__main__":
    unittest.main()
