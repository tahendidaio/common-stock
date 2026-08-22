from __future__ import annotations

from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import time
from threading import Lock
from threading import Thread
from typing import Any, Type
from urllib.parse import parse_qs, urlsplit

from .config import MarketConfig, market_config
from .data_source_registry import create_market_data_sync
from .google_drive_sync import CnAGoogleDriveDataSource, DriveSyncError
from .daily_store import DailyBarStore
from .snapshot_import import (
    CnALocalSnapshotDataSource,
    SnapshotImportError,
)
from .instrument_catalog import InstrumentCatalog, InstrumentCatalogError
from .metadata_enrichment import start_metadata_enrichment
from .seed_catalog import SeedSyncResult, migrate_cn_a_identities, sync_market_seed
from .stock_pool import ManualStockPoolStore, StockPoolError
from .strategy_seed import ensure_example_strategy
from .strategies.runtime import StrategyRuntime, StrategyRuntimeError
from .factors import FACTOR_REGISTRY
from .database_factors import DatabaseFactorError, DatabaseFactorStore
from .factor_seed import register_seed_factors


ASSET_TYPES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/instruments": ("index.html", "text/html; charset=utf-8"),
    "/instruments/": ("index.html", "text/html; charset=utf-8"),
    "/market": ("market.html", "text/html; charset=utf-8"),
    "/market/": ("market.html", "text/html; charset=utf-8"),
    "/pools": ("pools.html", "text/html; charset=utf-8"),
    "/pools/": ("pools.html", "text/html; charset=utf-8"),
    "/strategies": ("strategies.html", "text/html; charset=utf-8"),
    "/factors": ("factors.html", "text/html; charset=utf-8"),
    "/factors/": ("factors.html", "text/html; charset=utf-8"),
    "/assets/app.css": ("app.css", "text/css; charset=utf-8"),
    "/assets/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/assets/market.css": ("market.css", "text/css; charset=utf-8"),
    "/assets/market.js": ("market.js", "text/javascript; charset=utf-8"),
    "/assets/pools.css": ("pools.css", "text/css; charset=utf-8"),
    "/assets/pools.js": ("pools.js", "text/javascript; charset=utf-8"),
    "/assets/shell.js": ("shell.js", "text/javascript; charset=utf-8"),
    "/assets/strategies.css": ("strategies.css", "text/css; charset=utf-8"),
    "/assets/strategies-editor.css": ("strategies-editor.css", "text/css; charset=utf-8"),
    "/assets/strategies.js": ("strategies.js", "text/javascript; charset=utf-8"),
    "/assets/factors.css": ("factors.css", "text/css; charset=utf-8"),
    "/assets/factors.js": ("factors.js", "text/javascript; charset=utf-8"),
}


