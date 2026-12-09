"""增量拉取最新年报/中报财务指标。

默认**不**运行(2025 年报通常 4 月底前发布,如果你的最近一次更新已经包含
2024 年报,则 2026-01-01 ~ 2026-04-30 期间确实无新数据)。

如果你需要刷新 EPS / ROE,显式调用::

    python -m scripts.data.fetch_annual --start 2026-01-01

数据源:ak.stock_financial_analysis_indicator_em
"""

from __future__ import annotations

import argparse
import sys
from typing import Final

import akshare as ak
import pandas as pd
from tqdm import tqdm

from scripts.common import (
    DATA_DIR,
    STOCK_LIST_CSV,
    STOCK_LIST_SUFFIX_CSV,
    ProgressTracker,
    logger,
    retry,
)

PROGRESS_NAME: Final = "fetch_annual"
CACHE_DIR: Final = DATA_DIR / "annual_cache"
KEEP_COLS: Final = ["SECUCODE", "REPORT_DATE", "REPORT_TYPE", "NOTICE_DATE", "EPSJB", "ROEJQ"]


@retry(max_attempts=3, initial_delay=2.0, backoff=2.0)
def _fetch_one(symbol_full: str) -> pd.DataFrame:
    """拉单只股票的全部历史财务指标。"""
    df = ak.stock_financial_analysis_indicator_em(symbol=symbol_full, indicator="按报告期")
    if df is None or df.empty:
        return pd.DataFrame(columns=KEEP_COLS)
    for col in ["REPORT_DATE", "NOTICE_DATE"]:
        df[col] = pd.to_datetime(df[col])
    return df[KEEP_COLS].sort_values("NOTICE_DATE")


def _save(code: str, df: pd.DataFrame) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    fp = CACHE_DIR / f"{code}.csv"
    df.to_csv(fp, index=False, encoding="utf-8-sig")


def run(codes: list[str] | None = None, start_date: str | None = None) -> int:
    """拉取年报/中报财务指标。

    Args:
        codes: 股票代码列表,None = 从过滤后代码表读取。
        start_date: 起始日期(ISO),None = 拉全部历史。仅用于日志显示。
    """
    if codes is None:
        codes = pd.read_csv(STOCK_LIST_CSV, dtype={"代码": str})["代码"].tolist()
    suffix_map = pd.read_csv(STOCK_LIST_SUFFIX_CSV, dtype={"代码": str}).set_index("代码")["代码_full"].to_dict()

    tracker = ProgressTracker(PROGRESS_NAME)
    n_ok, n_skip, n_fail = 0, 0, 0

    for code in tqdm(codes, desc="下载财务"):
        if tracker.has(code):
            n_skip += 1
            continue
        full = suffix_map.get(code)
        if not full:
            logger.warning("找不到 %s 的后缀映射,跳过", code)
            n_fail += 1
            continue

        try:
            df = _fetch_one(full)
            if start_date:
                start_ts = pd.Timestamp(start_date)
                df = df[df["NOTICE_DATE"] >= start_ts]
            _save(code, df)
            tracker.add(code)
            n_ok += 1
        except Exception as e:  # noqa: BLE001
            logger.error("财务 %s 失败: %s", code, e)
            n_fail += 1

    logger.info("财务拉取完成: 成功=%d, 跳过=%d, 失败=%d", n_ok, n_skip, n_fail)
    return n_ok


def main() -> int:
    parser = argparse.ArgumentParser(description="增量拉取 A 股财务指标")
    parser.add_argument("--start", default=None, help="起始日期 YYYY-MM-DD")
    parser.add_argument("--codes", nargs="*", default=None)
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()

    if args.reset:
        ProgressTracker(PROGRESS_NAME).reset()

    run(args.codes, args.start)
    return 0


if __name__ == "__main__":
    sys.exit(main())
