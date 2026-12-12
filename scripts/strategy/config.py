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
RESEARCH_PATH = PROJECT_ROOT / "configs" / "research_strategies.json"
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
    "momentum": {
        "label": "中期动量", "column": "momentum", "ascending": False,
        "description": "过去约一年涨幅，跳过最近一个月", "research_only": True,
    },
    "volatility": {
        "label": "60 日波动", "column": "volatility", "ascending": True,
        "description": "最近 60 个交易记录的日收益标准差", "research_only": True,
    },
    "return_21": {
        "label": "近一月涨跌幅", "column": "return_21", "ascending": True,
        "description": "最近 21 个交易记录的价格变化", "research_only": True,
    },
}


def default_strategy() -> dict[str, Any]:
    """读取 Git 中保存的原版策略规则。"""
    strategy = deepcopy(_original)
    strategy.update(engine="legacy", market_filter=False)
    strategy["schedule"]["mode"] = "weekday"
    return strategy


def builtin_presets() -> dict[str, dict[str, Any]]:
    presets = {"original": normalize_strategy(None)}
    research = json.loads(RESEARCH_PATH.read_text(encoding="utf-8"))
    for spec in research["strategies"]:
        strategy = default_strategy()
        strategy.update(name=spec["name"], engine="research", select_stock_num=20,
                        market_filter=spec["market_filter"])
        strategy["schedule"]["mode"] = "monthly"
        for key in ("eps", "roe"):
            threshold = spec[key + "_min"]
            strategy["filters"][key] = {"enabled": threshold is not None, "min": threshold or 0}
        strategy["ranking"] = {key: {"enabled": False, "weight": 1, "ascending": meta["ascending"]}
                               for key, meta in INDICATORS.items()}
        for factor in spec["factors"]:
            key = "market_cap" if factor["key"] == "cap" else factor["key"]
            strategy["ranking"][key].update(enabled=True, weight=factor["weight"], ascending=not factor["higher"])
        presets["research_" + spec["id"]] = normalize_strategy(strategy)
    return presets


def normalize_strategy(raw: dict[str, Any] | None) -> dict[str, Any]:
    """填充缺省值并校验网页或 JSON 传入的方案。"""
    base = default_strategy()
    for key, meta in INDICATORS.items():
        base["ranking"].setdefault(key, {"enabled": False, "weight": 1.0, "ascending": meta["ascending"]})
    if raw:
        _deep_update(base, raw)
    base["name"] = str(base.get("name") or "未命名方案")[:80]
    base["select_stock_num"] = max(1, min(100, int(base.get("select_stock_num", 5))))
    base["exclude_st"] = bool(base.get("exclude_st", True))
    if base["engine"] not in ("legacy", "research"):
        raise ValueError("回测方式无效")
    base["market_filter"] = bool(base.get("market_filter", False))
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
    if schedule["mode"] not in ("monthly", "weekly", "weekday"):
        raise ValueError("请选择月度、周度或指定星期买卖")
    if base["engine"] == "legacy" and (schedule["mode"] != "weekday" or base["market_filter"] or
            any(ranking[key]["enabled"] for key, meta in INDICATORS.items() if meta.get("research_only"))):
        raise ValueError("历史窗口指标、趋势防守及周期调仓需要选择收盘模拟调仓")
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
    saved = json.loads(PRESETS_PATH.read_text(encoding="utf-8")) if PRESETS_PATH.exists() else {}
    return {**{key: normalize_strategy(value) for key, value in saved.items()}, **builtin_presets()}


def save_preset(raw: dict, key: str | None = None) -> tuple[str, dict]:
    preset = normalize_strategy(raw)
    with _presets_lock:
        presets = load_presets()
        builtins = builtin_presets()
        if key is not None and (key in builtins or key not in presets):
            raise ValueError("请选择可编辑的自定义方案，或另存一份")
        key = key or uuid4().hex
        presets = {key: value for key, value in presets.items() if key not in builtins}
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