class InstrumentWebApplication:
    """Local single-market research application backed by SQLite."""

    def __init__(
        self, database_path: Path | str, runtime_market: str,
        snapshot_directory: Path | None = None,
    ) -> None:
        self.market: MarketConfig = market_config(runtime_market)
        resolved_path = Path(database_path).expanduser()
        resolved_path.parent.mkdir(parents=True, exist_ok=True)
        self.catalog = InstrumentCatalog(resolved_path)
        # Startup is the migration boundary: a missing file/table is ready before serve_forever.
        self.schema_version = self.catalog.initialize()
        self.identity_migration_count = (
            migrate_cn_a_identities(self.catalog) if self.market.key == "CN_A" else 0
        )
        self.seed_sync: SeedSyncResult = sync_market_seed(self.catalog, self.market)
        self.daily_store = DailyBarStore(resolved_path)
        self.stock_pools = ManualStockPoolStore(resolved_path, self.market.key)
        self.factor_store = DatabaseFactorStore(
            resolved_path, self.market.key, FACTOR_REGISTRY
        )
        self.factor_seed = register_seed_factors(self.factor_store)
        self.strategies = StrategyRuntime(
            resolved_path, self.market.key, registry=self.factor_store
        )
        self.strategy_seed = ensure_example_strategy(
            self.stock_pools, self.strategies
        )
        self._strategy_validation_lock = Lock()
        self.data_sync = create_market_data_sync(
            self.market, resolved_path, snapshot_directory
        )
        # Transitional alias for old integrations; all new calls use data_sync.
        self.snapshot_import = self.data_sync
        self.enrichment = start_metadata_enrichment(self.catalog, self.market)
        self._drive_probe_lock = Lock()
        self._drive_probe_running = False
        self._drive_probe_started = 0.0
        self._schedule_drive_probe(force=True)

    def _schedule_drive_probe(self, *, force: bool = False) -> None:
        source = self.data_sync.source
        if not isinstance(source, CnAGoogleDriveDataSource):
            return
        with self._drive_probe_lock:
            if self._drive_probe_running:
                return
            now = time.monotonic()
            if not force and now - self._drive_probe_started < 60.0:
                return
            self._drive_probe_running = True
            self._drive_probe_started = now
        source.begin_remote_probe()
        try:
            self.data_sync.refresh_source_status(
                "正在只读检查 Drive 数据版本"
            )
        except ValueError:
            with self._drive_probe_lock:
                self._drive_probe_running = False
            return
        Thread(
            target=self._probe_drive_source,
            daemon=True,
            name="common-stock-drive-status",
        ).start()

    def _probe_drive_source(self) -> None:
        source = self.data_sync.source
        if not isinstance(source, CnAGoogleDriveDataSource):
            return
        try:
            descriptor = source.probe_remote()
            status = descriptor.status.get("remote_check_status")
            message = {
                "ready": "已读取远端数据版本",
                "unavailable": "远端暂不可用，仍可从本地数据包同步",
                "missing_credentials": "未配置公开数据地址，远端同步已禁用",
            }.get(status, "正在检查远端数据")
            try:
                self.data_sync.refresh_source_status(message)
            except ValueError:
                # A user may start a sync while the read-only probe is finishing.
                return
        finally:
            with self._drive_probe_lock:
                self._drive_probe_running = False

    def query(self, query_string: str) -> dict[str, object]:
        parameters = parse_qs(query_string, keep_blank_values=True)
        if "market" in parameters:
            raise ValueError("当前服务实例已固定市场，不接受 market 查询参数")
        unexpected = set(parameters) - {"q"}
        if unexpected:
            raise ValueError("查询包含不支持的参数")
        search = self._single(parameters, "q").strip()
        if len(search) > 100:
            raise ValueError("搜索内容不能超过 100 个字符")
        all_entries = tuple(
            entry
            for entry in self.catalog.list_entries()
            if entry.market in self.market.catalog_markets
        )
        entries = all_entries
        if search:
            needle = search.casefold()
            entries = tuple(
                entry
                for entry in entries
                if needle in entry.symbol.casefold() or needle in entry.name.casefold()
            )
        items = []
        for entry in entries:
            item = entry.to_dict()
            item["metadata_status"] = (
                "pending"
                if entry.source == "seed_pending" or "基础信息待补全" in entry.name
                else "ready"
            )
            items.append(item)
        return {
            "runtime_market": self.market.key,
            "market_label": self.market.label,
            "adapter_status": self.market.adapter_status,
            "data_source": {
                "key": self.market.data_source.source_key,
                "implementation": self.market.data_source.implementation,
                "type": self.market.data_source.source_type,
                "label": self.market.data_source.label,
                "requires_file_selection": (
                    self.market.data_source.requires_file_selection
                ),
                "implemented": self.market.data_source.implemented,
            },
            "enrichment": self.enrichment.snapshot(),
            "seed_sync": self.seed_sync.to_dict(),
            "identity_migration_count": self.identity_migration_count,
            "items": items,
            "count": len(entries),
            "total": len(all_entries),
            "pending_count": sum(
                entry.source == "seed_pending" or "基础信息待补全" in entry.name
                for entry in all_entries
            ),
            "filters": {"q": search},
        }

    def instrument_suggestions(self, query_string: str) -> dict[str, object]:
        parameters = parse_qs(query_string, keep_blank_values=True)
        if set(parameters) - {"q", "limit"}:
            raise ValueError("标的候选只接受 q 和 limit")
        search = self._single(parameters, "q").strip()
        if len(search) > 100:
            raise ValueError("搜索内容不能超过 100 个字符")
        limit = self._integer(
            parameters, "limit", default=12, minimum=1, maximum=20
        )
        if not search:
            return {"market": self.market.key, "query": "", "items": [], "count": 0}
        needle = search.casefold()
        matches: list[tuple[int, str, InstrumentEntry]] = []
        for entry in self.catalog.list_entries():
            if entry.market not in self.market.catalog_markets:
                continue
            symbol = entry.symbol.casefold()
            name = entry.name.casefold()
            if needle == symbol or needle == name:
                rank = 0
            elif symbol.startswith(needle):
                rank = 1
            elif name.startswith(needle):
                rank = 2
            elif needle in symbol:
                rank = 3
            elif needle in name:
                rank = 4
            else:
                continue
            matches.append((rank, entry.symbol, entry))
        matches.sort(key=lambda item: (item[0], item[1]))
        items = [
            {"symbol": entry.symbol, "name": entry.name}
            for _, _, entry in matches[:limit]
        ]
        return {
            "market": self.market.key,
            "query": search,
            "items": items,
            "count": len(matches),
        }

    def query_daily(self, query_string: str) -> dict[str, object]:
        if self.market.key != "CN_A":
            raise ValueError("当前市场尚未配置日线查询")
        parameters = parse_qs(query_string, keep_blank_values=True)
        symbol = self._single(parameters, "symbol").strip().upper()
        if not symbol:
            raise ValueError("必须提供 symbol")
        entry = self.catalog.get("CN_A", symbol)
        if entry is None:
            raise ValueError("当前市场没有这个标的")
        start = self._date(parameters, "start")
        end = self._date(parameters, "end")
        if start and end and start > end:
            raise ValueError("start 不能晚于 end")
        bars = self.daily_store.query_qfq("CN_A", symbol, start, end)
        return {
            "market": "CN_A",
            "symbol": symbol,
            "adjustment": "qfq",
            "price_basis": "qfq",
            "volume_basis": "raw_shares",
            "amount_basis": "raw_CNY",
            "turnover_rate_basis": "raw_percent",
            "adjustment_factor_source": "see_each_bar_source",
            "count": len(bars),
            "bars": bars,
        }

    def query_market_daily(self, query_string: str) -> dict[str, object]:
        if self.market.key != "CN_A":
            raise ValueError("当前市场尚未配置日线行情页面")
        parameters = parse_qs(query_string, keep_blank_values=True)
        unexpected = set(parameters) - {"symbol", "start", "end", "limit", "offset", "order"}
        if unexpected:
            raise ValueError("查询包含不支持的参数")
        symbol = self._single(parameters, "symbol").strip().upper()
        if not symbol:
            raise ValueError("必须提供 symbol")
        if re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", symbol) is None:
            raise ValueError("symbol 必须是完整 A 股代码，例如 600519.SH")
        entry = self.catalog.get("CN_A", symbol)
        if entry is None:
            raise ValueError("当前 A 股目录没有这个标的")
        start = self._date(parameters, "start")
        end = self._date(parameters, "end")
        if start and end and start > end:
            raise ValueError("start 不能晚于 end")
        limit = self._integer(parameters, "limit", default=1000, minimum=1, maximum=2000)
        offset = self._integer(parameters, "offset", default=0, minimum=0, maximum=200000)
        order = self._single(parameters, "order").strip().lower() or "asc"
        if order not in {"asc", "desc"}:
            raise ValueError("order 只能是 asc 或 desc")
        bars, total = self.daily_store.query_qfq_page(
            "CN_A", symbol, start, end, limit=limit, offset=offset, order=order
        )
        return {
            "market": "CN_A",
            "symbol": symbol,
            "name": entry.name,
            "currency": entry.currency,
            "adjustment": "qfq",
            "price_basis": "qfq",
            "volume_basis": "raw_shares",
            "amount_basis": "raw_CNY",
            "display_spec": self.market.market_data_display.to_dict(),
            "limit": limit,
            "max_limit": 2000,
            "offset": offset,
            "order": order,
            "count": len(bars),
            "total": total,
            "has_more": offset + len(bars) < total,
            "bars": bars,
        }

    def start_data_sync(self, payload: dict[str, object]) -> bool:
        source = self.data_sync.source
        if isinstance(source, CnAGoogleDriveDataSource):
            if not payload:
                mode = "remote"
            elif set(payload) == {"source"} and payload["source"] in {
                "remote", "local"
            }:
                mode = str(payload["source"])
            else:
                raise ValueError("同步请求只接受 source=remote 或 source=local")
            try:
                if mode == "remote":
                    self.data_sync.configure_source(
                        source.use_remote,
                        "已选择 Google Drive，正在启动远端同步",
                    )
                else:
                    self.data_sync.configure_source(
                        source.use_local,
                        "已选择本地数据包，正在启动本地同步",
                    )
            except DriveSyncError as error:
                raise ValueError(str(error)) from None
        elif payload:
            raise ValueError("同步请求不接受市场、路径或其他参数")
        return self.data_sync.start()

    def data_sync_status(self) -> dict[str, object]:
        self._schedule_drive_probe()
        return self.data_sync.snapshot()

    def workspace_summary(self, query_string: str) -> dict[str, object]:
        if parse_qs(query_string, keep_blank_values=True):
            raise ValueError("工作台摘要不接受查询参数")
        pools = self.stock_pools.list_pools()
        self._schedule_drive_probe()
        sync = self.data_sync.snapshot()
        return {
            "market": self.market.key,
            "market_label": self.market.label,
            "instrument_count": self.catalog.count_entries(market=self.market.key),
            "pool_count": len(pools),
            "latest_trade_date": self.daily_store.latest_qfq_date(self.market.key),
            "sync_state": sync.get("state"),
            "sync_generation": sync.get("generation"),
            "sync_message": sync.get("message"),
            "source_label": sync.get("source_label"),
            "source_configured": sync.get("source_configured"),
            "remote_data_end_date": sync.get("remote_data_end_date"),
            "local_data_end_date": (
                sync.get("local_data_end_date")
                or self.daily_store.latest_qfq_date(self.market.key)
            ),
            "remote_check_status": sync.get("remote_check_status"),
            "sync_needed": sync.get("sync_needed"),
            "collector_status": sync.get("collector_status"),
            "quota_remaining": sync.get("quota_remaining"),
            "fallback_available": sync.get("fallback_available"),
            "fallback_configured": sync.get("fallback_configured"),
        }

    def import_history(self, query_string: str) -> dict[str, object]:
        parameters = parse_qs(query_string, keep_blank_values=True)
        if set(parameters) - {"limit"}:
            raise ValueError("导入记录只接受 limit 参数")
        limit = self._integer(
            parameters, "limit", default=20, minimum=1, maximum=100
        )
        history = self.data_sync.history
        items = [] if history is None else history.list_runs(limit=limit)
        return {"market": self.market.key, "count": len(items), "items": items}

    def list_manual_pools(self, query_string: str) -> dict[str, object]:
        parameters = parse_qs(query_string, keep_blank_values=True)
        if parameters:
            raise ValueError("股票池列表不接受查询参数")
        pools = self.stock_pools.list_pools()
        return {"market": self.market.key, "pools": pools, "count": len(pools)}

    def manual_pool_view(self, pool_id: str, query_string: str) -> dict[str, object]:
        parameters = parse_qs(query_string, keep_blank_values=True)
        if "market" in parameters or set(parameters) - {"q", "limit", "offset"}:
            raise ValueError("成员查询只接受 q、limit 和 offset，不接受 market")
        limit = self._integer(
            parameters, "limit", default=100, minimum=1, maximum=200
        )
        offset = self._integer(
            parameters, "offset", default=0, minimum=0, maximum=200_000
        )
        return {
            "market": self.market.key,
            **self.stock_pools.pool_view(
                pool_id,
                self._single(parameters, "q"),
                limit=limit,
                offset=offset,
            ),
        }

    def create_manual_pool(self, payload: dict[str, object]) -> dict[str, object]:
        if set(payload) - {"name", "description"} or "name" not in payload:
            raise ValueError("创建股票池只接受 name 和可选 description")
        return self.stock_pools.create_pool(payload["name"], payload.get("description"))

    def list_strategies(self, query_string: str) -> dict[str, object]:
        if parse_qs(query_string, keep_blank_values=True):
            raise ValueError("策略列表不接受查询参数")
        items = self.strategies.list_configs()
        return {"market": self.market.key, "items": items, "count": len(items)}

    def daily_selections(self, query_string: str) -> dict[str, object]:
        parameters = parse_qs(query_string, keep_blank_values=True)
        if set(parameters) - {"date", "strategy_id", "limit", "offset"}:
            raise ValueError(
                "每日选股只接受 date、strategy_id、limit 和 offset"
            )
        decision_date = self._date(parameters, "date")
        strategy_text = self._single(parameters, "strategy_id").strip()
        strategy_id = None
        if strategy_text:
            if not strategy_text.isdigit() or int(strategy_text) < 1:
                raise ValueError("strategy_id 必须是正整数")
            strategy_id = int(strategy_text)
        return self.strategies.daily_selection_summary(
            decision_date=decision_date,
            strategy_id=strategy_id,
            limit=self._integer(
                parameters, "limit", default=50, minimum=1, maximum=200
            ),
            offset=self._integer(
                parameters, "offset", default=0, minimum=0, maximum=200000
            ),
        )

    def list_factors(self, query_string: str) -> dict[str, object]:
        if parse_qs(query_string, keep_blank_values=True):
            raise ValueError("因子库不接受查询参数；市场由当前服务固定")
        items = [
            self._factor_payload(definition)
            for definition in self.factor_store.definitions_for_market(self.market.key)
        ]
        return {"market": self.market.key, "count": len(items), "items": items}

    def factor_detail(
        self, factor_id: str, version: int, query_string: str
    ) -> dict[str, object]:
        if parse_qs(query_string, keep_blank_values=True):
            raise ValueError("因子详情不接受查询参数；市场由当前服务固定")
        if re.fullmatch(r"[a-z][a-z0-9._-]{0,127}", factor_id) is None:
            raise ValueError("factor_id 格式无效")
        if version < 1:
            raise ValueError("factor version 必须是正整数")
        for definition in self.factor_store.definitions_for_market(self.market.key):
            if definition.factor_id == factor_id and definition.version == version:
                return {"market": self.market.key, "item": self._factor_payload(definition)}
        raise ValueError("当前市场没有这个因子版本")

    def _factor_payload(self, definition: object) -> dict[str, object]:
        record = self.factor_store.record_or_none(
            definition.factor_id, definition.version
        )
        payload = {
            "factor_id": definition.factor_id,
            "display_name": definition.output.label,
            "version": definition.version,
            "description": definition.description,
            "logic_template": definition.logic_template,
            "output_description": definition.output_description,
            "output_example": definition.output_example,
            "parameters": [
                {
                    "name": parameter.name,
                        "type": parameter.value_type,
                        "display_name": parameter.display_name or parameter.name,
                        "description": parameter.description,
                    "required": parameter.required,
                    "default": parameter.default,
                    "minimum": parameter.minimum,
                    "maximum": parameter.maximum,
                }
                for parameter in definition.parameters
            ],
            "lookback": definition.lookback,
            "input_fields": list(definition.output.field_basis),
            "output": {
                "type": definition.output.value_type,
                "unit": definition.output.unit,
                "frequency": definition.frequency,
                "higher_is_better": definition.output.higher_is_better,
            },
            "available_at": definition.output.available_at,
            "supported_markets": list(definition.supported_markets),
            "source_type": "database_python" if record else "built_in",
            "editable": record is not None,
            "source_code": record["source_code"] if record else None,
            "created_at": record["created_at"] if record else None,
        }
        return payload

    def save_factor(self, payload: dict[str, object]) -> dict[str, object]:
        record = self.factor_store.publish(payload)
        return {
            "market": self.market.key,
            "item": self._factor_payload(record["definition"]),
        }

    def test_factor(self, payload: dict[str, object]) -> dict[str, object]:
        if set(payload) != {
            "definition", "symbol", "decision_date", "params"
        }:
            raise DatabaseFactorError("因子测试字段不完整或包含未知字段")
        result = self.factor_store.preview(
            payload["definition"], symbol=payload["symbol"],
            decision_date=payload["decision_date"], params=payload["params"],
        )
        return {"market": self.market.key, "result": result}

    def save_strategy(self, payload: dict[str, object]) -> dict[str, object]:
        return self.strategies.save_config(payload)

    def update_strategy(self, strategy_id: int, payload: dict[str, object]) -> dict[str, object]:
        return self.strategies.save_config(payload, strategy_id=strategy_id)

    def set_strategy_enabled(
        self, strategy_id: int, payload: dict[str, object]
    ) -> dict[str, object]:
        if set(payload) != {"enabled"} or not isinstance(payload["enabled"], bool):
            raise ValueError("策略启用状态只接受布尔值 enabled")
        return self.strategies.set_enabled(strategy_id, payload["enabled"])

    def run_strategy(self, payload: dict[str, object], *, test: bool) -> dict[str, object]:
        if test:
            if set(payload) - {"decision_date", "config", "persist", "strategy_id"} or "config" not in payload:
                raise ValueError("测试选股只接受 decision_date、config、strategy_id 和可选 persist")
            strategy_id = payload.get("strategy_id")
            if strategy_id is not None:
                strategy_id = self._payload_id(payload, "strategy_id")
            return self.strategies.run_test(
                payload["config"], self._payload_date(payload, "decision_date"),
                persist=payload.get("persist", True) is not False,
                strategy_id=strategy_id,
            )
        if set(payload) != {"strategy_id", "decision_date"}:
            raise ValueError("正式运行只接受 strategy_id 和 decision_date")
        return self.strategies.run_formal(
            self._payload_id(payload, "strategy_id"), self._payload_date(payload, "decision_date")
        )

    def validate_strategy(self, payload: dict[str, object]) -> dict[str, object]:
        if not self._strategy_validation_lock.acquire(blocking=False):
            raise StrategyRuntimeError("已有一个回跑任务正在运行，请等待完成后再试")
        try:
            return self._validate_strategy(payload)
        finally:
            self._strategy_validation_lock.release()

    def validation_factor_history(
        self, validation_id: int, query_string: str
    ) -> dict[str, object]:
        symbol, start, end = self._factor_history_query(query_string)
        return self.strategies.validation_factor_history(
            validation_id, symbol, start, end
        )

    def run_factor_history(
        self, run_id: int, query_string: str
    ) -> dict[str, object]:
        symbol, start, end = self._factor_history_query(query_string)
        return self.strategies.run_factor_history(run_id, symbol, start, end)

    def strategy_factor_history(
        self, strategy_id: int, query_string: str
    ) -> dict[str, object]:
        symbol, start, end = self._factor_history_query(query_string)
        return self.strategies.strategy_factor_history(
            strategy_id, symbol, start, end
        )

    def _factor_history_query(
        self, query_string: str
    ) -> tuple[str, date, date]:
        parameters = parse_qs(query_string, keep_blank_values=True)
        if set(parameters) != {"symbol", "start", "end"}:
            raise ValueError("因子历史只接受 symbol、start 和 end")
        symbol = self._single(parameters, "symbol").strip().upper()
        if re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", symbol) is None:
            raise ValueError("symbol 必须是完整 A 股代码")
        start = self._date(parameters, "start")
        end = self._date(parameters, "end")
        if start is None or end is None:
            raise ValueError("start 和 end 不能为空")
        if (end - start).days > 3660:
            raise ValueError("因子历史区间不能超过 10 年")
        return symbol, start, end

    def _validate_strategy(self, payload: dict[str, object]) -> dict[str, object]:
        allowed = {
            "strategy_id", "config", "decision_dates", "recent_decision_days",
            "start_date", "end_date", "holding_period", "holding_periods", "persist",
        }
        if set(payload) - allowed:
            raise ValueError("回跑请求包含未知字段")
        persist = payload.get("persist", False)
        if not isinstance(persist, bool):
            raise ValueError("persist 必须是布尔值")
        raw_periods = payload.get("holding_periods")
        if raw_periods is not None:
            if not isinstance(raw_periods, list) or not raw_periods or len(raw_periods) > 10:
                raise ValueError("holding_periods 必须包含 1–10 个周期")
            periods = tuple(sorted(set(
                self._positive_integer(value, "holding_periods") for value in raw_periods
            )))
            if any(value > 500 for value in periods):
                raise ValueError("未来交易日周期不能超过 500")
        else:
            periods = (self._payload_id(payload, "holding_period"),)
        holding = max(periods)
        strategy_id = payload.get("strategy_id")
        if strategy_id is not None:
            strategy_id = self._payload_id(payload, "strategy_id")
        raw_dates = payload.get("decision_dates")
        recent_days = payload.get("recent_decision_days")
        start_value = payload.get("start_date")
        end_value = payload.get("end_date")
        range_requested = start_value is not None or end_value is not None
        modes = sum((raw_dates is not None, recent_days is not None, range_requested))
        if modes != 1:
            raise ValueError("回跑须且只能提供一个日期范围")
        if strategy_id is not None:
            pool_id = int(self.strategies.get_config(strategy_id)["pool_id"])
        elif isinstance(payload.get("config"), dict):
            pool_id = self._payload_id(payload["config"], "pool_id")
        else:
            raise ValueError("回跑需要策略或临时配置")
        if range_requested:
            if start_value is None or end_value is None:
                raise ValueError("start_date 和 end_date 必须同时提供")
            start = self._iso_date(start_value, "start_date")
            end = self._iso_date(end_value, "end_date")
            dates = self.strategies.decision_dates_in_range(
                pool_id, start, end, holding
            )
            if not dates:
                raise ValueError("所选区间没有具备完整未来数据的交易日")
        elif recent_days is not None:
            recent_days = self._payload_id(payload, "recent_decision_days")
            dates = self.strategies.recent_decision_dates(
                pool_id, recent_days, holding
            )
            if not dates:
                raise ValueError("当前股票池没有足够的历史决策日")
        else:
            if not isinstance(raw_dates, list):
                raise ValueError("decision_dates 必须是日期数组")
            dates = tuple(self._iso_date(value, "decision_dates") for value in raw_dates)
        return self.strategies.validate(
            decision_dates=dates, holding_period=holding, strategy_id=strategy_id,
            payload=payload.get("config"), holding_periods=periods,
            persist=persist,
        )

    @staticmethod
    def _positive_integer(value: object, name: str) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError(f"{name} 只能包含正整数")
        return value

    @staticmethod
    def _payload_id(payload: dict[str, object], name: str) -> int:
        value = payload.get(name)
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError(f"{name} 必须是正整数")
        return value

    @classmethod
    def _payload_date(cls, payload: dict[str, object], name: str) -> date:
        return cls._iso_date(payload.get(name), name)

    @staticmethod
    def _iso_date(value: object, name: str) -> date:
        if not isinstance(value, str):
            raise ValueError(f"{name} 必须使用 YYYY-MM-DD")
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise ValueError(f"{name} 必须使用 YYYY-MM-DD") from None


    def add_manual_pool_member(
        self, pool_id: str, payload: dict[str, object]
    ) -> dict[str, object]:
        if set(payload) != {"symbol"}:
            raise ValueError("添加成员只接受 symbol")
        return self.stock_pools.add_member(pool_id, payload["symbol"])

    def start_snapshot_import(self, payload: dict[str, object]) -> bool:
        """Deprecated compatibility facade."""
        return self.start_data_sync(payload)

    def configure_snapshot_directory(self, path_value: object) -> dict[str, object]:
        if not isinstance(path_value, str) or not path_value.strip():
            raise ValueError("请输入快照文件夹路径")
        source = self.data_sync.source
        if isinstance(source, CnAGoogleDriveDataSource):
            return self.data_sync.configure_source(
                lambda: source.configure_fallback(path_value.strip()),
                "已选择本地数据包，等待从本地同步",
            )
        if not isinstance(source, CnALocalSnapshotDataSource):
            raise ValueError("当前数据源不使用本地文件夹")
        return self.data_sync.configure_source(
            lambda: source.configure(path_value.strip()),
            "文件夹已就绪，等待手动同步",
        )

    def choose_snapshot_directory(self) -> dict[str, object]:
        if not isinstance(
            self.data_sync.source,
            (CnALocalSnapshotDataSource, CnAGoogleDriveDataSource),
        ):
            raise ValueError("当前数据源不使用本地文件夹")
        current = (
            self.data_sync.snapshot().get("fallback_directory")
            or self.data_sync.snapshot().get("source_directory")
        )
        selected = _choose_macos_folder(str(current) if current else None)
        return self.configure_snapshot_directory(str(selected))

    @staticmethod
    def _single(parameters: dict[str, list[str]], name: str) -> str:
        values = parameters.get(name, [""])
        if len(values) != 1:
            raise ValueError(f"参数 {name} 只能提供一次")
        return values[0]

    @classmethod
    def _date(cls, parameters: dict[str, list[str]], name: str) -> date | None:
        value = cls._single(parameters, name).strip()
        if not value:
            return None
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise ValueError(f"参数 {name} 必须使用 YYYY-MM-DD") from None

    @classmethod
    def _integer(
        cls,
        parameters: dict[str, list[str]],
        name: str,
        *,
        default: int,
        minimum: int,
        maximum: int,
    ) -> int:
        value = cls._single(parameters, name).strip()
        if not value:
            return default
        try:
            result = int(value)
        except ValueError:
            raise ValueError(f"参数 {name} 必须是整数") from None
        if result < minimum or result > maximum:
            raise ValueError(f"参数 {name} 必须在 {minimum} 到 {maximum} 之间")
        return result


