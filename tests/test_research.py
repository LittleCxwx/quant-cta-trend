"""研究引擎的信号日期、费用、选股方向和缺失行情回归测试。"""

from copy import deepcopy

import pandas as pd
import pytest

from scripts.strategy.research import catalog, choose_stocks, simulate
from scripts.strategy import config


def quotes(day, prices=(10, 10), caps=(3e9, 4e9), changes=(0, 0)):
    frame = pd.DataFrame({
        "date": pd.to_datetime([day, day]), "code": ["000001", "000002"],
        "name": ["甲", "乙"], "close": prices, "cap": caps,
        "eps": [1., 1.], "roe": [15., 20.],
        "notice": pd.to_datetime(["2020-01-01", "2020-01-01"]),
        "observations": [300, 300], "active_days": [20, 20],
        "momentum": [.1, .5], "volatility": [.01, .04],
        "return_21": [-.2, .1], "change_pct": changes,
    })
    return frame.set_index("code", drop=False)


def strategy(name):
    return deepcopy(next(s for s in catalog()["strategies"] if s["id"] == name))


def run(days, spec=None):
    return simulate(
        tuple((pd.Timestamp(day), frame) for day, frame in days), spec or strategy("small_cap"),
        start="2025-01-02", count=1, cash=10_000., frequency="monthly",
        commission=.00012, slippage=0., trend=pd.Series(dtype=bool),
    )


@pytest.mark.parametrize("key,expected", [
    ("small_cap", "000001"), ("profitability", "000002"),
    ("momentum", "000002"), ("low_vol", "000001"), ("reversal", "000001"),
])
def test_factor_ranking_direction(key, expected):
    assert choose_stocks(quotes("2025-01-01"), strategy(key), 1).iloc[0]["code"] == expected


def test_signal_uses_prior_day_and_execution_uses_current_price():
    result = run([
        ("2025-01-01", quotes("2025-01-01", prices=(10, 10))),
        ("2025-01-02", quotes("2025-01-02", prices=(20, 10), caps=(5e9, 2.5e9))),
    ])
    trade = result["trades"][0]
    assert trade["code"] == "000001"
    assert trade["signal_date"] == "2025-01-01"
    assert trade["price"] == 20
    assert trade["shares"] == 400
    assert result["curve"][0]["total_asset"] == 9995


def test_missing_quote_preserves_mark_and_cash_is_nonnegative():
    last = quotes("2025-01-03").iloc[1:]
    result = run([
        ("2025-01-01", quotes("2025-01-01")),
        ("2025-01-02", quotes("2025-01-02")),
        ("2025-01-03", last),
    ])
    assert result["curve"][-1]["total_asset"] == 9995
    assert result["curve"][-1]["position_count"] == 1
    assert all(row["cash"] >= 0 for row in result["curve"])


def test_announcement_day_cannot_be_used_for_financial_screen():
    snap = quotes("2025-01-01")
    snap.loc["000001", "notice"] = pd.Timestamp("2025-01-01")
    assert choose_stocks(snap, strategy("small_cap"), 1).iloc[0]["code"] == "000002"


def test_limit_up_blocks_buy_and_down_blocks_sell():
    result = run([
        ("2025-01-01", quotes("2025-01-01")),
        ("2025-01-02", quotes("2025-01-02", changes=(10, 0))),
    ])
    assert result["trades"] == []
    assert result["blocked_orders"]["buy"] == 1

    result = run([
        ("2025-01-01", quotes("2025-01-01")),
        ("2025-01-02", quotes("2025-01-02")),
        ("2025-01-31", quotes("2025-01-31", caps=(5e9, 2.5e9))),
        ("2025-02-03", quotes("2025-02-03", changes=(-10, 0))),
    ])
    assert result["blocked_orders"]["sell"] == 1
    assert result["curve"][-1]["position_count"] == 1


def test_builtins_match_research_rules_and_old_presets_load(tmp_path, monkeypatch):
    presets_path = tmp_path / "presets.json"
    presets_path.write_text('{"old": {"name": "旧方案"}}', encoding="utf-8")
    monkeypatch.setattr(config, "PRESETS_PATH", presets_path)
    presets = config.load_presets()
    assert len(presets) == 9
    assert presets["old"]["engine"] == "legacy"
    for spec in catalog()["strategies"]:
        preset = presets["research_" + spec["id"]]
        assert preset["engine"] == "research"
        assert preset["schedule"]["mode"] == "monthly"
        assert preset["market_filter"] == spec["market_filter"]
        enabled = {key for key, rule in preset["ranking"].items() if rule["enabled"]}
        assert enabled == {"market_cap" if f["key"] == "cap" else f["key"] for f in spec["factors"]}
    preset = presets["research_balanced"]
    preset["name"] = "自定义均衡"
    key, saved = config.save_preset(preset)
    assert saved == config.load_presets()[key]
    import json
    assert set(json.loads(presets_path.read_text(encoding="utf-8"))) == {"old", key}
    with pytest.raises(ValueError):
        config.save_preset(preset, "research_balanced")


def test_weekday_schedule_sells_on_requested_day_and_records_time():
    spec = strategy("small_cap")
    spec["schedule"] = {"buy_weekday": 3, "sell_weekday": 4}
    days = [(day, quotes(day)) for day in ["2025-01-01", "2025-01-02", "2025-01-03", "2025-01-06"]]
    result = simulate(
        tuple((pd.Timestamp(day), frame) for day, frame in days), spec,
        start="2025-01-02", count=1, cash=10_000., frequency="weekday",
        commission=.00012, slippage=0., trend=pd.Series(dtype=bool),
    )
    buy, sell = result["trades"]
    assert buy["date"] == "2025-01-02"
    assert sell["date"] == "2025-01-03"
    assert sell["signal_date"] == "2025-01-02"
    assert sell["execution_time"] == "15:00 收盘模拟"
    assert sell["reason"] == "到达设定卖出星期"
    assert sell["amount"] == sell["price"] * sell["shares"]
    assert result["curve"][-1]["position_count"] == 0
    assert [event["sells"] for event in result["events"]] == [0, 1]


def test_defensive_signal_on_buy_day_attempts_exit():
    spec = strategy("trend_guard")
    spec["schedule"] = {"buy_weekday": 3, "sell_weekday": 2}
    days = ["2025-01-01", "2025-01-02", "2025-01-08", "2025-01-09"]
    # 周三跌停使卖出失败，次日买入检查时的防守信号再次尝试退出。
    frames = [quotes(day, changes=(-10, -10) if day == "2025-01-08" else (0, 0)) for day in days]
    result = simulate(
        tuple((pd.Timestamp(day), frame) for day, frame in zip(days, frames)), spec,
        start="2025-01-02", count=1, cash=10_000., frequency="weekday",
        commission=.00012, slippage=0.,
        trend=pd.Series([True, True, False], index=pd.to_datetime(days[:3])),
    )
    sells = [trade for trade in result["trades"] if trade["action"] == "sell"]
    assert len(sells) == 1
    assert sells[0]["date"] == "2025-01-09"
    assert sells[0]["reason"] == "趋势防守转现金"
    assert result["curve"][-1]["position_count"] == 0
