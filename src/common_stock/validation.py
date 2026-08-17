from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from statistics import mean, median

from .domain import DataSnapshot, Instrument
from .strategy import Candidate


@dataclass(frozen=True)
class ValidationSpec:
    future_periods: int

    def __post_init__(self) -> None:
        if self.future_periods <= 0:
            raise ValueError("future_periods must be positive")

    def canonical(self) -> dict[str, int]:
        return {"future_periods": self.future_periods}


@dataclass(frozen=True)
class ValidatedCandidate:
    instrument: Instrument
    candidate_rank: int
    entry_close: float | None
    exit_close: float | None
    future_return: float | None
    status: str


@dataclass(frozen=True)
class ValidationStats:
    candidate_count: int
    observed_count: int
    missing_count: int
    mean_return: float | None
    median_return: float | None
    hit_rate: float | None


@dataclass(frozen=True)
class ValidationResult:
    rows: tuple[ValidatedCandidate, ...]
    stats: ValidationStats


class Validator:
    """Measures outcomes; this is deliberately not an order or portfolio simulator."""

    def validate(
        self,
        snapshot: DataSnapshot,
        as_of: datetime,
        candidates: tuple[Candidate, ...],
        spec: ValidationSpec,
    ) -> ValidationResult:
        rows: list[ValidatedCandidate] = []
        for candidate in candidates:
            history = snapshot.history(candidate.instrument, as_of)
            future = snapshot.future(candidate.instrument, as_of)
            if not history:
                rows.append(
                    ValidatedCandidate(candidate.instrument, candidate.rank, None, None, None, "no_entry_bar")
                )
                continue
            if len(future) < spec.future_periods:
                rows.append(
                    ValidatedCandidate(
                        candidate.instrument,
                        candidate.rank,
                        history[-1].close,
                        None,
                        None,
                        "insufficient_future_periods",
                    )
                )
                continue
            entry = history[-1].close
            exit_price = future[spec.future_periods - 1].close
            rows.append(
                ValidatedCandidate(
                    candidate.instrument,
                    candidate.rank,
                    entry,
                    exit_price,
                    exit_price / entry - 1.0,
                    "observed",
                )
            )

        returns = [row.future_return for row in rows if row.future_return is not None]
        stats = ValidationStats(
            candidate_count=len(rows),
            observed_count=len(returns),
            missing_count=len(rows) - len(returns),
            mean_return=mean(returns) if returns else None,
            median_return=median(returns) if returns else None,
            hit_rate=(sum(value > 0 for value in returns) / len(returns)) if returns else None,
        )
        return ValidationResult(rows=tuple(rows), stats=stats)
