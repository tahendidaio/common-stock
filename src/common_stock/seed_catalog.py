"""One-way seed initialization for a market-scoped instrument catalog."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sqlite3

from .config import MarketConfig, MarketConfigurationError
from .instrument_catalog import InstrumentCatalog


@dataclass(frozen=True)
class SeedSyncResult:
    total: int
    created: int
    existing: int

    def to_dict(self) -> dict[str, int]:
        return {
            "total": self.total,
            "created": self.created,
            "existing": self.existing,
        }


def migrate_cn_a_identities(catalog: InstrumentCatalog) -> int:
    """Atomically rewrite legacy exchange identities without overwriting targets."""
    catalog.initialize()
    try:
        connection = sqlite3.connect(str(catalog.database_path), timeout=5.0)
        connection.row_factory = sqlite3.Row
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                "SELECT id, market, symbol FROM instruments "
                "WHERE market IN ('SSE', 'SZSE') ORDER BY id"
            ).fetchall()
            changes: list[tuple[str, int]] = []
            for row in rows:
                suffix = ".SH" if row["market"] == "SSE" else ".SZ"
                symbol = str(row["symbol"])
                target_symbol = symbol if symbol.endswith(suffix) else symbol + suffix
                conflict = connection.execute(
                    "SELECT id FROM instruments WHERE market = 'CN_A' AND symbol = ?",
                    (target_symbol,),
                ).fetchone()
                if conflict is not None:
                    raise MarketConfigurationError(
                        "cannot migrate legacy A-share identity because target exists: "
                        f"CN_A:{target_symbol}"
                    )
                changes.append((target_symbol, int(row["id"])))
            for target_symbol, row_id in changes:
                connection.execute(
                    "UPDATE instruments SET market = 'CN_A', symbol = ? WHERE id = ?",
                    (target_symbol, row_id),
                )
            return len(changes)
    except sqlite3.Error as error:
        raise MarketConfigurationError(
            f"cannot migrate legacy A-share identities: {error}"
        ) from None
    finally:
        if "connection" in locals():
            connection.close()


def load_seed_codes(path: Path) -> tuple[str, ...]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise MarketConfigurationError(f"cannot read seed file {path}: {error}") from None
    codes = tuple(line.strip() for line in lines if line.strip())
    if len(codes) != len(set(codes)):
        raise MarketConfigurationError(f"seed file contains duplicate codes: {path}")
    return codes


def sync_market_seed(
    catalog: InstrumentCatalog,
    config: MarketConfig,
) -> SeedSyncResult:
    codes = load_seed_codes(config.seed_path)
    created = 0
    for code in codes:
        market, symbol, currency = config.seed_identity(code)
        if catalog.get(market, symbol) is not None:
            continue
        catalog.create(
            market,
            symbol,
            f"{code}（基础信息待补全）",
            currency,
            source="seed_pending",
        )
        created += 1
    return SeedSyncResult(total=len(codes), created=created, existing=len(codes) - created)
