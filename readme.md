# 量化 CTA 趋势策略 · A 股小市值轮动

> 周频小市值 + 基本面趋势策略，端到端流水线：**数据增量更新 → 策略回测 → 实时选股 → 交易信号 → Web 可视化**。

[查看七种策略的收益、回撤与逐年对比](https://littlecxwx.github.io/quant-cta-trend/)

## Windows 本地回测

双击根目录的 `start-backtest.cmd`，或启动服务后打开 [本地回测页面](http://127.0.0.1:8000/)。

```powershell
uv venv .venv
uv pip install --python .venv/Scripts/python.exe -r requirements.txt
.venv/Scripts/python.exe -m scripts.cli serve --open
```

- 点右上角 **更新数据**，免费补齐最近已入库的收盘行情、当日涨跌幅、流通市值和财报。终端可运行 `.venv/Scripts/python.exe -m scripts.cli update-fast`。东方财富按交易日批量提供行情和市值，财报按报告期分页，沪深 300 来自腾讯。每日快照保存在本地，更新中断后可续跑。
- 在 **策略回测** 勾选或移除排名指标，改方向和权重，调整筛选门槛、持股数和买卖星期。选完日期按 **运行回测**，曲线可缩放，图中阴影标出最大回撤的峰值至低点区间。勾选 **对比原始方案** 可在同一图表比较两条曲线。
- **另存方案** 保存到 `data/strategy_presets.json`。日期、费用和未保存的调整由当前浏览器记忆。原方案规则见 `configs/strategy_presets.json`，修改前的 Git 版本标记为 `baseline-original-6828102`。
- 首次使用会从原始统一 CSV 生成 Parquet 缓存。快速更新沿用项目已有股票池，新增行情包含收盘字段，开盘价和成交量应使用原有日线流程。回测沿用前一交易日收盘买入参考价，股票暂缺报价时按最后收盘价估值。选股和交易信号页继续使用原规则。

## 多策略研究

启动本地服务后，打开 [多策略研究页](http://127.0.0.1:8000/research)。页面会同时计算七种方案，显示累计收益、最大回撤、期末资产、年化收益、年化波动、平均股票仓位和逐年收益。每种方案附有通俗解释、具体规则、风险与研究来源，并提供金融术语解释和对比表下载。

本地首页的“选择方案”包含原方案及七种研究方案。切换后同步载入筛选、排名指标、权重和买卖安排，并自动计算结果。“修改后自动计算”默认开启，可增减指标、调整权重、修改资金和时间区间。修改内置方案后点“另存方案”，可以保存自己的版本。

“买卖时间与费用”直接显示在编辑区，支持月初调仓、周初调仓、指定星期买入和卖出。周期调仓会先卖出移出或超额的部分，再买入补足，继续入选的股票可能跨期持有。指定星期模式在设定卖出日尝试卖出现有持仓，设定买入日按排名买入，遇休市等待下一次设定星期。启用趋势防守时，计划检查日出现弱势信号也会尝试卖出。收盘模拟均使用前一交易日信号，行情缺失或跌停限制可能使卖出延后至后续计划日期。

曲线上的三角标记显示实际发生的买入日和卖出日，交易表可筛选“只看卖出”，查看交易日期、模拟成交时点、信号日期、金额、费用与买卖原因，下载包含全部记录。公开研究页可选择单个策略，收益、解释和买卖日历同步切换，日历展示按日期汇总的买入与卖出笔数。

| 策略 | 怎么选与怎么做 |
| --- | --- |
| 盈利小市值 | EPS 大于 0、ROE 大于 10%，优先选流通市值小的公司 |
| 盈利能力 | EPS、ROE 大于 0，优先选已公告 ROE 高的公司 |
| 中期动量 | 比较 21 日前到 252 日前的股价涨幅，优先选涨幅大的股票 |
| 低波动 | 比较过去 60 个交易记录的日收益标准差，优先选波动小的股票 |
| 短期反转 | EPS 大于 0，优先选最近 21 个交易记录跌幅大的股票 |
| 多因子均衡 | 小市值、高 ROE、强动量、低波动各占 25% 排名分数 |
| 趋势防守 | 多因子选股，每次调仓时若前日沪深 300 低于 120 日均线则卖出可成交持仓，持有现金 |

默认设置为 10 万元、20 个持股名额、每月调仓，手续费万分之 1.2、每笔至少 5 元，双边滑点万分之 5，卖出另计当时的印花税。每个名额等金额分配，100 股取整可能使部分高价股票买不起，余款保留现金。开始日期、结束日期、资金、持股数、周频或月频、交易成本均可在本地页面调整。

研究页采用前一交易日确定选股信号、下一交易日收盘模拟成交的口径。原回测页曾采用前日收盘买入参考价，新研究页会按新的成交口径重算。财务筛选要求公告日严格早于信号日。各策略参数在本轮比较前固定，收益来自本项目 A 股数据计算。

原股票池约 3,400 只，历史退市与新上市覆盖不完整，存在幸存者偏差。股价为未复权收盘价，现金分红、送转和除权调整覆盖不足，会影响收益和价格信号。ROE 的年报、季报口径混合，历史财务数据可能包含后续修订。涨跌停和缺少报价的处理仍为近似模拟。页面列出完整口径与局限，便于解释回测差异。

指标按历史窗口计算并缓存，比较结果保存到 `data/market_cache/research-results/`。相同参数和数据可在重启后直接读取缓存，行情或研究代码变化时会自动重算。更新行情和生成公开报告可运行以下命令。

```powershell
.venv/Scripts/python.exe -m scripts.cli update-fast
.venv/Scripts/python.exe -m scripts.research_report
```

第二条命令生成 `docs/index.html`、公开曲线和静态资源，包含近一年、近三年、今年以来、全部可比区间四份汇总，最早从 2019-02-01 起算。提交并推送这些文件后，GitHub Pages 会更新报告。公开页面可以切换上述区间、选择曲线和下载汇总表，自定义参数的重新计算在本地服务完成。

## ✨ 核心功能

- **增量数据更新**：免费按交易日批量补齐回测字段，原有 AKShare 更新命令仍可用于下载完整日线。
- **策略回测**：周四选股买入、下周三卖出（涨停除外），含手续费、印花税、涨跌停判定。
- **实时选股**：输入日期，返回 Top N 候选股。
- **盘后交易信号**：每个交易日 16:00 后给出"明日开盘需执行的操作"清单。
- **Web 可视化**：FastAPI + 单页 HTML + 本地 ECharts，支持方案编辑、资金曲线、回撤和基准对比。
- **AI 友好**：所有核心逻辑以 `scripts/` 模块形式暴露，配有 type hints + Google-style docstring + CLI，可被 LLM 直接调用。

## 🚀 快速开始

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 增量更新数据(只补 2026-01-01 至今的日线+流通市值)
python -m scripts.cli update --start 2026-01-01
python -m scripts.cli update --start 2026-01-01 --with-annual

# 3. 跑一次回测(2018-01-01 至今)
python -m scripts.cli backtest --start 2018-01-01 --output data/result.json

# 4. 看今天该买/卖什么
python -m scripts.cli signals --date 2026-06-07 --budget 100000

# 如需用 JSON 文件维护持仓:
python -m scripts.cli signals --date 2026-06-04 --budget 100000 --save-positions
python -m scripts.cli signals --date 2026-06-10 --budget 100000 --positions-file data/positions.json --save-positions
# 新版 positions.json 会保存 shares/cost_price/cost_amount,卖出时打印估算盈利或亏损。

# 5. 选 Top 5 候选股
python -m scripts.cli select --date 2026-06-07 --num 5

# 6. 启动 Web 服务
python -m scripts.cli serve
# 浏览器打开 http://127.0.0.1:8000
```

## 📁 项目结构

```
quant-cta-trend/
├── scripts/                    # 核心代码(AI 友好,带 CLI 和 docstring)
│   ├── data/                   # 增量数据爬取
│   │   ├── fetch_daily.py
│   │   ├── fetch_market_value.py
│   │   ├── fetch_annual.py     # 可选:同步最新年报
│   │   ├── build_unified.py
│   │   └── update_all.py       # 一键更新入口
│   ├── strategy/               # 策略逻辑
│   │   ├── data_loader.py
│   │   ├── select_stocks.py
│   │   ├── trading_signals.py
│   │   └── backtest.py
│   ├── common.py               # 路径/重试/板块过滤等基础工具
│   └── cli.py                  # CLI 入口
├── web/                        # FastAPI + 单页 HTML
│   ├── backend.py
│   └── static/
│       ├── index.html
│       ├── app.js
│       └── style.css
├── tests/                      # 单元测试
│   ├── test_common.py
│   ├── test_select_stocks.py
│   └── test_trading_signals.py
├── docs/                       # 详细文档
├── data/                       # 数据(被 .gitignore 排除)
├── code/                       # 原始 Jupyter(只读,已迁移到 scripts/)
├── .gitignore
├── .gitattributes
├── LICENSE
├── requirements.txt
└── README.md
```

## 🧠 策略一句话

> 每周三收盘后基于"主板 + EPS>0 + ROE>10% + 流通市值升序"挑选 5 只股票，周四开盘等权买入（100 股取整），下周三按收盘价卖出（涨停一字板除外）。

详细规则、过滤条件、参数含义见 [`docs/03-stock-selection-strategy.md`](./docs/03-stock-selection-strategy.md)。

## 🛠 CLI 用法

```
python -m scripts.cli <command> [options]

Commands:
  update-fast 免费批量补最近缺失的回测数据
  update      增量更新本地数据(默认只补日线+流通市值)
  select      单日选股:返回 Top N 候选股
  signals     盘后交易信号:给出某日"明日开盘需执行的操作"
  backtest    历史回测,输出交易记录 + 评价指标
  serve       启动 Web 服务
```

完整参数：`python -m scripts.cli <command> --help`

## 🧪 测试

```bash
python -m pytest tests/ -v
```

66 个测试覆盖板块过滤、选股、信号生成、重试、原方案回测、多策略排名方向、信号与成交日期、公告日隔离、缺失行情估值、旧方案兼容、指定星期卖出、防守退出和页面资源版本更新。

## 🤖 给 AI 模型的使用说明

本项目刻意把核心逻辑封装在 `scripts/strategy/*.py`，每个公开函数都带：

- **PEP 484 type hints** —— LLM 能直接理解参数类型
- **Google-style docstring** —— 包含 Args / Returns / Raises / Example
- **`__all__` 显式导出** —— `from scripts.strategy import *` 行为可控
- **可独立运行的 CLI** —— 任何 shell 都能调

典型调用模式：

```python
from scripts.strategy import select_stocks_for_date, get_signals_for_date, run_backtest

# 选股
picks = select_stocks_for_date(date="2026-06-07", num=5)

# 信号
sigs = get_signals_for_date(date="2026-06-07", budget=100_000,
                            held_positions={"600519": 100})
print(sigs.summary)
for a in sigs.buy_list:  print("BUY", a.code, a.shares, a.reason)
for a in sigs.sell_list: print("SELL", a.code, a.shares, a.reason)

# 回测
result = run_backtest(start_date="2018-01-01", end_date="2025-12-31")
print(result.metrics)
```

## ⚠️ 风险提示

- 策略依赖小市值因子，A 股 2017 年后该效应已显著衰减。
- 多策略研究已计入滑点、涨跌停近似限制、ST 持仓卖出阈值与印花税减半，具体口径见研究页面。原方案的撮合假设见原回测文档。
- 数据来自第三方抓取接口，存在字段缺失 / 接口变动 / 退市股残留风险。
- 本项目**仅供学习与研究**，不构成投资建议。实盘请自行做尽职调查并控制仓位。

## 📚 文档索引

详见 [`docs/README.md`](./docs/README.md)：

- [01 · 项目概览](./docs/01-project-overview.md)
- [02 · 数据流水线](./docs/02-data-pipeline.md)
- [03 · 选股策略](./docs/03-stock-selection-strategy.md)
- [04 · 历史回测](./docs/04-backtest.md)
- [05 · 实时选股](./docs/05-future-stock-selection.md)
- [06 · 数据字典](./docs/06-data-dictionary.md)
- [07 · 已知问题与改进建议](./docs/07-known-issues.md)

## 🔧 进阶：做成 MCP（Model Context Protocol）服务器

如需让 Claude Desktop / Cursor / Cline 等 IDE 直接发现工具，可以加一层 MCP 包装（详见 [`docs/07-known-issues.md`](./docs/07-known-issues.md)）。当前 `scripts/` 的设计已经按 MCP 工具接口的最佳实践编写（type hints + docstring + 单一职责函数），未来加 MCP 包装层只需几行代码：

```python
# 未来扩展:mcp_server.py
from mcp.server import Server
from scripts.strategy import select_stocks_for_date, get_signals_for_date, run_backtest

app = Server("quant-cta-trend")
@app.tool()
def select_stocks(date: str, num: int = 5) -> dict:
    """对某一日选股,返回 Top N 候选股 JSON。"""
    return select_stocks_for_date(date=date, select_stock_num=num).to_dict(orient="records")
```

## 📜 协议

[MIT](./LICENSE) — 包含"不构成投资建议"的免责声明。
