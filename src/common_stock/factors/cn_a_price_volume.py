"""CN_A price/volume factors migrated from the legacy stock workspace."""
from __future__ import annotations

from typing import Mapping, Sequence

from .contracts import (
    FACTOR_REGISTRY,
    FactorDefinition,
    FactorOutputMetadata,
    FactorParameterSpec,
    FactorScalar,
)


def _number(bar: Mapping[str, object], field: str) -> float | None:
    value = bar.get(field)
    return None if value is None else float(value)


class CnAGapReturnFactor:
    definition = FactorDefinition(
        factor_id="cn_a.gap_return",
        version=1,
        parameters=(),
        output=FactorOutputMetadata(
            label="跳空涨跌幅",
            value_type="number",
            unit="ratio",
            higher_is_better=True,
            field_basis=(
                "adjusted_daily_bars.open[qfq]",
                "adjusted_daily_bars.close[qfq,previous_session]",
            ),
            available_at="session_open",
        ),
        description="决策日开盘价相对上一根交易日收盘价的涨跌幅。",
        lookback="2 bars",
        frequency="daily",
        supported_markets=("CN_A",),
        logic_template="决策日开盘价 ÷ 上一交易日收盘价 - 1",
        output_description="正值表示跳空高开，负值表示跳空低开。",
        output_example="0.02 表示开盘价比上一交易日收盘价高 2%。",
    )

    def lookback(self, params: Mapping[str, object]) -> int:
        return 2

    def compute(
        self, bars: Sequence[Mapping[str, object]], params: Mapping[str, object]
    ) -> FactorScalar:
        if len(bars) < 2:
            return None
        current_open = _number(bars[-1], "open")
        previous_close = _number(bars[-2], "close")
        if current_open is None or previous_close is None or previous_close <= 0:
            return None
        return current_open / previous_close - 1.0


class CnAVolumeRatioFactor:
    definition = FactorDefinition(
        factor_id="cn_a.volume_ratio",
        version=1,
        parameters=(
            FactorParameterSpec(
                name="period",
                value_type="integer",
                display_name="计算周期（交易日）",
                description="窗口包含决策日当日。",
                required=False,
                default=20,
                minimum=1,
                maximum=500,
            ),
        ),
        output=FactorOutputMetadata(
            label="成交量量比",
            value_type="number",
            unit="ratio",
            higher_is_better=True,
            field_basis=("adjusted_daily_bars.volume[raw_shares]",),
            available_at="session_close",
        ),
        description="决策日原始成交量除以包含当日在内的 N 日平均成交量。",
        lookback="period bars（默认 20，窗口包含当日）",
        frequency="daily",
        supported_markets=("CN_A",),
        logic_template="当日成交量 ÷ 最近 {period} 个交易日平均成交量",
        output_description="输出为倍数，不是百分比。",
        output_example="3.0 表示当日成交量为窗口平均成交量的 3 倍。",
    )

    def lookback(self, params: Mapping[str, object]) -> int:
        return int(params.get("period", 20))

    def compute(
        self, bars: Sequence[Mapping[str, object]], params: Mapping[str, object]
    ) -> FactorScalar:
        period = self.lookback(params)
        if len(bars) < period:
            return None
        volumes = [_number(bar, "volume") for bar in bars[-period:]]
        if any(value is None for value in volumes):
            return None
        numeric = [float(value) for value in volumes if value is not None]
        average = sum(numeric) / period
        return None if average <= 0 else numeric[-1] / average


class CnAIntradayReturnFactor:
    definition = FactorDefinition(
        factor_id="cn_a.intraday_return",
        version=1,
        parameters=(),
        output=FactorOutputMetadata(
            label="日内涨跌幅",
            value_type="number",
            unit="ratio",
            higher_is_better=True,
            field_basis=(
                "adjusted_daily_bars.open[qfq]",
                "adjusted_daily_bars.close[qfq]",
            ),
            available_at="session_close",
        ),
        description="决策日收盘价相对开盘价的涨跌幅。",
        lookback="1 bar",
        frequency="daily",
        supported_markets=("CN_A",),
        logic_template="决策日收盘价 ÷ 开盘价 - 1",
        output_description="正值表示阳线，负值表示阴线。",
        output_example="0.02 表示收盘价比开盘价高 2%。",
    )

    def lookback(self, params: Mapping[str, object]) -> int:
        return 1

    def compute(
        self, bars: Sequence[Mapping[str, object]], params: Mapping[str, object]
    ) -> FactorScalar:
        if not bars:
            return None
        open_price = _number(bars[-1], "open")
        close_price = _number(bars[-1], "close")
        if open_price is None or close_price is None or open_price <= 0:
            return None
        return close_price / open_price - 1.0


