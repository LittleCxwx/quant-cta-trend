"""按周运行选股策略并计算资金曲线、回撤和交易明细。"""

from __future__ import annotations

import json
from functools import lru_cache
from dataclasses import dataclass, field, asdict

import numpy as np
import pandas as pd

from scripts.common import logger, parse_date
from scripts.strategy.data_loader import load_daily_window
from scripts.strategy.market_cache import CACHE_DIR, RECENT, UNIFIED_CSV, sql_path
from scripts.strategy.select_stocks import select_stocks
from scripts.strategy.config import normalize_strategy

WEEKDAY_BUY = 3
WEEKDAY_SELL = 2


@dataclass
class BacktestParams:
    """回测参数(可序列化)。"""
    start_date: str
    end_date: str
    init_cash: float = 10_000.0
    select_stock_num: int = 5
    eps_threshold: float = 0.0
    roe_threshold: float = 10.0
    c_rate: float = 1.2 / 10000      # 手续费
    t_rate: float = 1.0 / 1000       # 印花税(卖出单边)
    exclude_st: bool = True
    buy_weekday: int = WEEKDAY_BUY
    sell_weekday: int = WEEKDAY_SELL
    strategy: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


DEFAULT_PARAMS = BacktestParams(
    start_date="2018-01-01",
    end_date="2025-12-31",
)


@dataclass
class BacktestResult:
    """回测结果(给前端/LLM 用)。"""
    params: BacktestParams
    asset_curve: list[dict] = field(default_factory=list)  # [{date, total_asset, cash, mv, drawdown, bench_value}, ...]
    trades: list[dict] = field(default_factory=list)      # [{date, code, name, action, price, shares, amount, cash_after}, ...]
    metrics: dict = field(default_factory=dict)            # {累计收益, 年化, 最大回撤, 夏普, ...}
    base_index: str = "沪深300"                             # 基准名
    base_index_code: str = "sh000300"

    def to_dict(self) -> dict:
        return {
            "params": self.params.to_dict(),
            "asset_curve": self.asset_curve,
            "trades": self.trades,
            "metrics": self.metrics,
            "base_index": self.base_index,
            "base_index_code": self.base_index_code,
        }

    def to_json(self, **kwargs) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, **kwargs)


def _data_version() -> tuple:
    return tuple(path.stat().st_mtime_ns if path.exists() else None for path in (UNIFIED_CSV, RECENT))


@lru_cache(maxsize=1)
def _prepare_window(start: str, end: str, version: tuple) -> pd.DataFrame:
    df = load_daily_window(start, end)
    previous = df.groupby("股票代码", sort=False)["收盘"].shift(1)
    df["is_limit_up"] = df["收盘"] >= previous * 1.10 - 1e-6
    df["涨跌幅"] = df["涨跌幅"].fillna((df["收盘"] / previous.where(previous > 0) - 1) * 100)
    return df


def _fetch_benchmark(symbol: str, start: str, end: str) -> pd.Series:
    """从快速更新器的本地指数缓存读取基准。"""
    import duckdb

    path = CACHE_DIR / "hs300.parquet"
    if not path.exists():
        return pd.Series(dtype=float)
    with duckdb.connect() as conn:
        df = conn.execute(
            f"SELECT date, close FROM read_parquet({sql_path(path)}) WHERE date BETWEEN ? AND ? ORDER BY date",
            [parse_date(start).date(), parse_date(end).date()],
        ).df()
    return df.set_index("date")["close"]


