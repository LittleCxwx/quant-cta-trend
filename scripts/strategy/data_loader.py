"""行情查询。默认从本地 Parquet 按日期读取，兼容自定义 CSV。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import duckdb
import pandas as pd

from scripts.common import STOCK_LIST_CSV, UNIFIED_CSV, parse_date
from scripts.strategy.market_cache import source_sql

BACKTEST_COLUMNS = ("日期", "股票代码", "名称", "收盘", "流通市值", "EPSJB", "ROEJQ", "涨跌幅")


class DataLoader:
    def __init__(self, path=UNIFIED_CSV) -> None:
        self.path = Path(path)
        self._cache = None
        self._version = None

    def _csv(self) -> pd.DataFrame:
        version = self.path.stat().st_mtime_ns
        if self._cache is None or version != self._version:
            self._cache = pd.read_csv(
                self.path, dtype={"股票代码": str, "股票代码_full": str, "名称": str},
            ).sort_values(["日期", "股票代码"])
            for column in ("日期", "NOTICE_DATE"):
                if column in self._cache:
                    self._cache[column] = pd.to_datetime(self._cache[column], errors="coerce")
            self._version = version
        return self._cache

    def _query(self, clause="", params=None, columns="*") -> pd.DataFrame:
        source = source_sql()
        with duckdb.connect(config={"threads": 4}) as conn:
            df = conn.execute(f'SELECT {columns} FROM {source} {clause}', params or []).df()
        return df

    def load(
        self, start: str | datetime | None = None, end: str | datetime | None = None,
        *, columns: tuple[str, ...] | None = None,
    ) -> pd.DataFrame:
        if self.path != UNIFIED_CSV:
            df = self._csv()
            if start is not None:
                df = df[df["日期"] >= parse_date(start)]
            if end is not None:
                df = df[df["日期"] <= parse_date(end)]
            return df.loc[:, list(columns)].copy() if columns else df.copy()

        conditions, params = [], []
        for value, operator in ((start, ">="), (end, "<=")):
            if value is not None:
                conditions.append(f'"日期" {operator} ?')
                params.append(parse_date(value).date())
        where = "WHERE " + " AND ".join(conditions) if conditions else ""
        projection = ", ".join(f'"{c}"' for c in columns) if columns else "*"
        return self._query(where + ' ORDER BY "日期", "股票代码"', params, projection)

    def status(self) -> dict:
        if self.path != UNIFIED_CSV:
            dates = self._csv()["日期"]
            return {"rows": len(dates), "start": dates.min(), "end": dates.max()}
        return self._query(columns='count(*) AS rows, min("日期") AS start, max("日期") AS "end"').iloc[0].to_dict()

    def latest_trade_date(self) -> pd.Timestamp:
        return pd.Timestamp(self.status()["end"])

    def get_day_snapshot(self, trade_date: str | datetime) -> pd.DataFrame:
        return self.load(trade_date, trade_date)

    def get_prev_day_snapshot(self, trade_date: str | datetime) -> pd.DataFrame | None:
        target = parse_date(trade_date)
        if self.path != UNIFIED_CSV:
            df = self._csv()
            previous = df.loc[df["日期"] < target, "日期"].max()
            return None if pd.isna(previous) else df[df["日期"] == previous].copy()
        source = source_sql()
        df = self._query(
            f'WHERE "日期" = (SELECT max("日期") FROM {source} WHERE "日期" < ?) ORDER BY "股票代码"',
            [target.date()],
        )
        return None if df.empty else df

    def invalidate(self) -> None:
        self._cache = None


_default_loader = DataLoader()


def get_default_loader() -> DataLoader:
    return _default_loader


def load_unified(start=None, end=None) -> pd.DataFrame:
    return get_default_loader().load(start, end)


def load_daily_window(start: str, end: str) -> pd.DataFrame:
    return get_default_loader().load(start, end, columns=BACKTEST_COLUMNS)


def load_stock_list() -> pd.DataFrame:
    return pd.read_csv(STOCK_LIST_CSV, dtype={"代码": str})
