"""免费批量行情更新。每个交易日和财报分页单独落盘以支持续跑。"""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import local
from time import sleep, perf_counter
from uuid import uuid4
from zoneinfo import ZoneInfo

import duckdb
import pandas as pd
import requests

from scripts.common import STOCK_LIST_CSV, logger
from scripts.strategy.market_cache import CACHE_DIR, COLUMNS, RECENT, prepare_history, sql_path, write_parquet

EM_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
TX_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
BENCHMARK = CACHE_DIR / "hs300.parquet"
SHANGHAI = ZoneInfo("Asia/Shanghai")
PAGE_SIZE = 5000
_thread = local()


def _get_json(url: str, params: dict) -> dict:
    if not hasattr(_thread, "session"):
        _thread.session = requests.Session()
    for attempt in range(3):
        try:
            response = _thread.session.get(url, params=params, timeout=(5, 20))
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError):
            if attempt == 2:
                raise
            sleep(1.5 * (attempt + 1))


def _eastmoney(report: str, columns: str, condition: str) -> list[dict]:
    params = dict(reportName=report, columns=columns, filter=condition, pageSize=PAGE_SIZE,
                  sortColumns="SECURITY_CODE", sortTypes=1, pageNumber=1)
    rows = []
    while True:
        payload = _get_json(EM_URL, params)
        result = payload.get("result")
        if not payload.get("success") or not result or not result.get("data"):
            raise RuntimeError(f"{report} 返回空数据：{condition}，{payload.get('message')}")
        if params["pageNumber"] == 1:
            expected = result["count"]
        rows.extend(result["data"])
        if params["pageNumber"] >= result["pages"]:
            if len(rows) != expected or len({row["SECURITY_CODE"] for row in rows}) != expected:
                raise RuntimeError(f"{report} 分页不完整：{condition}，收到 {len(rows)} / {expected} 条")
            return rows
        params["pageNumber"] += 1


