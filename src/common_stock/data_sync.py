"""Source-driven market data synchronization orchestration.

The generic layer owns batching, bounded parallel reads, one-writer ordering and
job state. Market-specific normalization and price adjustment stay behind the
MarketDataProcessor boundary.
"""

from __future__ import annotations

from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timezone
import os
from uuid import uuid4
from threading import Lock, Thread
from typing import Any, Callable, Mapping, Protocol, Sequence


@dataclass(frozen=True)
class DataSourceDescriptor:
    source_key: str
    implementation: str
    source_type: str
    label: str
    requires_file_selection: bool
    configured: bool
    status: Mapping[str, object]


@dataclass(frozen=True)
class RawDataBatch:
    market: str
    source_key: str
    source_type: str
    identity: str
    payload: object


@dataclass(frozen=True)
class ProcessedBatch:
    status: str
    metrics: Mapping[str, int]
    new_data_start_date: date | None = None
    new_data_end_date: date | None = None


class DataSource(Protocol):
    @property
    def descriptor(self) -> DataSourceDescriptor: ...

    def items(self, symbols: Sequence[str] | None = None) -> Sequence[object]: ...

    def read(self, item: object) -> RawDataBatch: ...

    def run_id(self) -> str: ...


class MarketDataProcessor(Protocol):
    def process(
        self,
        batch: RawDataBatch,
        repository: object,
        run_id: str,
        compute: Callable[[Callable[[Any], Any], Any], Any],
    ) -> ProcessedBatch: ...

    def finalize(self, summary: dict[str, object]) -> None: ...


class ImportHistoryRecorder(Protocol):
    def begin_run(
        self, *, trigger_type: str, source_type: str, source_label: str,
        source_name: str | None,
    ) -> int: ...

    def finish_run(
        self, run_id: int, *, status: str, result: Mapping[str, object],
        failure_code: str | None = None,
    ) -> None: ...


class UnconfiguredApiDataSource:
    """Contract placeholder for a future credential/config driven API source."""

    source_key = "unconfigured_api"

    def __init__(self, market: str, label: str) -> None:
        self.market = market
        self.label = label

    @property
    def descriptor(self) -> DataSourceDescriptor:
        return DataSourceDescriptor(
            source_key=self.source_key,
            implementation=type(self).__name__,
            source_type="api",
            label=self.label,
            requires_file_selection=False,
            configured=False,
            status={"configuration_status": "adapter_not_implemented"},
        )

    def items(self, symbols: Sequence[str] | None = None) -> Sequence[object]:
        raise ValueError(f"{self.market} API 数据源尚未实现")

    def read(self, item: object) -> RawDataBatch:
        raise ValueError(f"{self.market} API 数据源尚未实现")

    def run_id(self) -> str:
        return f"api:{self.source_key}:unconfigured"


class UsApiDataSource(UnconfiguredApiDataSource):
    """Explicit placeholder bound to the US market configuration."""

    source_key = "us_api"

    def __init__(self) -> None:
        super().__init__("US", "美股行情 API")


class CryptoApiDataSource(UnconfiguredApiDataSource):
    """Explicit placeholder bound to the CRYPTO market configuration."""

    source_key = "crypto_api"

    def __init__(self) -> None:
        super().__init__("CRYPTO", "加密行情 API")


class UnconfiguredMarketDataProcessor:
    def process(
        self,
        batch: RawDataBatch,
        repository: object,
        run_id: str,
        compute: Callable[[Callable[[Any], Any], Any], Any],
    ) -> ProcessedBatch:
        raise ValueError("市场数据处理器尚未实现")

    def finalize(self, summary: dict[str, object]) -> None:
        return