class CnAPriceRangePositionFactor:
    definition = FactorDefinition(
        factor_id="cn_a.price_range_position",
        version=1,
        parameters=(
            FactorParameterSpec(
                name="period",
                value_type="integer",
                display_name="价格区间周期（交易日）",
                description="窗口包含决策日当日。",
                required=False,
                default=60,
                minimum=1,
                maximum=500,
            ),
        ),
        output=FactorOutputMetadata(
            label="价格区间位置",
            value_type="number",
            unit="ratio",
            higher_is_better=None,
            field_basis=(
                "adjusted_daily_bars.close[qfq]",
                "adjusted_daily_bars.high[qfq]",
                "adjusted_daily_bars.low[qfq]",
            ),
            available_at="session_close",
        ),
        description="当前收盘价在 N 日最高价与最低价区间中的相对位置。",
        lookback="period bars（默认 60，窗口包含当日）",
        frequency="daily",
        supported_markets=("CN_A",),
        logic_template="(当前收盘价 - N 日最低价) ÷ (N 日最高价 - N 日最低价)",
        output_description="0 表示区间最低端，1 表示区间最高端；区间无波动时取 0.5。",
        output_example="0.40 表示当前收盘价位于观察区间下方 40% 位置。",
    )

    def lookback(self, params: Mapping[str, object]) -> int:
        return int(params.get("period", 60))

    def compute(
        self, bars: Sequence[Mapping[str, object]], params: Mapping[str, object]
    ) -> FactorScalar:
        period = self.lookback(params)
        if len(bars) < period:
            return None
        window = bars[-period:]
        highs = [_number(bar, "high") for bar in window]
        lows = [_number(bar, "low") for bar in window]
        close = _number(window[-1], "close")
        if close is None or any(value is None for value in (*highs, *lows)):
            return None
        highest = max(float(value) for value in highs if value is not None)
        lowest = min(float(value) for value in lows if value is not None)
        price_range = highest - lowest
        return 0.5 if price_range == 0 else (close - lowest) / price_range


class CnAIntradayClosePositionFactor:
    definition = FactorDefinition(
        factor_id="cn_a.intraday_close_position",
        version=1,
        parameters=(),
        output=FactorOutputMetadata(
            label="日内 K 线位置",
            value_type="number",
            unit="ratio",
            higher_is_better=True,
            field_basis=(
                "adjusted_daily_bars.close[qfq]",
                "adjusted_daily_bars.high[qfq]",
                "adjusted_daily_bars.low[qfq]",
            ),
            available_at="session_close",
        ),
        description="收盘价在决策日最高价与最低价区间中的相对位置。",
        lookback="1 bar",
        frequency="daily",
        supported_markets=("CN_A",),
        logic_template="(收盘价 - 最低价) ÷ (最高价 - 最低价)",
        output_description="1 表示收在最高价，0 表示收在最低价；无波动时取 0.5。",
        output_example="0.80 表示收盘价位于当日振幅上方 20% 区域。",
    )

    def lookback(self, params: Mapping[str, object]) -> int:
        return 1

    def compute(
        self, bars: Sequence[Mapping[str, object]], params: Mapping[str, object]
    ) -> FactorScalar:
        if not bars:
            return None
        high = _number(bars[-1], "high")
        low = _number(bars[-1], "low")
        close = _number(bars[-1], "close")
        if high is None or low is None or close is None:
            return None
        price_range = high - low
        return 0.5 if price_range == 0 else (close - low) / price_range


class CnAAverageTotalMarketCapFactor:
    definition = FactorDefinition(
        factor_id="cn_a.average_total_market_cap",
        version=1,
        parameters=(
            FactorParameterSpec(
                name="period",
                value_type="integer",
                display_name="平均周期（交易日）",
                description="窗口包含决策日当日。",
                required=False,
                default=20,
                minimum=1,
                maximum=500,
            ),
        ),
        output=FactorOutputMetadata(
            label="平均总市值",
            value_type="number",
            unit="CNY",
            higher_is_better=True,
            field_basis=("raw_daily_bars.total_market_cap[raw_CNY]",),
            available_at="session_close",
        ),
        description="最近 N 个交易日总市值的简单算术平均值。",
        lookback="period bars（默认 20，窗口包含当日）",
        frequency="daily",
        supported_markets=("CN_A",),
        logic_template="最近 {period} 个交易日总市值的算术平均值",
        output_description="用于在筛选结果中优先选择规模较大的股票。",
        output_example="period=20 时输出最近 20 个交易日总市值的平均人民币金额。",
    )

    def lookback(self, params: Mapping[str, object]) -> int:
        return int(params.get("period", 20))

    def compute(
        self, bars: Sequence[Mapping[str, object]], params: Mapping[str, object]
    ) -> FactorScalar:
        period = self.lookback(params)
        if len(bars) < period:
            return None
        values = [_number(bar, "total_market_cap") for bar in bars[-period:]]
        if any(value is None for value in values):
            return None
        return sum(float(value) for value in values if value is not None) / period


for _factor_type in (
    CnAGapReturnFactor,
    CnAVolumeRatioFactor,
    CnAIntradayReturnFactor,
    CnAPriceRangePositionFactor,
    CnAIntradayClosePositionFactor,
    CnAAverageTotalMarketCapFactor,
):
    FACTOR_REGISTRY.register(_factor_type)
