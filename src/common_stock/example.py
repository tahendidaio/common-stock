from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .domain import CanonicalBar, CanonicalBars, DataSnapshot, Instrument
from .factors import FactorSpec
from .pipeline import RunContext
from .strategy import FilterSpec, ScoreSpec, StrategySpec
from .validation import ValidationSpec


def _series(
    instrument: Instrument,
    start: datetime,
    volumes: list[float],
    closes: list[float],
) -> CanonicalBars:
    bars = []
    if len(volumes) != len(closes):
        raise ValueError("volumes and closes must have equal lengths")
    for index, (volume, close) in enumerate(zip(volumes, closes)):
        timestamp = start + timedelta(days=index)
        bars.append(
            CanonicalBar(
                timestamp=timestamp,
                open=close,
                high=close,
                low=close,
                close=close,
                volume=volume,
            )
        )
    return CanonicalBars.from_iterable(instrument, bars)


def build_demo() -> RunContext:
    shanghai = Instrument("XSHG", "600000", "CNY")
    new_york = Instrument("XNYS", "ACME", "USD")
    start = datetime(2026, 1, 1, 8, tzinfo=timezone.utc)
    series = {
        shanghai: _series(
            shanghai,
            start,
            [100] * 19 + [260] + [120] * 3,
            [10] * 20 + [10.2, 10.5, 10.4],
        ),
        new_york: _series(
            new_york,
            start + timedelta(hours=8),
            [100] * 19 + [180] + [110] * 3,
            [20] * 20 + [19.8, 20.2, 20.6],
        ),
    }
    snapshot = DataSnapshot("synthetic-v1", series)
    strategy = StrategySpec(
        factors=(FactorSpec("volume_ratio_20d", "volume_ratio", {"window": 20}),),
        filters=(
            FilterSpec("volume_ratio_20d", "percentile_rank", minimum=0.0),
        ),
        scores=(ScoreSpec("volume_ratio_20d", weight=1.0),),
        top_n=2,
    )
    # This instant is after both markets' 20th synthetic bars. Each instrument's
    # subsequent observations are counted as its own future trading periods.
    as_of = start + timedelta(days=19, hours=8)
    return RunContext(snapshot, as_of, strategy, ValidationSpec(future_periods=2))


def main() -> None:
    print(build_demo().execute().to_json())


if __name__ == "__main__":
    main()
