"""本地列式行情缓存。原始 CSV 保留，新增日线由快速更新器维护。"""

from __future__ import annotations

import os
from pathlib import Path
from threading import Lock
from uuid import uuid4

import duckdb

from scripts.common import DATA_DIR, UNIFIED_CSV, logger

CACHE_DIR = DATA_DIR / "market_cache"
HISTORY = CACHE_DIR / "history-v1.parquet"
RECENT = CACHE_DIR / "recent-v1.parquet"
COLUMNS = (
    "日期", "股票代码", "名称", "开盘", "收盘", "最高", "最低",
    "成交量", "成交额", "振幅", "涨跌幅", "涨跌额", "换手率",
    "NOTICE_DATE", "EPSJB", "ROEJQ", "流通市值", "股票代码_full",
)
_lock = Lock()


def sql_path(path: Path) -> str:
    return "'" + path.as_posix().replace("'", "''") + "'"


def write_parquet(conn, query: str, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.stem}-{uuid4().hex}.parquet")
    try:
        conn.execute(f"COPY ({query}) TO {sql_path(tmp)} (FORMAT PARQUET, COMPRESSION ZSTD)")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def prepare_history() -> Path:
    """首次读取旧 CSV，之后只在 CSV 更新时重建。"""
    with _lock:
        if HISTORY.exists() and (
            not UNIFIED_CSV.exists() or HISTORY.stat().st_mtime_ns >= UNIFIED_CSV.stat().st_mtime_ns
        ):
            return HISTORY
        if not UNIFIED_CSV.exists():
            raise FileNotFoundError(f"找不到原始行情文件 {UNIFIED_CSV}")
        logger.info("正在建立历史行情缓存，首次需要读取原始 CSV")
        with duckdb.connect(config={"threads": 4}) as conn:
            source = f"read_csv({sql_path(UNIFIED_CSV)}, header=true, all_varchar=true, strict_mode=false)"
            available = {row[0] for row in conn.execute(f"DESCRIBE SELECT * FROM {source}").fetchall()}
            expressions = []
            for col in COLUMNS:
                dtype = ("DATE" if col in {"日期", "NOTICE_DATE"} else "VARCHAR"
                         if col in {"股票代码", "名称", "股票代码_full"} else "DOUBLE")
                expr = f'try_cast("{col}" AS {dtype})' if col in available else f"NULL::{dtype}"
                expressions.append(f'{expr} AS "{col}"')
            write_parquet(conn, f'''
                SELECT {",".join(expressions)} FROM {source}
                WHERE try_cast("日期" AS DATE) IS NOT NULL
                ORDER BY "日期", "股票代码"
            ''', HISTORY)
        return HISTORY


def source_sql() -> str:
    history = f"read_parquet({sql_path(prepare_history())})"
    if not RECENT.exists():
        return history
    recent = f"read_parquet({sql_path(RECENT)})"
    # 日期以原始 CSV 为先，避免使用旧更新器后同一天重复。
    return f'(SELECT * FROM {history} UNION ALL SELECT * FROM {recent} WHERE "日期" > (SELECT max("日期") FROM {history}))'