# ===== 评价指标 =====
def _calc_metrics(asset: pd.Series, bench: pd.Series, init_cash: float) -> dict:
    """计算评价指标。"""
    trading_days = 252
    n = len(asset)
    if n < 2:
        return {"error": "回测窗口太短"}

    total_ret = float(asset.iloc[-1] / init_cash - 1)
    annual_ret = float((1 + total_ret) ** (trading_days / n) - 1)
    cum_max = asset.cummax().clip(lower=init_cash)
    drawdown = asset / cum_max - 1
    max_dd = float(drawdown.min())

    daily_ret = asset.pct_change().dropna()
    sharpe = float(daily_ret.mean() / daily_ret.std() * np.sqrt(trading_days)) if pd.notna(daily_ret.std()) and daily_ret.std() > 0 else 0.0

    if not bench.empty:
        bench_ret = float(bench.iloc[-1] / bench.iloc[0] - 1)
        bench_daily = bench.pct_change().dropna()
        # beta
        aligned = pd.concat([daily_ret, bench_daily], axis=1, join="inner").dropna()
        aligned.columns = ["s", "b"]
        if len(aligned) > 2 and aligned["b"].var() > 0:
            beta = float(aligned[["s", "b"]].cov().iloc[0, 1] / aligned["b"].var())
            alpha = float(
                (daily_ret.mean() - beta * bench_daily.mean()) * trading_days
            )
        else:
            beta = alpha = 0.0
    else:
        bench_ret = beta = alpha = None

    return {
        "累计收益率": round(total_ret, 4),
        "年化收益率": round(annual_ret, 4),
        "最大回撤":   round(max_dd, 4),
        "夏普比率":   round(sharpe, 4),
        "基准累计收益率": round(bench_ret, 4) if bench_ret is not None else None,
        "alpha": round(alpha, 4) if alpha is not None else None,
        "beta": round(beta, 4) if beta is not None else None,
        "交易日数": int(n),
        "期末总资产": round(float(asset.iloc[-1]), 2),
    }


