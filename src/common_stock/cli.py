from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Sequence

from .config import MARKETS, default_database_path
from .csv_adapter import CSVDataAdapter, CSVDataError
from .snapshot_import import SnapshotImportError, import_snapshot_directory
from .domain import CanonicalBar, DataSnapshot, Instrument
from .factors import FactorSpec
from .instrument_catalog import InstrumentCatalog
from .pipeline import RunContext
from .strategy import FilterSpec, ScoreSpec, StrategySpec
from .validation import ValidationSpec


def _aware_datetime(value: str) -> datetime:
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        result = datetime.fromisoformat(normalized)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be an ISO 8601 datetime") from error
    if result.tzinfo is None or result.utcoffset() is None:
        raise argparse.ArgumentTypeError("must include a UTC offset or Z")
    return result


def _positive_int(value: str) -> int:
    try:
        result = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be an integer") from error
    if result <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return result


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("端口必须是整数") from error
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("端口必须在 0 到 65535 之间")
    return port


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="common-stock",
        description="Import and inspect canonical daily OHLCV, then run screening validation.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    import_parser = subparsers.add_parser("import", help="validate and summarize a CSV")
    _data_arguments(import_parser)

    view_parser = subparsers.add_parser("view", help="view one instrument's bars")
    _data_arguments(view_parser)
    view_parser.add_argument("--market", required=True)
    view_parser.add_argument("--symbol", required=True)
    view_parser.add_argument("--currency", required=True)
    view_parser.add_argument("--start", type=_aware_datetime)
    view_parser.add_argument("--end", type=_aware_datetime)

    run_parser = subparsers.add_parser("run", help="run volume-ratio screening and validation")
    _data_arguments(run_parser)
    run_parser.add_argument("--as-of", required=True, type=_aware_datetime)
    run_parser.add_argument("--window", type=_positive_int, default=20)
    run_parser.add_argument("--top-n", type=_positive_int, default=10)
    run_parser.add_argument("--future-periods", type=_positive_int, default=5)
    run_parser.add_argument(
        "--filter-mode", choices=("raw_value", "percentile_rank"), default="raw_value"
    )
    run_parser.add_argument("--filter-min", type=float)
    run_parser.add_argument("--filter-max", type=float)

    instruments_parser = subparsers.add_parser(
        "instruments", help="manage the authoritative SQLite instrument directory"
    )
    instrument_commands = instruments_parser.add_subparsers(
        dest="instrument_command", required=True
    )

    init_parser = instrument_commands.add_parser("init", help="initialize or migrate schema")
    _catalog_database_argument(init_parser)

    add_parser = instrument_commands.add_parser("add", help="create an instrument")
    _catalog_database_argument(add_parser)
    _catalog_identity_arguments(add_parser)
    add_parser.add_argument("--name", required=True)
    add_parser.add_argument("--currency", required=True)
    add_parser.add_argument("--source", default="manual")

    list_parser = instrument_commands.add_parser("list", help="list catalog instruments")
    _catalog_database_argument(list_parser)
    list_parser.add_argument("--market")
    delete_parser = instrument_commands.add_parser(
        "delete", help="permanently delete an instrument"
    )
    _catalog_database_argument(delete_parser)
    _catalog_identity_arguments(delete_parser)
    delete_parser.add_argument(
        "--yes", action="store_true", help="confirm permanent deletion"
    )

    web_parser = subparsers.add_parser("web", help="启动只读标的池查询页面")
    web_parser.add_argument(
        "--market",
        required=True,
        choices=tuple(MARKETS),
        help="当前服务实例的运行市场",
    )
    web_parser.add_argument(
        "--db",
        type=Path,
        help="临时覆盖当前市场的默认 SQLite 数据库路径",
    )
    web_parser.add_argument("--host", default="127.0.0.1", help="监听地址")
    web_parser.add_argument("--port", default=8000, type=_port, help="监听端口")
    snapshot_parser = subparsers.add_parser(
        "import-cn-a-snapshot", help="导入本地 A 股 CSV 快照并重建 qfq"
    )
    snapshot_parser.add_argument("--source-dir", required=True, type=Path)
    snapshot_parser.add_argument("--db", type=Path, help="覆盖 CN_A 默认数据库路径")
    snapshot_parser.add_argument("--symbol", action="append", help="仅导入指定完整代码；可重复")

    return parser


def _data_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("csv", type=Path, help="canonical OHLCV CSV path")
    parser.add_argument("--snapshot-id", help="explicit snapshot identifier")
    parser.add_argument(
        "--catalog-db", type=Path, help="optionally sync imported instruments to SQLite"
    )


def _catalog_database_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--runtime-market",
        choices=tuple(MARKETS),
        help="用于解析市场独立默认数据库；显式 --db 时可省略",
    )
    parser.add_argument(
        "--db",
        type=Path,
        help="override the runtime market's default SQLite database path",
    )


def _catalog_identity_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--market", required=True)
    parser.add_argument("--symbol", required=True)


def _summary(snapshot: DataSnapshot) -> dict[str, object]:
    return {
        "snapshot_id": snapshot.snapshot_id,
        "snapshot_digest": snapshot.digest(),
        "instrument_count": len(snapshot.instruments),
        "bar_count": sum(len(series.bars) for series in snapshot.series.values()),
        "instruments": [
            {
                "market": item.market,
                "symbol": item.symbol,
                "currency": item.currency,
                "bar_count": len(snapshot.series[item].bars),
                "first_timestamp": snapshot.series[item].bars[0].timestamp.isoformat(),
                "last_timestamp": snapshot.series[item].bars[-1].timestamp.isoformat(),
            }
            for item in snapshot.instruments
        ],
    }