def _atomic_json(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.stem}-{uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _download_day(day: date) -> None:
    path = CACHE_DIR / "daily" / f"{day}.json"
    if path.exists():
        return
    rows = _eastmoney(
        "RPT_VALUEANALYSIS_DET",
        "SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_DATE,CLOSE_PRICE,CHANGE_RATE,NOTLIMITED_MARKETCAP_A",
        f"(TRADE_DATE='{day}')",
    )
    if len(rows) < 4500 or any(row["TRADE_DATE"][:10] != str(day) for row in rows):
        raise RuntimeError(f"{day} 市场快照尚未齐备：{len(rows)} 条")
    _atomic_json(path, rows)


def _download_financial(period: date, refresh: bool) -> None:
    path = CACHE_DIR / "financial" / f"{period}.json"
    if path.exists() and not refresh:
        return
    rows = _eastmoney(
        "RPT_LICO_FN_CPD", "SECURITY_CODE,NOTICE_DATE,REPORTDATE,BASIC_EPS,WEIGHTAVG_ROE",
        f"(REPORTDATE='{period}')",
    )
    _atomic_json(path, rows)


def _benchmark(start: date, end: date) -> pd.DataFrame:
    rows = []
    while start <= end:
        stop = min(start + timedelta(days=700), end)
        payload = _get_json(TX_URL, {"param": f"sh000300,day,{start},{stop},640,"})
        days = payload.get("data", {}).get("sh000300", {}).get("day")
        if payload.get("code") != 0 or days is None:
            raise RuntimeError(f"腾讯沪深300日线未返回 {start} 至 {stop}")
        rows.extend((row[0], float(row[2])) for row in days if str(start) <= row[0] <= str(stop))
        start = stop + timedelta(days=1)
    frame = pd.DataFrame(rows, columns=["date", "close"]).drop_duplicates("date")
    frame["date"] = pd.to_datetime(frame["date"])
    return frame.sort_values("date")


def _publish(conn, history: Path, cutoff: date, through: date) -> int:
    daily = sql_path(CACHE_DIR / "daily" / "*.json")
    financial = sql_path(CACHE_DIR / "financial" / "*.json")
    universe = sql_path(STOCK_LIST_CSV)
    baseline = sql_path(history)
    # 延用项目原有股票池，同时保留每只股票最后可知的历史财务数据。
    fields = 'q."日期", q."股票代码", q."名称", NULL::DOUBLE AS "开盘", q."收盘"'
    fields += ', ' + ', '.join(
        f'NULL::DOUBLE AS "{c}"' if c != "涨跌幅" else '"涨跌幅"' for c in COLUMNS[5:13]
    )
    fields += ', f."NOTICE_DATE", f."EPSJB", f."ROEJQ", "流通市值", "股票代码_full"'
    conn.execute(f'''
        CREATE TEMP TABLE next_rows AS
        WITH universe AS (
            SELECT DISTINCT "代码" AS code
            FROM read_csv({universe}, all_varchar=true)
            WHERE regexp_matches("代码", '^(00[0-3]|60[0-5])[0-9]{{3}}$')
        ), quotes AS (
            SELECT TRADE_DATE::DATE AS "日期", SECURITY_CODE AS "股票代码",
                   SECURITY_NAME_ABBR AS "名称", CLOSE_PRICE::DOUBLE AS "收盘",
                   CHANGE_RATE::DOUBLE AS "涨跌幅", NOTLIMITED_MARKETCAP_A::DOUBLE AS "流通市值",
                   SECURITY_CODE || CASE WHEN starts_with(SECURITY_CODE, '6') THEN '.SH' ELSE '.SZ' END AS "股票代码_full"
            FROM read_json_auto({daily}, sample_size=-1)
            JOIN universe ON SECURITY_CODE = code
            WHERE TRADE_DATE::DATE > $cutoff AND TRADE_DATE::DATE <= $through
                AND CLOSE_PRICE > 0
        ), prior AS (
            SELECT "股票代码", "NOTICE_DATE", "EPSJB", "ROEJQ", NULL::DATE AS report_period, 0 AS priority
            FROM read_parquet({baseline})
            WHERE "NOTICE_DATE" <= "日期"
            QUALIFY row_number() OVER (
                PARTITION BY "股票代码" ORDER BY "NOTICE_DATE" DESC, "日期" DESC
            ) = 1
        ), reports AS (
            SELECT SECURITY_CODE AS "股票代码", NOTICE_DATE::DATE AS "NOTICE_DATE",
                   BASIC_EPS::DOUBLE AS "EPSJB", WEIGHTAVG_ROE::DOUBLE AS "ROEJQ",
                   REPORTDATE::DATE AS report_period, 1 AS priority
            FROM read_json_auto({financial}, sample_size=-1)
            JOIN universe ON SECURITY_CODE = code
            WHERE NOTICE_DATE IS NOT NULL
        ), combined AS (
            SELECT * FROM (SELECT * FROM prior UNION ALL SELECT * FROM reports)
            QUALIFY row_number() OVER (
                PARTITION BY "股票代码", "NOTICE_DATE" ORDER BY priority DESC, report_period DESC
            ) = 1
        )
        SELECT {fields} FROM quotes q ASOF LEFT JOIN combined f
        ON q."股票代码" = f."股票代码" AND q."日期" >= f."NOTICE_DATE"
    ''', {"cutoff": cutoff, "through": through})
    count = conn.execute("SELECT count(*) FROM next_rows").fetchone()[0]
    if count:
        write_parquet(conn, 'SELECT * FROM next_rows ORDER BY "日期", "股票代码"', RECENT)
    conn.execute("DROP TABLE next_rows")
    return count


def update_market(end: date | None = None, workers: int = 6) -> dict:
    """将历史 CSV 末尾之后的完整交易日发布到本地缓存。"""
    started = perf_counter()
    now = datetime.now(SHANGHAI)
    # 收盘后再核验指数交易日与全市场快照，避免写入盘中报价。
    allowed_end = now.date() - timedelta(days=int(now.hour < 16))
    target = min(end or allowed_end, allowed_end)
    history = prepare_history()
    with duckdb.connect(config={"threads": 4}) as conn:
        first, cutoff = conn.execute(
            f'SELECT min("日期"), max("日期") FROM read_parquet({sql_path(history)})'
        ).fetchall()[0]
        if target <= cutoff:
            return {"through": str(cutoff), "rows": 0}
        if BENCHMARK.exists():
            cached = conn.execute(f"SELECT * FROM read_parquet({sql_path(BENCHMARK)})").df()
        else:
            cached = pd.DataFrame()
        start = first if cached.empty else cached["date"].max().date() + timedelta(days=1)
        if start <= target:
            new = _benchmark(start, target)
            benchmark = pd.concat([cached, new], ignore_index=True)
            conn.register("benchmark_frame", benchmark)
            write_parquet(conn, "SELECT DISTINCT * FROM benchmark_frame ORDER BY date", BENCHMARK)
        else:
            benchmark = cached

        dates = [ts.date() for ts in benchmark["date"] if cutoff < ts.date() <= target]
        if not dates:
            return {"through": str(cutoff), "rows": 0}
        through = dates[-1]
        if RECENT.exists():
            published = conn.execute(f'SELECT max("日期") FROM read_parquet({sql_path(RECENT)})').fetchall()[0][0]
            if published is not None and published >= through:
                return {"through": str(published), "rows": 0, "trading_days": 0}
        periods = [date(year, month, day) for year in range(cutoff.year - 1, through.year + 1)
                   for month, day in [(3, 31), (6, 30), (9, 30), (12, 31)]]
        periods = [period for period in periods
                   if cutoff - timedelta(days=125) <= period <= through - timedelta(days=10)]
        logger.info("批量更新 %s 至 %s，共 %d 个交易日", dates[0], through, len(dates))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            reports = [pool.submit(_download_financial, period, period == periods[-1]) for period in periods]
            jobs = [pool.submit(_download_day, day) for day in dates]
            for job in reports:
                job.result()
            for index, job in enumerate(jobs, start=1):
                job.result()
                if index % 20 == 0 or index == len(jobs):
                    logger.info("行情批次已完成 %d/%d", index, len(jobs))
        count = _publish(conn, history, cutoff, through)
        if not count:
            raise RuntimeError("更新后股票池没有匹配到日行情")
        result = {"through": str(through), "rows": count, "trading_days": len(dates),
                  "seconds": round(perf_counter() - started, 1)}
        logger.info("数据缓存已更新 %s", result)
        return result
