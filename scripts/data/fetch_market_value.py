"""增量拉取个股历史流通市值。

对每只股票调用 ``ak.stock_value_em`` 拉历史市值,定位"上次拉到的最后一天",
只补齐之后的数据。合并到 ``data/stock_zh_a_spot_em_filtered_with_suffix.csv``
时只用最新一天的市值(下游策略关心"昨日市值"做截面排序)。

数据源:ak.stock_value_em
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
    DATA_DIR,
    STOCK_LIST_CSV,
    STOCK_LIST_SUFFIX_CSV,
    ProgressTracker,
    add_market_suffix,
    is_excluded,
    logger,
    normalize_code,
    parse_date,
    retry,
)

PROGRESS_NAME: Final = "fetch_mv"
CACHE_DIR: Final = DATA_DIR / "market_value_cache"


def _progress_key(code: str, target_str: str) -> str:
    """按目标日期记录断点,避免旧任务阻断后续刷新。"""
    return f"{normalize_code(code)}:{target_str}"


@retry(max_attempts=3, initial_delay=2.0, backoff=2.0)
def _fetch_one(symbol: str) -> pd.DataFrame:
    """拉单只股票的全历史流通市值。"""
    try:
        df = ak.stock_value_em(symbol=symbol)
    except TypeError:
        return pd.DataFrame(columns=["数据日期", "流通市值"])
    if df is None or df.empty:
        return pd.DataFrame(columns=["数据日期", "流通市值"])
    df = df.rename(columns={"数据日期": "日期"})
    df["日期"] = pd.to_datetime(df["日期"])
    return df[["日期", "流通市值"]].sort_values("日期")


def _last_date_in_cache(code: str) -> pd.Timestamp | None:
    """读取本地市值缓存,返回最后一天日期。"""
    fp = CACHE_DIR / f"{code}.csv"
    if not fp.exists():
        return None
    try:
        df = pd.read_csv(fp, usecols=["日期"])
        return pd.to_datetime(df["日期"]).max()
    except (pd.errors.EmptyDataError, KeyError, ValueError):
        return None


def _save(code: str, df: pd.DataFrame) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    fp = CACHE_DIR / f"{code}.csv"
    df.to_csv(fp, index=False, encoding="utf-8-sig")


def run(codes: list[str] | None = None, target_date: str | None = None) -> int:
    """增量拉取流通市值。

    Args:
        codes: 股票代码列表,None 表示从过滤后的代码表读取。
        target_date: 目标刷新日期,用于区分断点续传任务。

    Returns:
        成功拉取的股票数。
    """
    target_ts = parse_date(target_date) if target_date else pd.Timestamp.today().normalize()
    target_str = target_ts.strftime("%Y%m%d")

    if codes is None:
        codes = pd.read_csv(STOCK_LIST_CSV, dtype={"代码": str})["代码"].tolist()
    codes = [normalize_code(c) for c in codes]
    before = len(codes)
    codes = [c for c in codes if not is_excluded(c)]
    skipped = before - len(codes)
    if skipped:
        logger.info("已按 EXCLUDED_PREFIXES 跳过 %d 只(创业板/科创板/北交所)", skipped)

    tracker = ProgressTracker(PROGRESS_NAME)
    n_ok, n_skip, n_fail = 0, 0, 0

    for code in tqdm(codes, desc="下载市值"):
        key = _progress_key(code, target_str)
        last = _last_date_in_cache(code)
        if last is not None and last >= target_ts:
            tracker.add(key)
            n_skip += 1
            continue
        if tracker.has(key):
            n_skip += 1
            continue

        try:
            df = _fetch_one(code)
            if df.empty:
                logger.info("市值 %s 无数据(跳过)", code)
                tracker.add(key)
                n_skip += 1
            else:
                _save(code, df)
                tracker.add(key)
                n_ok += 1
        except Exception as e:  # noqa: BLE001
            logger.error("市值 %s 失败: %s", code, e)
            n_fail += 1

    logger.info("市值拉取完成: 成功=%d, 跳过=%d, 失败=%d", n_ok, n_skip, n_fail)
    return n_ok


def main() -> int:
    parser = argparse.ArgumentParser(description="增量拉取 A 股流通市值")
    parser.add_argument("--codes", nargs="*", default=None)
    parser.add_argument("--target-date", default=pd.Timestamp.today().strftime("%Y-%m-%d"),
                        help="目标刷新日期 YYYY-MM-DD (默认今天)")
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()

    if args.reset:
        ProgressTracker(PROGRESS_NAME).reset()
        logger.warning("已重置市值续传进度")

    run(args.codes, target_date=args.target_date)
    return 0


if __name__ == "__main__":
    sys.exit(main())
