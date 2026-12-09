"""统一数据更新入口:一键拉日线 + 拉市值 + 重建统一底表。

默认行为(增量、低成本):
    1. fetch_daily     -- 拉 2026-01-01 ~ today 的日线
    2. fetch_market_value  -- 拉全量(本地缓存已存在则秒过)
    3. build_unified   -- 合并并增量追加到 A股_日行情_年报_流通市值.csv

可选项:
    --with-annual  同步最新年报/中报(约 50 分钟,慎用)

用法:
    python -m scripts.data.update_all --start 2026-01-01
    python -m scripts.data.update_all --start 2026-01-01 --with-annual
    python -m scripts.data.update_all --codes 600519 000001
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime

from scripts.common import logger
from scripts.data import build_unified, fetch_daily, fetch_market_value


def main() -> int:
    parser = argparse.ArgumentParser(description="一键增量更新 A 股数据")
    parser.add_argument("--start", default="2026-01-01",
                        help="起始日期 YYYY-MM-DD (默认 2026-01-01)")
    parser.add_argument("--end", default=datetime.now().strftime("%Y-%m-%d"),
                        help="结束日期 YYYY-MM-DD (默认今天)")
    parser.add_argument("--codes", nargs="*", default=None,
                        help="只更新指定股票代码(默认全量)")
    parser.add_argument("--with-annual", action="store_true",
                        help="同步最新年报/中报(慢)")
    parser.add_argument("--skip-daily", action="store_true")
    parser.add_argument("--skip-mv", action="store_true")
    parser.add_argument("--skip-unified", action="store_true")
    parser.add_argument("--reset", action="store_true",
                        help="清空断点续传进度,强制全量")
    args = parser.parse_args()

    logger.info("==== 数据更新开始: %s ~ %s ====", args.start, args.end)

    if args.reset:
        from scripts.common import ProgressTracker
        ProgressTracker("fetch_daily").reset()
        ProgressTracker("fetch_mv").reset()
        logger.warning("已清空断点续传")

    if not args.skip_daily:
        logger.info(">>> [1/3] 拉日线 …")
        fetch_daily.run(args.start, args.end, args.codes)

    if not args.skip_mv:
        logger.info(">>> [2/3] 拉流通市值 …")
        fetch_market_value.run(args.codes, target_date=args.end)

    if args.with_annual:
        logger.info(">>> [2.5/3] 拉财务指标(可选) …")
        from scripts.data import fetch_annual
        fetch_annual.run(args.codes, args.start)

    if not args.skip_unified:
        logger.info(">>> [3/3] 合并统一底表 …")
        build_unified._build_or_append_unified(args.start)

    logger.info("==== 数据更新完成 ====")
    return 0


if __name__ == "__main__":
    sys.exit(main())
