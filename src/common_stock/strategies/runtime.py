"""SQLite-backed selection runtime shared by test selection and backruns."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from statistics import mean, median
from typing import Iterator, Mapping

from ..factors import FACTOR_REGISTRY, FactorRegistry
from .contracts import (
    FactorRef, StrategyDefinition, parse_strategy_definition,
)


class StrategyRuntimeError(ValueError):
    pass


class StrategyRuntime:
    def __init__(self, database_path: Path | str, market: str, registry: FactorRegistry = FACTOR_REGISTRY) -> None:
        self.database_path = Path(database_path)
        self.market = market
        self.registry = registry

    def list_configs(self) -> tuple[dict[str, object], ...]:
        with self._connection() as db:
            rows = db.execute(
                """SELECT s.id,s.market,s.pool_id,s.name,s.description,s.version,s.enabled,
                          s.config_json,s.created_at,s.updated_at,p.name pool_name,
                          (SELECT r.id FROM strategy_runs r WHERE r.strategy_id=s.id AND r.run_kind='test'
                           ORDER BY r.created_at DESC,r.id DESC LIMIT 1) recent_run_id,
                          (SELECT r.run_kind FROM strategy_runs r WHERE r.strategy_id=s.id AND r.run_kind='test'
                           ORDER BY r.created_at DESC,r.id DESC LIMIT 1) recent_run_kind,
                          (SELECT r.decision_date FROM strategy_runs r WHERE r.strategy_id=s.id AND r.run_kind='test'
                           ORDER BY r.created_at DESC,r.id DESC LIMIT 1) recent_run_date,
                          (SELECT r.selected_count FROM strategy_runs r WHERE r.strategy_id=s.id AND r.run_kind='test'
                           ORDER BY r.created_at DESC,r.id DESC LIMIT 1) recent_selected_count,
                          (SELECT v.id FROM strategy_validations v WHERE v.strategy_id=s.id
                           ORDER BY v.created_at DESC,v.id DESC LIMIT 1) recent_validation_id,
                          (SELECT v.observation_count FROM strategy_validations v WHERE v.strategy_id=s.id
                           ORDER BY v.created_at DESC,v.id DESC LIMIT 1) recent_validation_count
                   FROM strategy_configs s
                   JOIN manual_stock_pools p ON p.id=s.pool_id AND p.market=s.market
                   WHERE s.market=? ORDER BY s.updated_at DESC,s.id DESC""",
                (self.market,),
            ).fetchall()
        return tuple(self._config_row(row) for row in rows)

    def daily_selection_summary(
        self,
        *,
        decision_date: date | None = None,
        strategy_id: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, object]:
        """Return the persisted formal-selection blotter for the workbench."""
        if not 1 <= limit <= 200 or offset < 0:
            raise StrategyRuntimeError("每日选股分页参数无效")
        if strategy_id is not None:
            strategy_id = _id(strategy_id, "strategy_id")
        with self._connection() as db:
            strategies = db.execute(
                """SELECT s.id,s.name,s.description,s.version,s.enabled,
                          r.id latest_run_id,r.decision_date latest_date,
                          COALESCE(r.selected_count,0) selected_count,
                          r.created_at latest_run_created_at
                   FROM strategy_configs s
                   LEFT JOIN strategy_runs r ON r.id=(
                       SELECT latest.id FROM strategy_runs latest
                       WHERE latest.market=s.market
                         AND latest.strategy_id=s.id
                         AND latest.run_kind='formal'
                       ORDER BY latest.decision_date DESC,
                                latest.created_at DESC,latest.id DESC LIMIT 1
                   )
                   WHERE s.market=?
                   ORDER BY r.id IS NULL,s.updated_at DESC,s.id DESC""",
                (self.market,),
            ).fetchall()
            strategy_payload = [dict(row) for row in strategies]
            for item in strategy_payload:
                item["enabled"] = bool(item["enabled"])
            strategy_ids = {int(item["id"]) for item in strategy_payload}
            if strategy_id not in strategy_ids:
                strategy_id = next(
                    (
                        int(item["id"]) for item in strategy_payload
                        if item["latest_run_id"] is not None
                    ),
                    int(strategy_payload[0]["id"]) if strategy_payload else None,
                )
            run_rows = [] if strategy_id is None else db.execute(
                """SELECT id,decision_date,selected_count,created_at
                   FROM strategy_runs
                   WHERE market=? AND strategy_id=? AND run_kind='formal'
                   ORDER BY decision_date DESC,created_at DESC,id DESC""",
                (self.market, strategy_id),
            ).fetchall()
            latest_by_date: dict[str, dict[str, object]] = {}
            for row in run_rows:
                run = dict(row)
                latest_by_date.setdefault(str(run["decision_date"]), run)
                if len(latest_by_date) >= 30:
                    break
            date_options = [
                {
                    "date": run_date,
                    "run_id": int(run["id"]),
                    "selected_count": int(run["selected_count"]),
                }
                for run_date, run in latest_by_date.items()
            ]
            dates = [item["date"] for item in date_options]
            requested_date = decision_date.isoformat() if decision_date is not None else None
            selected_date = requested_date if requested_date in latest_by_date else (
                dates[0] if dates else None
            )
            active_run = latest_by_date.get(selected_date or "")
            run_id = None if active_run is None else int(active_run["id"])
            total = 0 if active_run is None else int(active_run["selected_count"])
            results: list[dict[str, object]] = []
            if run_id is not None and selected_date is not None:
                rows = db.execute(
                    """SELECT c.symbol,i.name,c.final_rank,c.score,c.decision_close,
                              c.factor_values_json,a.close,
                              (SELECT previous.close FROM adjusted_daily_bars previous
                               WHERE previous.market=r.market
                                 AND previous.symbol=c.symbol
                                 AND previous.trade_date<r.decision_date
                                 AND previous.close IS NOT NULL
                               ORDER BY previous.trade_date DESC LIMIT 1) previous_close
                       FROM strategy_run_candidates c
                       JOIN strategy_runs r ON r.id=c.run_id
                       JOIN instruments i
                         ON i.market=r.market AND i.symbol=c.symbol
                       LEFT JOIN adjusted_daily_bars a
                         ON a.market=r.market AND a.symbol=c.symbol
                        AND a.trade_date=r.decision_date
                       WHERE c.run_id=? AND c.selected=1
                       ORDER BY c.final_rank IS NULL,c.final_rank,c.symbol
                       LIMIT ? OFFSET ?""",
                    (run_id, limit, offset),
                ).fetchall()
                for row in rows:
                    item = dict(row)
                    item["factor_values"] = json.loads(
                        item.pop("factor_values_json") or "{}"
                    )
                    close = item.get("close") or item.get("decision_close")
                    previous = item.get("previous_close")
                    item["change_pct"] = (
                        None if close is None or previous in {None, 0}
                        else (float(close) / float(previous) - 1.0) * 100.0
                    )
                    results.append(item)
        return {
            "market": self.market,
            "date": selected_date,
            "dates": dates,
            "date_options": date_options,
            "selected_strategy_id": strategy_id,
            "run_id": run_id,
            "strategies": strategy_payload,
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": offset + len(results) < total,
            "results": results,
        }

    def save_config(self, payload: object, strategy_id: int | None = None) -> dict[str, object]:
        enabled: bool | None = None
        definition_payload = payload
        if isinstance(payload, dict) and "enabled" in payload:
            enabled = _enabled(payload["enabled"])
            definition_payload = dict(payload)
            definition_payload.pop("enabled")
        definition = parse_strategy_definition(
            definition_payload, market=self.market, registry=self.registry
        )
        now = _now()
        config_json = _canonical(definition.to_dict())
        with self._connection() as db:
            self._require_pool(db, definition.pool_id)
            if strategy_id is None:
                try:
                    cursor = db.execute(
                        "INSERT INTO strategy_configs(market,pool_id,name,description,version,enabled,config_json,created_at,updated_at) VALUES(?,?,?,?,1,?,?,?,?)",
                        (self.market, definition.pool_id, definition.name, definition.description, int(enabled is not False), config_json, now, now),
                    )
                except sqlite3.IntegrityError:
                    raise StrategyRuntimeError("当前市场已存在同名策略") from None
                strategy_id = int(cursor.lastrowid)
            else:
                strategy_id = _id(strategy_id, "strategy_id")
                if enabled is None:
                    cursor = db.execute(
                        "UPDATE strategy_configs SET pool_id=?,name=?,description=?,version=version+1,config_json=?,updated_at=? WHERE id=? AND market=?",
                        (definition.pool_id, definition.name, definition.description, config_json, now, strategy_id, self.market),
                    )
                else:
                    cursor = db.execute(
                        "UPDATE strategy_configs SET pool_id=?,name=?,description=?,enabled=?,version=version+1,config_json=?,updated_at=? WHERE id=? AND market=?",
                        (definition.pool_id, definition.name, definition.description, int(enabled), config_json, now, strategy_id, self.market),
                    )
                if cursor.rowcount != 1:
                    raise StrategyRuntimeError("当前市场没有这个策略")
        return self.get_config(strategy_id)

    def set_enabled(self, strategy_id: int, enabled: object) -> dict[str, object]:
        """Toggle formal daily selection without rewriting the strategy definition."""
        strategy_id = _id(strategy_id, "strategy_id")
        clean_enabled = _enabled(enabled)
        with self._connection() as db:
            cursor = db.execute(
                "UPDATE strategy_configs SET enabled=?,updated_at=? "
                "WHERE id=? AND market=?",
                (int(clean_enabled), _now(), strategy_id, self.market),
            )
            if cursor.rowcount != 1:
                raise StrategyRuntimeError("当前市场没有这个策略")
        return self.get_config(strategy_id)

    def get_config(self, strategy_id: int) -> dict[str, object]:
        strategy_id = _id(strategy_id, "strategy_id")
        with self._connection() as db:
            row = db.execute(
                """SELECT s.id,s.market,s.pool_id,s.name,s.description,s.version,s.enabled,
                          s.config_json,s.created_at,s.updated_at,p.name pool_name,
                          (SELECT r.id FROM strategy_runs r WHERE r.strategy_id=s.id AND r.run_kind='test'
                           ORDER BY r.created_at DESC,r.id DESC LIMIT 1) recent_run_id,
                          (SELECT r.run_kind FROM strategy_runs r WHERE r.strategy_id=s.id AND r.run_kind='test'
                           ORDER BY r.created_at DESC,r.id DESC LIMIT 1) recent_run_kind,
                          (SELECT r.decision_date FROM strategy_runs r WHERE r.strategy_id=s.id AND r.run_kind='test'
                           ORDER BY r.created_at DESC,r.id DESC LIMIT 1) recent_run_date,
                          (SELECT r.selected_count FROM strategy_runs r WHERE r.strategy_id=s.id AND r.run_kind='test'
                           ORDER BY r.created_at DESC,r.id DESC LIMIT 1) recent_selected_count,
                          (SELECT v.id FROM strategy_validations v WHERE v.strategy_id=s.id
                           ORDER BY v.created_at DESC,v.id DESC LIMIT 1) recent_validation_id,
                          (SELECT v.observation_count FROM strategy_validations v WHERE v.strategy_id=s.id
                           ORDER BY v.created_at DESC,v.id DESC LIMIT 1) recent_validation_count
                   FROM strategy_configs s JOIN manual_stock_pools p ON p.id=s.pool_id
                   WHERE s.id=? AND s.market=? AND p.market=s.market""",
                (strategy_id, self.market),
            ).fetchone()
        if row is None:
            raise StrategyRuntimeError("当前市场没有这个策略")
        return self._config_row(row)

    def run_formal(self, strategy_id: int, decision_date: date) -> dict[str, object]:
        saved = self.get_config(strategy_id)
        if not saved["enabled"]:
            raise StrategyRuntimeError("策略尚未启用，不能执行正式每日选股")
        definition = parse_strategy_definition(saved["config"], market=self.market, registry=self.registry)
        return self._execute(definition, decision_date, "formal", strategy_id, int(saved["version"]), True)

    def run_test(
        self, payload: object, decision_date: date, *, persist: bool = True,
        strategy_id: int | None = None,
    ) -> dict[str, object]:
        if strategy_id is not None:
            self.get_config(strategy_id)
        definition = parse_strategy_definition(payload, market=self.market, registry=self.registry)
        return self._execute(definition, decision_date, "test", strategy_id, None, persist)

    def validate(
        self, *, decision_dates: tuple[date, ...], holding_period: int,
        strategy_id: int | None = None, payload: object | None = None,
        holding_periods: tuple[int, ...] | None = None,
        persist: bool = True,
    ) -> dict[str, object]:
        if not decision_dates or len(decision_dates) > 500:
            raise StrategyRuntimeError("回跑交易日数量须为 1–500")
        periods = tuple(sorted(set(holding_periods or (holding_period,))))
        if not periods or len(periods) > 10 or any(item < 1 or item > 500 for item in periods):
            raise StrategyRuntimeError("未来交易日周期须为 1–500，最多 10 个")
        holding_period = max(periods)
        if strategy_id is not None:
            saved = self.get_config(strategy_id)
            definition = parse_strategy_definition(saved["config"], market=self.market, registry=self.registry)
        elif payload is not None:
            saved = None
            definition = parse_strategy_definition(payload, market=self.market, registry=self.registry)
        else:
            raise StrategyRuntimeError("验证必须提供 strategy_id 或临时 config")
        observations: list[dict[str, object]] = []
        daily_results: list[dict[str, object]] = []
        for decision_day in decision_dates:
            selection = self._select(definition, decision_day)
            daily_returns: dict[int, list[float]] = {period: [] for period in periods}
            with self._connection() as db:
                for candidate in selection["candidates"]:
                    if not candidate["selected"] or candidate["decision_close"] is None:
                        continue
                    future_rows = db.execute(
                        "SELECT trade_date,close FROM adjusted_daily_bars WHERE market=? AND symbol=? AND trade_date>? AND close IS NOT NULL ORDER BY trade_date LIMIT ?",
                        (self.market, candidate["symbol"], decision_day.isoformat(), holding_period),
                    ).fetchall()
                    returns: dict[str, dict[str, object]] = {}
                    for period in periods:
                        if len(future_rows) < period:
                            continue
                        future = future_rows[period - 1]
                        value = float(future["close"]) / float(candidate["decision_close"]) - 1.0
                        returns[str(period)] = {
                            "exit_date": future["trade_date"],
                            "exit_close": future["close"],
                            "future_return": value,
                        }
                        daily_returns[period].append(value)
                    if not returns:
                        continue
                    legacy = returns.get(str(holding_period)) or returns[str(max(map(int, returns)))]
                    observations.append({
                        "decision_date": decision_day.isoformat(), "instrument_id": candidate["instrument_id"],
                        "symbol": candidate["symbol"], "name": candidate.get("name"),
                        "entry_close": candidate["decision_close"],
                        "exit_date": legacy["exit_date"], "exit_close": legacy["exit_close"],
                        "future_return": legacy["future_return"], "returns": returns,
                        "factor_values": candidate["factor_values"],
                    })
            period_results: dict[str, dict[str, object]] = {}
            for period, values in daily_returns.items():
                period_results[str(period)] = {
                    "observation_count": len(values),
                    "mean_return": mean(values) if values else None,
                    "median_return": median(values) if values else None,
                    "hit_rate": sum(value > 0 for value in values) / len(values) if values else None,
                }
            daily_results.append({
                "decision_date": decision_day.isoformat(),
                "candidate_count": selection["funnel"]["selected"],
                "periods": period_results,
            })
        period_stats: dict[str, dict[str, object]] = {}
        for period in periods:
            values = [
                float(item["returns"][str(period)]["future_return"])
                for item in observations if str(period) in item["returns"]
            ]
            period_stats[str(period)] = {
                "count": len(values), "mean": mean(values) if values else None,
                "median": median(values) if values else None,
                "hit_rate": sum(value > 0 for value in values) / len(values) if values else None,
            }
        stats = period_stats[str(holding_period)]
        config_json = _canonical(definition.to_dict())
        validation_id: int | None = None
        if persist:
            with self._connection() as db:
                cursor = db.execute(
                    "INSERT INTO strategy_validations(market,strategy_id,pool_id,config_json,config_hash,decision_dates_json,holding_period,observation_count,mean_return,median_return,hit_rate,created_at,daily_results_json,holding_periods_json,period_stats_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (self.market, strategy_id, definition.pool_id, config_json, _hash(config_json), _canonical([d.isoformat() for d in decision_dates]), holding_period, stats["count"], stats["mean"], stats["median"], stats["hit_rate"], _now(), _canonical(daily_results), _canonical(periods), _canonical(period_stats)),
                )
                validation_id = int(cursor.lastrowid)
                db.executemany(
                    "INSERT INTO strategy_validation_observations(validation_id,decision_date,instrument_id,symbol,entry_close,exit_date,exit_close,future_return,returns_json,factor_values_json) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    [(validation_id, item["decision_date"], item["instrument_id"], item["symbol"], item["entry_close"], item["exit_date"], item["exit_close"], item["future_return"], _canonical(item["returns"]), _canonical(item["factor_values"])) for item in observations],
                )
        return {"id": validation_id, "persisted": persist, "market": self.market, "strategy_id": strategy_id, "holding_period": holding_period, "holding_periods": list(periods), "decision_dates": [d.isoformat() for d in decision_dates], "stats": stats, "period_stats": period_stats, "daily_results": daily_results, "observations": observations}

    def decision_dates_in_range(
        self, pool_id: int, start: date, end: date, holding_period: int
    ) -> tuple[date, ...]:
        pool_id = _id(pool_id, "pool_id")
        if start > end:
            raise StrategyRuntimeError("开始日期不能晚于结束日期")
        if holding_period < 1 or holding_period > 500:
            raise StrategyRuntimeError("未来交易日周期须为 1–500")
        with self._connection() as db:
            self._require_pool(db, pool_id)
            calendar = db.execute(
                """SELECT i.symbol FROM instruments i
                   WHERE i.market=? AND EXISTS (
                     SELECT 1 FROM adjusted_daily_bars a
                     WHERE a.market=i.market AND a.symbol=i.symbol AND a.close IS NOT NULL
                   )
                   ORDER BY i.symbol LIMIT 1""",
                (self.market,),
            ).fetchone()
            if calendar is None:
                return ()
            calendar_symbol = calendar["symbol"]
            cutoff = db.execute(
                """SELECT trade_date FROM adjusted_daily_bars
                   WHERE market=? AND symbol=? AND close IS NOT NULL
                   ORDER BY trade_date DESC LIMIT 1 OFFSET ?""",
                (self.market, calendar_symbol, holding_period),
            ).fetchone()
            if cutoff is None:
                return ()
            effective_end = min(end.isoformat(), cutoff["trade_date"])
            rows = db.execute(
                """SELECT trade_date FROM adjusted_daily_bars
                   WHERE market=? AND symbol=? AND close IS NOT NULL
                     AND trade_date BETWEEN ? AND ?
                   ORDER BY trade_date LIMIT 501""",
                (self.market, calendar_symbol, start.isoformat(), effective_end),
            ).fetchall()
        if len(rows) > 500:
            raise StrategyRuntimeError("所选区间超过 500 个可回跑交易日，请缩短日期范围")
        return tuple(date.fromisoformat(row["trade_date"]) for row in rows)

    def recent_decision_dates(
        self, pool_id: int, count: int, holding_period: int
    ) -> tuple[date, ...]:
        pool_id = _id(pool_id, "pool_id")
        if count < 1 or count > 500:
            raise StrategyRuntimeError("最近决策日数量须为 1–500")
        if holding_period < 1 or holding_period > 500:
            raise StrategyRuntimeError("未来持有期须为 1–500 根日线")
        with self._connection() as db:
            self._require_pool(db, pool_id)
            rows = db.execute(
                """SELECT DISTINCT a.trade_date
                   FROM manual_stock_pool_members m
                   JOIN manual_stock_pools p ON p.id=m.pool_id
                   JOIN instruments i ON i.id=m.instrument_id
                   JOIN adjusted_daily_bars a
                     ON a.market=i.market AND a.symbol=i.symbol
                   WHERE p.id=? AND p.market=? AND i.market=? AND a.close IS NOT NULL
                   ORDER BY a.trade_date DESC LIMIT ? OFFSET ?""",
                (pool_id, self.market, self.market, count, holding_period),
            ).fetchall()
        return tuple(date.fromisoformat(row["trade_date"]) for row in reversed(rows))

    def get_run(self, run_id: int) -> dict[str, object]:
        run_id = _id(run_id, "run_id")
        with self._connection() as db:
            run = db.execute("SELECT * FROM strategy_runs WHERE id=? AND market=?", (run_id, self.market)).fetchone()
            if run is None:
                raise StrategyRuntimeError("当前市场没有这个运行结果")
            rows = db.execute(
                """SELECT c.symbol,i.name,c.factor_values_json,c.filter_results_json,
                          c.passed,c.score,c.final_rank,c.selected,c.decision_close
                   FROM strategy_run_candidates c
                   JOIN instruments i ON i.market=? AND i.symbol=c.symbol
                   WHERE c.run_id=? ORDER BY c.selected DESC,c.final_rank,c.symbol""",
                (self.market, run_id),
            ).fetchall()
        result = dict(run)
        result["config"] = json.loads(result.pop("config_json"))
        result["candidates"] = [{**dict(row), "factor_values": json.loads(row["factor_values_json"]), "filter_results": json.loads(row["filter_results_json"])} for row in rows]
        for item in result["candidates"]:
            item.pop("factor_values_json"); item.pop("filter_results_json")
        return result

    def run_factor_history(
        self, run_id: int, symbol: str, start: date, end: date
    ) -> dict[str, object]:
        run_id = _id(run_id, "run_id")
        with self._connection() as db:
            row = db.execute(
                "SELECT config_json FROM strategy_runs WHERE id=? AND market=?",
                (run_id, self.market),
            ).fetchone()
            if row is None:
                raise StrategyRuntimeError("当前市场没有这个运行结果")
            observed = db.execute(
                "SELECT 1 FROM strategy_run_candidates WHERE run_id=? AND symbol=? LIMIT 1",
                (run_id, symbol),
            ).fetchone()
            if observed is None:
                raise StrategyRuntimeError("这个标的不在该运行结果中")
        return self._factor_history(row["config_json"], symbol, start, end, {
            "run_id": run_id,
        })

    def strategy_factor_history(
        self, strategy_id: int, symbol: str, start: date, end: date
    ) -> dict[str, object]:
        strategy_id = _id(strategy_id, "strategy_id")
        with self._connection() as db:
            row = db.execute(
                "SELECT pool_id,config_json FROM strategy_configs WHERE id=? AND market=?",
                (strategy_id, self.market),
            ).fetchone()
            if row is None:
                raise StrategyRuntimeError("当前市场没有这个策略")
            member = db.execute(
                """SELECT 1 FROM manual_stock_pool_members m
                   JOIN instruments i ON i.id=m.instrument_id
                   WHERE m.pool_id=? AND i.market=? AND i.symbol=? LIMIT 1""",
                (row["pool_id"], self.market, symbol),
            ).fetchone()
            if member is None:
                raise StrategyRuntimeError("这个标的不在该策略的股票池中")
        return self._factor_history(row["config_json"], symbol, start, end, {
            "strategy_id": strategy_id,
        })

    def get_validation(self, validation_id: int) -> dict[str, object]:
        validation_id = _id(validation_id, "validation_id")
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM strategy_validations WHERE id=? AND market=?",
                (validation_id, self.market),
            ).fetchone()
            if row is None:
                raise StrategyRuntimeError("当前市场没有这个验证结果")
            observations = db.execute(
                """SELECT o.decision_date,o.symbol,i.name,o.entry_close,o.exit_date,
                          o.exit_close,o.future_return,o.returns_json,o.factor_values_json
                   FROM strategy_validation_observations o
                   JOIN instruments i
                     ON i.market=? AND i.symbol=o.symbol
                   WHERE o.validation_id=?
                   ORDER BY o.decision_date,o.symbol""",
                (self.market, validation_id),
            ).fetchall()
        result = dict(row)
        result["config"] = json.loads(result.pop("config_json"))
        result["decision_dates"] = json.loads(result.pop("decision_dates_json"))
        result["daily_results"] = json.loads(result.pop("daily_results_json") or "[]")
        result["holding_periods"] = json.loads(result.pop("holding_periods_json") or f'[{result["holding_period"]}]')
        result["period_stats"] = json.loads(result.pop("period_stats_json") or "null")
        result["stats"] = {
            "count": result.pop("observation_count"),
            "mean": result.pop("mean_return"),
            "median": result.pop("median_return"),
            "hit_rate": result.pop("hit_rate"),
        }
        result["observations"] = [dict(item) for item in observations]
        for item in result["observations"]:
            item["returns"] = json.loads(item.pop("returns_json") or "null")
            item["factor_values"] = json.loads(item.pop("factor_values_json") or "{}")
            if item["returns"] is None:
                item["returns"] = {str(result["holding_period"]): {
                    "exit_date": item["exit_date"], "exit_close": item["exit_close"],
                    "future_return": item["future_return"],
                }}
        if result["period_stats"] is None:
            result["period_stats"] = {str(result["holding_period"]): result["stats"]}
        return result

    def validation_factor_history(
        self, validation_id: int, symbol: str, start: date, end: date
    ) -> dict[str, object]:
        validation_id = _id(validation_id, "validation_id")
        if start > end:
            raise StrategyRuntimeError("start 不能晚于 end")
        with self._connection() as db:
            row = db.execute(
                "SELECT config_json FROM strategy_validations WHERE id=? AND market=?",
                (validation_id, self.market),
            ).fetchone()
            if row is None:
                raise StrategyRuntimeError("当前市场没有这个验证结果")
            instrument = db.execute(
                "SELECT name FROM instruments WHERE market=? AND symbol=?",
                (self.market, symbol),
            ).fetchone()
            if instrument is None:
                raise StrategyRuntimeError("当前市场没有这个标的")
            observed = db.execute(
                "SELECT 1 FROM strategy_validation_observations WHERE validation_id=? AND symbol=? LIMIT 1",
                (validation_id, symbol),
            ).fetchone()
            if observed is None:
                raise StrategyRuntimeError("这个标的不在该验证结果中")
        return self._factor_history(row["config_json"], symbol, start, end, {
            "validation_id": validation_id,
        })

    def _factor_history(
        self, config_json: str, symbol: str, start: date, end: date,
        identity: dict[str, int],
    ) -> dict[str, object]:
        if start > end:
            raise StrategyRuntimeError("start 不能晚于 end")
        with self._connection() as db:
            instrument = db.execute(
                "SELECT name FROM instruments WHERE market=? AND symbol=?",
                (self.market, symbol),
            ).fetchone()
            if instrument is None:
                raise StrategyRuntimeError("当前市场没有这个标的")
            definition = parse_strategy_definition(
                json.loads(config_json), market=self.market, registry=self.registry
            )
            refs = {item.factor.key: item.factor for item in (*definition.filters, *definition.scoring)}
            factors = []
            max_lookback = 1
            for ref in refs.values():
                factor_type = self.registry.resolve(ref.factor_id, ref.factor_version)
                factor = factor_type()
                lookback = factor.lookback(ref.params)
                max_lookback = max(max_lookback, lookback)
                factors.append((ref, factor, lookback))
            rows = db.execute(
                """SELECT a.trade_date,a.open,a.high,a.low,a.close,a.volume,
                          a.amount,a.turnover_rate,r.total_market_cap
                   FROM adjusted_daily_bars a
                   LEFT JOIN raw_daily_bars r
                     ON r.market=a.market AND r.symbol=a.symbol
                    AND r.trade_date=a.trade_date
                   WHERE a.market=? AND a.symbol=? AND a.trade_date<=?
                   ORDER BY a.trade_date DESC LIMIT ?""",
                (self.market, symbol, end.isoformat(), 2000 + max_lookback),
            ).fetchall()[::-1]
        bars = [dict(item) for item in rows]
        values: dict[str, dict[str, float | int | None]] = {}
        for index, bar in enumerate(bars):
            trade_day = date.fromisoformat(str(bar["trade_date"]))
            if trade_day < start:
                continue
            day_values: dict[str, float | int | None] = {}
            for ref, factor, lookback in factors:
                day_values[_ref_name(ref)] = factor.compute(
                    bars[max(0, index - lookback + 1):index + 1], ref.params
                )
            values[trade_day.isoformat()] = day_values
        return {
            "market": self.market,
            **identity,
            "symbol": symbol,
            "name": instrument["name"],
            "start": start.isoformat(),
            "end": end.isoformat(),
            "factors": [
                {
                    "key": _ref_name(ref),
                    "factor_id": ref.factor_id,
                    "factor_version": ref.factor_version,
                    "params": dict(ref.params),
                    "display_name": factor.definition.output.label,
                }
                for ref, factor, _ in factors
            ],
            "values": values,
        }

    def _execute(self, definition: StrategyDefinition, decision_date: date, run_kind: str, strategy_id: int | None, strategy_version: int | None, persist: bool) -> dict[str, object]:
        selected = self._select(definition, decision_date)
        config_json = _canonical(definition.to_dict())
        response = {"id": None, "market": self.market, "strategy_id": strategy_id, "strategy_version": strategy_version, "run_kind": run_kind, "decision_date": decision_date.isoformat(), "data_as_of": decision_date.isoformat(), "config_hash": _hash(config_json), **selected}
        if not persist:
            return response
        with self._connection() as db:
            cursor = db.execute(
                "INSERT INTO strategy_runs(market,strategy_id,pool_id,run_kind,decision_date,config_json,config_hash,initial_count,eligible_count,passed_count,selected_count,created_at,strategy_version,data_as_of) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self.market, strategy_id, definition.pool_id, run_kind, decision_date.isoformat(), config_json, response["config_hash"], selected["funnel"]["initial"], selected["funnel"]["eligible"], selected["funnel"]["passed"], selected["funnel"]["selected"], _now(), strategy_version, decision_date.isoformat()),
            )
            run_id = int(cursor.lastrowid)
            db.executemany(
                "INSERT INTO strategy_run_candidates(run_id,instrument_id,symbol,factor_values_json,filter_results_json,passed,score,final_rank,selected,decision_close) VALUES(?,?,?,?,?,?,?,?,?,?)",
                [(run_id, c["instrument_id"], c["symbol"], _canonical(c["factor_values"]), _canonical(c["filter_results"]), int(c["passed"]), c["score"], c["final_rank"], int(c["selected"]), c["decision_close"]) for c in selected["candidates"]],
            )
        response["id"] = run_id
        return response

    def _select(self, definition: StrategyDefinition, decision_date: date) -> dict[str, object]:
        with self._connection() as db:
            self._require_pool(db, definition.pool_id)
            members = db.execute(
                "SELECT i.id instrument_id,i.symbol,i.name FROM manual_stock_pool_members m JOIN manual_stock_pools p ON p.id=m.pool_id JOIN instruments i ON i.id=m.instrument_id WHERE p.id=? AND p.market=? AND i.market=? ORDER BY i.symbol",
                (definition.pool_id, self.market, self.market),
            ).fetchall()
            initial_count = len(members)
            candidates: list[dict[str, object]] = []
            refs = {item.factor.key: item.factor for item in (*definition.filters, *definition.scoring)}
            factors = []
            max_lookback = 1
            for ref in refs.values():
                factor_type = self.registry.resolve(
                    ref.factor_id, ref.factor_version
                )
                factor = factor_type()
                lookback = factor.lookback(ref.params)
                max_lookback = max(max_lookback, lookback)
                factors.append((ref, factor, lookback))
            for member in members:
                bars = [dict(row) for row in db.execute(
                    """SELECT a.trade_date,a.open,a.high,a.low,a.close,a.volume,
                              a.amount,a.turnover_rate,r.total_market_cap
                       FROM adjusted_daily_bars a
                       LEFT JOIN raw_daily_bars r
                         ON r.market=a.market AND r.symbol=a.symbol
                        AND r.trade_date=a.trade_date
                       WHERE a.market=? AND a.symbol=? AND a.trade_date<=?
                       ORDER BY a.trade_date DESC LIMIT ?""",
                    (
                        self.market, member["symbol"],
                        decision_date.isoformat(), max_lookback,
                    ),
                ).fetchall()][::-1]
                if (
                    not bars
                    or bars[-1]["trade_date"] != decision_date.isoformat()
                    or bars[-1]["close"] is None
                ):
                    continue
                values: dict[str, float | int | None] = {}
                for ref, factor, lookback in factors:
                    values[_ref_name(ref)] = factor.compute(
                        bars[-lookback:], ref.params
                    )
                candidates.append({"instrument_id": member["instrument_id"], "symbol": member["symbol"], "name": member["name"], "decision_close": bars[-1]["close"], "factor_values": values, "filter_results": [], "passed": True, "score": None, "final_rank": None, "selected": False})
        for spec in definition.filters:
            name = _ref_name(spec.factor)
            valid = {c["symbol"]: c["factor_values"].get(name) for c in candidates if c["factor_values"].get(name) is not None}
            transformed = valid if spec.method == "raw" else _ranks(valid, spec.ascending, percentile=spec.method in {"percentile", "pct"}, tie="average")
            for candidate in candidates:
                value = transformed.get(candidate["symbol"])
                passed = value is not None and _compare(float(value), spec.operator, spec.threshold)
                candidate["filter_results"].append({"factor": name, "method": spec.method, "value": value, "passed": passed, "scope": "initial_pool"})
                candidate["passed"] = candidate["passed"] and passed
        survivors = [c for c in candidates if c["passed"]]
        if definition.scoring:
            totals = {c["symbol"]: 0.0 for c in survivors}
            total_weight = sum(spec.weight for spec in definition.scoring)
            for spec in definition.scoring:
                name = _ref_name(spec.factor)
                values = {c["symbol"]: c["factor_values"].get(name) for c in survivors if c["factor_values"].get(name) is not None}
                ranks = _ranks(values, spec.ascending, percentile=True, tie="min")
                for candidate in survivors:
                    rank = ranks.get(candidate["symbol"])
                    if rank is None:
                        candidate["passed"] = False
                    else:
                        totals[candidate["symbol"]] += float(rank) * spec.weight / total_weight
            survivors = [c for c in survivors if c["passed"]]
            for candidate in survivors: candidate["score"] = totals[candidate["symbol"]]
            survivors.sort(key=lambda c: (c["score"], c["symbol"]))
        else:
            survivors.sort(key=lambda c: c["symbol"])
        for index, candidate in enumerate(survivors, 1):
            candidate["final_rank"] = index
            candidate["selected"] = (
                definition.selection.method == "all_matches"
                or index <= int(definition.selection.count)
            )
        candidates.sort(key=lambda c: (not c["selected"], c["final_rank"] is None, c["final_rank"] or 0, c["symbol"]))
        return {"funnel": {"initial": initial_count, "eligible": len(candidates), "passed": len(survivors), "selected": sum(bool(c["selected"]) for c in candidates)}, "candidates": candidates}

    def _require_pool(self, db: sqlite3.Connection, pool_id: int) -> None:
        if db.execute("SELECT 1 FROM manual_stock_pools WHERE id=? AND market=?", (pool_id, self.market)).fetchone() is None:
            raise StrategyRuntimeError("当前市场没有这个股票池")

    def _config_row(self, row: sqlite3.Row) -> dict[str, object]:
        result = dict(row)
        result["enabled"] = bool(result["enabled"])
        result["config"] = json.loads(result.pop("config_json"))
        return result

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(str(self.database_path), timeout=10.0)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db
        finally:
            db.close()


def _ranks(values: Mapping[str, object], ascending: bool, *, percentile: bool, tie: str) -> dict[str, float]:
    ordered = sorted(values.items(), key=lambda item: ((float(item[1]) if ascending else -float(item[1])), item[0]))
    result: dict[str, float] = {}; n = len(ordered); index = 0
    while index < n:
        end = index + 1
        while end < n and float(ordered[end][1]) == float(ordered[index][1]): end += 1
        rank = float(index + 1 if tie == "min" else ((index + 1) + end) / 2)
        if percentile: rank = rank / n
        for position in range(index, end): result[ordered[position][0]] = rank
        index = end
    return result


def _compare(value: float, operator: str, threshold: float) -> bool:
    return {">": value > threshold, ">=": value >= threshold, "<": value < threshold, "<=": value <= threshold, "==": value == threshold, "!=": value != threshold}[operator]


def _ref_name(ref: FactorRef) -> str: return f"{ref.factor_id}@{ref.factor_version}:{_canonical(ref.params)}"
def _canonical(value: object) -> str: return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
def _hash(value: str) -> str: return hashlib.sha256(value.encode()).hexdigest()
def _now() -> str: return datetime.now(timezone.utc).isoformat()
def _id(value: object, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1: raise StrategyRuntimeError(f"{name} 必须是正整数")
    return value


def _enabled(value: object) -> bool:
    if not isinstance(value, bool):
        raise StrategyRuntimeError("enabled 必须是布尔值")
    return value
