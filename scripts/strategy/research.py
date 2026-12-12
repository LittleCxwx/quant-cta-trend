"""多策略研究。所有信号均在模拟成交的前一个交易日确定。"""

from __future__ import annotations

import hashlib
import json
import math
import os
from datetime import date
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import perf_counter

import duckdb
import numpy as np
import pandas as pd

from scripts.common import PROJECT_ROOT
from scripts.strategy.market_cache import CACHE_DIR, HISTORY, RECENT, source_sql, sql_path, write_parquet
from scripts.update_market import BENCHMARK

CATALOG_PATH = PROJECT_ROOT / "configs" / "research_strategies.json"
FEATURE_PATH = CACHE_DIR / "research-features.parquet"
FEATURE_META = CACHE_DIR / "research-features.json"
RESULT_DIR = CACHE_DIR / "research-results"
ENGINE_VERSION = 1
_feature_lock = Lock()
_compare_lock = Lock()

FACTOR_COLUMNS = {
    "cap": "cap", "roe": "roe", "momentum": "momentum",
    "volatility": "volatility", "return_21": "return_21", "eps": "eps",
    "change_pct": "change_pct", "price": "close",
}


def catalog() -> dict:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


def _version() -> list:
    paths = (HISTORY, RECENT, BENCHMARK, CATALOG_PATH, Path(__file__))
    return [ENGINE_VERSION, *[
        (path.stat().st_mtime_ns, path.stat().st_size) if path.exists() else None for path in paths
    ]]


def prepare_features() -> None:
    """窗口只朝历史取数，磁盘缓存跟随原始缓存版本失效。"""
    with _feature_lock:
        source = source_sql()
        version = json.dumps(_version())
        if FEATURE_PATH.exists() and FEATURE_META.exists() and FEATURE_META.read_text() == version:
            return
        with duckdb.connect(config={"threads": 4}) as conn:
            query = f'''
                WITH prices AS (
                    SELECT "日期" AS date, "股票代码" AS code, "名称" AS name,
                           "收盘" AS close, "流通市值" AS cap, "EPSJB" AS eps, "ROEJQ" AS roe,
                           "NOTICE_DATE" AS notice, "涨跌幅" AS reported_change,
                           lag("收盘") OVER stock AS prev_close,
                           lag("收盘", 21) OVER stock AS lag_21,
                           lag("收盘", 252) OVER stock AS lag_252,
                           row_number() OVER stock AS observations
                    FROM {source}
                    WHERE "收盘" > 0
                    WINDOW stock AS (PARTITION BY "股票代码" ORDER BY "日期")
                ), returns AS (
                    SELECT *, close / nullif(prev_close, 0) - 1 AS daily_return
                    FROM prices
                )
                SELECT date, code, name, close, cap, eps, roe, notice, observations,
                       coalesce(reported_change, daily_return * 100) AS change_pct,
                       lag_21 / nullif(lag_252, 0) - 1 AS momentum,
                       close / nullif(lag_21, 0) - 1 AS return_21,
                       CASE WHEN count(daily_return) OVER past_60 = 60
                            THEN stddev_samp(daily_return) OVER past_60 END AS volatility,
                       count(*) FILTER (abs(daily_return) > 0.000001) OVER past_20 AS active_days
                FROM returns
                WINDOW past_60 AS (PARTITION BY code ORDER BY date ROWS BETWEEN 59 PRECEDING AND CURRENT ROW),
                       past_20 AS (PARTITION BY code ORDER BY date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW)
                ORDER BY date, code
            '''
            write_parquet(conn, query, FEATURE_PATH)
        if json.dumps(_version()) != version:
            raise RuntimeError("行情在建立指标缓存时已更新，请重试")
        temporary = FEATURE_META.with_suffix(".tmp")
        temporary.write_text(version, encoding="utf-8")
        os.replace(temporary, FEATURE_META)


