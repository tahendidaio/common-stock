from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
import math
import re
from types import MappingProxyType
from typing import Iterable, Mapping


@dataclass(frozen=True, order=True)
class Instrument:
    """Canonical security identity; symbol alone is not globally unique."""

    market: str
    symbol: str
    currency: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Z][A-Z0-9._-]{1,15}", self.market):
            raise ValueError(
                "market must be a 2-16 character uppercase market code"
            )
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,31}", self.symbol):
            raise ValueError(
                "symbol must be a 1-32 character uppercase canonical symbol"
            )
        if not re.fullmatch(r"[A-Z]{3}", self.currency):
            raise ValueError("currency must be a three-letter uppercase code")

    @property
    def key(self) -> str:
        return f"{self.market}:{self.symbol}"


@dataclass(frozen=True)
class CanonicalBar:
    """A canonical, already-adjusted bar in one instrument's local session stream."""

    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float

    def __post_init__(self) -> None:
        if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
            raise ValueError("bar timestamps must be timezone-aware")
        if not all(math.isfinite(value) for value in (self.open, self.high, self.low, self.close)):
            raise ValueError("OHLC prices must be finite")
        if not math.isfinite(self.volume):
            raise ValueError("volume must be finite")
        if min(self.open, self.high, self.low, self.close) <= 0:
            raise ValueError("OHLC prices must be positive")
        if self.volume < 0:
            raise ValueError("volume cannot be negative")
        if (
            self.low > min(self.open, self.close)
            or self.high < max(self.open, self.close)
            or self.low > self.high
        ):
            raise ValueError("OHLC values are inconsistent")


@dataclass(frozen=True)
class CanonicalBars:
    instrument: Instrument
    bars: tuple[CanonicalBar, ...]

    def __post_init__(self) -> None:
        if not self.bars:
            raise ValueError(f"{self.instrument.key} has no bars")
        timestamps = [bar.timestamp for bar in self.bars]
        if timestamps != sorted(timestamps) or len(timestamps) != len(set(timestamps)):
            raise ValueError(f"{self.instrument.key} bars must be sorted and unique")

    @classmethod
    def from_iterable(
        cls, instrument: Instrument, bars: Iterable[CanonicalBar]
    ) -> "CanonicalBars":
        return cls(instrument=instrument, bars=tuple(bars))

    def through(self, as_of: datetime) -> tuple[CanonicalBar, ...]:
        """Only information observable at ``as_of`` (the anti-lookahead boundary)."""

        return tuple(bar for bar in self.bars if bar.timestamp <= as_of)

    def after(self, as_of: datetime) -> tuple[CanonicalBar, ...]:
        """Future local trading periods, for outcome validation only."""

        return tuple(bar for bar in self.bars if bar.timestamp > as_of)


@dataclass(frozen=True)
class DataSnapshot:
    """Immutable input data. Its digest makes a run reproducible and auditable."""

    snapshot_id: str
    series: Mapping[Instrument, CanonicalBars]

    def __post_init__(self) -> None:
        if not self.snapshot_id:
            raise ValueError("snapshot_id must be non-empty")
        copied = dict(self.series)
        identities: dict[tuple[str, str], str] = {}
        for instrument, canonical in copied.items():
            if instrument != canonical.instrument:
                raise ValueError("series key and CanonicalBars.instrument differ")
            identity = (instrument.market, instrument.symbol)
            previous_currency = identities.setdefault(identity, instrument.currency)
            if previous_currency != instrument.currency:
                raise ValueError(
                    f"conflicting currencies for {instrument.market}:{instrument.symbol}"
                )
        object.__setattr__(self, "series", MappingProxyType(copied))

    @property
    def instruments(self) -> tuple[Instrument, ...]:
        return tuple(sorted(self.series))

    def history(self, instrument: Instrument, as_of: datetime) -> tuple[CanonicalBar, ...]:
        return self.series[instrument].through(as_of)

    def future(self, instrument: Instrument, as_of: datetime) -> tuple[CanonicalBar, ...]:
        return self.series[instrument].after(as_of)

    def digest(self) -> str:
        payload = {
            "snapshot_id": self.snapshot_id,
            "series": [
                {
                    "instrument": {
                        "market": instrument.market,
                        "symbol": instrument.symbol,
                        "currency": instrument.currency,
                    },
                    "bars": [
                        {
                            "timestamp": bar.timestamp.isoformat(),
                            "open": bar.open,
                            "high": bar.high,
                            "low": bar.low,
                            "close": bar.close,
                            "volume": bar.volume,
                        }
                        for bar in self.series[instrument].bars
                    ],
                }
                for instrument in self.instruments
            ],
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        return sha256(encoded).hexdigest()