# ===== 主回测 =====
def run_backtest(
    start_date: str = "2018-01-01",
    end_date: str = "2025-12-31",
    init_cash: float = 10_000.0,
    select_stock_num: int = 5,
    eps_threshold: float = 0.0,
    roe_threshold: float = 10.0,
    c_rate: float = 1.2 / 10000,
    t_rate: float = 1.0 / 1000,
    exclude_st: bool = True,
    include_benchmark: bool = True,
    strategy_config: dict | None = None,
    buy_weekday: int | None = None,
    sell_weekday: int | None = None,
) -> BacktestResult:
    """执行向量化回测。

    Args:
        start_date / end_date: 回测窗口。
        init_cash: 初始资金。
        select_stock_num: 每周持仓数。
        eps_threshold / roe_threshold: 基本面过滤。
        c_rate: 手续费(双边)。
        t_rate: 印花税(卖出单边)。
        exclude_st: 剔除 ST。
        include_benchmark: 是否拉沪深 300 基准。

    Returns:
        BacktestResult 对象,内含 asset_curve / trades / metrics。

    Example:
        >>> result = run_backtest("2020-01-01", "2024-12-31")
        >>> print(result.metrics)
    """
    config = normalize_strategy(strategy_config)
    if strategy_config is not None:
        select_stock_num = int(config["select_stock_num"])
        eps_threshold = float(config["filters"]["eps"]["min"])
        roe_threshold = float(config["filters"]["roe"]["min"])
        exclude_st = bool(config["exclude_st"])
    buy_day = int(config["schedule"]["buy_weekday"] if buy_weekday is None else buy_weekday)
    sell_day = int(config["schedule"]["sell_weekday"] if sell_weekday is None else sell_weekday)
    params = BacktestParams(
        start_date=start_date, end_date=end_date,
        init_cash=init_cash, select_stock_num=select_stock_num,
        eps_threshold=eps_threshold, roe_threshold=roe_threshold,
        c_rate=c_rate, t_rate=t_rate, exclude_st=exclude_st,
        buy_weekday=buy_day, sell_weekday=sell_day,
        strategy=config if strategy_config is not None else {},
    )
    result = BacktestResult(params=params)

    if parse_date(start_date) > parse_date(end_date):
        raise ValueError("开始日期必须早于或等于结束日期")
    df = _prepare_window(start_date, end_date, _data_version())
    if df.empty:
        raise ValueError("所选区间没有可用于回测的行情")

    cash = init_cash
    positions: dict[str, int] = {}
    last_close: dict[str, float] = {}
    asset_records: list[dict] = []
    trade_records: list[dict] = []
    peak = init_cash
    prev_snap = None
    for d, day in df.groupby("日期", sort=False):
        wd = d.weekday()
        date_text = d.strftime("%Y-%m-%d")
        day_quotes = day.set_index("股票代码") if positions or wd == buy_day else None
        if positions:
            held_quotes = day_quotes.reindex(list(positions))
            last_close.update(held_quotes["收盘"].dropna().to_dict())
        else:
            held_quotes = None

        # 卖出日处理持仓
        if wd == sell_day and positions:
            for code in list(positions.keys()):
                shares = positions[code]
                price = held_quotes.at[code, "收盘"]
                if pd.isna(price):
                    # 停牌,顺延
                    continue
                if held_quotes.at[code, "is_limit_up"] == True:
                    # 涨停,不能卖
                    continue
                amt = price * shares
                tax = amt * t_rate
                commission = amt * c_rate
                cash += amt - tax - commission
                trade_records.append({
                    "date": date_text,
                    "signal_date": date_text, "execution_time": "15:00 收盘模拟",
                    "reason": "到达设定卖出星期",
                    "code": code, "name": str(held_quotes.at[code, "名称"]), "action": "sell",
                    "price": round(price, 4), "shares": shares,
                    "amount": round(amt, 2), "fee": round(tax + commission, 2),
                    "cash_after": round(cash, 2),
                })
                del positions[code]
                last_close.pop(code, None)

        # 买入日按上一交易日截面选股
        if wd == buy_day and cash > 0 and prev_snap is not None:
            picks = select_stocks(
                prev_snap,
                select_stock_num=select_stock_num,
                eps_threshold=eps_threshold,
                roe_threshold=roe_threshold,
                exclude_st=exclude_st,
                strategy_config=config if strategy_config is not None else None,
            )
            if not picks.empty:
                per = cash / len(picks)
                for _, row in picks.iterrows():
                    code = str(row["股票代码"])
                    name = str(row.get("名称", "?"))
                    price = float(row["收盘"])
                    if not np.isfinite(price) or price <= 0 or code not in day_quotes.index:
                        continue
                    shares = int(per // (price * 100)) * 100
                    if shares == 0:
                        continue
                    cost = price * shares
                    commission = cost * c_rate
                    if cash < cost + commission:
                        continue
                    cash -= cost + commission
                    positions[code] = positions.get(code, 0) + shares
                    last_close[code] = float(day_quotes.at[code, "收盘"])
                    trade_records.append({
                        "date": date_text,
                        "signal_date": pd.Timestamp(prev_snap["日期"].iloc[0]).strftime("%Y-%m-%d"),
                        "execution_time": "买入日记账，前日收盘参考价",
                        "reason": "到达设定买入星期，按前一交易日排名买入",
                        "code": code, "name": name, "action": "buy",
                        "price": round(price, 4), "shares": shares,
                        "amount": round(cost, 2), "fee": round(commission, 2),
                        "cash_after": round(cash, 2),
                    })

        # ===== 每日资产统计 =====
        market_value = sum(
            last_close.get(c, 0) * s for c, s in positions.items()
        )
        total_asset = cash + market_value
        peak = max(peak, total_asset)
        dd = total_asset / peak - 1
        asset_records.append({
            "date": date_text,
            "cash": round(cash, 2),
            "market_value": round(market_value, 2),
            "total_asset": round(total_asset, 2),
            "drawdown": round(dd, 4),
            "position_count": len(positions),
        })
        prev_snap = day

    result.asset_curve = asset_records
    result.trades = trade_records

    # 本地基准缺失时，保留策略结果并返回空基准。
    asset_series = pd.Series(
        [row["total_asset"] for row in asset_records],
        index=pd.to_datetime([row["date"] for row in asset_records]),
    )
    bench_value = pd.Series(dtype=float)
    if include_benchmark:
        bench = _fetch_benchmark(result.base_index_code, start_date, end_date)
        aligned = bench.reindex(asset_series.index).ffill()
        if not aligned.empty and pd.notna(aligned.iloc[0]) and aligned.iloc[0] > 0:
            bench_value = init_cash * aligned / aligned.iloc[0]
            for row, value in zip(asset_records, bench_value):
                row["bench_value"] = round(float(value), 2)
    result.metrics = _calc_metrics(asset_series, bench_value, init_cash)
    trough = min(range(len(asset_records)), key=lambda i: asset_records[i]["drawdown"])
    prior = max(range(trough + 1), key=lambda i: asset_records[i]["total_asset"])
    recovered = next((row["date"] for row in asset_records[trough + 1:]
                      if row["total_asset"] >= max(init_cash, asset_records[prior]["total_asset"])), None)
    if asset_records[trough]["drawdown"] < 0:
        result.metrics["回撤峰值日期"] = asset_records[prior]["date"]
        result.metrics["回撤最低日期"] = asset_records[trough]["date"]
        result.metrics["回撤恢复日期"] = recovered

    logger.info("回测完成: %s", json.dumps(result.metrics, ensure_ascii=False))
    return result
