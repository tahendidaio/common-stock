from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime
from hashlib import sha256
import json

from .domain import DataSnapshot, Instrument
from .factors import FactorEngine
from .strategy import Candidate, StrategyEngine, StrategySpec
from .validation import ValidationResult, ValidationSpec, Validator


@dataclass(frozen=True)
class RunArtifact:
    run_id: str
    snapshot_id: str
    snapshot_digest: str
    as_of: datetime
    initial_universe: tuple[Instrument, ...]
    candidates: tuple[Candidate, ...]
    validation: ValidationResult

    def to_dict(self) -> dict[str, object]:
        return _jsonable(self)  # type: ignore[return-value]

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, indent=2)


@dataclass(frozen=True)
class RunContext:
    snapshot: DataSnapshot
    as_of: datetime
    strategy: StrategySpec
    validation: ValidationSpec
    universe: tuple[Instrument, ...] | None = None

    def execute(self) -> RunArtifact:
        universe = self.snapshot.instruments if self.universe is None else tuple(sorted(set(self.universe)))
        factor_table = FactorEngine().compute(
            self.snapshot, self.as_of, self.strategy.factors, universe
        )
        candidates = StrategyEngine().select(factor_table, self.strategy)
        result = Validator().validate(
            self.snapshot, self.as_of, candidates, self.validation
        )
        digest = self.snapshot.digest()
        identity = {
            "snapshot_digest": digest,
            "as_of": self.as_of.isoformat(),
            "strategy": self.strategy.canonical(),
            "validation": self.validation.canonical(),
            "universe": [instrument.key for instrument in universe],
        }
        run_id = sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:16]
        return RunArtifact(
            run_id=run_id,
            snapshot_id=self.snapshot.snapshot_id,
            snapshot_digest=digest,
            as_of=self.as_of,
            initial_universe=universe,
            candidates=candidates,
            validation=result,
        )


def _jsonable(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _jsonable(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value
