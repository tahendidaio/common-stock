from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from common_stock.metadata_enrichment import EnrichmentStatus
from common_stock.seed_catalog import SeedSyncResult
from common_stock.web import InstrumentWebApplication
from common_stock.snapshot_import import EXPECTED_HEADER
from common_stock.strategy_seed import (
    EXAMPLE_STRATEGY_NAME,
    VOLUME_GAP_STRATEGY_NAME,
    VOLUME_LOW_STRATEGY_NAME,
)


def database_factor_payload() -> dict[str, object]:
    return {
        "factor_id": "cn_a.web_factor",
        "display_name": "页面测试因子",
        "description": "从 Web 接口发布",
        "source_code": (
            "def lookback(params):\n    return 2\n\n"
            "def compute(bars, params):\n"
            "    return sum(float(bar['close']) for bar in bars[-2:]) / 2\n"
        ),
        "parameters": [],
        "lookback": "最近 2 个交易日",
        "input_fields": ["adjusted_daily_bars.close[qfq]"],
        "output": {
            "type": "number", "unit": "CNY",
            "higher_is_better": True, "frequency": "daily",
        },
        "available_at": "session_close",
        "logic_template": "最近两日平均收盘价",
        "output_description": "输出两日均价。",
        "output_example": "10 与 12 输出 11。",
    }


class InstrumentWebApplicationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "web.sqlite"
        drive_environment = {
            "COMMON_STOCK_CN_A_CACHE_DIR": str(
                Path(self.temporary.name) / "drive-cache"
            ),
        }
        with patch.dict("os.environ", drive_environment):
            with patch(
                "common_stock.google_drive_sync.LOCAL_PUBLIC_DATA_CONFIG_FILE",
                Path(self.temporary.name) / "missing-local-public-data.json",
            ), patch(
                "common_stock.web.sync_market_seed",
                return_value=SeedSyncResult(total=0, created=0, existing=0),
            ), patch(
                "common_stock.web.start_metadata_enrichment",
                side_effect=lambda catalog, market: EnrichmentStatus(market),
            ):
                self.application = InstrumentWebApplication(
                    self.database, "CN_A"
                )
        self.addCleanup(self._wait_for_drive_probe)
        self.application.catalog.create(
            "CN_A", "600001.SH", "甲公司", "CNY", source="manual"
        )
        with sqlite3.connect(self.database) as connection:
            connection.executemany(
                """INSERT INTO adjusted_daily_bars
                   (market,symbol,trade_date,open,high,low,close,volume,
                    source,adjustment,snapshot_id,fetched_at,volume_basis,
                    amount,turnover_rate,adjustment_factor)
                   VALUES ('CN_A','600001.SH',?,?,?,?,?,1000,'fixture','qfq',
                           'fixture','2026-01-10T00:00:00+00:00',
                           'raw_shares',?,NULL,1)""",
                [
                    ("2026-01-02", 10, 10, 10, 10, 100_000_000),
                    ("2026-01-05", 11, 11, 11, 11, 200_000_000),
                    ("2026-01-06", 12, 12, 12, 12, 300_000_000),
                ],
            )

    def _wait_for_drive_probe(self) -> None:
        deadline = time.monotonic() + 2.0
        while self.application._drive_probe_running and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_workspace_summary_and_market_page_are_real_and_paginated(self) -> None:
        self.application.stock_pools.create_pool("观察池")

        summary = self.application.workspace_summary("")
        market = self.application.query_market_daily(
            "symbol=600001.SH&limit=2&offset=0&order=desc"
        )

        self.assertEqual(summary["instrument_count"], 1)
        self.assertEqual(summary["pool_count"], 2)
        seeded_strategies = self.application.list_strategies("")["items"]
        self.assertEqual(len(seeded_strategies), 3)
        strategies_by_name = {
            item["name"]: item for item in seeded_strategies
        }
        self.assertEqual(set(strategies_by_name), {
            EXAMPLE_STRATEGY_NAME,
            VOLUME_GAP_STRATEGY_NAME,
            VOLUME_LOW_STRATEGY_NAME,
        })
        self.assertFalse(strategies_by_name[EXAMPLE_STRATEGY_NAME]["enabled"])
        self.assertTrue(strategies_by_name[VOLUME_GAP_STRATEGY_NAME]["enabled"])
        self.assertTrue(strategies_by_name[VOLUME_LOW_STRATEGY_NAME]["enabled"])
        self.assertEqual(summary["latest_trade_date"], "2026-01-06")
        self.assertEqual(summary["sync_state"], "not_configured")
        sync = self.application.data_sync.snapshot()
        self.assertEqual(sync["source_key"], "cn_a_google_drive")
        self.assertFalse(sync["source_requires_file_selection"])
        self.assertEqual(summary["local_data_end_date"], "2026-01-06")
        self.assertIn(
            summary["remote_check_status"],
            {"missing_credentials", "checking"},
        )
        self.assertEqual((market["count"], market["total"], market["has_more"]), (
            2, 3, True,
        ))
        self.assertEqual(market["order"], "desc")
        self.assertEqual(market["bars"][0]["trade_date"], "2026-01-06")
        self.assertEqual(
            market["display_spec"]["default_lower_metric_key"], "raw_amount"
        )

    def test_instrument_suggestions_match_partial_symbol_and_name(self) -> None:
        self.application.catalog.create(
            "CN_A", "600002.SH", "乙公司", "CNY", source="manual"
        )

        by_symbol = self.application.instrument_suggestions("q=600&limit=1")
        by_name = self.application.instrument_suggestions("q=%E4%B9%99")

        self.assertEqual(by_symbol["count"], 2)
        self.assertEqual(by_symbol["items"], [
            {"symbol": "600001.SH", "name": "甲公司"}
        ])
        self.assertEqual(by_name["items"], [
            {"symbol": "600002.SH", "name": "乙公司"}
        ])
        with self.assertRaisesRegex(ValueError, "只接受 q 和 limit"):
            self.application.instrument_suggestions("q=600&market=US")

    def test_manual_pool_members_api_supports_server_side_pagination(self) -> None:
        self.application.catalog.create(
            "CN_A", "600002.SH", "乙公司", "CNY", source="manual"
        )
        pool = self.application.stock_pools.create_pool("分页池")
        self.application.stock_pools.ensure_all_market_members(pool["id"])

        first = self.application.manual_pool_view(
            str(pool["id"]), "limit=1&offset=0"
        )
        second = self.application.manual_pool_view(
            str(pool["id"]), "limit=1&offset=1"
        )

        self.assertEqual(first["member_total"], 2)
        self.assertEqual(len(first["members"]), 1)
        self.assertTrue(first["member_has_more"])
        self.assertEqual(second["member_offset"], 1)
        self.assertFalse(second["member_has_more"])
        with self.assertRaisesRegex(ValueError, "q、limit 和 offset"):
            self.application.manual_pool_view(str(pool["id"]), "market=US")

    def test_strategy_enabled_toggle_requires_a_boolean_only_payload(self) -> None:
        strategy = next(
            item for item in self.application.list_strategies("")["items"]
            if item["name"] == EXAMPLE_STRATEGY_NAME
        )

        enabled = self.application.set_strategy_enabled(
            strategy["id"], {"enabled": True}
        )

        self.assertTrue(enabled["enabled"])
        self.assertEqual(enabled["version"], strategy["version"])
        with self.assertRaisesRegex(ValueError, "布尔值 enabled"):
            self.application.set_strategy_enabled(
                strategy["id"], {"enabled": 1}
            )

    def test_factor_api_is_market_scoped_and_uses_registry_metadata(self) -> None:
        factors = self.application.list_factors("")
        detail = self.application.factor_detail("cn_a.amount_ratio", 1, "")

        self.assertEqual(factors["count"], 7)
        self.assertEqual(
            {item["display_name"] for item in factors["items"]},
            {
                "成交额量比", "平均总市值", "跳空涨跌幅", "日内 K 线位置",
                "日内涨跌幅", "价格区间位置", "成交量量比",
            },
        )
        self.assertEqual(detail["item"]["parameters"][0]["name"], "period")
        self.assertEqual(detail["item"]["output"]["unit"], "ratio")
        with self.assertRaisesRegex(ValueError, "不接受查询参数"):
            self.application.list_factors("market=US")
        with self.assertRaisesRegex(ValueError, "没有这个因子版本"):
            self.application.factor_detail("cn_a.missing", 1, "")

    def test_factor_api_publishes_tests_and_lists_database_python(self) -> None:
        definition = database_factor_payload()

        saved = self.application.save_factor(definition)
        tested = self.application.test_factor({
            "definition": definition,
            "symbol": "600001.SH",
            "decision_date": "2026-01-06",
            "params": {},
        })
        detail = self.application.factor_detail("cn_a.web_factor", 1, "")
        listed = self.application.list_factors("")

        self.assertEqual(saved["item"]["version"], 1)
        self.assertEqual(tested["result"]["value"], 11.5)
        self.assertEqual(listed["count"], 8)
        self.assertEqual(detail["item"]["source_type"], "database_python")
        self.assertTrue(detail["item"]["editable"])
        self.assertIn("def compute", detail["item"]["source_code"])

    def test_request_boundaries_reject_market_switching_and_sync_parameters(self) -> None:
        with self.assertRaisesRegex(ValueError, "固定市场"):
            self.application.query("market=US")
        with self.assertRaisesRegex(ValueError, "不支持的参数"):
            self.application.query_market_daily(
                "symbol=600001.SH&market=US"
            )
        with self.assertRaisesRegex(ValueError, "source=remote 或 source=local"):
            self.application.start_data_sync({"path": "/tmp/snapshot"})
        with self.assertRaisesRegex(ValueError, "未配置公开数据地址"):
            self.application.start_data_sync({})

        fallback = Path(self.temporary.name) / "fallback"
        fallback.mkdir()
        (fallback / "sh600002.csv").write_text(
            "数据说明\n"
            + ",".join(EXPECTED_HEADER)
            + "\n"
            + "sh600002,乙公司,2026-01-06,10,11,9,10,9,100,1000,10000,20000\n",
            encoding="gb18030",
        )
        state = self.application.configure_snapshot_directory(str(fallback))
        self.assertTrue(state["fallback_active"])
        self.assertTrue(state["source_configured"])
        self.assertEqual(state["state"], "idle")
        with patch.object(
            self.application.data_sync, "start", return_value=True
        ) as start:
            self.assertTrue(
                self.application.start_data_sync({"source": "local"})
            )
        start.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
