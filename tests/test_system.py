from __future__ import annotations

from datetime import datetime, timedelta, timezone
import unittest

from common_stock.domain import CanonicalBar, CanonicalBars, DataSnapshot, Instrument
from common_stock.factors import FactorEngine, FactorSpec
from common_stock.pipeline import RunContext
from common_stock.strategy import FilterSpec, ScoreSpec, StrategyEngine, StrategySpec
from common_stock.validation import ValidationSpec


BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def instrument(symbol: str, market: str = "XTEST") -> Instrument:
    return Instrument(market, symbol, "USD")


def bars(item: Instrument, volumes: list[float], closes: list[float] | None = None) -> CanonicalBars:
    prices = closes or [10.0] * len(volumes)
    if len(volumes) != len(prices):
        raise ValueError("volumes and prices must have equal lengths")
    return CanonicalBars.from_iterable(
        item,
        (
            CanonicalBar(BASE + timedelta(days=index), price, price, price, price, volume)
            for index, (volume, price) in enumerate(zip(volumes, prices))
        ),
    )


def volume_factor() -> FactorSpec:
    return FactorSpec("vr20", "volume_ratio", {"window": 20})


def strategy(
    *, filters: tuple[FilterSpec, ...] = (), top_n: int = 10
) -> StrategySpec:
    return StrategySpec(
        factors=(volume_factor(),),
        filters=filters,
        scores=(ScoreSpec("vr20"),),
        top_n=top_n,
    )


class FactorTests(unittest.TestCase):
    def test_volume_ratio_mean_includes_current_bar(self) -> None:
        item = instrument("A")
        snapshot = DataSnapshot("inclusive", {item: bars(item, [100] * 19 + [200])})
        table = FactorEngine().compute(snapshot, BASE + timedelta(days=19), (volume_factor(),))

        self.assertAlmostEqual(table["vr20"][item], 200 / ((19 * 100 + 200) / 20))

    def test_factor_cannot_read_future_bars(self) -> None:
        item = instrument("A")
        as_of = BASE + timedelta(days=19)
        left = DataSnapshot("left", {item: bars(item, [100] * 19 + [200] + [1])})
        right = DataSnapshot("right", {item: bars(item, [100] * 19 + [200] + [9_999_999])})

        left_value = FactorEngine().compute(left, as_of, (volume_factor(),))["vr20"][item]
        right_value = FactorEngine().compute(right, as_of, (volume_factor(),))["vr20"][item]
        self.assertEqual(left_value, right_value)


class StrategyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.a, self.b, self.c = (instrument(symbol) for symbol in ("A", "B", "C"))
        self.table = {"vr20": {self.a: 1.0, self.b: 2.0, self.c: 3.0}}

    def test_percentile_filter_uses_initial_universe(self) -> None:
        result = StrategyEngine().select(
            self.table,
            strategy(filters=(FilterSpec("vr20", "percentile_rank", minimum=0.5),)),
        )

        self.assertEqual([candidate.instrument for candidate in result], [self.c, self.b])
        self.assertEqual(result[1].initial_percentiles["vr20"], 0.5)

    def test_scoring_reranks_after_all_filters(self) -> None:
        result = StrategyEngine().select(
            self.table,
            strategy(filters=(FilterSpec("vr20", "raw_value", minimum=2.0),)),
        )

        by_symbol = {candidate.instrument.symbol: candidate for candidate in result}
        self.assertEqual(by_symbol["B"].initial_percentiles["vr20"], 0.5)
        self.assertEqual(by_symbol["B"].final_percentiles["vr20"], 0.0)
        self.assertEqual(by_symbol["C"].final_percentiles["vr20"], 1.0)

    def test_ties_have_equal_scores_and_stable_instrument_key_order(self) -> None:
        table = {"vr20": {self.c: 2.0, self.a: 2.0, self.b: 2.0}}
        result = StrategyEngine().select(table, strategy(top_n=2))

        self.assertEqual([candidate.instrument.symbol for candidate in result], ["A", "B"])
        self.assertEqual(result[0].score, result[1].score)


class PipelineTests(unittest.TestCase):
    def test_same_snapshot_and_configuration_are_reproducible(self) -> None:
        us = instrument("US", "XNYS")
        hk = instrument("HK", "XHKG")
        snapshot = DataSnapshot(
            "multi-market-v1",
            {
                us: bars(us, [100] * 19 + [200, 100, 100], [10] * 20 + [11, 12]),
                hk: bars(hk, [100] * 19 + [150, 100, 100], [20] * 20 + [19, 21]),
            },
        )
        context = RunContext(
            snapshot=snapshot,
            as_of=BASE + timedelta(days=19),
            strategy=strategy(top_n=2),
            validation=ValidationSpec(future_periods=2),
        )

        first = context.execute()
        second = context.execute()

        self.assertEqual(first, second)
        self.assertEqual(first.to_json(), second.to_json())
        self.assertEqual(first.validation.stats.observed_count, 2)
        self.assertEqual(
            {row.instrument.market for row in first.validation.rows}, {"XNYS", "XHKG"}
        )


if __name__ == "__main__":
    unittest.main()
