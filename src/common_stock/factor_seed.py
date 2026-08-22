"""Versioned SQLite factors required by the starter research workspace."""
from __future__ import annotations

from .database_factors import DatabaseFactorStore


AMOUNT_RATIO_FACTOR_ID = "cn_a.amount_ratio"
AMOUNT_RATIO_FACTOR_VERSION = 1

AMOUNT_RATIO_SOURCE = '''def lookback(params):
    return int(params.get("period", 20))


def compute(bars, params):
    period = int(params.get("period", 20))
    if len(bars) < period:
        return None
    amounts = [bar.get("amount") for bar in bars[-period:]]
    if any(value is None for value in amounts):
        return None
    numeric = [float(value) for value in amounts]
    average = sum(numeric) / period
    return None if average <= 0 else numeric[-1] / average
'''


AMOUNT_RATIO_SEED = {
    "factor_id": AMOUNT_RATIO_FACTOR_ID,
    "display_name": "成交额量比",
    "description": "当日原始人民币成交额除以包含当日在内的 N 日平均原始成交额。",
    "source_code": AMOUNT_RATIO_SOURCE,
    "parameters": [{
        "name": "period",
        "type": "integer",
        "display_name": "计算周期（交易日）",
        "description": "用于计算平均值，窗口包含决策日当日。",
        "required": False,
        "default": 20,
        "minimum": 1,
        "maximum": 500,
    }],
    "lookback": "period bars（默认 20，窗口包含当日）",
    "input_fields": ["adjusted_daily_bars.amount[raw_CNY]"],
    "output": {
        "type": "number",
        "unit": "ratio",
        "higher_is_better": True,
        "frequency": "daily",
    },
    "available_at": "session_close",
    "logic_template": "当日成交额 ÷ 最近 {period} 个交易日平均成交额",
    "output_description": "输出为当日成交额相对近期平均成交额的倍数，不是百分比。",
    "output_example": (
        "period=20 时，1.50 表示当日成交额为近 20 日平均的 1.5 倍；"
        "0.80 表示 0.8 倍。"
    ),
}


SEED_FACTOR_REGISTRY = {
    "CN_A": ((AMOUNT_RATIO_FACTOR_VERSION, AMOUNT_RATIO_SEED),),
}


def register_seed_factors(
    store: DatabaseFactorStore,
) -> tuple[dict[str, object], ...]:
    """Idempotently materialize the current market's seed factors in SQLite."""
    return tuple(
        store.register_seed(payload, version=version)
        for version, payload in SEED_FACTOR_REGISTRY.get(store.market, ())
    )
