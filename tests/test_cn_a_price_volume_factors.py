from __future__ import annotations

import unittest

from common_stock.factors import (
    CnAAverageTotalMarketCapFactor,
    CnAGapReturnFactor,
    CnAIntradayClosePositionFactor,
    CnAIntradayReturnFactor,
    CnAPriceRangePositionFactor,
    CnAVolumeRatioFactor,
    FACTOR_REGISTRY,
)


class CnAPriceVolumeFactorTests(unittest.TestCase):
    def test_migrated_factor_math_matches_stock_definitions(self) -> None:
        bars = [
            {
                "open": 9.5, "high": 12.0, "low": 8.0, "close": 10.0,
                "volume": 100.0, "total_market_cap": 1_000.0,
            },
            {
                "open": 10.2, "high": 11.0, "low": 9.0, "close": 10.8,
                "volume": 400.0, "total_market_cap": 1_200.0,
            },
        ]

        self.assertAlmostEqual(CnAGapReturnFactor().compute(bars, {}), 0.02)
        self.assertAlmostEqual(
            CnAVolumeRatioFactor().compute(bars, {"period": 2}), 1.6
        )
        self.assertAlmostEqual(
            CnAIntradayReturnFactor().compute(bars[-1:], {}),
            10.8 / 10.2 - 1,
        )
        self.assertAlmostEqual(
            CnAPriceRangePositionFactor().compute(bars, {"period": 2}),
            (10.8 - 8.0) / (12.0 - 8.0),
        )
        self.assertAlmostEqual(
            CnAIntradayClosePositionFactor().compute(bars[-1:], {}), 0.9
        )
        self.assertAlmostEqual(
            CnAAverageTotalMarketCapFactor().compute(bars, {"period": 2}),
            1_100.0,
        )

    def test_missing_history_or_source_value_is_not_silently_imputed(self) -> None:
        bar = {
            "open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0,
            "volume": 0.0, "total_market_cap": None,
        }

        self.assertIsNone(CnAGapReturnFactor().compute([bar], {}))
        self.assertIsNone(
            CnAVolumeRatioFactor().compute([bar], {"period": 1})
        )
        self.assertIsNone(
            CnAAverageTotalMarketCapFactor().compute([bar], {"period": 1})
        )
        self.assertEqual(
            CnAPriceRangePositionFactor().compute([bar], {"period": 1}), 0.5
        )
        self.assertEqual(CnAIntradayClosePositionFactor().compute([bar], {}), 0.5)

    def test_all_migrated_factors_are_registered_for_cn_a_only(self) -> None:
        expected = {
            "cn_a.gap_return",
            "cn_a.volume_ratio",
            "cn_a.intraday_return",
            "cn_a.price_range_position",
            "cn_a.intraday_close_position",
            "cn_a.average_total_market_cap",
        }

        self.assertTrue(expected.issubset({
            item.factor_id
            for item in FACTOR_REGISTRY.definitions_for_market("CN_A")
        }))
        self.assertTrue(expected.isdisjoint({
            item.factor_id
            for item in FACTOR_REGISTRY.definitions_for_market("US")
        }))


if __name__ == "__main__":
    unittest.main()
