"""发布可离线查看的多策略汇总，不包含持仓与逐笔交易文件。"""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from scripts.common import PROJECT_ROOT
from scripts.strategy.data_loader import get_default_loader
from scripts.strategy.research import catalog, compare


def _public_result(result: dict) -> dict:
    data = {key: value for key, value in result.items() if key != "strategies"}
    data["strategies"] = [
        {key: item[key] for key in ("id", "name", "metrics", "annual", "curve", "events")}
        for item in result["strategies"]
    ]
    return data


def export_report() -> Path:
    end = get_default_loader().latest_trade_date()
    earliest = pd.Timestamp("2019-02-01")
    definitions = [
        ("year", "近一年", max(earliest, end - pd.DateOffset(years=1))),
        ("three_years", "近三年", max(earliest, end - pd.DateOffset(years=3))),
        ("year_to_date", f"{end.year} 年至今", max(earliest, pd.Timestamp(end.year, 1, 1))),
        ("all", "全部可比区间", earliest),
    ]
    periods = {}
    for key, label, start in definitions:
        result = compare(str(start.date()), str(end.date()))
        periods[key] = {"label": label, "result": _public_result(result)}
        print(label, result["start"], result["end"], "seconds", result["elapsed_seconds"], flush=True)
    archive = {
        "generated_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        "through": str(end.date()), "catalog": catalog(), "periods": periods,
    }
    docs = PROJECT_ROOT / "docs"
    static = PROJECT_ROOT / "web" / "static"
    content = (static / "research.html").read_text(encoding="utf-8")
    content = content.replace('data-mode="live"', 'data-mode="published"')
    content = content.replace('./static/', './')
    content = content.replace('href="/" class="home-link"', 'href="./" class="home-link"')
    temporary = docs / "research-data.tmp"
    temporary.write_text(json.dumps(archive, ensure_ascii=False, allow_nan=False, separators=(",", ":")), encoding="utf-8")
    temporary.replace(docs / "research-data.json")
    (docs / "index.html").write_text(content, encoding="utf-8")
    for name in ("research.css", "research.js"):
        shutil.copyfile(static / name, docs / name)
    (docs / "vendor").mkdir(exist_ok=True)
    for name in ("echarts.min.js", "ECHARTS-LICENSE.txt", "ECHARTS-NOTICE.txt"):
        shutil.copyfile(static / "vendor" / name, docs / "vendor" / name)
    return docs / "index.html"


def main() -> None:
    parser = argparse.ArgumentParser(description="生成近一年、近三年、今年与全部区间的公开回测报告")
    parser.parse_args()
    print(export_report())


if __name__ == "__main__":
    main()