class DataSyncOrchestrator:
    """Read in parallel, process and persist in stable order with one writer."""

    def __init__(
        self,
        source: DataSource,
        processor: MarketDataProcessor,
        repository: object,
        *,
        safe_batch_errors: tuple[type[BaseException], ...],
    ) -> None:
        self.source = source
        self.processor = processor
        self.repository = repository
        self.safe_batch_errors = safe_batch_errors

    def run(
        self,
        *,
        symbols: Sequence[str] | None = None,
        progress: Callable[[dict[str, object]], None] | None = None,
        workers: int | None = None,
    ) -> dict[str, object]:
        items = tuple(self.source.items(symbols))
        worker_count = workers or min(8, max(2, os.cpu_count() or 2))
        if worker_count < 1:
            raise ValueError("workers must be positive")
        descriptor = self.source.descriptor
        run_id = self.source.run_id()
        summary: dict[str, object] = {
            "source_key": descriptor.source_key,
            "source_implementation": descriptor.implementation,
            "source_type": descriptor.source_type,
            "source_label": descriptor.label,
            **descriptor.status,
            "run_id": run_id,
            "phase": "importing",
            "total": len(items),
            "workers": worker_count,
            "imported": 0,
            "skipped": 0,
            "failed": 0,
            "failures": [],
        }
        pending: deque[tuple[object, Future[RawDataBatch]]] = deque()
        iterator = iter(items)
        with ThreadPoolExecutor(
            max_workers=worker_count,
            thread_name_prefix="common-stock-data-reader",
        ) as executor:
            for _ in range(min(len(items), worker_count * 2)):
                item = next(iterator, None)
                if item is None:
                    break
                pending.append((item, executor.submit(self.source.read, item)))
            current = 0
            while pending:
                item, future = pending.popleft()
                current += 1
                identity = str(item)
                try:
                    batch = future.result()
                    identity = batch.identity
                    bars = getattr(batch.payload, "bars", ())
                    dates = [getattr(bar, "trade_date", None) for bar in bars]
                    dates = [value for value in dates if value is not None]
                    if dates:
                        batch_start = min(dates).isoformat()
                        batch_end = max(dates).isoformat()
                        summary["data_start_date"] = min(
                            filter(None, (summary.get("data_start_date"), batch_start))
                        )
                        summary["data_end_date"] = max(
                            filter(None, (summary.get("data_end_date"), batch_end))
                        )

                    def compute(function: Callable[[Any], Any], value: Any) -> Any:
                        return executor.submit(function, value).result()

                    outcome = self.processor.process(
                        batch, self.repository, run_id, compute
                    )
                    summary[outcome.status] = int(summary[outcome.status]) + 1
                    for name, value in outcome.metrics.items():
                        summary[name] = int(summary.get(name, 0)) + value
                    if outcome.new_data_start_date is not None:
                        new_start = outcome.new_data_start_date.isoformat()
                        current_start = summary.get("new_data_start_date")
                        summary["new_data_start_date"] = (
                            min(str(current_start), new_start)
                            if current_start else new_start
                        )
                    if outcome.new_data_end_date is not None:
                        new_end = outcome.new_data_end_date.isoformat()
                        current_end = summary.get("new_data_end_date")
                        summary["new_data_end_date"] = (
                            max(str(current_end), new_end)
                            if current_end else new_end
                        )
                except self.safe_batch_errors:
                    summary["failed"] = int(summary["failed"]) + 1
                    failures = summary["failures"]
                    assert isinstance(failures, list)
                    failures.append(
                        {"item": identity, "category": "invalid_source_batch"}
                    )
                next_item = next(iterator, None)
                if next_item is not None:
                    pending.append(
                        (next_item, executor.submit(self.source.read, next_item))
                    )
                summary["current"] = current
                summary["current_item"] = identity
                summary["phase"] = "importing"
                self.processor.finalize(summary)
                if progress:
                    progress(dict(summary))
        self.processor.finalize(summary)
        return summary


