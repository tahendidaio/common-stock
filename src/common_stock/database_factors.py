"""SQLite-backed trusted Python factors with immutable versions."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from typing import Callable, Iterator, Mapping, Sequence

from .factors.contracts import (
    FactorDefinition,
    FactorOutputMetadata,
    FactorParameterSpec,
    FactorRegistry,
    FactorScalar,
)
from .instrument_catalog import InstrumentCatalog


FACTOR_ID_PATTERN = re.compile(r"[a-z][a-z0-9._-]{0,127}")
PARAMETER_NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,63}")
MAX_SOURCE_LENGTH = 65_536
MAX_LOOKBACK = 2_000


class DatabaseFactorError(ValueError):
    """Invalid definition, source code, preview, or persisted factor."""


class DatabaseFactorStore:
    """Merge built-in factors with trusted Python definitions from SQLite."""

    def __init__(
        self,
        database_path: Path | str,
        market: str,
        builtins: FactorRegistry,
    ) -> None:
        self.database_path = Path(database_path)
        self.market = market
        self.builtins = builtins
        self._type_cache: dict[tuple[str, int, str], type] = {}
        InstrumentCatalog(self.database_path).initialize()

    def definitions(self) -> tuple[FactorDefinition, ...]:
        return self.definitions_for_market(self.market)

    def definitions_for_market(self, market: str) -> tuple[FactorDefinition, ...]:
        builtins = self.builtins.definitions_for_market(market)
        if market != self.market:
            return builtins
        definitions = {
            (item.factor_id, item.version): item for item in builtins
        }
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT definition_json FROM python_factor_definitions
                   WHERE market=? AND enabled=1
                   ORDER BY factor_id,version""",
                (self.market,),
            ).fetchall()
        for row in rows:
            definition = _definition_from_json(row["definition_json"])
            definitions.setdefault(
                (definition.factor_id, definition.version), definition
            )
        return tuple(definitions[key] for key in sorted(definitions))

    def resolve(self, factor_id: str, version: int) -> type:
        try:
            return self.builtins.resolve(factor_id, version)
        except ValueError:
            pass
        with self._connection() as connection:
            row = connection.execute(
                """SELECT definition_json,source_code,source_sha256
                   FROM python_factor_definitions
                   WHERE market=? AND factor_id=? AND version=? AND enabled=1""",
                (self.market, factor_id, version),
            ).fetchone()
        if row is None:
            raise ValueError(f"unknown factor: {factor_id}@{version}")
        key = factor_id, version, str(row["source_sha256"])
        cached = self._type_cache.get(key)
        if cached is not None:
            return cached
        definition = _definition_from_json(row["definition_json"])
        factor_type = _database_factor_type(
            definition, str(row["source_code"])
        )
        self._type_cache[key] = factor_type
        return factor_type

    def publish(self, payload: object) -> dict[str, object]:
        normalized = _normalize_payload(payload)
        source_code = str(normalized.pop("source_code"))
        lookback_function, _ = _compile_source(source_code)
        factor_id = str(normalized["factor_id"])
        now = datetime.now(timezone.utc).isoformat()
        source_sha256 = hashlib.sha256(source_code.encode()).hexdigest()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            database_version = connection.execute(
                """SELECT MAX(version) FROM python_factor_definitions
                   WHERE market=? AND factor_id=?""",
                (self.market, factor_id),
            ).fetchone()[0]
            builtin_versions = [
                item.version
                for item in self.builtins.definitions_for_market(self.market)
                if item.factor_id == factor_id
            ]
            version = max(
                [0, *(builtin_versions or []), database_version or 0]
            ) + 1
            definition = _definition_from_normalized(
                normalized, market=self.market, version=version
            )
            defaults = _default_parameters(definition)
            _checked_lookback(lookback_function, defaults)
            definition_json = _definition_json(definition)
            connection.execute(
                """INSERT INTO python_factor_definitions
                   (market,factor_id,version,name,description,source_code,
                    definition_json,source_sha256,enabled,created_at)
                   VALUES (?,?,?,?,?,?,?,?,1,?)""",
                (
                    self.market, factor_id, version,
                    definition.output.label, definition.description or None,
                    source_code, definition_json, source_sha256, now,
                ),
            )
        return self.require_record(factor_id, version)

    def register_seed(
        self, payload: object, *, version: int = 1
    ) -> dict[str, object]:
        """Register one fixed SQLite factor version without overwriting it."""
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise DatabaseFactorError("seed factor version 必须是正整数")
        normalized = _normalize_payload(payload)
        source_code = str(normalized.pop("source_code"))
        lookback_function, _ = _compile_source(source_code)
        factor_id = str(normalized["factor_id"])
        definition = _definition_from_normalized(
            normalized, market=self.market, version=version
        )
        _checked_lookback(lookback_function, _default_parameters(definition))
        now = datetime.now(timezone.utc).isoformat()
        source_sha256 = hashlib.sha256(source_code.encode()).hexdigest()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """SELECT id FROM python_factor_definitions
                   WHERE market=? AND factor_id=? AND version=?""",
                (self.market, factor_id, version),
            ).fetchone()
            if existing is None:
                connection.execute(
                    """INSERT INTO python_factor_definitions
                       (market,factor_id,version,name,description,source_code,
                        definition_json,source_sha256,enabled,created_at)
                       VALUES (?,?,?,?,?,?,?,?,1,?)""",
                    (
                        self.market, factor_id, version,
                        definition.output.label, definition.description or None,
                        source_code, _definition_json(definition), source_sha256,
                        now,
                    ),
                )
        return self.require_record(factor_id, version)

    def require_record(self, factor_id: str, version: int) -> dict[str, object]:
        with self._connection() as connection:
            row = connection.execute(
                """SELECT * FROM python_factor_definitions
                   WHERE market=? AND factor_id=? AND version=?""",
                (self.market, factor_id, version),
            ).fetchone()
        if row is None:
            raise DatabaseFactorError("当前市场没有这个数据库因子版本")
        definition = _definition_from_json(row["definition_json"])
        return {
            "id": int(row["id"]),
            "market": row["market"],
            "factor_id": row["factor_id"],
            "version": int(row["version"]),
            "source_code": row["source_code"],
            "source_sha256": row["source_sha256"],
            "enabled": bool(row["enabled"]),
            "created_at": row["created_at"],
            "definition": definition,
        }

    def record_or_none(
        self, factor_id: str, version: int
    ) -> dict[str, object] | None:
        try:
            return self.require_record(factor_id, version)
        except DatabaseFactorError:
            return None

    def preview(
        self,
        payload: object,
        *,
        symbol: object,
        decision_date: object,
        params: object,
    ) -> dict[str, object]:
        normalized = _normalize_payload(payload)
        source_code = str(normalized.pop("source_code"))
        definition = _definition_from_normalized(
            normalized, market=self.market, version=1
        )
        clean_symbol = _required_string(symbol, "symbol", 1, 32)
        if not isinstance(decision_date, str):
            raise DatabaseFactorError("decision_date 必须是 YYYY-MM-DD")
        try:
            decision_day = date.fromisoformat(decision_date)
        except ValueError:
            raise DatabaseFactorError("decision_date 必须是 YYYY-MM-DD") from None
        clean_params = _parameters(definition, params)
        lookback_function, compute_function = _compile_source(source_code)
        lookback = _checked_lookback(lookback_function, clean_params)
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT a.trade_date,a.open,a.high,a.low,a.close,a.volume,
                          a.amount,a.turnover_rate,a.adjustment_factor,
                          r.pre_close,r.float_market_cap,r.total_market_cap
                   FROM adjusted_daily_bars a
                   LEFT JOIN raw_daily_bars r
                     ON r.market=a.market AND r.symbol=a.symbol
                    AND r.trade_date=a.trade_date
                   WHERE a.market=? AND a.symbol=? AND a.trade_date<=?
                   ORDER BY a.trade_date DESC LIMIT ?""",
                (self.market, clean_symbol, decision_day.isoformat(), lookback),
            ).fetchall()[::-1]
        bars = [dict(row) for row in rows]
        if not bars or bars[-1]["trade_date"] != decision_day.isoformat():
            raise DatabaseFactorError("该标的在测试日期没有行情")
        try:
            value = _factor_result(
                compute_function(tuple(dict(bar) for bar in bars), dict(clean_params))
            )
        except Exception as error:
            raise DatabaseFactorError(
                f"因子执行失败：{type(error).__name__}: {error}"
            ) from None
        return {
            "market": self.market,
            "symbol": clean_symbol,
            "decision_date": decision_day.isoformat(),
            "lookback": lookback,
            "bars_loaded": len(bars),
            "params": clean_params,
            "value": value,
        }

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(str(self.database_path), timeout=10.0)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            with connection:
                yield connection
        finally:
            connection.close()


def _database_factor_type(
    definition: FactorDefinition, source_code: str
) -> type:
    def initialize(self: object) -> None:
        lookback_function, compute_function = _compile_source(source_code)
        self._lookback_function = lookback_function
        self._compute_function = compute_function

    def lookback(self: object, params: Mapping[str, object]) -> int:
        return _checked_lookback(self._lookback_function, dict(params))

    def compute(
        self: object,
        bars: Sequence[Mapping[str, object]],
        params: Mapping[str, object],
    ) -> FactorScalar:
        try:
            return _factor_result(
                self._compute_function(
                    tuple(dict(bar) for bar in bars), dict(params)
                )
            )
        except Exception:
            # A research factor failure excludes this candidate without taking
            # down the Web process or the rest of the selection run.
            return None

    class_name = "DatabaseFactor_" + re.sub(
        r"[^A-Za-z0-9_]", "_", f"{definition.factor_id}_{definition.version}"
    )
    return type(
        class_name,
        (),
        {
            "definition": definition,
            "database_defined": True,
            "__init__": initialize,
            "lookback": lookback,
            "compute": compute,
        },
    )


def _compile_source(
    source_code: str,
) -> tuple[Callable[[Mapping[str, object]], object], Callable[..., object]]:
    if not isinstance(source_code, str) or not source_code.strip():
        raise DatabaseFactorError("Python 代码不能为空")
    if len(source_code) > MAX_SOURCE_LENGTH:
        raise DatabaseFactorError("Python 代码不能超过 65536 个字符")
    try:
        compiled = compile(source_code, "<database-factor>", "exec")
        namespace: dict[str, object] = {}
        exec(compiled, namespace)
    except Exception as error:
        raise DatabaseFactorError(
            f"Python 代码无法加载：{type(error).__name__}: {error}"
        ) from None
    lookback_function = namespace.get("lookback")
    compute_function = namespace.get("compute")
    if not callable(lookback_function) or not callable(compute_function):
        raise DatabaseFactorError("Python 代码必须定义 lookback(params) 和 compute(bars, params)")
    return lookback_function, compute_function


def _checked_lookback(
    function: Callable[[Mapping[str, object]], object],
    params: Mapping[str, object],
) -> int:
    try:
        value = function(dict(params))
    except Exception as error:
        raise DatabaseFactorError(
            f"lookback 执行失败：{type(error).__name__}: {error}"
        ) from None
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_LOOKBACK:
        raise DatabaseFactorError(f"lookback 必须是 1-{MAX_LOOKBACK} 的整数")
    return value


def _factor_result(value: object) -> FactorScalar:
    if value is None:
        return None
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise DatabaseFactorError("compute 返回值必须是数字或 None")
    number = float(value)
    if not math.isfinite(number):
        raise DatabaseFactorError("compute 返回值必须是有限数字或 None")
    return number


def _normalize_payload(payload: object) -> dict[str, object]:
    if not isinstance(payload, dict):
        raise DatabaseFactorError("因子定义必须是 JSON 对象")
    allowed = {
        "factor_id", "display_name", "description", "source_code",
        "parameters", "lookback", "input_fields", "output", "available_at",
        "logic_template", "output_description", "output_example",
    }
    if set(payload) - allowed or set(payload) != allowed:
        raise DatabaseFactorError("因子定义字段不完整或包含未知字段")
    factor_id = _required_string(payload["factor_id"], "factor_id", 1, 128)
    if FACTOR_ID_PATTERN.fullmatch(factor_id) is None:
        raise DatabaseFactorError("factor_id 格式无效")
    display_name = _required_string(payload["display_name"], "display_name", 1, 80)
    description = _optional_string(payload["description"], "description", 500)
    source_code = _required_string(
        payload["source_code"], "source_code", 1, MAX_SOURCE_LENGTH,
        strip=False,
    )
    parameters = _normalize_parameter_payload(payload["parameters"])
    lookback = _required_string(payload["lookback"], "lookback", 1, 120)
    input_fields = payload["input_fields"]
    if (
        not isinstance(input_fields, list) or len(input_fields) > 30
        or any(not isinstance(item, str) or not item.strip() or len(item.strip()) > 160 for item in input_fields)
    ):
        raise DatabaseFactorError("input_fields 必须是最多 30 个非空字段说明")
    output = payload["output"]
    if not isinstance(output, dict) or set(output) != {
        "type", "unit", "higher_is_better", "frequency"
    }:
        raise DatabaseFactorError("output 格式无效")
    if output["type"] != "number":
        raise DatabaseFactorError("当前 Python 因子只支持 number 输出")
    unit = _optional_string(output["unit"], "output.unit", 32)
    direction = output["higher_is_better"]
    if direction is not None and not isinstance(direction, bool):
        raise DatabaseFactorError("output.higher_is_better 必须是布尔值或 null")
    frequency = _required_string(output["frequency"], "output.frequency", 1, 32)
    available_at = _required_string(payload["available_at"], "available_at", 1, 80)
    logic_template = _required_string(payload["logic_template"], "logic_template", 1, 500)
    output_description = _required_string(payload["output_description"], "output_description", 1, 500)
    output_example = _required_string(payload["output_example"], "output_example", 1, 500)
    return {
        "factor_id": factor_id,
        "display_name": display_name,
        "description": description,
        "source_code": source_code,
        "parameters": parameters,
        "lookback": lookback,
        "input_fields": [item.strip() for item in input_fields],
        "output": {
            "type": "number", "unit": unit,
            "higher_is_better": direction, "frequency": frequency,
        },
        "available_at": available_at,
        "logic_template": logic_template,
        "output_description": output_description,
        "output_example": output_example,
    }


def _normalize_parameter_payload(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list) or len(value) > 20:
        raise DatabaseFactorError("parameters 必须是最多 20 项的数组")
    normalized = []
    names: set[str] = set()
    for item in value:
        if not isinstance(item, dict) or set(item) != {
            "name", "type", "display_name", "description", "required",
            "default", "minimum", "maximum",
        }:
            raise DatabaseFactorError("参数定义格式无效")
        name = _required_string(item["name"], "parameter.name", 1, 64)
        if PARAMETER_NAME_PATTERN.fullmatch(name) is None or name in names:
            raise DatabaseFactorError("参数名称格式无效或重复")
        names.add(name)
        value_type = item["type"]
        if value_type not in {"integer", "number", "string", "boolean"}:
            raise DatabaseFactorError("参数类型无效")
        display_name = _required_string(
            item["display_name"], "parameter.display_name", 1, 80
        )
        description = _optional_string(
            item["description"], "parameter.description", 300
        )
        required = item["required"]
        if not isinstance(required, bool):
            raise DatabaseFactorError("parameter.required 必须是布尔值")
        default = item["default"]
        if default is None:
            raise DatabaseFactorError("数据库因子的每个参数都必须提供默认值")
        minimum = item["minimum"]
        maximum = item["maximum"]
        if value_type not in {"integer", "number"} and (
            minimum is not None or maximum is not None
        ):
            raise DatabaseFactorError("只有数字参数可以声明最小值或最大值")
        for boundary in (minimum, maximum):
            if boundary is not None and (
                not isinstance(boundary, (int, float)) or isinstance(boundary, bool)
            ):
                raise DatabaseFactorError("参数范围必须是数字或 null")
        spec = FactorParameterSpec(
            name=name, value_type=value_type, display_name=display_name,
            description=description, required=required, default=default,
            minimum=minimum, maximum=maximum,
        )
        _validate_parameter_value(spec, default)
        if minimum is not None and maximum is not None and minimum > maximum:
            raise DatabaseFactorError("参数最小值不能大于最大值")
        normalized.append({
            "name": name, "type": value_type, "display_name": display_name,
            "description": description, "required": required, "default": default,
            "minimum": minimum, "maximum": maximum,
        })
    return normalized


def _definition_from_normalized(
    value: Mapping[str, object], *, market: str, version: int
) -> FactorDefinition:
    parameters = tuple(
        FactorParameterSpec(
            name=item["name"], value_type=item["type"],
            display_name=item["display_name"], description=item["description"],
            required=item["required"], default=item["default"],
            minimum=item["minimum"], maximum=item["maximum"],
        )
        for item in value["parameters"]
    )
    output = value["output"]
    return FactorDefinition(
        factor_id=str(value["factor_id"]), version=version,
        parameters=parameters,
        output=FactorOutputMetadata(
            label=str(value["display_name"]), value_type=str(output["type"]),
            unit=output["unit"], higher_is_better=output["higher_is_better"],
            field_basis=tuple(value["input_fields"]),
            available_at=str(value["available_at"]),
        ),
        description=str(value["description"] or ""),
        lookback=str(value["lookback"]), frequency=str(output["frequency"]),
        supported_markets=(market,),
        logic_template=str(value["logic_template"]),
        output_description=str(value["output_description"]),
        output_example=str(value["output_example"]),
    )


def _definition_json(definition: FactorDefinition) -> str:
    value = {
        "factor_id": definition.factor_id,
        "version": definition.version,
        "parameters": [
            {
                "name": item.name, "value_type": item.value_type,
                "display_name": item.display_name,
                "description": item.description, "required": item.required,
                "default": item.default, "minimum": item.minimum,
                "maximum": item.maximum,
            }
            for item in definition.parameters
        ],
        "output": {
            "label": definition.output.label,
            "value_type": definition.output.value_type,
            "unit": definition.output.unit,
            "higher_is_better": definition.output.higher_is_better,
            "field_basis": list(definition.output.field_basis),
            "available_at": definition.output.available_at,
        },
        "description": definition.description,
        "lookback": definition.lookback,
        "frequency": definition.frequency,
        "supported_markets": list(definition.supported_markets),
        "logic_template": definition.logic_template,
        "output_description": definition.output_description,
        "output_example": definition.output_example,
    }
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _definition_from_json(value: str) -> FactorDefinition:
    try:
        item = json.loads(value)
        parameters = tuple(
            FactorParameterSpec(**parameter) for parameter in item["parameters"]
        )
        output = FactorOutputMetadata(
            label=item["output"]["label"],
            value_type=item["output"]["value_type"],
            unit=item["output"]["unit"],
            higher_is_better=item["output"]["higher_is_better"],
            field_basis=tuple(item["output"]["field_basis"]),
            available_at=item["output"]["available_at"],
        )
        return FactorDefinition(
            factor_id=item["factor_id"], version=item["version"],
            parameters=parameters, output=output,
            description=item["description"], lookback=item["lookback"],
            frequency=item["frequency"],
            supported_markets=tuple(item["supported_markets"]),
            logic_template=item["logic_template"],
            output_description=item["output_description"],
            output_example=item["output_example"],
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        raise DatabaseFactorError("数据库因子元数据损坏") from None


def _default_parameters(definition: FactorDefinition) -> dict[str, object]:
    return {item.name: item.default for item in definition.parameters}


def _parameters(
    definition: FactorDefinition, value: object
) -> dict[str, object]:
    if not isinstance(value, dict):
        raise DatabaseFactorError("测试参数必须是 JSON 对象")
    specs = {item.name: item for item in definition.parameters}
    if set(value) - set(specs):
        raise DatabaseFactorError("测试参数包含未知字段")
    result = _default_parameters(definition)
    result.update(value)
    for name, spec in specs.items():
        _validate_parameter_value(spec, result[name])
    return result


def _validate_parameter_value(
    parameter: FactorParameterSpec, value: object
) -> None:
    expected = {
        "integer": int,
        "number": (int, float),
        "string": str,
        "boolean": bool,
    }[parameter.value_type]
    if isinstance(value, bool) != (parameter.value_type == "boolean") or not isinstance(value, expected):
        raise DatabaseFactorError(f"参数 {parameter.name} 类型错误")
    if parameter.minimum is not None and float(value) < parameter.minimum:
        raise DatabaseFactorError(f"参数 {parameter.name} 小于最小值")
    if parameter.maximum is not None and float(value) > parameter.maximum:
        raise DatabaseFactorError(f"参数 {parameter.name} 大于最大值")


def _required_string(
    value: object, name: str, minimum: int, maximum: int, *, strip: bool = True
) -> str:
    if not isinstance(value, str):
        raise DatabaseFactorError(f"{name} 必须是字符串")
    result = value.strip() if strip else value
    if not minimum <= len(result) <= maximum:
        raise DatabaseFactorError(f"{name} 长度必须为 {minimum}-{maximum}")
    return result


def _optional_string(value: object, name: str, maximum: int) -> str:
    if value in (None, ""):
        return ""
    return _required_string(value, name, 1, maximum)
