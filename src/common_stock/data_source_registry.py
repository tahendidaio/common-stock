"""Concrete DataSource registry keyed by stable configuration identity."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional, Union

from .config import MarketConfig, MarketConfigurationError
from .data_sync import (
    CryptoApiDataSource,
    DataSyncJob,
    DataSyncOrchestrator,
    UnconfiguredMarketDataProcessor,
    UsApiDataSource,
)
from .google_drive_sync import create_cn_a_google_drive_sync_job


DataSourceFactory = Callable[[Union[Path, str], Optional[Path]], DataSyncJob]


def _cn_a_google_drive(
    database_path: Path | str, source_dir: Path | None
) -> DataSyncJob:
    if source_dir is not None:
        raise MarketConfigurationError(
            "Google Drive 数据源不接受本地快照目录"
        )
    return create_cn_a_google_drive_sync_job(database_path)


def _unconfigured_api(source: UsApiDataSource | CryptoApiDataSource) -> DataSyncJob:
    return DataSyncJob(
        DataSyncOrchestrator(
            source,
            UnconfiguredMarketDataProcessor(),
            object(),
            safe_batch_errors=(ValueError,),
        )
    )


def _us_api(database_path: Path | str, source_dir: Path | None) -> DataSyncJob:
    return _unconfigured_api(UsApiDataSource())


def _crypto_api(database_path: Path | str, source_dir: Path | None) -> DataSyncJob:
    return _unconfigured_api(CryptoApiDataSource())


DATA_SOURCE_FACTORIES: dict[str, DataSourceFactory] = {
    "cn_a_google_drive": _cn_a_google_drive,
    "us_api": _us_api,
    "crypto_api": _crypto_api,
}


def create_market_data_sync(
    market: MarketConfig,
    database_path: Path | str,
    source_dir: Path | None = None,
) -> DataSyncJob:
    """Create exactly the implementation named by MarketConfig.data_source."""
    configured = market.data_source
    try:
        factory = DATA_SOURCE_FACTORIES[configured.source_key]
    except KeyError:
        raise MarketConfigurationError(
            f"unregistered data source key: {configured.source_key}"
        ) from None
    job = factory(database_path, source_dir)
    actual = job.source.descriptor
    if (
        actual.source_key != configured.source_key
        or actual.implementation != configured.implementation
        or actual.source_type != configured.source_type
    ):
        raise MarketConfigurationError(
            f"data source registry mismatch for {configured.source_key}"
        )
    return job