class DataSyncJob:
    """Asynchronous, single-run facade shared by Web and external callers."""

    _MAX_LOG_ENTRIES = 240

    def __init__(
        self,
        orchestrator: DataSyncOrchestrator,
        history: ImportHistoryRecorder | None = None,
    ) -> None:
        self.orchestrator = orchestrator
        self.source = orchestrator.source
        self.history = history
        self._lock = Lock()
        # A generation number only identifies runs inside one Web process.  The
        # browser also needs a process identity so a service restart cannot make
        # a fresh generation=0 look older than the interrupted generation.
        self._instance_id = uuid4().hex
        self._log_sequence = 0
        descriptor = self.source.descriptor
        self._status: dict[str, object] = {
            "instance_id": self._instance_id,
            "state": "idle" if descriptor.configured else "not_configured",
            "message": (
                "等待手动同步" if descriptor.configured else "当前数据源尚未配置"
            ),
            "source_type": descriptor.source_type,
            "source_key": descriptor.source_key,
            "source_implementation": descriptor.implementation,
            "source_label": descriptor.label,
            "source_requires_file_selection": descriptor.requires_file_selection,
            "source_configured": descriptor.configured,
            **descriptor.status,
            "phase": "idle",
            "current": 0,
            "total": 0,
            "current_csv": None,
            "package_current": 0,
            "package_total": 0,
            "download_bytes": 0,
            "download_total_bytes": 0,
            "download_percent": 0,
            "imported": 0,
            "skipped": 0,
            "failed": 0,
            "last_error": None,
            "generation": 0,
            "started_at": None,
            "finished_at": None,
            "trigger_type": None,
            "history_run_id": None,
            "logs": [],
        }

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            snapshot = dict(self._status)
            snapshot["logs"] = list(self._status.get("logs", []))
            return snapshot

    def refresh_source(self, message: str = "数据源已就绪，等待手动同步") -> dict[str, object]:
        descriptor = self.source.descriptor
        with self._lock:
            if self._status["state"] == "running":
                raise ValueError("同步进行中，不能修改数据源")
            return self._refresh_source_unlocked(descriptor, message)

    def refresh_source_status(self, message: str) -> dict[str, object]:
        """Merge a read-only source probe without erasing the last run result."""
        descriptor = self.source.descriptor
        with self._lock:
            if self._status["state"] == "running":
                raise ValueError("同步进行中，不能刷新数据源")
            self._status.update(
                source_type=descriptor.source_type,
                source_key=descriptor.source_key,
                source_implementation=descriptor.implementation,
                source_label=descriptor.label,
                source_requires_file_selection=descriptor.requires_file_selection,
                source_configured=descriptor.configured,
                **descriptor.status,
            )
            if self._status["state"] in {"idle", "not_configured"}:
                self._status.update(
                    state="idle" if descriptor.configured else "not_configured",
                    message=message,
                    last_error=None,
                )
            return dict(self._status)

    def configure_source(
        self, configure: Callable[[], None],
        message: str = "数据源已就绪，等待手动同步",
    ) -> dict[str, object]:
        with self._lock:
            if self._status["state"] == "running":
                raise ValueError("同步进行中，不能修改数据源")
            configure()
            return self._refresh_source_unlocked(self.source.descriptor, message)

    def _refresh_source_unlocked(
        self, descriptor: DataSourceDescriptor, message: str
    ) -> dict[str, object]:
        self._status.update(
                state="idle" if descriptor.configured else "not_configured",
                message=message,
                source_type=descriptor.source_type,
                source_key=descriptor.source_key,
                source_implementation=descriptor.implementation,
                source_label=descriptor.label,
                source_requires_file_selection=descriptor.requires_file_selection,
                source_configured=descriptor.configured,
                **descriptor.status,
                phase="idle",
                current=0,
                total=0,
                current_csv=None,
                package_current=0,
                package_total=0,
                download_bytes=0,
                download_total_bytes=0,
                download_percent=0,
                last_error=None,
                finished_at=None,
                logs=[],
            )
        self._log_sequence = 0
        return dict(self._status)

    def start(self, *, trigger_type: str = "manual") -> bool:
        if trigger_type not in {"manual", "automatic"}:
            raise ValueError("同步触发方式只能是 manual 或 automatic")
        with self._lock:
            if self._status["state"] == "running":
                return False
            descriptor = self.source.descriptor
            if not descriptor.configured:
                raise ValueError("当前数据源尚未配置，不能同步")
            source_type = descriptor.source_type
            source_name = descriptor.status.get("source_directory")
            if descriptor.status.get("fallback_active"):
                source_type = "local_snapshot"
                source_name = descriptor.status.get("fallback_directory")
            history_run_id = None
            if self.history is not None:
                history_run_id = self.history.begin_run(
                    trigger_type=trigger_type,
                    source_type=source_type,
                    source_label=(
                        "本地 A 股数据包"
                        if source_type == "local_snapshot" else descriptor.label
                    ),
                    source_name=(
                        None if source_name is None else str(source_name)
                    ),
                )
            generation = int(self._status["generation"]) + 1
            self._status.update(
                state="running",
                message=f"正在同步{descriptor.label}",
                **descriptor.status,
                phase="starting",
                current=0,
                total=0,
                current_csv=None,
                package_current=0,
                package_total=0,
                download_bytes=0,
                download_total_bytes=0,
                download_percent=0,
                imported=0,
                skipped=0,
                failed=0,
                last_error=None,
                generation=generation,
                started_at=datetime.now(timezone.utc).isoformat(),
                finished_at=None,
                trigger_type=trigger_type,
                history_run_id=history_run_id,
                logs=[],
            )
            self._log_sequence = 0
            self._append_log_unlocked(
                f"同步任务已创建 · {descriptor.label}", "info"
            )
        Thread(target=self._run, daemon=True, name="common-stock-data-sync").start()
        return True

    def _run(self) -> None:
        try:
            result = self.orchestrator.run(progress=self._progress)
            state = "completed" if not result["failed"] else "partial"
            with self._lock:
                self._status.update(
                    result,
                    state=state,
                    message="数据同步完成",
                    phase="completed",
                    finished_at=datetime.now(timezone.utc).isoformat(),
                )
                self._append_log_unlocked(
                    "同步完成 · "
                    f"导入 {int(result.get('imported', 0))} 个文件，"
                    f"新增 {int(result.get('new_rows', 0)):,} 行，"
                    f"修订 {int(result.get('revised_rows', 0)):,} 行",
                    "success",
                )
                history_run_id = self._status.get("history_run_id")
            if self.history is not None and isinstance(history_run_id, int):
                try:
                    self.history.finish_run(
                        history_run_id, status=state, result=result
                    )
                except Exception:
                    with self._lock:
                        self._append_log_unlocked(
                            "同步已完成，但导入记录写入失败", "error"
                        )
        except Exception:
            # Background jobs expose a stable category, never raw supplier details.
            with self._lock:
                self._status.update(
                    state="failed",
                    message="数据同步失败",
                    phase="failed",
                    last_error="数据源或数据库不可用",
                    finished_at=datetime.now(timezone.utc).isoformat(),
                )
                self._append_log_unlocked(
                    "同步中止 · 数据文件校验、缓存或数据库写入失败",
                    "error",
                )
                history_run_id = self._status.get("history_run_id")
                failure_result = dict(self._status)
            if self.history is not None and isinstance(history_run_id, int):
                try:
                    self.history.finish_run(
                        history_run_id,
                        status="failed",
                        result=failure_result,
                        failure_code="sync_failed",
                    )
                except Exception:
                    # The import failure remains authoritative even if its audit
                    # row cannot be finalized; startup can still expose it as running.
                    pass

    def _progress(self, values: dict[str, object]) -> None:
        with self._lock:
            previous = dict(self._status)
            self._status.update(values)
            self._log_progress_unlocked(previous)

    def _log_progress_unlocked(self, previous: Mapping[str, object]) -> None:
        phase = str(self._status.get("phase") or "")
        previous_phase = str(previous.get("phase") or "")
        filename = str(self._status.get("current_file") or "数据文件")
        current_file = int(self._status.get("current") or 0)
        total_files = int(self._status.get("total") or 0)

        if current_file and (
            current_file != int(previous.get("current") or 0)
            or filename != str(previous.get("current_file") or "")
        ):
            self._append_log_unlocked(
                f"开始处理文件 {current_file}/{total_files or '?'} · {filename}"
            )

        if phase != previous_phase:
            if phase == "preparing":
                self._append_log_unlocked(
                    f"远端文件链校验完成 · 待处理 {total_files} 个文件"
                )
            elif phase == "downloading":
                total = int(self._status.get("download_total_bytes") or 0)
                self._append_log_unlocked(
                    f"开始下载 · {filename} · {_format_log_bytes(total)}"
                )
            elif phase == "extracting":
                self._append_log_unlocked(
                    f"文件校验通过，开始解压 · {filename}"
                )
            elif phase == "cached":
                self._append_log_unlocked(
                    f"已命中本地缓存 · {filename}"
                )
            elif phase == "importing":
                self._append_log_unlocked(
                    f"开始导入行情并计算 qfq · {filename}"
                )

        if phase == "downloading":
            percent = int(self._status.get("download_percent") or 0)
            previous_percent = int(previous.get("download_percent") or 0)
            crossed_milestone = percent == 100 or percent // 10 > previous_percent // 10
            if crossed_milestone and percent != previous_percent:
                downloaded = int(self._status.get("download_bytes") or 0)
                total = int(self._status.get("download_total_bytes") or 0)
                self._append_log_unlocked(
                    f"下载 {percent}% · {_format_log_bytes(downloaded)} / "
                    f"{_format_log_bytes(total)}"
                )

        package_current = int(self._status.get("package_current") or 0)
        previous_package = int(previous.get("package_current") or 0)
        package_total = int(self._status.get("package_total") or 0)
        should_log_batch = (
            phase == "importing"
            and package_current != previous_package
            and (
                package_current == 1
                or package_current == package_total
                or package_current % 100 == 0
            )
        )
        if should_log_batch:
            current_csv = str(self._status.get("current_csv") or filename)
            processed = sum(
                int(self._status.get(key) or 0)
                for key in ("new_rows", "revised_rows", "unchanged_rows")
            )
            qfq = int(self._status.get("qfq_rebuilt") or 0) + int(
                self._status.get("qfq_appended") or 0
            )
            self._append_log_unlocked(
                f"CSV {package_current}/{package_total or '?'} · {current_csv} · "
                f"累计 {processed:,} 行 · qfq {qfq:,} 只"
            )

        imported = int(self._status.get("imported") or 0)
        if imported > int(previous.get("imported") or 0):
            self._append_log_unlocked(
                f"数据文件导入完成 · {filename} · "
                f"新增 {int(self._status.get('new_rows') or 0):,} 行 · "
                f"修订 {int(self._status.get('revised_rows') or 0):,} 行",
                "success",
            )

    def _append_log_unlocked(self, message: str, level: str = "info") -> None:
        logs = self._status.setdefault("logs", [])
        assert isinstance(logs, list)
        if logs and logs[-1].get("message") == message:
            return
        self._log_sequence += 1
        logs.append({
            "sequence": self._log_sequence,
            "at": datetime.now(timezone.utc).isoformat(),
            "level": level,
            "message": message,
        })
        if len(logs) > self._MAX_LOG_ENTRIES:
            del logs[:-self._MAX_LOG_ENTRIES]


def _format_log_bytes(value: int) -> str:
    if value < 1024:
        return f"{value} B"
    if value < 1024 ** 2:
        return f"{value / 1024:.1f} KB"
    if value < 1024 ** 3:
        return f"{value / 1024 ** 2:.1f} MB"
    return f"{value / 1024 ** 3:.2f} GB"
