"""Idempotent starter strategy for a fresh CN_A research workspace."""
from __future__ import annotations

from dataclasses import dataclass

from .stock_pool import ManualStockPoolStore, StockPoolError
from .strategies.runtime import StrategyRuntime, StrategyRuntimeError


EXAMPLE_POOL_NAME = "全市场 A 股"
EXAMPLE_STRATEGY_NAME = "测试策略 · 成交额放量"


@dataclass(frozen=True)
class StrategySeedResult:
    created: bool
    strategy_id: int | None
    pool_id: int | None


def ensure_example_strategy(
    pools: ManualStockPoolStore,
    runtime: StrategyRuntime,
) -> StrategySeedResult:
    """Keep the starter all-market pool and seed one disabled strategy when empty."""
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
    if existing:
        return StrategySeedResult(False, int(existing[0]["id"]), int(pool["id"]))

    payload = {
        "enabled": False,
        "pool_id": pool["id"],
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
    }
    try:
        strategy = runtime.save_config(payload)
    except StrategyRuntimeError:
        # A second process may have seeded or created a strategy after our read.
        current = runtime.list_configs()
        if not current:
            raise
        return StrategySeedResult(False, int(current[0]["id"]), int(pool["id"]))
    return StrategySeedResult(True, int(strategy["id"]), int(pool["id"]))