def _asset(name: str) -> bytes:
    return resources.files("common_stock").joinpath("web_assets", name).read_bytes()


def _choose_macos_folder(initial: str | None) -> Path:
    script = """
on run argv
  try
    if (count of argv) > 0 and item 1 of argv is not "" then
      set selectedFolder to choose folder with prompt "选择 A 股快照文件夹" default location (POSIX file (item 1 of argv))
    else
      set selectedFolder to choose folder with prompt "选择 A 股快照文件夹"
    end if
    return POSIX path of selectedFolder
  on error errorMessage number errorNumber
    if errorNumber is -128 then
      return "__COMMON_STOCK_CANCELLED__"
    end if
    error errorMessage number errorNumber
  end try
end run
"""
    arguments = ["/usr/bin/osascript", "-e", script, "--"]
    if initial:
        arguments.append(initial)
    try:
        result = subprocess.run(
            arguments, capture_output=True, text=True, timeout=300, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("无法打开系统文件夹选择器，请使用下方路径输入") from None
    selected = result.stdout.strip()
    if selected == "__COMMON_STOCK_CANCELLED__":
        raise ValueError("已取消选择，当前文件夹未改变")
    if result.returncode != 0 or not selected:
        raise ValueError("系统文件夹选择器不可用，请使用下方路径输入")
    return Path(selected)


def make_handler(application: InstrumentWebApplication) -> Type[BaseHTTPRequestHandler]:
    class InstrumentRequestHandler(BaseHTTPRequestHandler):
        server_version = "CommonStock/0.1"

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            target = urlsplit(self.path)
            if target.path == "/api/instruments":
                self._serve_api(target.query)
                return
            if target.path == "/api/instrument-suggestions":
                self._serve_pool_call(application.instrument_suggestions, target.query)
                return
            if target.path == "/api/workspace-summary":
                self._serve_pool_call(application.workspace_summary, target.query)
                return
            if target.path == "/api/import-history":
                self._serve_pool_call(application.import_history, target.query)
                return
            if target.path == "/api/daily":
                self._serve_daily_api(target.query)
                return
            if target.path == "/api/market-data/daily":
                self._serve_market_daily_api(target.query)
                return
            if target.path == "/api/manual-pools":
                self._serve_pool_call(application.list_manual_pools, target.query)
                return
            if target.path == "/api/strategies":
                self._serve_pool_call(application.list_strategies, target.query)
                return
            if target.path == "/api/daily-selections":
                self._serve_pool_call(application.daily_selections, target.query)
                return
            if target.path == "/api/factors":
                self._serve_pool_call(application.list_factors, target.query)
                return
            factor_detail = re.fullmatch(
                r"/api/factors/([a-z][a-z0-9._-]{0,127})/([1-9][0-9]*)",
                target.path,
            )
            if factor_detail:
                self._serve_pool_call(
                    lambda query: application.factor_detail(
                        factor_detail.group(1), int(factor_detail.group(2)), query
                    ),
                    target.query,
                )
                return
            run_factors = re.fullmatch(
                r"/api/strategy-runs/([1-9][0-9]*)/factor-history",
                target.path,
            )
            if run_factors:
                try:
                    self._send_json(
                        HTTPStatus.OK,
                        application.run_factor_history(
                            int(run_factors.group(1)), target.query
                        ),
                    )
                except (ValueError, StrategyRuntimeError) as error:
                    self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                return
            strategy_run = re.fullmatch(r"/api/strategy-runs/([1-9][0-9]*)", target.path)
            if strategy_run:
                try:
                    self._send_json(HTTPStatus.OK, application.strategies.get_run(int(strategy_run.group(1))))
                except StrategyRuntimeError as error:
                    self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                return
            strategy_factors = re.fullmatch(
                r"/api/strategies/([1-9][0-9]*)/factor-history",
                target.path,
            )
            if strategy_factors:
                try:
                    self._send_json(
                        HTTPStatus.OK,
                        application.strategy_factor_history(
                            int(strategy_factors.group(1)), target.query
                        ),
                    )
                except (ValueError, StrategyRuntimeError) as error:
                    self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                return
            strategy = re.fullmatch(r"/api/strategies/([1-9][0-9]*)", target.path)
            if strategy:
                try:
                    self._send_json(HTTPStatus.OK, application.strategies.get_config(int(strategy.group(1))))
                except StrategyRuntimeError as error:
                    self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                return
            validation = re.fullmatch(r"/api/strategy-validations/([1-9][0-9]*)", target.path)
            validation_factors = re.fullmatch(
                r"/api/strategy-validations/([1-9][0-9]*)/factor-history",
                target.path,
            )
            if validation_factors:
                try:
                    self._send_json(
                        HTTPStatus.OK,
                        application.validation_factor_history(
                            int(validation_factors.group(1)), target.query
                        ),
                    )
                except (ValueError, StrategyRuntimeError) as error:
                    self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                return
            if validation:
                try:
                    self._send_json(HTTPStatus.OK, application.strategies.get_validation(int(validation.group(1))))
                except StrategyRuntimeError as error:
                    self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                return
            pool_members = re.fullmatch(r"/api/manual-pools/([1-9][0-9]*)/members", target.path)
            if pool_members:
                self._serve_pool_call(
                    lambda query: application.manual_pool_view(pool_members.group(1), query),
                    target.query,
                )
                return
            if target.path in {"/api/data-sync", "/api/snapshot-import"}:
                self._send_json(HTTPStatus.OK, application.data_sync_status())
                return
            asset = ASSET_TYPES.get(target.path)
            if asset is None and re.fullmatch(
                r"/factors/(?:new|[a-z][a-z0-9._-]{0,127}/[1-9][0-9]*(?:/edit)?)",
                target.path,
            ):
                asset = ("factors.html", "text/html; charset=utf-8")
            if asset is None and re.fullmatch(r"/strategies/(new|[1-9][0-9]*)", target.path):
                asset = ("strategies.html", "text/html; charset=utf-8")
            if asset is None:
                self._json_error(HTTPStatus.NOT_FOUND, "没有找到这个页面")
                return
            name, content_type = asset
            try:
                self._send(HTTPStatus.OK, _asset(name), content_type)
            except OSError:
                self._json_error(HTTPStatus.INTERNAL_SERVER_ERROR, "页面资源读取失败")

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            target = urlsplit(self.path)
            print(f"[web] POST {target.path} received", flush=True)
            if target.path in {"/api/factors", "/api/factors/test"}:
                if target.query:
                    self._json_error(
                        HTTPStatus.BAD_REQUEST, "因子写入接口不接受查询参数"
                    )
                    return
                try:
                    payload = self._read_json()
                    if target.path == "/api/factors":
                        result = application.save_factor(payload)
                        status = HTTPStatus.CREATED
                    else:
                        result = application.test_factor(payload)
                        status = HTTPStatus.OK
                except (
                    ValueError, DatabaseFactorError, json.JSONDecodeError
                ) as error:
                    self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                    return
                except sqlite3.OperationalError:
                    self._json_error(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        "数据库正在处理其他研究任务，请稍后重试",
                    )
                    return
                self._send_json(status, result)
                return
            if target.path == "/api/manual-pools":
                try:
                    result = application.create_manual_pool(self._read_json())
                except (ValueError, StockPoolError, json.JSONDecodeError) as error:
                    self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                    return
                self._send_json(HTTPStatus.CREATED, result)
                return
            if target.path in {"/api/strategies", "/api/strategy-runs", "/api/strategy-test-runs", "/api/strategy-validations", "/api/strategy-backruns"}:
                try:
                    payload = self._read_json()
                    if target.path == "/api/strategies":
                        result = application.save_strategy(payload); status = HTTPStatus.CREATED
                    elif target.path == "/api/strategy-runs":
                        result = application.run_strategy(payload, test=False); status = HTTPStatus.CREATED
                    elif target.path == "/api/strategy-test-runs":
                        result = application.run_strategy(payload, test=True); status = HTTPStatus.CREATED
                    else:
                        result = application.validate_strategy(payload); status = HTTPStatus.CREATED
                except (ValueError, StrategyRuntimeError, json.JSONDecodeError) as error:
                    self._json_error(HTTPStatus.BAD_REQUEST, str(error)); return
                except sqlite3.OperationalError:
                    self._json_error(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        "数据库正在处理其他研究任务，请稍后重试",
                    ); return
                self._send_json(status, result); return
            pool_members = re.fullmatch(r"/api/manual-pools/([1-9][0-9]*)/members", target.path)
            if pool_members:
                try:
                    result = application.add_manual_pool_member(
                        pool_members.group(1), self._read_json()
                    )
                except (ValueError, StockPoolError, json.JSONDecodeError) as error:
                    self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                    return
                self._send_json(HTTPStatus.CREATED, result)
                return
            if target.path in {
                "/api/snapshot-directory/select", "/api/snapshot-directory"
            }:
                if self.client_address[0] not in {"127.0.0.1", "::1"}:
                    self._json_error(
                        HTTPStatus.FORBIDDEN, "文件夹选择只允许从本机访问"
                    )
                    return
                try:
                    payload = self._read_json()
                    if target.path == "/api/snapshot-directory/select":
                        if payload:
                            raise ValueError("系统选择请求不接受参数")
                        state = application.choose_snapshot_directory()
                    else:
                        if set(payload) != {"path"}:
                            raise ValueError("路径请求只接受 path")
                        state = application.configure_snapshot_directory(
                            payload["path"]
                        )
                except (ValueError, SnapshotImportError, DriveSyncError) as error:
                    self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                    return
                self._send_json(HTTPStatus.OK, state)
                return
            if target.path in {"/data-sync", "/snapshot-import"}:
                try:
                    started = application.start_data_sync({})
                except ValueError as error:
                    print(f"[web] POST {target.path} rejected: configuration", flush=True)
                    self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                    return
                state = application.data_sync.snapshot()
                print(
                    f"[web] POST {target.path} native accepted={started} "
                    f"generation={state.get('generation')} state={state.get('state')}",
                    flush=True,
                )
                self._redirect("/?snapshot_import_started=1")
                return
            if target.path not in {"/api/data-sync", "/api/snapshot-import"}:
                self._json_error(HTTPStatus.NOT_FOUND, "没有找到这个接口")
                return
            try:
                payload = self._read_json()
                started = application.start_data_sync(payload)
            except (ValueError, DriveSyncError, json.JSONDecodeError) as error:
                self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                return
            if not started:
                print("[web] POST data-sync conflict", flush=True)
                self._json_error(HTTPStatus.CONFLICT, "数据同步任务已在运行")
                return
            state = application.data_sync.snapshot()
            print(
                f"[web] POST {target.path} accepted "
                f"generation={state.get('generation')} state={state.get('state')}",
                flush=True,
            )
            self._send_json(HTTPStatus.ACCEPTED, state)

        def do_PUT(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            target = urlsplit(self.path)
            strategy = re.fullmatch(r"/api/strategies/([1-9][0-9]*)", target.path)
            if strategy is None or target.query:
                self._json_error(HTTPStatus.NOT_FOUND, "没有找到这个接口")
                return
            try:
                result = application.update_strategy(
                    int(strategy.group(1)), self._read_json()
                )
            except (ValueError, StrategyRuntimeError, json.JSONDecodeError) as error:
                self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                return
            self._send_json(HTTPStatus.OK, result)

        def do_PATCH(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            target = urlsplit(self.path)
            strategy = re.fullmatch(
                r"/api/strategies/([1-9][0-9]*)/enabled", target.path
            )
            if strategy is None or target.query:
                self._json_error(HTTPStatus.NOT_FOUND, "没有找到这个接口")
                return
            try:
                result = application.set_strategy_enabled(
                    int(strategy.group(1)), self._read_json()
                )
            except (ValueError, StrategyRuntimeError, json.JSONDecodeError) as error:
                self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                return
            self._send_json(HTTPStatus.OK, result)


        def do_DELETE(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            target = urlsplit(self.path)
            if target.query:
                self._json_error(HTTPStatus.BAD_REQUEST, "删除请求不接受查询参数")
                return
            pool = re.fullmatch(r"/api/manual-pools/([1-9][0-9]*)", target.path)
            member = re.fullmatch(
                r"/api/manual-pools/([1-9][0-9]*)/members/([A-Za-z0-9._-]{1,32})",
                target.path,
            )
            try:
                if pool:
                    application.stock_pools.delete_pool(pool.group(1))
                elif member:
                    application.stock_pools.remove_member(
                        member.group(1), member.group(2)
                    )
                else:
                    self._json_error(HTTPStatus.NOT_FOUND, "没有找到这个接口")
                    return
            except StockPoolError as error:
                self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                return
            self._send_json(HTTPStatus.OK, {"deleted": True})

        def _read_json(self) -> dict[str, object]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 65536:
                raise ValueError("请求大小无效")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("请求必须是 JSON 对象")
            return payload

        def _serve_api(self, query_string: str) -> None:
            try:
                payload = application.query(query_string)
            except ValueError as error:
                self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                return
            except InstrumentCatalogError:
                self._json_error(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    "标的目录暂时无法读取，请检查数据库文件",
                )
                return
            self._send_json(HTTPStatus.OK, payload)

        def _serve_daily_api(self, query_string: str) -> None:
            try:
                payload = application.query_daily(query_string)
            except ValueError as error:
                self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                return
            self._send_json(HTTPStatus.OK, payload)

        def _serve_market_daily_api(self, query_string: str) -> None:
            try:
                payload = application.query_market_daily(query_string)
            except ValueError as error:
                self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                return
            self._send_json(HTTPStatus.OK, payload)

        def _serve_pool_call(self, call: Any, query_string: str) -> None:
            try:
                payload = call(query_string)
            except (ValueError, StockPoolError) as error:
                self._json_error(HTTPStatus.BAD_REQUEST, str(error))
                return
            self._send_json(HTTPStatus.OK, payload)

        def _json_error(self, status: HTTPStatus, message: str) -> None:
            self._send_json(status, {"error": message})

        def _redirect(self, location: str) -> None:
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
            self._send(status, body, "application/json; charset=utf-8")

        def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'")
            self.end_headers()
            self.wfile.write(body)

        def send_response(self, code: int, message: str | None = None) -> None:
            path = urlsplit(self.path).path
            print(f"[web] {self.command} {path} -> {code}", flush=True)
            super().send_response(code, message)

        def log_message(self, format: str, *args: object) -> None:
            # Keep local output concise and never include database content.
            return

    return InstrumentRequestHandler


def create_server(
    database_path: Path | str,
    runtime_market: str,
    host: str = "127.0.0.1",
    port: int = 8000,
    snapshot_directory: Path | None = None,
) -> ThreadingHTTPServer:
    application = InstrumentWebApplication(
        database_path, runtime_market, snapshot_directory
    )
    return ThreadingHTTPServer((host, port), make_handler(application))


def serve(
    database_path: Path | str,
    runtime_market: str,
    host: str = "127.0.0.1",
    port: int = 8000,
    snapshot_directory: Path | None = None,
) -> None:
    server = create_server(
        database_path, runtime_market, host, port, snapshot_directory
    )
    address, actual_port = server.server_address[:2]
    active_market = market_config(runtime_market)
    print(
        f"{active_market.label}研究页面已启动：http://{address}:{actual_port}"
    )
    print(f"数据库：{Path(database_path).expanduser()}")
    print("按 Ctrl+C 停止服务")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
