"""FastAPI 后端入口。

启动:
    python -m scripts.cli serve
    # 或
    uvicorn web.backend:app --reload --port 8000

API:
    GET  /                        # 静态首页
    GET  /api/health              # 健康检查
    GET  /api/data/status         # 数据状态(最新日期、股票数等)
    GET  /api/select?date=YYYY-MM-DD&num=5
    GET  /api/signals?date=YYYY-MM-DD&budget=10000
    POST /api/backtest            # Body: {start, end, num, cash, ...}
    GET  /api/chart/echarts?start=YYYY-MM-DD&end=YYYY-MM-DD
"""

from __future__ import annotations

import hashlib
import logging
from datetime import date, datetime
from pathlib import Path
from threading import Lock
from time import perf_counter
from typing import Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from scripts.common import (
    STOCK_LIST_CSV,
    UNIFIED_CSV,
    logger,
)
from scripts.strategy.config import WEEKDAYS, builtin_presets, indicator_options, load_presets, normalize_strategy, save_preset
from scripts.strategy.data_loader import get_default_loader
from scripts.strategy.market_cache import HISTORY, RECENT

# ===== 静态文件目录 =====
WEB_DIR = Path(__file__).resolve().parent
STATIC_DIR = WEB_DIR / "static"
INDEX_HTML = STATIC_DIR / "index.html"

# ===== FastAPI app =====
app = FastAPI(
    title="量化策略 Web",
    description="A 股小市值轮动策略 · 选股 / 回测 / 交易信号",
    version="0.1.0",
)

logging.basicConfig(level=logging.INFO)
_update_lock = Lock()
_update_state = {"status": "idle"}


def render_page(path: Path) -> HTMLResponse:
    """将页面与其当前脚本版本绑定，升级后自动跳过旧浏览器缓存。"""
    content = path.read_text(encoding="utf-8")
    for name in ("style.css", "app.js", "backtest.js", "research.css", "research.js"):
        reference = f'static/{name}"'
        if reference in content:
            version = hashlib.sha256((STATIC_DIR / name).read_bytes()).hexdigest()[:12]
            content = content.replace(reference, f'static/{name}?v={version}"')
    return HTMLResponse(content, headers={"Cache-Control": "no-store"})


# ===== 辅助:把单日截面转成 dict(给前端)=====
def _df_to_records(df, columns: list[str] | None = None) -> list[dict]:
    if df is None or df.empty:
        return []
    if columns:
        df = df[[c for c in columns if c in df.columns]]
    df = df.copy()
    for c in df.select_dtypes(include=["datetime64[ns]", "datetimetz"]).columns:
        df[c] = df[c].dt.strftime("%Y-%m-%d")
    return df.fillna("").to_dict(orient="records")


# ===== 路由 =====
@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "ts": datetime.now().isoformat()}


@app.get("/api/data/status")
def data_status() -> dict:
    """返回当前数据状态(用于前端判断"数据是否更新")。"""
    info: dict = {
        "unified_exists": UNIFIED_CSV.exists() or HISTORY.exists(),
        "unified_path": str(UNIFIED_CSV),
        "stock_list_exists": STOCK_LIST_CSV.exists(),
        "recent_exists": RECENT.exists(),
    }
    if info["unified_exists"]:
        try:
            status = get_default_loader().status()
            info["unified_rows"] = int(status["rows"])
            info["unified_min_date"] = status["start"].date().isoformat() if info["unified_rows"] else None
            info["unified_max_date"] = status["end"].date().isoformat() if info["unified_rows"] else None
        except Exception as e:  # noqa: BLE001
            info["error"] = str(e)
    return info


def _run_update() -> None:
    global _update_state
    from scripts.update_market import update_market

    try:
        state = {"status": "done", **update_market()}
    except Exception as exc:
        logger.exception("快速更新失败")
        state = {"status": "failed", "detail": str(exc)}
    with _update_lock:
        _update_state = state


@app.post("/api/data/update", status_code=202)
def start_update(tasks: BackgroundTasks) -> dict:
    global _update_state
    with _update_lock:
        if _update_state["status"] != "running":
            _update_state = {"status": "running"}
            tasks.add_task(_run_update)
        return _update_state.copy()


