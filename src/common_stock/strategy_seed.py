"""Idempotent starter strategies for the CN_A research workspace."""
from __future__ import annotations

from dataclasses import dataclass

from .stock_pool import ManualStockPoolStore, StockPoolError
from .strategies.runtime import StrategyRuntime, StrategyRuntimeError


EXAMPLE_POOL_NAME = "全市场 A 股"
EXAMPLE_STRATEGY_NAME = "测试策略 · 成交额放量"
VOLUME_GAP_STRATEGY_NAME = "放量跳空大阳线"
VOLUME_LOW_STRATEGY_NAME = "放量大涨低位强势"


@dataclass(frozen=True)
class StrategySeedResult:
    created: bool
    strategy_id: int | None
    pool_id: int | None


def ensure_example_strategy(
    pools: ManualStockPoolStore,
    runtime: StrategyRuntime,
) -> StrategySeedResult:
    """Keep the all-market pool and add missing built-in strategies by name."""
    if runtime.market != "CN_A":
        return StrategySeedResult(False, None, None)

    pool = next(
        (item for item in pools.list_pools() if item["name"] == EXAMPLE_POOL_NAME),
        None,
    )
    if pool is None:
        try:
            pool = pools.create_pool(
                EXAMPLE_POOL_NAME,
                "启动初始化：包含当前目录中的全部 A 股，服务重启时自动补齐新增标的。",
            )
        except StockPoolError:
            pool = next(
                (
                    item for item in pools.list_pools()
                    if item["name"] == EXAMPLE_POOL_NAME
                ),
                None,
            )
            if pool is None:
                raise
    pools.ensure_all_market_members(pool["id"])

    existing = runtime.list_configs()
    existing_names = {str(item["name"]): item for item in existing}
    payloads = _starter_payloads(int(pool["id"]))
    # Preserve the original starter rule: a user's existing workspace does not
    # unexpectedly gain the generic test strategy.  The two explicitly shipped
    # CN_A strategies are versioned application defaults and are filled in when
    # missing without overwriting an existing strategy of the same name.
    if existing:
        payloads = tuple(
            payload for payload in payloads
            if payload["name"] != EXAMPLE_STRATEGY_NAME
        )

    created = False
    primary_id = int(existing[0]["id"]) if existing else None
    for payload in payloads:
        name = str(payload["name"])
        if name in existing_names:
            if primary_id is None:
                primary_id = int(existing_names[name]["id"])
            continue
        try:
            strategy = runtime.save_config(payload)
        except StrategyRuntimeError:
            # A second Web process can win the same unique-name insert.
            current = {str(item["name"]): item for item in runtime.list_configs()}
            if name not in current:
                raise
            strategy = current[name]
        else:
            created = True
        existing_names[name] = strategy
        if primary_id is None:
            primary_id = int(strategy["id"])
    return StrategySeedResult(created, primary_id, int(pool["id"]))


def _starter_payloads(pool_id: int) -> tuple[dict[str, object], ...]:
    average_market_cap = {
        "factor_id": "cn_a.average_total_market_cap",
        "factor_version": 1,
        "params": {"period": 20},
    }
    return (
        {
            "enabled": False,
            "pool_id": pool_id,
            "name": EXAMPLE_STRATEGY_NAME,
            "description": "默认测试策略：筛选成交额显著高于近期均值的股票，可直接编辑并按需启用。",
            "filters": [{
                "factor": {
                    "factor_id": "cn_a.amount_ratio",
                    "factor_version": 1,
                    "params": {"period": 20},
                },
                "method": "raw",
                "operator": ">",
                "threshold": 1.5,
                "ascending": True,
                "scope": "initial_pool",
            }],
            "scoring": [],
            "selection": {
                "method": "all_matches",
                "count": None,
                "tie_breaker": "symbol_asc",
            },
        },
        {
            "enabled": True,
            "pool_id": pool_id,
            "name": VOLUME_GAP_STRATEGY_NAME,
            "description": (
                "迁移自 stock：跳空高开至少 1%、20 日成交量量比至少 2.5，"
                "且收盘价较开盘价上涨至少 2%。"
            ),
            "filters": [
                _raw_filter("cn_a.gap_return", {}, ">=", 0.01),
                _raw_filter("cn_a.volume_ratio", {"period": 20}, ">=", 2.5),
                _raw_filter("cn_a.intraday_return", {}, ">=", 0.02),
            ],
            "scoring": [],
            "selection": {
                "method": "fixed_count",
                "count": 100,
                "tie_breaker": "symbol_asc",
            },
        },
        {
            "enabled": True,
            "pool_id": pool_id,
            "name": VOLUME_LOW_STRATEGY_NAME,
            "description": (
                "迁移自 stock：20 日成交量量比至少 1.3、位于 120 日价格区间"
                "下半部、收盘处于当日振幅上方 30%，且日内上涨至少 2%。"
            ),
            "filters": [
                _raw_filter("cn_a.volume_ratio", {"period": 20}, ">=", 1.3),
                _raw_filter(
                    "cn_a.price_range_position", {"period": 120}, "<", 0.5
                ),
                _raw_filter("cn_a.intraday_close_position", {}, ">=", 0.7),
                _raw_filter("cn_a.intraday_return", {}, ">=", 0.02),
            ],
            "scoring": [{
                "factor": average_market_cap,
                "weight": 1,
                "ascending": False,
                "scope": "post_filter",
            }],
            "selection": {
                "method": "fixed_count",
                "count": 100,
                "tie_breaker": "symbol_asc",
            },
        },
    )


def _raw_filter(
    factor_id: str,
    params: dict[str, object],
    operator: str,
    threshold: float,
) -> dict[str, object]:
    return {
        "factor": {
            "factor_id": factor_id,
            "factor_version": 1,
            "params": params,
        },
        "method": "raw",
        "operator": operator,
        "threshold": threshold,
        "ascending": True,
        "scope": "initial_pool",
    }
