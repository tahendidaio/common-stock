"""Non-blocking, best-effort instrument metadata enrichment."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Queue
from threading import Lock, Thread
from typing import Callable, TypeVar

from .akshare_adapter import (
    AKShareDataError,
    AKShareError,
    AKShareMetadataAdapter,
)
from .config import MarketConfig
from .instrument_catalog import InstrumentCatalog


T = TypeVar("T")
SNAPSHOT_TIMEOUT_SECONDS = 30.0
_active_lock = Lock()
_active_databases: set[str] = set()


class EnrichmentStatus:
    def __init__(self, market: MarketConfig) -> None:
        self._lock = Lock()
        self._payload: dict[str, object] = {
            "state": "not_configured" if market.key != "CN_A" else "scheduled",
            "message": market.adapter_status,
            "total": 0,
            "succeeded": 0,
            "failed": 0,
            "last_error": None,
            "updated_at": _now(),
        }

    def update(self, **values: object) -> None:
        with self._lock:
            self._payload.update(values)
            self._payload["updated_at"] = _now()

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return dict(self._payload)


def start_metadata_enrichment(
    catalog: InstrumentCatalog,
    market: MarketConfig,
) -> EnrichmentStatus:
    status = EnrichmentStatus(market)
    if market.key != "CN_A":
        return status
    database_key = str(Path(catalog.database_path).resolve())
    with _active_lock:
        if database_key in _active_databases:
            status.update(state="running", message="基础信息补全任务已在运行")
            return status
        _active_databases.add(database_key)
    Thread(
        target=_run_cn_a,
        args=(catalog, status, database_key),
        daemon=True,
        name="common-stock-cn-a-metadata",
    ).start()
    return status


def _run_cn_a(
    catalog: InstrumentCatalog,
    status: EnrichmentStatus,
    database_key: str,
) -> None:
    try:
        pending = tuple(
            entry
            for entry in catalog.list_entries(market="CN_A")
            if entry.source == "seed_pending" or "基础信息待补全" in entry.name
        )
        status.update(
            state="running",
            message="正在后台补全 A 股基础信息",
            total=len(pending),
        )
        if not pending:
            status.update(state="completed", message="没有待补全的标的")
            return
        try:
            adapter = AKShareMetadataAdapter.from_optional_sdk()
        except AKShareError:
            status.update(
                state="unavailable",
                message="基础信息待补全",
                last_error="未安装 AKShare SDK；下次启动会重试",
            )
            return

        try:
            names = _with_timeout(adapter.fetch_a_share_names, SNAPSHOT_TIMEOUT_SECONDS)
        except TimeoutError:
            status.update(
                state="partial",
                message="基础信息仍待补全",
                failed=len(pending),
                last_error="AKShare 请求超时；下次启动会重试",
            )
            return
        except AKShareDataError:
            status.update(
                state="partial",
                message="基础信息仍待补全",
                failed=len(pending),
                last_error="AKShare 返回的数据未通过校验；下次启动会重试",
            )
            return
        except AKShareError:
            status.update(
                state="partial",
                message="基础信息仍待补全",
                failed=len(pending),
                last_error="AKShare 请求失败（网络或供应商服务）；下次启动会重试",
            )
            return
        except Exception:
            status.update(
                state="partial",
                message="基础信息仍待补全",
                failed=len(pending),
                last_error="基础信息补全失败；下次启动会重试",
            )
            return

        succeeded = 0
        failed = 0
        last_error: str | None = None
        for entry in pending:
            try:
                name = names.get(entry.symbol)
                if name is None:
                    failed += 1
                    last_error = "AKShare 列表未返回部分种子代码；下次启动会重试"
                    continue
                if catalog.complete_pending_metadata(
                    "CN_A", entry.symbol, name, "CNY", source="akshare"
                ):
                    succeeded += 1
            except Exception:
                failed += 1
                last_error = "基础信息补全失败；下次启动会重试"
            status.update(succeeded=succeeded, failed=failed, last_error=last_error)
        status.update(
            state="completed" if failed == 0 else "partial",
            message="基础信息补全完成" if failed == 0 else "部分基础信息仍待补全",
        )
    finally:
        with _active_lock:
            _active_databases.discard(database_key)


def _with_timeout(action: Callable[[], T], timeout: float) -> T:
    results: Queue[tuple[bool, object]] = Queue(maxsize=1)

    def invoke() -> None:
        try:
            results.put((True, action()))
        except Exception as error:
            results.put((False, error))

    Thread(target=invoke, daemon=True).start()
    try:
        succeeded, value = results.get(timeout=timeout)
    except Empty:
        raise TimeoutError from None
    if succeeded:
        return value  # type: ignore[return-value]
    raise value  # type: ignore[misc]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
