"""增量拉取个股日 K 线。

只下载 [start, end] 区间内缺失的交易日数据,逐只股票写入
``data/stock_daily_data/<code>.csv``。支持断点续传(以"股票代码"为粒度)。

数据源:ak.stock_zh_a_hist_tx(腾讯财经)。
说明:东方财富(ak.stock_zh_a_hist)字段最全,但 push2his.eastmoney.com 在部分
网络环境下被 CDN 掐断;腾讯源稳定可达,字段略少(缺 换手率/振幅/涨跌幅/
涨跌额,缺这些列时填 NaN,下游策略不依赖这些列)。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Final

import akshare as ak
import pandas as pd
from tqdm import tqdm

from scripts.common import (
    DAILY_DIR,
    PROGRESS_DIR,
    STOCK_LIST_CSV,
    ProgressTracker,
    add_market_suffix,
    is_excluded,
    logger,
    normalize_code,
    parse_date,
    retry,
)

PROGRESS_NAME: Final = "fetch_daily"
COLUMNS: Final = [
    "日期", "股票代码", "开盘", "收盘", "最高", "最低",
    "成交量", "成交额", "振幅", "涨跌幅", "涨跌额", "换手率",
]


def _progress_key(code: str, end_str: str) -> str:
    """按目标结束日记录断点,避免旧日期任务阻断后续增量。"""
    return f"{normalize_code(code)}:{end_str}"


# 腾讯源 symbol 需要小写 sz/sh/bj 前缀
def _to_tx_symbol(code: str) -> str:
    code = normalize_code(code)
    if code.startswith(("0", "2", "3")):
        return f"sz{code}"
    if code.startswith("6"):
        return f"sh{code}"
    if code.startswith(("8", "9")):
        return f"bj{code}"
    return f"sz{code}"


@retry(max_attempts=4, initial_delay=2.0, backoff=2.0)
def _fetch_one(symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
    """调腾讯源拉单只股票的日线,带重试。"""
    tx_symbol = _to_tx_symbol(symbol)
    df = ak.stock_zh_a_hist_tx(
        symbol=tx_symbol,
        start_date=start_date,
        end_date=end_date,
        adjust="",  # 不复权,与原项目保持一致
    )
    if df is None or df.empty:
        return pd.DataFrame(columns=COLUMNS)
    df = df.rename(columns={
        "date": "日期",
        "open": "开盘",
        "close": "收盘",
        "high": "最高",
        "low": "最低",
        "amount": "成交量手",  # 腾讯字段名是 amount,实际是成交量(手)
    })
    df["日期"] = pd.to_datetime(df["日期"]).dt.strftime("%Y-%m-%d")
    df["股票代码"] = normalize_code(symbol)
    df["成交量"] = pd.to_numeric(df["成交量手"], errors="coerce") * 100  # 手 → 股
    for col in ("成交额", "振幅", "涨跌幅", "涨跌额", "换手率"):
        df[col] = pd.NA
    return df[COLUMNS]


def _last_date_in_file(code: str) -> pd.Timestamp | None:
    """读取本地日线文件,返回最后一行日期。无文件返回 None。"""
    fp = DAILY_DIR / f"{code}.csv"
    if not fp.exists():
        return None
    try:
        df = pd.read_csv(fp, usecols=["日期"], dtype={"股票代码": str})
        return pd.to_datetime(df["日期"]).max()
    except (pd.errors.EmptyDataError, KeyError, ValueError):
        return None


def _append_or_write(code: str, new_df: pd.DataFrame) -> None:
    """把新数据追加/合并到 ``data/stock_daily_data/<code>.csv``。"""
    DAILY_DIR.mkdir(parents=True, exist_ok=True)
    fp = DAILY_DIR / f"{code}.csv"
    if new_df.empty:
        return
    new_df["日期"] = pd.to_datetime(new_df["日期"])
    new_df = new_df.sort_values("日期").drop_duplicates(subset=["日期"], keep="last")

    if fp.exists():
        old = pd.read_csv(fp, dtype={"股票代码": str})
        old["日期"] = pd.to_datetime(old["日期"])
        merged = pd.concat([old, new_df], ignore_index=True)
        merged = merged.sort_values("日期").drop_duplicates(subset=["日期"], keep="last")
    else:
        merged = new_df

    merged = merged[COLUMNS]
    merged.to_csv(fp, index=False, encoding="utf-8-sig")


def run(start: str, end: str, codes: list[str] | None = None) -> int:
    """增量拉取日线。

    Args:
        start: 起始日期,格式 ``YYYY-MM-DD`` 或 ``YYYYMMDD``。
        end: 结束日期,同上。
        codes: 要拉取的股票代码列表,None 表示从
            ``stock_zh_a_spot_em_filtered.csv`` 读取全部。

    Returns:
        成功下载的股票数量。
    """
    start_ts = parse_date(start)
    end_ts = parse_date(end)
    start_str = start_ts.strftime("%Y%m%d")
    end_str = end_ts.strftime("%Y%m%d")

    if codes is None:
        codes = pd.read_csv(STOCK_LIST_CSV, dtype={"代码": str})["代码"].tolist()
    codes = [normalize_code(c) for c in codes]
    # 排除项目策略范围外的板块(创业板/科创板/北交所)。注意:
    # 1) stock_zh_a_spot_em_filtered.csv 是旧脚本生成的,可能仍含 920xxx;
    # 2) 腾讯源对北交所(920xxx)响应里没有 "day" 字段,会 KeyError;
    # 3) 这些板块本就在 is_excluded() 的 EXCLUDED_PREFIXES 范围内。
    before = len(codes)
    codes = [c for c in codes if not is_excluded(c)]
    skipped = before - len(codes)
    if skipped:
        logger.info("已按 EXCLUDED_PREFIXES 跳过 %d 只(创业板/科创板/北交所)", skipped)

    tracker = ProgressTracker(PROGRESS_NAME)
    n_ok, n_skip, n_fail = 0, 0, 0

    for code in tqdm(codes, desc="下载日线"):
        last = _last_date_in_file(code)
        key = _progress_key(code, end_str)
        if last is not None and last >= end_ts:
            tracker.add(key)
            n_skip += 1
            continue
        if tracker.has(key):
            n_skip += 1
            continue

        # 如果本地有数据,只拉 last+1 之后;否则拉全区间
        if last is None:
            sub_start = start_str
        else:
            sub_start = (last + pd.Timedelta(days=1)).strftime("%Y%m%d")

        try:
            df = _fetch_one(code, sub_start, end_str)
            _append_or_write(code, df)
            tracker.add(key)
            n_ok += 1
        except Exception as e:  # noqa: BLE001
            logger.error("拉取 %s 失败: %s", code, e)
            n_fail += 1

    logger.info(
        "完成: 成功=%d, 跳过=%d, 失败=%d, 进度文件=%s",
        n_ok, n_skip, n_fail, PROGRESS_DIR / f".{PROGRESS_NAME}.json",
    )
    return n_ok


def main() -> int:
    parser = argparse.ArgumentParser(description="增量拉取 A 股日 K 线")
    parser.add_argument("--start", required=True, help="起始日期 YYYY-MM-DD")
    parser.add_argument("--end", default=pd.Timestamp.today().strftime("%Y-%m-%d"),
                        help="结束日期 YYYY-MM-DD (默认今天)")
    parser.add_argument("--codes", nargs="*", default=None,
                        help="指定股票代码(默认全量)")
    parser.add_argument("--reset", action="store_true",
                        help="清空断点续传进度,强制全量重拉")
    args = parser.parse_args()

    if args.reset:
        ProgressTracker(PROGRESS_NAME).reset()
        logger.warning("已重置断点续传进度")

    run(args.start, args.end, args.codes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
