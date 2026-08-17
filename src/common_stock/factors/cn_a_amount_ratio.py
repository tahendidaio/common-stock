"""CN_A amount-ratio factor using raw CNY turnover retained in qfq rows."""
from __future__ import annotations

from typing import Mapping, Sequence

from .contracts import (
    FACTOR_REGISTRY, FactorDefinition, FactorOutputMetadata, FactorParameterSpec,
    FactorScalar,
)


class CnAAmountRatioFactor:
    definition = FactorDefinition(
        factor_id="cn_a.amount_ratio",
        version=1,
        parameters=(
            FactorParameterSpec(
                name="period", value_type="integer",
                display_name="计算周期（交易日）",
                description="用于计算平均值，窗口包含决策日当日。",
                required=False,
                default=20, minimum=1, maximum=500,
            ),
        ),
        output=FactorOutputMetadata(
            label="成交额量比", value_type="number", unit="ratio",
            higher_is_better=True,
            field_basis=("adjusted_daily_bars.amount[raw_CNY]",),
            available_at="session_close",
        ),
        description="当日原始人民币成交额除以包含当日在内的 N 日平均原始成交额。",
        lookback="period bars（默认 20，窗口包含当日）",
        frequency="daily",
        supported_markets=("CN_A",),
        logic_template="当日成交额 ÷ 最近 {period} 个交易日平均成交额",
        output_description="输出为当日成交额相对近期平均成交额的倍数（ratio），不是百分比。",
        output_example=(
            "period=20 时，1.50 表示当日成交额为近 20 日平均的 1.5 倍，"
            "不是 150%；0.80 表示 0.8 倍，也就是 80%。"
        ),
    )

    def lookback(self, params: Mapping[str, object]) -> int:
        return int(params.get("period", 20))

    def compute(
        self, bars: Sequence[Mapping[str, object]], params: Mapping[str, object]
    ) -> FactorScalar:
        period = self.lookback(params)
        if len(bars) < period:
            return None
        amounts = [bar.get("amount") for bar in bars[-period:]]
        if any(value is None for value in amounts):
            return None
        numeric = [float(value) for value in amounts]
        average = sum(numeric) / period
        return None if average <= 0 else numeric[-1] / average


FACTOR_REGISTRY.register(CnAAmountRatioFactor)