@lru_cache(maxsize=1)
def _window(start: str, end: str, feature_stamp: int, benchmark_stamp: int):
    with duckdb.connect(config={"threads": 4}) as conn:
        start_day = date.fromisoformat(start)
        # 区间前的一个交易日用于第一次信号；所有指标已经在全历史窗口中算好。
        previous = conn.execute(
            f"SELECT max(date) FROM read_parquet({sql_path(FEATURE_PATH)}) WHERE date < ?", [start_day]
        ).fetchall()[0][0]
        df = conn.execute(
            f"SELECT * FROM read_parquet({sql_path(FEATURE_PATH)}) WHERE date BETWEEN ? AND ? ORDER BY date, code",
            [previous or start_day, date.fromisoformat(end)],
        ).df()
        benchmark = conn.execute(
            f"SELECT date, close FROM read_parquet({sql_path(BENCHMARK)}) ORDER BY date",
        ).df().set_index("date")["close"]
    trend = benchmark > benchmark.rolling(120, min_periods=120).mean()
    return tuple((pd.Timestamp(day), frame.set_index("code", drop=False)) for day, frame in df.groupby("date", sort=False)), benchmark, trend


def choose_stocks(snapshot: pd.DataFrame, strategy: dict, count: int) -> pd.DataFrame:
    """根据已知截面的百分位得分选股，缺失因子按不可选处理。"""
    eligible = (
        ~snapshot["name"].fillna("").str.contains(
            r"ST|退" if strategy.get("exclude_st", True) else "退", case=False, regex=True)
        & ~snapshot["code"].str.startswith(("300", "301", "688", "689", "8", "92", "43"))
        & (snapshot["close"] >= 2)
        & (snapshot["cap"] >= 2_000_000_000)
        & (snapshot["observations"] >= 253)
        & (snapshot["active_days"] >= 5)
    )
    financial = (strategy.get("eps_min") is not None or strategy.get("roe_min") is not None or
                 any(factor["key"] in ("eps", "roe") for factor in strategy["factors"]))
    if financial:
        # 公告日没有时间字段，保守地至少晚一个交易日再使用。
        eligible &= snapshot["notice"].notna() & (snapshot["notice"] < snapshot["date"])
    if strategy.get("eps_min") is not None:
        eligible &= snapshot["eps"] > strategy["eps_min"]
    if strategy.get("roe_min") is not None:
        eligible &= snapshot["roe"] > strategy["roe_min"]
    columns = [FACTOR_COLUMNS[factor["key"]] for factor in strategy["factors"]]
    eligible &= np.isfinite(snapshot[columns]).all(axis=1)
    selected = snapshot.loc[eligible].copy().rename_axis(None)
    scores = pd.Series(0.0, index=selected.index)
    total = sum(factor["weight"] for factor in strategy["factors"])
    for factor in strategy["factors"]:
        values = selected[FACTOR_COLUMNS[factor["key"]]]
        scores += values.rank(pct=True, ascending=factor["higher"]) * factor["weight"] / total
    selected["score"] = scores
    return selected.sort_values(["score", "code"], ascending=[False, True]).head(count)


def _metrics(rows: list[dict], initial: float, fees: float, trades: list[dict]) -> tuple[dict, list[dict]]:
    asset = pd.Series([row["total_asset"] for row in rows], index=pd.to_datetime([row["date"] for row in rows]))
    daily = asset / asset.shift(1, fill_value=initial) - 1
    std = float(daily.std()) if len(daily) > 1 else 0.0
    trough = int(np.argmin([row["drawdown"] for row in rows]))
    high = max(initial, max(row["total_asset"] for row in rows[:trough + 1]))
    peak = next((row["date"] for row in reversed(rows[:trough + 1]) if row["total_asset"] >= high - 0.001), rows[0]["date"])
    recover = next((row["date"] for row in rows[trough + 1:] if row["total_asset"] >= high), None)
    metrics = {
        "累计收益率": round(float(asset.iloc[-1] / initial - 1), 6),
        "年化收益率": round(float((asset.iloc[-1] / initial) ** (252 / len(rows)) - 1), 6) if len(rows) >= 126 else None,
        "最大回撤": round(min(row["drawdown"] for row in rows), 6),
        "年化波动": round(std * math.sqrt(252), 6),
        "夏普比率": round(float(daily.mean()) / std * math.sqrt(252), 4) if std > 0 else None,
        "期末总资产": round(float(asset.iloc[-1]), 2),
        "交易日数": len(rows), "成交笔数": len(trades), "费用与滑点": round(fees, 2),
        "平均股票仓位": round(float(np.mean([row["exposure"] for row in rows])), 6),
        "回撤峰值日期": peak if rows[trough]["drawdown"] < 0 else None,
        "回撤最低日期": rows[trough]["date"] if rows[trough]["drawdown"] < 0 else None,
        "回撤恢复日期": recover,
    }
    annual = []
    previous = initial
    for year, values in asset.groupby(asset.index.year):
        annual.append({"year": int(year), "return": round(float(values.iloc[-1] / previous - 1), 6)})
        previous = float(values.iloc[-1])
    return metrics, annual


