"""Factor domain: legacy snapshot engine plus the new code registry contract."""
from .legacy import FactorEngine, FactorSpec, FactorTable
from .contracts import (
    FACTOR_REGISTRY, Factor, FactorDefinition, FactorOutputMetadata,
    FactorParameterSpec, FactorRegistry, FactorScalar,
)
from .cn_a_amount_ratio import CnAAmountRatioFactor
from .cn_a_price_volume import (
    CnAAverageTotalMarketCapFactor,
    CnAGapReturnFactor,
    CnAIntradayClosePositionFactor,
    CnAIntradayReturnFactor,
    CnAPriceRangePositionFactor,
    CnAVolumeRatioFactor,
)

__all__ = [
    "FACTOR_REGISTRY", "Factor", "FactorDefinition", "FactorEngine",
    "FactorOutputMetadata", "FactorParameterSpec", "FactorRegistry",
    "FactorScalar", "FactorSpec", "FactorTable", "CnAAmountRatioFactor",
    "CnAAverageTotalMarketCapFactor", "CnAGapReturnFactor",
    "CnAIntradayClosePositionFactor", "CnAIntradayReturnFactor",
    "CnAPriceRangePositionFactor", "CnAVolumeRatioFactor",
]
