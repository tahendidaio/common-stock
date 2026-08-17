from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Mapping, Optional

from ..domain import DataSnapshot, Instrument


@dataclass(frozen=True)
class FactorSpec:
    name: str
    kind: str
    params: Mapping[str, int | float | str] = field(default_factory=dict)
    higher_is_better: bool = True

    def __post_init__(self) -> None:
        if not self.name or not self.kind:
            raise ValueError("factor name and kind must be non-empty")
        object.__setattr__(self, "params", MappingProxyType(dict(self.params)))

    def canonical(self) -> dict[str, object]:
        return {
            "name": self.name,
            "kind": self.kind,
            "params": dict(sorted(self.params.items())),
            "higher_is_better": self.higher_is_better,
        }


FactorTable = Mapping[str, Mapping[Instrument, Optional[float]]]


class FactorEngine:
    """Computes factors against a hard ``as_of`` history boundary."""

    def compute(
        self,
        snapshot: DataSnapshot,
        as_of: datetime,
        specs: tuple[FactorSpec, ...],
        universe: tuple[Instrument, ...] | None = None,
    ) -> FactorTable:
        selected = snapshot.instruments if universe is None else tuple(sorted(set(universe)))
        unknown = set(selected).difference(snapshot.instruments)
        if unknown:
            raise ValueError(f"universe contains unknown instruments: {sorted(unknown)}")
        if len({spec.name for spec in specs}) != len(specs):
            raise ValueError("factor names must be unique")

        table: dict[str, Mapping[Instrument, float | None]] = {}
        for spec in specs:
            values = {
                instrument: self._compute_one(snapshot, instrument, as_of, spec)
                for instrument in selected
            }
            table[spec.name] = MappingProxyType(values)
        return MappingProxyType(table)

    def _compute_one(
        self,
        snapshot: DataSnapshot,
        instrument: Instrument,
        as_of: datetime,
        spec: FactorSpec,
    ) -> float | None:
        # Every factor receives history already cut at as_of. Adding a new factor here
        # cannot accidentally see validation-period bars unless it bypasses this API.
        history = snapshot.history(instrument, as_of)
        if spec.kind == "volume_ratio":
            window = int(spec.params.get("window", 20))
            if window <= 0:
                raise ValueError("volume_ratio window must be positive")
            if len(history) < window:
                return None
            current = history[-1].volume
            mean = sum(bar.volume for bar in history[-window:]) / window
            return None if mean == 0 else current / mean
        raise ValueError(f"unsupported factor kind: {spec.kind}")
