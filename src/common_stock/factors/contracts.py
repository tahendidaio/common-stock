"""Stable contracts for code-defined factors; concrete factors register separately."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Mapping, Optional, Protocol, Sequence, Union

FactorScalar = Optional[Union[float, int]]

@dataclass(frozen=True)
class FactorParameterSpec:
    name: str
    value_type: str
    display_name: str | None = None
    description: str = ""
    required: bool = True
    default: object | None = None
    minimum: float | None = None
    maximum: float | None = None

@dataclass(frozen=True)
class FactorOutputMetadata:
    label: str
    value_type: str
    unit: str | None
    higher_is_better: bool | None
    field_basis: tuple[str, ...]
    available_at: str

@dataclass(frozen=True)
class FactorDefinition:
    factor_id: str
    version: int
    parameters: tuple[FactorParameterSpec, ...]
    output: FactorOutputMetadata
    description: str = ""
    lookback: str = "由参数决定"
    frequency: str = "daily"
    supported_markets: tuple[str, ...] = ()
    logic_template: str = ""
    output_description: str = ""
    output_example: str = ""

class Factor(Protocol):
    definition: FactorDefinition
    def lookback(self, params: Mapping[str, object]) -> int: ...
    def compute(self, bars: Sequence[Mapping[str, object]], params: Mapping[str, object]) -> FactorScalar: ...

class FactorRegistry:
    def __init__(self) -> None: self._items: dict[tuple[str, int], type[Factor]] = {}
    def register(self, factor_type: type[Factor]) -> None:
        definition=factor_type.definition; key=(definition.factor_id,definition.version)
        if key in self._items: raise ValueError(f"duplicate factor registration: {key}")
        if not definition.factor_id or definition.version < 1: raise ValueError("factor id/version invalid")
        self._items[key]=factor_type
    def resolve(self, factor_id: str, version: int) -> type[Factor]:
        try:return self._items[(factor_id,version)]
        except KeyError:raise ValueError(f"unknown factor: {factor_id}@{version}") from None
    def definitions(self) -> tuple[FactorDefinition, ...]:
        return tuple(t.definition for _,t in sorted(self._items.items()))

    def definitions_for_market(self, market: str) -> tuple[FactorDefinition, ...]:
        return tuple(
            definition for definition in self.definitions()
            if not definition.supported_markets or market in definition.supported_markets
        )

FACTOR_REGISTRY=FactorRegistry()
