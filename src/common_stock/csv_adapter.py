from __future__ import annotations

import csv
from datetime import datetime
import math
from pathlib import Path
from typing import TextIO, Union

from .domain import CanonicalBar, CanonicalBars, DataSnapshot, Instrument


REQUIRED_COLUMNS = (
    "market",
    "symbol",
    "currency",
    "timestamp",
    "open",
    "high",
    "low",
    "close",
    "volume",
)


class CSVDataError(ValueError):
    """A CSV schema or row error with source and line context."""


class CSVDataAdapter:
    """Strict adapter from canonical daily OHLCV CSV to a DataSnapshot."""

    def load(
        self, path: Union[str, Path], snapshot_id: str | None = None
    ) -> DataSnapshot:
        source = Path(path)
        if not source.is_file():
            raise CSVDataError(f"CSV file does not exist: {source}")
        with source.open("r", encoding="utf-8-sig", newline="") as handle:
            return self.load_stream(
                handle,
                source_name=str(source),
                snapshot_id=snapshot_id or f"csv:{source.name}",
            )

    def load_stream(
        self, handle: TextIO, *, source_name: str, snapshot_id: str
    ) -> DataSnapshot:
        reader = csv.DictReader(handle)
        self._validate_header(reader.fieldnames, source_name)

        grouped: dict[Instrument, list[CanonicalBar]] = {}
        canonical_currencies: dict[tuple[str, str], str] = {}
        previous_timestamp: dict[Instrument, datetime] = {}
        row_count = 0
        for line_number, row in enumerate(reader, start=2):
            row_count += 1
            try:
                if None in row:
                    raise ValueError("row has more fields than the header")
                instrument = Instrument(
                    self._required(row, "market"),
                    self._required(row, "symbol"),
                    self._required(row, "currency"),
                )
                identity = (instrument.market, instrument.symbol)
                known_currency = canonical_currencies.setdefault(identity, instrument.currency)
                if known_currency != instrument.currency:
                    raise ValueError(
                        f"currency conflicts with earlier rows for {instrument.key}"
                    )

                timestamp = self._timestamp(self._required(row, "timestamp"))
                prior = previous_timestamp.get(instrument)
                if prior is not None and timestamp <= prior:
                    detail = "duplicate" if timestamp == prior else "out of order"
                    raise ValueError(
                        f"timestamp is {detail}; rows for each instrument must increase strictly"
                    )

                values = {
                    name: self._finite_number(self._required(row, name), name)
                    for name in ("open", "high", "low", "close", "volume")
                }
                bar = CanonicalBar(timestamp=timestamp, **values)
            except ValueError as error:
                raise CSVDataError(f"{source_name}: row {line_number}: {error}") from error

            grouped.setdefault(instrument, []).append(bar)
            previous_timestamp[instrument] = timestamp

        if row_count == 0:
            raise CSVDataError(f"{source_name}: CSV contains no data rows")

        return DataSnapshot(
            snapshot_id=snapshot_id,
            series={
                instrument: CanonicalBars.from_iterable(instrument, bars)
                for instrument, bars in grouped.items()
            },
        )

    @staticmethod
    def dump_stream(snapshot: DataSnapshot, handle: TextIO) -> None:
        """Write a snapshot in the exact schema accepted by ``load_stream``."""

        writer = csv.DictWriter(handle, fieldnames=REQUIRED_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for instrument in snapshot.instruments:
            for bar in snapshot.series[instrument].bars:
                writer.writerow(
                    {
                        "market": instrument.market,
                        "symbol": instrument.symbol,
                        "currency": instrument.currency,
                        "timestamp": bar.timestamp.isoformat(),
                        "open": bar.open,
                        "high": bar.high,
                        "low": bar.low,
                        "close": bar.close,
                        "volume": bar.volume,
                    }
                )

    @staticmethod
    def _validate_header(fieldnames: list[str] | None, source_name: str) -> None:
        if fieldnames is None:
            raise CSVDataError(f"{source_name}: missing CSV header")
        if len(fieldnames) != len(set(fieldnames)):
            raise CSVDataError(f"{source_name}: duplicate CSV columns")
        missing = set(REQUIRED_COLUMNS).difference(fieldnames)
        unexpected = set(fieldnames).difference(REQUIRED_COLUMNS)
        if missing or unexpected:
            parts = []
            if missing:
                parts.append(f"missing columns: {', '.join(sorted(missing))}")
            if unexpected:
                parts.append(f"unexpected columns: {', '.join(sorted(unexpected))}")
            raise CSVDataError(f"{source_name}: {'; '.join(parts)}")

    @staticmethod
    def _required(row: dict[str, str | None], name: str) -> str:
        value = row.get(name)
        if value is None or not value.strip():
            raise ValueError(f"{name} is required")
        if value != value.strip():
            raise ValueError(f"{name} must not contain surrounding whitespace")
        return value

    @staticmethod
    def _timestamp(value: str) -> datetime:
        normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
        try:
            timestamp = datetime.fromisoformat(normalized)
        except ValueError as error:
            raise ValueError("timestamp must be an ISO 8601 datetime") from error
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("timestamp must include a UTC offset or Z")
        return timestamp

    @staticmethod
    def _finite_number(value: str, name: str) -> float:
        try:
            number = float(value)
        except ValueError as error:
            raise ValueError(f"{name} must be numeric") from error
        if not math.isfinite(number):
            raise ValueError(f"{name} must be finite")
        return number