@app.get("/api/data/update")
def update_status() -> dict:
    with _update_lock:
        return _update_state.copy()


@app.get("/api/strategies")
def strategies() -> dict:
    return {"indicators": indicator_options(), "presets": load_presets(), "weekdays": WEEKDAYS,
            "builtin_keys": list(builtin_presets())}


@app.get("/api/research/catalog")
def research_catalog() -> dict:
    from scripts.strategy.research import catalog

    return catalog()


class ResearchRequest(BaseModel):
    start: date
    end: date
    cash: float = Field(100_000, gt=0, allow_inf_nan=False)
    count: int = Field(20, ge=1, le=100)
    frequency: str = "monthly"
    commission: float = Field(0.00012, ge=0, le=0.01, allow_inf_nan=False)
    slippage: float = Field(0.0005, ge=0, le=0.02, allow_inf_nan=False)


@app.post("/api/research/compare")
def research_compare(req: ResearchRequest) -> dict:
    from scripts.strategy.research import compare

    try:
        return compare(**req.model_dump(mode="json"))
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/research")
def research_page() -> HTMLResponse:
    return render_page(STATIC_DIR / "research.html")


class PresetRequest(BaseModel):
    key: str | None = None
    strategy: dict


@app.post("/api/strategies")
def create_strategy(req: PresetRequest) -> dict:
    try:
        key, preset = save_preset(req.strategy, req.key)
    except (TypeError, ValueError, AttributeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"key": key, "strategy": preset}