def simulate(
    days: tuple, strategy: dict, *, start: str, count: int, cash: float,
    frequency: str, commission: float, slippage: float, trend: pd.Series,
) -> dict:
    initial = cash
    positions: dict[str, int] = {}
    marks: dict[str, float] = {}
    rows, trades, events = [], [], []
    fees = 0.0
    peak = cash
    previous = None
    last_picks = []
    last_signal = None
    blocked = {"buy": 0, "sell": 0}
    for day, quotes in days:
        if day < pd.Timestamp(start):
            previous = (day, quotes)
            continue
        if positions:
            marks.update(quotes["close"].reindex(list(positions)).dropna().to_dict())
        equity = cash + sum(marks[code] * shares for code, shares in positions.items())
        schedule = strategy.get("schedule", {})
        due = not rows
        if previous is not None:
            prior_day, snapshot = previous
            current_period = day.to_period("M") if frequency == "monthly" else day.to_period("W-SUN")
            prior_period = prior_day.to_period("M") if frequency == "monthly" else prior_day.to_period("W-SUN")
            due |= current_period != prior_period
        buy_due = due
        sell_due = due
        if frequency == "weekday":
            buy_due = day.weekday() == schedule.get("buy_weekday", 3)
            sell_due = day.weekday() == schedule.get("sell_weekday", 2)
            due = buy_due or sell_due
        if due and previous is not None:
            picks = choose_stocks(snapshot, strategy, count)
            defensive = strategy["market_filter"] and not bool(trend.get(prior_day, False))
            sell_due |= bool(defensive)
            if defensive or not buy_due:
                picks = picks.iloc[:0]
            last_signal = str(prior_day.date())
            last_picks = json.loads(picks.reset_index(drop=True).to_json(
                orient="records", date_format="iso", force_ascii=False,
            ))
            # 每个名额只分配 1/N 资金，候选不足时保留剩余现金。
            targets = {}
            for code in picks["code"]:
                if code in quotes.index:
                    targets[code] = int((equity / count) // (float(quotes.at[code, "close"]) * 100)) * 100

            first_trade = len(trades)
            sell_reason = "趋势防守转现金" if defensive else "定期调仓减持或移出候选"
            if frequency == "weekday" and not defensive:
                sell_reason = "到达设定卖出星期"
            sell_codes = sorted(set(positions) | set(targets)) if sell_due else []
            for code in sell_codes:
                held = positions.get(code, 0)
                wanted = 0 if frequency == "weekday" else targets.get(code, 0)
                if held <= wanted:
                    continue
                if code not in quotes.index:
                    blocked["sell"] += 1
                    continue
                rate = quotes.at[code, "change_pct"]
                threshold = 4.8 if "ST" in str(quotes.at[code, "name"]).upper() else 9.5
                if not pd.notna(rate) or rate <= -threshold:
                    blocked["sell"] += 1
                    continue
                shares = held - wanted
                close = float(quotes.at[code, "close"])
                price = close * (1 - slippage)
                amount = price * shares
                tax_rate = 0.0005 if day >= pd.Timestamp("2023-08-28") else 0.001
                fee = max(5.0, amount * commission) + amount * tax_rate
                cash += amount - fee
                fees += fee + close * shares * slippage
                if wanted:
                    positions[code] = wanted
                else:
                    positions.pop(code)
                    marks.pop(code, None)
                trades.append({
                    "date": str(day.date()), "signal_date": last_signal, "action": "sell", "code": code,
                    "name": str(quotes.at[code, "name"]), "shares": shares,
                    "price": round(price, 4), "fee": round(fee, 2),
                    "amount": round(amount, 2), "cash_after": round(cash, 2),
                    "execution_time": "15:00 收盘模拟", "reason": sell_reason,
                })

            # 已有持仓先卖后买，现金不足时按排名依次分配。
            for code in picks["code"]:
                wanted = targets.get(code, 0) - positions.get(code, 0)
                if wanted <= 0:
                    continue
                rate = quotes.at[code, "change_pct"]
                threshold = 4.8 if "ST" in str(quotes.at[code, "name"]).upper() else 9.5
                if not pd.notna(rate) or rate >= threshold:
                    blocked["buy"] += 1
                    continue
                close = float(quotes.at[code, "close"])
                price = close * (1 + slippage)
                affordable = max(0, int((cash - 5) // (price * (1 + commission) * 100))) * 100
                shares = min(wanted, affordable)
                if shares <= 0:
                    continue
                amount = shares * price
                fee = max(5.0, amount * commission)
                if amount + fee > cash + 1e-8:
                    continue
                cash -= amount + fee
                fees += fee + close * shares * slippage
                positions[code] = positions.get(code, 0) + shares
                marks[code] = close
                trades.append({
                    "date": str(day.date()), "signal_date": last_signal, "action": "buy", "code": code,
                    "name": str(quotes.at[code, "name"]), "shares": shares,
                    "price": round(price, 4), "fee": round(fee, 2),
                    "amount": round(amount, 2), "cash_after": round(cash, 2),
                    "execution_time": "15:00 收盘模拟", "reason": "按前一交易日排名买入或补足仓位",
                })
            completed = trades[first_trade:]
            events.append({
                "date": str(day.date()), "signal_date": last_signal,
                "execution_time": "15:00 收盘模拟", "defensive": bool(defensive),
                "buys": sum(t["action"] == "buy" for t in completed),
                "sells": sum(t["action"] == "sell" for t in completed),
            })
        value = sum(marks[code] * shares for code, shares in positions.items())
        total = cash + value
        peak = max(peak, total)
        rows.append({
            "date": str(day.date()), "total_asset": round(total, 2), "drawdown": total / peak - 1,
            "cash": round(cash, 2), "position_count": len(positions),
            "exposure": value / total if total else 0.0,
        })
        previous = (day, quotes)
    metrics, annual = _metrics(rows, initial, fees, trades)
    return {
        "id": strategy["id"], "name": strategy["name"], "metrics": metrics, "annual": annual,
        "curve": rows, "trades": trades, "last_signal": last_signal,
        "last_picks": last_picks, "blocked_orders": blocked,
        "events": events,
    }


def compare(
    start: str, end: str, cash: float = 100_000, count: int = 20,
    frequency: str = "monthly", commission: float = 0.00012, slippage: float = 0.0005,
    custom_strategy: dict | None = None,
) -> dict:
    started = perf_counter()
    if date.fromisoformat(start) > date.fromisoformat(end):
        raise ValueError("开始日期应早于结束日期")
    if start < "2019-02-01":
        raise ValueError("多策略统一比较从 2019-02-01 起，以预留一年指标历史")
    if not 1 <= count <= 100 or not math.isfinite(cash) or cash <= 0:
        raise ValueError("请设置有效的起始资金与持股数量")
    if frequency not in (("monthly", "weekly", "weekday") if custom_strategy else ("monthly", "weekly")):
        raise ValueError("调仓频率应为 monthly 或 weekly")
    if not 0 <= commission <= 0.01 or not 0 <= slippage <= 0.02:
        raise ValueError("手续费或滑点超出支持范围")
    with _compare_lock:
        prepare_features()
        if not BENCHMARK.exists():
            raise ValueError("缺少沪深 300 基准，请先更新数据")
        settings = {
            "start": start, "end": end, "cash": cash, "count": count,
            "frequency": frequency, "commission": commission, "slippage": slippage,
        }
        if custom_strategy is not None:
            settings["strategy"] = custom_strategy
        signature = json.dumps([settings, _version()], sort_keys=True)
        key = hashlib.sha256(signature.encode()).hexdigest()[:24]
        path = RESULT_DIR / (key + ".json")
        if path.exists():
            result = json.loads(path.read_text(encoding="utf-8"))
            result["cached"] = True
            result["elapsed_seconds"] = round(perf_counter() - started, 2)
            return result
        days, benchmark, trend = _window(
            start, end, FEATURE_PATH.stat().st_mtime_ns, BENCHMARK.stat().st_mtime_ns,
        )
        active_dates = [day for day, _ in days if day >= pd.Timestamp(start)]
        if len(active_dates) < 2:
            raise ValueError("所选区间至少需要两个交易日")
        if active_dates[-1].date().isoformat() < end:
            end_note = "结束日按本地最近可用交易日计算"
        else:
            end_note = ""
        strategies = [custom_strategy] if custom_strategy is not None else catalog()["strategies"]
        results = [simulate(days, strategy, start=start, count=count, cash=cash, frequency=frequency,
                            commission=commission, slippage=slippage, trend=trend)
                   for strategy in strategies]
        bench = benchmark.reindex(active_dates).ffill()
        if bench.isna().any():
            raise ValueError("比较区间内基准日期不完整，请更新数据")
        bench_curve = cash * bench / float(bench.iloc[0])
        benchmark_rows = [{"date": str(day.date()), "total_asset": round(value, 2),
                           "drawdown": value / max(cash, float(bench_curve.loc[:day].max())) - 1,
                           "exposure": 1.0}
                          for day, value in bench_curve.items()]
        benchmark_metrics, benchmark_annual = _metrics(benchmark_rows, cash, 0.0, [])
        result = {
            "settings": settings, "start": str(active_dates[0].date()), "end": str(active_dates[-1].date()),
            "trading_days": len(active_dates), "end_note": end_note,
            "strategies": results, "benchmark": {"metrics": benchmark_metrics, "annual": benchmark_annual,
                                                "curve": benchmark_rows},
            "methodology": [
                "所有方案使用同一股票池、起始资金、持股数和调仓频率，每个名额等金额分配。",
                "共同过滤含 ST 或退字的快照名称、价格低于 2 元、流通市值低于 20 亿元、历史不足 253 个交易记录的股票；最近 20 条记录至少 5 天价格有变化。",
                "第一交易日及每个新月或新周的第一交易日收盘调仓，信号来自前一个交易日；财报至少在公告日之后使用。",
                "100 股取整，手续费双边计收且每笔至少 5 元；卖出印花税在 2023-08-28 前为千分之一，之后为万分之五。",
                "买入价格上调、卖出价格下调滑点。单日涨幅达到 9.5% 时跳过买入，跌幅达到 9.5% 时跳过卖出；ST 持仓卖出阈值按 4.8%。",
                "缺少报价时保留持仓并按最后收盘价估值，剩余现金利息为 0；期末资产含持仓市值。",
                "沪深 300 为价格指数参照，按首日收盘归一化，指数参照未扣模拟交易费用。各年收益包含选定区间内的部分年份。",
            ],
            "engine_version": ENGINE_VERSION, "cached": False,
            "elapsed_seconds": round(perf_counter() - started, 2),
        }
        RESULT_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        os.replace(tmp, path)
        return result


def configured_backtest(config: dict, *, start: str, end: str, cash: float,
                        commission: float, slippage: float) -> dict:
    """让方案编辑器和研究比较共用同一套指标、选股与收盘成交计算。"""
    from scripts.strategy.config import normalize_strategy

    config = normalize_strategy(config)
    spec = {
        "id": "custom", "name": config["name"], "market_filter": config["market_filter"],
        "exclude_st": config["exclude_st"], "schedule": config["schedule"],
        "eps_min": config["filters"]["eps"]["min"] if config["filters"]["eps"]["enabled"] else None,
        "roe_min": config["filters"]["roe"]["min"] if config["filters"]["roe"]["enabled"] else None,
        "factors": [{"key": "cap" if key == "market_cap" else key,
                     "higher": not rule["ascending"], "weight": rule["weight"]}
                    for key, rule in config["ranking"].items() if rule["enabled"] and rule["weight"] > 0],
    }
    result = compare(start, end, cash, config["select_stock_num"], config["schedule"]["mode"],
                     commission, slippage, custom_strategy=spec)
    selected = result["strategies"][0]
    rows = [dict(row, bench_value=bench["total_asset"]) for row, bench in
            zip(selected["curve"], result["benchmark"]["curve"])]
    return {
        "params": {"init_cash": cash, "strategy": config}, "asset_curve": rows,
        "trades": selected["trades"], "events": selected["events"],
        "metrics": {**selected["metrics"], "基准累计收益率": result["benchmark"]["metrics"]["累计收益率"]},
        "blocked_orders": selected["blocked_orders"], "elapsed_seconds": result["elapsed_seconds"],
        "cached": result["cached"], "engine": "research",
    }
