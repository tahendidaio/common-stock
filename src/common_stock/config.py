"""Runtime market configuration and stable local paths."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re


APPLICATION_SUPPORT_DIR = Path.home() / "Library" / "Application Support" / "common-stock"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
SEEDS_DIR = PROJECT_ROOT / "seeds"


class MarketConfigurationError(ValueError):
    """Invalid runtime market or seed code."""


@dataclass(frozen=True)
class DataSourceConfig:
    source_key: str
    implementation: str
    source_type: str
    label: str
    requires_file_selection: bool
    implemented: bool
    public_manifest_url: str | None = None


@dataclass(frozen=True)
class MarketMetricDisplay:
    key: str
    field: str
    label: str
    unit: str
    optional: bool = False
    scale: float = 1.0

    def to_dict(self) -> dict[str, object]:
        return {
            "key": self.key, "field": self.field, "label": self.label,
            "unit": self.unit, "optional": self.optional, "scale": self.scale,
        }


@dataclass(frozen=True)
class MarketDataDisplayConfig:
    price_label: str
    price_unit: str
    default_lower_metric_key: str
    lower_metrics: tuple[MarketMetricDisplay, ...]

    def __post_init__(self) -> None:
        keys = [metric.key for metric in self.lower_metrics]
        if len(keys) != len(set(keys)):
            raise MarketConfigurationError("market display metric keys must be unique")
        if self.default_lower_metric_key not in keys:
            raise MarketConfigurationError("default lower metric must exist in lower_metrics")
        if any(metric.scale <= 0 for metric in self.lower_metrics):
            raise MarketConfigurationError("market display metric scale must be positive")

    def to_dict(self) -> dict[str, object]:
        return {
            "price_label": self.price_label,
            "price_unit": self.price_unit,
            "default_lower_metric_key": self.default_lower_metric_key,
            "lower_metrics": [metric.to_dict() for metric in self.lower_metrics],
        }


@dataclass(frozen=True)
class MarketConfig:
    key: str
    label: str
    database_filename: str
    seed_filename: str
    catalog_markets: tuple[str, ...]
    currency: str
    adapter_status: str
    data_source: DataSourceConfig
    market_data_display: MarketDataDisplayConfig

    @property
    def database_path(self) -> Path:
        return APPLICATION_SUPPORT_DIR / self.database_filename

    @property
    def seed_path(self) -> Path:
        return SEEDS_DIR / self.seed_filename

    def seed_identity(self, code: str) -> tuple[str, str, str]:
        value = code.strip().upper()
        if self.key == "CN_A":
            if re.fullmatch(r"[0-9]{6}\.(SH|SZ)", value) is None:
                raise MarketConfigurationError(
                    f"CN_A seed code must look like 600519.SH or 000001.SZ: {code}"
                )
            return ("CN_A", value, "CNY")
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,31}", value):
            raise MarketConfigurationError(f"invalid {self.key} seed code: {code}")
        return (self.catalog_markets[0], value, self.currency)


MARKETS = {
    "CN_A": MarketConfig(
        key="CN_A",
        label="A 股",
        database_filename="common-stock-cn-a.sqlite",
        seed_filename="cn_a.txt",
        catalog_markets=("CN_A",),
        currency="CNY",
        adapter_status="AKShare 基础信息后台补全",
        data_source=DataSourceConfig(
            source_key="cn_a_google_drive",
            implementation="CnAGoogleDriveDataSource",
            source_type="google_drive",
            label="Google Drive A 股数据链",
            requires_file_selection=False,
            implemented=True,
            public_manifest_url="",
        ),
        market_data_display=MarketDataDisplayConfig(
            price_label="前复权价格", price_unit="CNY",
            default_lower_metric_key="raw_amount",
            lower_metrics=(
                MarketMetricDisplay("raw_amount", "amount", "成交额", "亿元", True, 100_000_000.0),
                MarketMetricDisplay("raw_volume", "volume", "原始成交量", "股", True),
            ),
        ),
    ),
    "US": MarketConfig(
        key="US",
        label="美股",
        database_filename="common-stock-us.sqlite",
        seed_filename="us.txt",
        catalog_markets=("US",),
        currency="USD",
        adapter_status="基础信息适配器暂未配置",
        data_source=DataSourceConfig(
            source_key="us_api", implementation="UsApiDataSource",
            source_type="api", label="美股行情 API",
            requires_file_selection=False, implemented=False,
        ),
        market_data_display=MarketDataDisplayConfig(
            price_label="复权价格", price_unit="USD",
            default_lower_metric_key="raw_volume",
            lower_metrics=(
                MarketMetricDisplay("raw_volume", "volume", "原始成交量", "shares"),
                MarketMetricDisplay("adjusted_volume", "adjusted_volume", "复权成交量", "shares", True),
            ),
        ),
    ),
    "CRYPTO": MarketConfig(
        key="CRYPTO",
        label="加密资产",
        database_filename="common-stock-crypto.sqlite",
        seed_filename="crypto.txt",
        catalog_markets=("CRYPTO",),
        currency="USD",
        adapter_status="基础信息适配器暂未配置",
        data_source=DataSourceConfig(
            source_key="crypto_api", implementation="CryptoApiDataSource",
            source_type="api", label="加密行情 API",
            requires_file_selection=False, implemented=False,
        ),
        market_data_display=MarketDataDisplayConfig(
            price_label="市场价格", price_unit="quote currency",
            default_lower_metric_key="quote_turnover",
            lower_metrics=(
                MarketMetricDisplay("base_volume", "base_volume", "Base volume", "base asset"),
                MarketMetricDisplay("quote_turnover", "quote_turnover", "Quote turnover", "quote currency", True),
            ),
        ),
    ),
}


def market_config(value: str) -> MarketConfig:
    try:
        return MARKETS[value]
    except KeyError:
        choices = ", ".join(MARKETS)
        raise MarketConfigurationError(
            f"unsupported runtime market {value!r}; choose one of: {choices}"
        ) from None


def default_database_path(value: str) -> Path:
    return market_config(value).database_path
