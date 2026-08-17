"""Typed, versioned strategy configuration shared by all run modes."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Literal, Mapping, Protocol

from ..factors.contracts import FactorRegistry


@dataclass(frozen=True)
class FactorRef:
    factor_id: str
    factor_version: int
    params: Mapping[str, object]

    @property
    def key(self) -> tuple[str, int, str]:
        import json
        return self.factor_id, self.factor_version, json.dumps(self.params, sort_keys=True)


@dataclass(frozen=True)
class FilterSpec:
    factor: FactorRef
    method: Literal["raw", "percentile", "pct", "rank"]
    operator: Literal[">", ">=", "<", "<=", "==", "!="]
    threshold: float
    ascending: bool = True
    scope: Literal["initial_pool"] = "initial_pool"


@dataclass(frozen=True)
class ScoringSpec:
    factor: FactorRef
    weight: float
    ascending: bool = True
    scope: Literal["post_filter"] = "post_filter"


@dataclass(frozen=True)
class SelectionSpec:
    method: Literal["fixed_count", "all_matches"]
    count: int | None
    tie_breaker: Literal["symbol_asc"] = "symbol_asc"


@dataclass(frozen=True)
class StrategyDefinition:
    market: str
    pool_id: int
    name: str
    description: str | None
    filters: tuple[FilterSpec, ...]
    scoring: tuple[ScoringSpec, ...]
    selection: SelectionSpec

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class StrategyRunContext:
    market: str
    strategy_id: int | None
    strategy_version: int | None
    decision_date: date
    data_as_of: date
    run_kind: Literal["formal", "test"]


class MarketStrategyProcessor(Protocol):
    market: str
    def prepare(self, context: StrategyRunContext, definition: StrategyDefinition) -> object: ...


class StrategyConfigRepository(Protocol):
    database_path: Path
    def save(self, definition: StrategyDefinition) -> int: ...
    def load(self, strategy_id: int, market: str) -> StrategyDefinition: ...


def parse_strategy_definition(
    value: object, *, market: str, registry: FactorRegistry
) -> StrategyDefinition:
    if not isinstance(value, dict):
        raise ValueError("策略配置必须是 JSON 对象")
    allowed = {"market", "pool_id", "name", "description", "filters", "scoring", "selection"}
    if set(value) - allowed:
        raise ValueError("策略配置包含未知字段")
    if "market" in value and value["market"] != market:
        raise ValueError("策略配置市场与当前服务不一致")
    pool_id = _positive_int(value.get("pool_id"), "pool_id")
    name = value.get("name")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
        raise ValueError("策略名称须为 1–80 个字符")
    description = value.get("description")
    if description in (None, ""):
        description = None
    elif not isinstance(description, str) or len(description) > 500:
        raise ValueError("策略说明最多 500 个字符")
    filters = tuple(_parse_filter(item, registry) for item in _list(value.get("filters", []), "filters"))
    scoring = tuple(_parse_scoring(item, registry) for item in _list(value.get("scoring", []), "scoring"))
    selection_value = value.get("selection", {"method": "fixed_count", "count": 10})
    if not isinstance(selection_value, dict) or set(selection_value) - {"method", "count", "tie_breaker"}:
        raise ValueError("selection 格式无效")
    method = selection_value.get("method", "fixed_count")
    if method not in {"fixed_count", "all_matches"}:
        raise ValueError("selection.method 只支持 fixed_count 或 all_matches")
    count = None
    if method == "fixed_count":
        count = _positive_int(selection_value.get("count"), "selection.count")
        if count > 1000:
            raise ValueError("selection.count 不能超过 1000")
    elif selection_value.get("count") is not None:
        raise ValueError("all_matches 不接受 selection.count")
    if selection_value.get("tie_breaker", "symbol_asc") != "symbol_asc":
        raise ValueError("当前只支持 symbol_asc 稳定并列排序")
    return StrategyDefinition(
        market, pool_id, name.strip(), description, filters, scoring,
        SelectionSpec(method, count),
    )


def _factor_ref(value: object, registry: FactorRegistry) -> FactorRef:
    if not isinstance(value, dict) or set(value) - {"factor_id", "factor_version", "params"}:
        raise ValueError("factor 引用格式无效")
    factor_id = value.get("factor_id")
    version = value.get("factor_version", 1)
    params = value.get("params", {})
    if not isinstance(factor_id, str) or not factor_id:
        raise ValueError("factor_id 不能为空")
    if not isinstance(version, int) or isinstance(version, bool):
        raise ValueError("factor_version 必须是整数")
    if not isinstance(params, dict):
        raise ValueError("factor params 必须是对象")
    factor_type = registry.resolve(factor_id, version)
    definition = factor_type.definition
    expected = {parameter.name: parameter for parameter in definition.parameters}
    if set(params) - set(expected):
        raise ValueError(f"{factor_id} 包含未知参数")
    normalized = dict(params)
    python_types = {"integer": int, "number": (int, float), "string": str, "boolean": bool}
    for parameter in expected.values():
        if parameter.required and parameter.name not in params and parameter.default is None:
            raise ValueError(f"{factor_id} 缺少参数 {parameter.name}")
        if parameter.name not in normalized and parameter.default is not None:
            normalized[parameter.name] = parameter.default
        if parameter.name not in normalized:
            continue
        expected_type = python_types.get(parameter.value_type)
        if expected_type is None:
            raise ValueError(f"{factor_id} 参数契约类型无效")
        parameter_value = normalized[parameter.name]
        if isinstance(parameter_value, bool) != (parameter.value_type == "boolean") or not isinstance(parameter_value, expected_type):
            raise ValueError(f"{factor_id} 参数 {parameter.name} 类型错误")
        if parameter.minimum is not None and float(parameter_value) < parameter.minimum:
            raise ValueError(f"{factor_id} 参数 {parameter.name} 小于最小值")
        if parameter.maximum is not None and float(parameter_value) > parameter.maximum:
            raise ValueError(f"{factor_id} 参数 {parameter.name} 大于最大值")
    return FactorRef(factor_id, version, normalized)


def _parse_filter(value: object, registry: FactorRegistry) -> FilterSpec:
    if not isinstance(value, dict) or set(value) - {"factor", "method", "operator", "threshold", "ascending", "scope"}:
        raise ValueError("filter 格式无效")
    method = value.get("method", "raw")
    operator = value.get("operator")
    if method not in {"raw", "percentile", "pct", "rank"} or operator not in {">", ">=", "<", "<=", "==", "!="}:
        raise ValueError("filter method/operator 无效")
    if value.get("scope", "initial_pool") != "initial_pool":
        raise ValueError("filter scope 必须是 initial_pool")
    threshold = value.get("threshold")
    if not isinstance(threshold, (int, float)) or isinstance(threshold, bool):
        raise ValueError("filter threshold 必须是数字")
    return FilterSpec(_factor_ref(value.get("factor"), registry), method, operator, float(threshold), bool(value.get("ascending", True)))


def _parse_scoring(value: object, registry: FactorRegistry) -> ScoringSpec:
    if not isinstance(value, dict) or set(value) - {"factor", "weight", "ascending", "scope"}:
        raise ValueError("scoring 格式无效")
    if value.get("scope", "post_filter") != "post_filter":
        raise ValueError("scoring scope 必须是 post_filter")
    weight = value.get("weight")
    if not isinstance(weight, (int, float)) or isinstance(weight, bool) or weight <= 0:
        raise ValueError("scoring weight 必须大于 0")
    return ScoringSpec(_factor_ref(value.get("factor"), registry), float(weight), bool(value.get("ascending", True)))


def _list(value: object, name: str) -> list[object]:
    if not isinstance(value, list):
        raise ValueError(f"{name} 必须是数组")
    return value


def _positive_int(value: object, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError(f"{name} 必须是正整数")
    return value
