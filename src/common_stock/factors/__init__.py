"""Factor domain: legacy snapshot engine plus the new code registry contract."""
from .legacy import FactorEngine, FactorSpec, FactorTable
from .contracts import (
    FACTOR_REGISTRY, Factor, FactorDefinition, FactorOutputMetadata,
    FactorParameterSpec, FactorRegistry, FactorScalar,
)

__all__ = [
    "FACTOR_REGISTRY", "Factor", "FactorDefinition", "FactorEngine",
    "FactorOutputMetadata", "FactorParameterSpec", "FactorRegistry",
    "FactorScalar", "FactorSpec", "FactorTable",
]