def _bar_dict(bar: CanonicalBar) -> dict[str, object]:
    return {
        "timestamp": bar.timestamp.isoformat(),
        "open": bar.open,
        "high": bar.high,
        "low": bar.low,
        "close": bar.close,
        "volume": bar.volume,
    }


def _sync_catalog(
    snapshot: DataSnapshot, database_path: Path | None, *, source: str
) -> dict[str, int] | None:
    if database_path is None:
        return None
    return InstrumentCatalog(database_path).sync_snapshot(
        snapshot, source=source
    ).to_dict()


def _with_catalog_sync(
    payload: dict[str, object], sync: dict[str, int] | None
) -> dict[str, object]:
    if sync is not None:
        payload["catalog_sync"] = sync
    return payload


def _execute_instrument_command(args: argparse.Namespace) -> dict[str, object]:
    database_path = args.db
    if database_path is None:
        if args.runtime_market is None:
            raise ValueError("provide --runtime-market or an explicit --db path")
        database_path = default_database_path(args.runtime_market)
        database_path.parent.mkdir(parents=True, exist_ok=True)
    catalog = InstrumentCatalog(database_path)
    action = args.instrument_command
    if action == "init":
        return {
            "command": "instruments.init",
            "database": str(database_path),
            "schema_version": catalog.initialize(),
        }
    if action == "add":
        entry = catalog.create(
            args.market,
            args.symbol,
            args.name,
            args.currency,
            source=args.source,
        )
        return {"command": "instruments.add", "instrument": entry.to_dict()}
    if action == "list":
        entries = catalog.list_entries(market=args.market)
        return {
            "command": "instruments.list",
            "count": len(entries),
            "instruments": [entry.to_dict() for entry in entries],
        }
    if not args.yes:
        raise ValueError("permanent deletion requires --yes")
    deleted = catalog.delete(args.market, args.symbol)
    if not deleted:
        raise ValueError(f"instrument not found: {args.market}:{args.symbol}")
    return {
        "command": "instruments.delete",
        "deleted": True,
        "market": args.market,
        "symbol": args.symbol,
    }


def _execute(args: argparse.Namespace) -> dict[str, object] | DataSnapshot:
    if args.command == "import-cn-a-snapshot":
        return {
            "command": "import-cn-a-snapshot",
            **import_snapshot_directory(
                args.db or default_database_path("CN_A"),
                args.source_dir,
                symbols=args.symbol,
            ),
        }
    if args.command == "instruments":
        return _execute_instrument_command(args)

    snapshot = CSVDataAdapter().load(args.csv, snapshot_id=args.snapshot_id)
    catalog_sync = _sync_catalog(snapshot, args.catalog_db, source="csv")
    if args.command == "import":
        return _with_catalog_sync(
            {"command": "import", **_summary(snapshot)}, catalog_sync
        )

    if args.command == "view":
        item = Instrument(args.market, args.symbol, args.currency)
        if item not in snapshot.series:
            raise ValueError(f"instrument not found: {item.key} ({item.currency})")
        if args.start and args.end and args.start > args.end:
            raise ValueError("start cannot be after end")
        selected = [
            bar
            for bar in snapshot.series[item].bars
            if (args.start is None or bar.timestamp >= args.start)
            and (args.end is None or bar.timestamp <= args.end)
        ]
        return _with_catalog_sync(
            {
                "command": "view",
                "snapshot_id": snapshot.snapshot_id,
                "instrument": {
                    "market": item.market,
                    "symbol": item.symbol,
                    "currency": item.currency,
                },
                "start": args.start.isoformat() if args.start else None,
                "end": args.end.isoformat() if args.end else None,
                "bar_count": len(selected),
                "bars": [_bar_dict(bar) for bar in selected],
            },
            catalog_sync,
        )

    filters = ()
    if args.filter_min is not None or args.filter_max is not None:
        filters = (
            FilterSpec(
                "volume_ratio",
                args.filter_mode,
                minimum=args.filter_min,
                maximum=args.filter_max,
            ),
        )
    strategy = StrategySpec(
        factors=(
            FactorSpec(
                "volume_ratio",
                "volume_ratio",
                {"window": args.window},
                higher_is_better=True,
            ),
        ),
        filters=filters,
        scores=(ScoreSpec("volume_ratio", weight=1.0),),
        top_n=args.top_n,
    )
    artifact = RunContext(
        snapshot=snapshot,
        as_of=args.as_of,
        strategy=strategy,
        validation=ValidationSpec(args.future_periods),
    ).execute()
    return _with_catalog_sync(
        {"command": "run", **artifact.to_dict()}, catalog_sync
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "web":
        try:
            from .web import serve

            database_path = args.db or default_database_path(args.market)
            serve(database_path, args.market, args.host, args.port)
        except (OSError, ValueError) as error:
            print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
            return 2
        return 0
    try:
        result = _execute(args)
    except (CSVDataError, SnapshotImportError, ValueError, KeyError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2
    if isinstance(result, DataSnapshot):
        CSVDataAdapter.dump_stream(result, sys.stdout)
    else:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
