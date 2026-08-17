"""Optional AKShare adapter for one-shot A-share code/name metadata."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Protocol


class AKShareError(ValueError):
    """Safe boundary error for AKShare metadata calls."""


class AKShareConfigurationError(AKShareError):
    """AKShare optional dependency is unavailable."""


class AKShareDataError(AKShareError):
    """AKShare returned malformed or conflicting metadata."""


class AKShareClient(Protocol):
    def stock_info_a_code_name(self) -> Any: ...


@dataclass(frozen=True)
class AKShareMetadataAdapter:
    client: AKShareClient

    @classmethod
    def from_optional_sdk(cls) -> "AKShareMetadataAdapter":
        try:
            import akshare as ak
        except ImportError:
            raise AKShareConfigurationError(
                "AKShare SDK is not installed; install the optional akshare dependency"
            ) from None
        return cls(ak)

    def fetch_a_share_names(self) -> dict[str, str]:
        try:
            value = self.client.stock_info_a_code_name()
        except Exception:
            raise AKShareError("AKShare A-share name request failed") from None
        if hasattr(value, "to_dict"):
            value = value.to_dict(orient="records")
        if not isinstance(value, (list, tuple)):
            raise AKShareDataError("AKShare returned an unsupported result type")

        names: dict[str, str] = {}
        for record in value:
            if not isinstance(record, dict):
                raise AKShareDataError("AKShare returned a non-record row")
            code = str(record.get("code", "")).strip()
            name = str(record.get("name", "")).strip()
            if not re.fullmatch(r"[0-9]{6}", code) or not name:
                raise AKShareDataError("AKShare returned an invalid code or name")
            suffix = self._exchange_suffix(code)
            if suffix is None:
                continue
            symbol = f"{code}.{suffix}"
            previous = names.get(symbol)
            if previous is not None and previous != name:
                raise AKShareDataError(f"AKShare returned conflicting names for {symbol}")
            names[symbol] = name
        if not names:
            raise AKShareDataError("AKShare returned no supported A-share names")
        return names

    @staticmethod
    def _exchange_suffix(code: str) -> str | None:
        # Keep exchange derivation local to the provider boundary. The catalog
        # identity remains CN_A + full symbol and never stores an exchange field.
        if code.startswith(("600", "601", "603", "605", "688", "689")):
            return "SH"
        if code.startswith(("000", "001", "002", "003", "300", "301")):
            return "SZ"
        return None
