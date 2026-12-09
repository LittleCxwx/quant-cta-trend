"""可保存、可调整的策略方案。

方案文件只保存参数，不保存行情数据。这样可以在网页中修改指标开关、
权重和时间安排，并在以后重新打开项目时继续使用同一套方案。
"""

from __future__ import annotations

import json
import math
import os
from copy import deepcopy
from threading import Lock
from typing import Any
from uuid import uuid4

from scripts.common import DATA_DIR, PROJECT_ROOT

PRESETS_PATH = DATA_DIR / "strategy_presets.json"
ORIGINAL_PATH = PROJECT_ROOT / "configs" / "strategy_presets.json"
_original = json.loads(ORIGINAL_PATH.read_text(encoding="utf-8"))["original"]
_presets_lock = Lock()

WEEKDAYS = {
    0: "周一",
    1: "周二",
    2: "周三",
    3: "周四",
    4: "周五",
}

INDICATORS: dict[str, dict[str, Any]] = {
    "market_cap": {
        "label": "流通市值",
        "column": "流通市值",
        "ascending": True,
        "description": "市值越小，排名越靠前",
    },
    "eps": {
        "label": "每股收益 EPS",
        "column": "EPSJB",
        "ascending": False,
        "description": "盈利越高，排名越靠前",
    },
    "roe": {
        "label": "净资产收益率 ROE",
        "column": "ROEJQ",
        "ascending": False,
        "description": "资本回报越高，排名越靠前",
    },
    "change_pct": {
        "label": "当日涨跌幅",
        "column": "涨跌幅",
        "ascending": False,
        "description": "当日涨幅越高，排名越靠前",
    },
    "price": {
        "label": "收盘价",
        "column": "收盘",
        "ascending": True,
        "description": "股价越低，排名越靠前",
    },
}


def default_strategy() -> dict[str, Any]:
    """读取 Git 中保存的原版策略规则。"""
    return deepcopy(_original)


def normalize_strategy(raw: dict[str, Any] | None) -> dict[str, Any]:
    """填充缺省值并校验网页或 JSON 传入的方案。"""
    base = default_strategy()
    if raw:
        _deep_update(base, raw)
    base["name"] = str(base.get("name") or "未命名方案")[:80]
    base["select_stock_num"] = max(1, min(100, int(base.get("select_stock_num", 5))))
    base["exclude_st"] = bool(base.get("exclude_st", True))
    for key in ("eps", "roe"):
        item = base["filters"].setdefault(key, {})
        item["enabled"] = bool(item.get("enabled", True))
        item["min"] = float(item.get("min", 0.0 if key == "eps" else 10.0))
        if not math.isfinite(item["min"]):
            raise ValueError("筛选门槛必须为有限数字")
    ranking = base["ranking"]
    for key, meta in INDICATORS.items():
        item = ranking.setdefault(key, {})
        item["enabled"] = bool(item.get("enabled", key == "market_cap"))
        item["weight"] = float(item.get("weight", 1.0 if key == "market_cap" else 0.0))
        if not math.isfinite(item["weight"]) or not 0 <= item["weight"] <= 10000:
            raise ValueError("指标权重应在 0 到 10000 之间")
        item["ascending"] = bool(item.get("ascending", meta["ascending"]))
    if not any(ranking[key]["enabled"] and ranking[key]["weight"] > 0 for key in INDICATORS):
        raise ValueError("请启用至少一个排序指标，并给它设置大于 0 的权重")
    schedule = base["schedule"]
    schedule["sell_weekday"] = max(0, min(4, int(schedule.get("sell_weekday", 2))))
    schedule["buy_weekday"] = max(0, min(4, int(schedule.get("buy_weekday", 3))))
    return base


def _deep_update(target: dict[str, Any], source: dict[str, Any]) -> None:
    for key, value in source.items():
        if key not in target:
            continue
        if isinstance(target[key], dict):
            if not isinstance(value, dict):
                raise ValueError(f"{key} 配置的格式错误")
            _deep_update(target[key], value)
        else:
            target[key] = value


def load_presets() -> dict[str, dict[str, Any]]:
    """读取本地方案和始终可恢复的原版方案。"""
    if not PRESETS_PATH.exists():
        return {"original": default_strategy()}
    saved = json.loads(PRESETS_PATH.read_text(encoding="utf-8"))
    return {**saved, "original": default_strategy()}


def save_preset(raw: dict, key: str | None = None) -> tuple[str, dict]:
    preset = normalize_strategy(raw)
    with _presets_lock:
        presets = load_presets()
        if key is not None and (key == "original" or key not in presets):
            raise ValueError("请选择可编辑的自定义方案，或另存一份")
        key = key or uuid4().hex
        presets.pop("original")
        presets[key] = preset
        PRESETS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = PRESETS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(presets, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, PRESETS_PATH)
    return key, preset


def indicator_options() -> list[dict[str, Any]]:
    return [{"key": key, **meta} for key, meta in INDICATORS.items()]


__all__ = [
    "INDICATORS", "PRESETS_PATH", "WEEKDAYS", "default_strategy",
    "indicator_options", "load_presets", "normalize_strategy", "save_preset",
]