@app.get("/api/select")
def api_select(
    date: str = Query(..., description="目标日期 YYYY-MM-DD"),
    num: int = Query(5, ge=1, le=20),
    eps: float = Query(0.0),
    roe: float = Query(10.0),
    include_st: bool = Query(False),
) -> dict:
    """单日选股。"""
    try:
        from scripts.strategy import select_stocks_for_date
        df = select_stocks_for_date(
            date=date, select_stock_num=num,
            eps_threshold=eps, roe_threshold=roe,
            exclude_st=not include_st,
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {
        "date": date,
        "base_date": None,
        "num": num,
        "picks": _df_to_records(df, [
            "股票代码", "名称", "EPSJB", "ROEJQ",
            "收盘", "流通市值", "选股权重",
        ]),
    }


@app.get("/api/signals")
def api_signals(
    date: str = Query(..., description="信号日 YYYY-MM-DD"),
    num: int = Query(5, ge=1, le=20),
    budget: float = Query(10_000.0, gt=0),
    holdings: Optional[str] = Query(None, description="code:shares,code:shares"),
) -> dict:
    """盘后交易信号。"""
    held = None
    if holdings:
        try:
            held = {c.strip(): int(s) for c, s in (t.split(":") for t in holdings.split(","))}
        except ValueError:
            raise HTTPException(400, "holdings 格式错误,应为 code:shares,code:shares")
    try:
        from scripts.strategy import get_signals_for_date
        sigs = get_signals_for_date(date=date, select_stock_num=num, budget=budget, held_positions=held)
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    return sigs.to_dict()


class BacktestRequest(BaseModel):
    start: date = date(2018, 1, 1)
    end: date = date(2025, 12, 31)
    num: int = Field(5, ge=1, le=20)
    cash: float = Field(10_000.0, gt=0)
    eps: float = Field(0.0)
    roe: float = Field(10.0)
    c_rate: float = Field(1.2 / 10000, ge=0, lt=1)
    t_rate: float = Field(1.0 / 1000, ge=0, lt=1)
    include_st: bool = Field(False)
    no_benchmark: bool = Field(False)
    strategy: dict | None = None
    compare_original: bool = False
    slippage: float = Field(0.0005, ge=0, le=0.02, allow_inf_nan=False)


@app.post("/api/backtest")
def api_backtest(req: BacktestRequest) -> dict:
    """历史回测(POST 因为参数较多)。"""
    started = perf_counter()
    try:
        from scripts.strategy import run_backtest
        options = dict(
            start_date=req.start.isoformat(), end_date=req.end.isoformat(),
            init_cash=req.cash,
            c_rate=req.c_rate, t_rate=req.t_rate,
        )
        config = normalize_strategy(req.strategy)
        if req.strategy and config["engine"] == "research":
            from scripts.strategy.research import configured_backtest
            data = configured_backtest(config, start=req.start.isoformat(), end=req.end.isoformat(),
                                       cash=req.cash, commission=req.c_rate, slippage=req.slippage)
        else:
            result = run_backtest(
                **options, select_stock_num=req.num, eps_threshold=req.eps, roe_threshold=req.roe,
                exclude_st=not req.include_st,
                include_benchmark=not req.no_benchmark,
                strategy_config=req.strategy,
            )
            data = result.to_dict()
            data["engine"] = "legacy"
        if req.compare_original:
            from scripts.strategy.config import default_strategy
            original = run_backtest(**options, include_benchmark=False, strategy_config=default_strategy())
            data["comparison"] = {"metrics": original.metrics, "asset_curve": original.asset_curve}
    except (FileNotFoundError, ValueError, TypeError, AttributeError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # noqa: BLE001
        logger.exception("回测失败")
        raise HTTPException(status_code=500, detail=f"回测失败: {e}")
    data["elapsed_seconds"] = round(perf_counter() - started, 2)
    return data


@app.get("/api/chart/echarts")
def api_echarts(
    start: str = Query("2018-01-01"),
    end: str = Query("2025-12-31"),
    num: int = Query(5),
    cash: float = Query(10_000.0),
) -> dict:
    """返回 ECharts 用的 JSON(option 结构)。"""
    try:
        from scripts.strategy import run_backtest
        result = run_backtest(
            start_date=start, end_date=end,
            init_cash=cash, select_stock_num=num,
            include_benchmark=True,
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"回测失败: {e}")

    return _build_echarts_option(result)


def _build_echarts_option(result) -> dict:
    """把 BacktestResult 转成 ECharts 标准 option。"""
    curve = result.asset_curve
    dates = [r["date"] for r in curve]
    assets = [r["total_asset"] for r in curve]
    benches = [r.get("bench_value") for r in curve]
    drawdowns = [r["drawdown"] * 100 for r in curve]  # 百分比

    # 标记买入 / 卖出点
    buy_pts = [{"coord": [t["date"], t["price"]], "value": "B"}
               for t in result.trades if t["action"] == "buy"]
    sell_pts = [{"coord": [t["date"], t["price"]], "value": "S"}
                for t in result.trades if t["action"] == "sell"]

    return {
        "title": {"text": "策略资金 & 回撤 vs 沪深300", "left": "center"},
        "tooltip": {"trigger": "axis", "axisPointer": {"type": "cross"}},
        "legend": {"top": 30},
        "grid": [
            {"left": 60, "right": 60, "top": 80, "height": "55%"},
            {"left": 60, "right": 60, "top": "72%", "height": "20%"},
        ],
        "xAxis": [
            {"type": "category", "data": dates, "gridIndex": 0},
            {"type": "category", "data": dates, "gridIndex": 1},
        ],
        "yAxis": [
            {"name": "资金(元)", "gridIndex": 0},
            {"name": "回撤(%)", "gridIndex": 1},
        ],
        "dataZoom": [
            {"type": "inside", "xAxisIndex": [0, 1]},
            {"type": "slider", "xAxisIndex": [0, 1]},
        ],
        "series": [
            {
                "name": "策略总资产",
                "type": "line", "data": assets, "smooth": True,
                "lineStyle": {"color": "#1f77b4", "width": 2},
                "markPoint": {"data": buy_pts[:200], "symbol": "triangle",
                              "symbolSize": 6, "itemStyle": {"color": "red"}},
            },
            {
                "name": "沪深300",
                "type": "line", "data": benches, "smooth": True,
                "lineStyle": {"color": "#ff7f0e", "width": 1.5},
            },
            {
                "name": "回撤",
                "type": "line", "xAxisIndex": 1, "yAxisIndex": 1,
                "data": drawdowns,
                "lineStyle": {"color": "red", "width": 1},
                "areaStyle": {"color": "rgba(255,0,0,0.1)"},
            },
        ],
    }


# ===== 静态首页 =====
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def index() -> HTMLResponse:
    if not INDEX_HTML.exists():
        raise HTTPException(404, f"index.html 不存在: {INDEX_HTML}")
    return render_page(INDEX_HTML)
