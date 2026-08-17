"""A small, deterministic multi-market screening validation toolkit."""

from .domain import CanonicalBar, CanonicalBars, DataSnapshot, Instrument
from .csv_adapter import CSVDataAdapter, CSVDataError
from .factors import FactorEngine, FactorSpec
from .instrument_catalog import (
    CatalogSyncResult,
    InstrumentAlreadyExistsError,
    InstrumentCatalog,
    InstrumentCatalogError,
    InstrumentEntry,
)
from .pipeline import RunArtifact, RunContext
from .strategy import FilterSpec, ScoreSpec, StrategyEngine, StrategySpec
from .validation import ValidationSpec, Validator

__all__ = [
    "CanonicalBar",
    "CanonicalBars",
    "DataSnapshot",
    "CSVDataAdapter",
    "CSVDataError",
    "FactorEngine",
    "FactorSpec",
    "CatalogSyncResult",
    "FilterSpec",
    "Instrument",
    "InstrumentAlreadyExistsError",
    "InstrumentCatalog",
    "InstrumentCatalogError",
    "InstrumentEntry",
    "RunArtifact",
    "RunContext",
    "ScoreSpec",
    "StrategyEngine",
    "StrategySpec",
    "ValidationSpec",
    "Validator",
]
