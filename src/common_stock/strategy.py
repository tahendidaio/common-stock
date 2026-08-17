from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal, Mapping

from .domain import Instrument
from .factors import FactorSpec, FactorTable


FilterMode = Literal["raw_value", "percentile_rank"]


@dataclass(frozen=True)
class FilterSpec:
    factor: str
    mode: FilterMode
    minimum: float | None = None
    maximum: float | None = None

    def __post_init__(self) -> None:
        if self.mode not in ("raw_value", "percentile_rank"):
            raise ValueError(f"unsupported filter mode: {self.mode}")
        if self.minimum is None and self.maximum is None:
            raise ValueError("filter must set minimum and/or maximum")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("filter minimum cannot exceed maximum")

    def canonical(self) -> dict[str, object]:
        return {
            "factor": self.factor,
            "mode": self.mode,
            "minimum": self.minimum,
            "maximum": self.maximum,
        }


@dataclass(frozen=True)
class ScoreSpec:
    factor: str
    weight: float = 1.0

    def __post_init__(self) -> None:
        if self.weight < 0:
            raise ValueError("score weight cannot be negative")

    def canonical(self) -> dict[str, object]:
        return {"factor": self.factor, "weight": self.weight}


@dataclass(frozen=True)
class StrategySpec:
    factors: tuple[FactorSpec, ...]
    filters: tuple[FilterSpec, ...]
    scores: tuple[ScoreSpec, ...]
    top_n: int

    def __post_init__(self) -> None:
        names = {factor.name for factor in self.factors}
        if len(names) != len(self.factors):
            raise ValueError("factor names must be unique")
        referenced = {item.factor for item in (*self.filters, *self.scores)}
        if not referenced.issubset(names):
            raise ValueError(f"unknown factors referenced: {sorted(referenced - names)}")
        if not self.scores or sum(score.weight for score in self.scores) <= 0:
            raise ValueError("at least one positive score weight is required")
        if self.top_n <= 0:
            raise ValueError("top_n must be positive")

    def canonical(self) -> dict[str, object]:
        return {
            "factors": [factor.canonical() for factor in self.factors],
            "filters": [item.canonical() for item in self.filters],
            "scores": [item.canonical() for item in self.scores],
            "top_n": self.top_n,
        }


@dataclass(frozen=True)
class Candidate:
    instrument: Instrument
    rank: int
    score: float
    factor_values: Mapping[str, float]
    initial_percentiles: Mapping[str, float]
    final_percentiles: Mapping[str, float]

    def __post_init__(self) -> None:
        object.__setattr__(self, "factor_values", MappingProxyType(dict(self.factor_values)))
        object.__setattr__(self, "initial_percentiles", MappingProxyType(dict(self.initial_percentiles)))
        object.__setattr__(self, "final_percentiles", MappingProxyType(dict(self.final_percentiles)))


def percentile_ranks(
    values: Mapping[Instrument, float], higher_is_better: bool
) -> Mapping[Instrument, float]:
    """Inclusive 0..1 average-tie ranks; 1 is always the most desirable value."""

    if not values:
        return MappingProxyType({})
    ordered_values = sorted(set(values.values()), reverse=not higher_is_better)
    # Average positional ranks make ties equal. Singleton universes score 1.0.
    positions: dict[float, list[int]] = {value: [] for value in ordered_values}
    for position, (_, value) in enumerate(
        sorted(values.items(), key=lambda item: (item[1], item[0]), reverse=not higher_is_better)
    ):
        positions[value].append(position)
    denominator = len(values) - 1
    result = {
        instrument: (
            1.0
            if denominator == 0
            else sum(positions[value]) / len(positions[value]) / denominator
        )
        for instrument, value in values.items()
    }
    return MappingProxyType(result)


class StrategyEngine:
    def select(self, table: FactorTable, spec: StrategySpec) -> tuple[Candidate, ...]:
        directions = {factor.name: factor.higher_is_better for factor in spec.factors}
        initial_universe = tuple(
            sorted(
                instrument
                for instrument in next(iter(table.values()), {})
                if all(table[name].get(instrument) is not None for name in directions)
            )
        )
        raw = {
            name: {instrument: float(table[name][instrument]) for instrument in initial_universe}
            for name in directions
        }
        initial_pct = {
            name: percentile_ranks(values, directions[name]) for name, values in raw.items()
        }

        survivors = tuple(
            instrument
            for instrument in initial_universe
            if all(self._passes(item, instrument, raw, initial_pct) for item in spec.filters)
        )
        # Compatibility rule: filters use initial-universe ranks; scoring starts fresh
        # after all filters have passed.
        final_pct = {
            name: percentile_ranks(
                {instrument: raw[name][instrument] for instrument in survivors}, directions[name]
            )
            for name in directions
        }
        total_weight = sum(score.weight for score in spec.scores)
        scored = [
            (
                sum(item.weight * final_pct[item.factor][instrument] for item in spec.scores)
                / total_weight,
                instrument,
            )
            for instrument in survivors
        ]
        scored.sort(key=lambda item: (-item[0], item[1].key))
        return tuple(
            Candidate(
                instrument=instrument,
                rank=index,
                score=score,
                factor_values={name: raw[name][instrument] for name in directions},
                initial_percentiles={name: initial_pct[name][instrument] for name in directions},
                final_percentiles={name: final_pct[name][instrument] for name in directions},
            )
            for index, (score, instrument) in enumerate(scored[: spec.top_n], start=1)
        )

    @staticmethod
    def _passes(
        item: FilterSpec,
        instrument: Instrument,
        raw: Mapping[str, Mapping[Instrument, float]],
        initial_pct: Mapping[str, Mapping[Instrument, float]],
    ) -> bool:
        value = raw[item.factor][instrument] if item.mode == "raw_value" else initial_pct[item.factor][instrument]
        return (item.minimum is None or value >= item.minimum) and (
            item.maximum is None or value <= item.maximum
        )
