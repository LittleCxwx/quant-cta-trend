"""把增量数据合并成统一底表 ``A股_日行情_年报_流通市值.csv``。

策略 / 回测 / Web 全部读这一张表。

合并逻辑(增量):
1. 读现有 ``all_stocks_daily.csv``,取 max_date。
2. 把 ``stock_daily_data/<code>.csv`` 里 max_date 之后的新行 append 上去。
3. 读现有统一底表,只取 2018-01-01 ~ max_date_old,再拼接
   ``2026-01-01~today`` 的新数据(用日线 + 年报 + 流通市值 join)。
4. 输出新统一底表。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Final

import pandas as pd
from tqdm import tqdm

from scripts.common import (
    ALL_DAILY_CSV,
    DAILY_DIR,
    DATA_DIR,
    STOCK_LIST_CSV,
    STOCK_LIST_SUFFIX_CSV,
    UNIFIED_CSV,
    logger,
    normalize_code,
    parse_date,
)

# 缓存目录(本模块私有)
ANNUAL_CACHE_DIR: Final = DATA_DIR / "annual_cache"
MARKET_VALUE_CACHE_DIR: Final = DATA_DIR / "market_value_cache"

# 默认 2018-01-01 作为底表起始日(与原项目保持一致)
DEFAULT_START: Final = "2018-01-01"


def _rebuild_all_daily_csv() -> int:
    """合并 ``stock_daily_data/<code>.csv`` 为 ``all_stocks_daily.csv``。

    Returns:
        写入的总行数。
    """
    logger.info("重建 all_stocks_daily.csv …")
    chunks: list[pd.DataFrame] = []
    for fp in tqdm(sorted(DAILY_DIR.glob("*.csv")), desc="合并日线"):
        code = fp.stem
        df = pd.read_csv(fp, dtype={"股票代码": str})
        if df.empty:
            continue
        df.insert(0, "代码", code)
        chunks.append(df)
    big = pd.concat(chunks, ignore_index=True)
    big["日期"] = pd.to_datetime(big["日期"])
    big = big.sort_values(["日期", "股票代码"]).reset_index(drop=True)
    big.to_csv(ALL_DAILY_CSV, index=False, encoding="utf-8-sig")
    logger.info("all_stocks_daily.csv: %d 行", len(big))
    return len(big)


def _process_one_stock(
    code: str,
    daily_df: pd.DataFrame,
    annual_cache: dict[str, pd.DataFrame],
    mv_cache: dict[str, pd.DataFrame],
    code_full: str,
    name: str,
) -> pd.DataFrame | None:
    """对单只股票做"日线 + 年报 + 流通市值"的合并。"""
    sub = daily_df[daily_df["股票代码"] == code].copy()
    if sub.empty:
        return None
    sub["日期"] = pd.to_datetime(sub["日期"])
    sub = sub.sort_values("日期")

    # 年报: merge_asof 向后回填(用最近的 NOTICE_DATE)
    if code in annual_cache and not annual_cache[code].empty:
        annual = annual_cache[code][["NOTICE_DATE", "EPSJB", "ROEJQ"]].copy()
        annual["NOTICE_DATE"] = pd.to_datetime(annual["NOTICE_DATE"])
        annual = annual.sort_values("NOTICE_DATE")
        sub = pd.merge_asof(
            sub, annual,
            left_on="日期", right_on="NOTICE_DATE",
            direction="backward",
        )

    # 流通市值: merge_asof 向后回填
    if code in mv_cache and not mv_cache[code].empty:
        mv = mv_cache[code][["日期", "流通市值"]].copy()
        mv["日期"] = pd.to_datetime(mv["日期"])
        mv = mv.sort_values("日期")
        sub = pd.merge_asof(sub, mv, on="日期", direction="backward")

    sub["名称"] = name
    sub["股票代码_full"] = code_full
    return sub


def _build_or_append_unified(start_date: str) -> int:
    """构建 / 追加 统一底表 ``A股_日行情_年报_流通市值.csv``。

    策略:
        - 如果文件不存在,全量构建 2018-01-01 之后的数据。
        - 如果文件存在,定位文件中 max(日期) = T,只重算 [start, T]
          的部分(实际上保留文件中已有的部分,只补 [T+1, today])。
    """
    start_ts = parse_date(start_date)

    existing_max: pd.Timestamp | None = None
    if UNIFIED_CSV.exists():
        try:
            tail = pd.read_csv(UNIFIED_CSV, usecols=["日期"], dtype={"日期": "string"})
            tail["日期"] = pd.to_datetime(tail["日期"], errors="coerce")
            existing_max = tail["日期"].max()
            logger.info("已存在统一底表, max(日期)=%s", existing_max)
        except Exception as e:  # noqa: BLE001
            logger.warning("读取旧统一底表失败,将全量重建: %s", e)
            existing_max = None

    # stock_daily_data 目录下有新文件或文件比 ALL_DAILY_CSV 新 -> 重建
    if not ALL_DAILY_CSV.exists():
        _rebuild_all_daily_csv()
    else:
        any_newer = False
        all_mtime = ALL_DAILY_CSV.stat().st_mtime
        for fp in DAILY_DIR.glob("*.csv"):
            if fp.stat().st_mtime > all_mtime:
                any_newer = True
                break
        if any_newer:
            logger.info("stock_daily_data 有新文件,触发重建 all_stocks_daily.csv")
            _rebuild_all_daily_csv()
    daily_df = pd.read_csv(ALL_DAILY_CSV, dtype={"股票代码": str})
    daily_df["日期"] = pd.to_datetime(daily_df["日期"])
    daily_df = daily_df[daily_df["日期"] >= start_ts]

    codes = pd.read_csv(STOCK_LIST_CSV, dtype={"代码": str})
    suffix = pd.read_csv(STOCK_LIST_SUFFIX_CSV, dtype={"代码": str})

    annual_cache: dict[str, pd.DataFrame] = {}
    if ANNUAL_CACHE_DIR.exists():
        for fp in ANNUAL_CACHE_DIR.glob("*.csv"):
            annual_cache[fp.stem] = pd.read_csv(fp)
        logger.info("已加载 %d 个年报缓存", len(annual_cache))

    mv_cache: dict[str, pd.DataFrame] = {}
    if MARKET_VALUE_CACHE_DIR.exists():
        for fp in MARKET_VALUE_CACHE_DIR.glob("*.csv"):
            mv_cache[fp.stem] = pd.read_csv(fp)
        logger.info("已加载 %d 个市值缓存", len(mv_cache))

    rows: list[pd.DataFrame] = []
    name_map = codes.set_index("代码")["名称"].to_dict()
    full_map = suffix.set_index("代码")["代码_full"].to_dict()

    for code in tqdm(codes["代码"], desc="合并统一表"):
        df_one = _process_one_stock(
            code=normalize_code(code),
            daily_df=daily_df,
            annual_cache=annual_cache,
            mv_cache=mv_cache,
            code_full=full_map.get(code, code),
            name=name_map.get(code, ""),
        )
        if df_one is not None:
            rows.append(df_one)

    if not rows:
        logger.info("无新日线数据(区间 %s+ 尚无可合并的行),跳过写盘", start_date)
        return 0
    new_df = pd.concat(rows, ignore_index=True)

    if existing_max is not None:
        new_df = new_df[new_df["日期"] > existing_max]
        logger.info("增量追加 %d 行 (日期 > %s)", len(new_df), existing_max)
        if new_df.empty:
            logger.info("无新数据,跳过写盘")
            return 0
        new_df.to_csv(UNIFIED_CSV, mode="a", header=False, index=False, encoding="utf-8")
    else:
        new_df = new_df.sort_values(["日期", "股票代码"]).reset_index(drop=True)
        new_df.to_csv(UNIFIED_CSV, index=False, encoding="utf-8")
        logger.info("全量写入 %d 行", len(new_df))

    return len(new_df)


def main() -> int:
    parser = argparse.ArgumentParser(description="构建/追加统一底表")
    parser.add_argument("--start", default=DEFAULT_START,
                        help=f"起始日期(默认 {DEFAULT_START})")
    parser.add_argument("--full-rebuild-daily", action="store_true",
                        help="强制从 stock_daily_data 重建 all_stocks_daily.csv")
    args = parser.parse_args()

    if args.full_rebuild_daily:
        _rebuild_all_daily_csv()

    n = _build_or_append_unified(args.start)
    logger.info("统一底表更新完成,新增 %d 行", n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
