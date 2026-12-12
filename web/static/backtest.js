(() => {
  "use strict";

  const $ = selector => document.querySelector(selector);
  const form = $("#form-backtest");
  const input = name => form.elements.namedItem(name);
  const preset = $("#preset");
  const percent = value => value == null ? "—" : (value * 100).toFixed(2) + "%";
  const money = value => value == null ? "—" : Number(value).toLocaleString("zh-CN", {
    minimumFractionDigits: 2, maximumFractionDigits: 2,
  });
  const draftKey = "quant-cta-backtest-v1";
  let catalog, status, chart, latest;
  let running = false;
  let revision = 0, rerun = false, autoTimer;

  async function api(path, body) {
    const options = body === undefined ? {} : {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
    };
    const response = await fetch(path, options);
    const data = await response.json();
    if (!response.ok) {
      const detail = Array.isArray(data.detail) ? data.detail.map(e => e.msg).join("，") : data.detail;
      throw new Error(detail || "请求失败");
    }
    return data;
  }

  function message(text) {
    $("#strategy-message").textContent = text;
    $("#update-message").textContent = "";
  }

  function selectOptions(element, entries, value) {
    element.replaceChildren(...entries.map(([key, label]) => new Option(label, key)));
    element.value = value;
  }

  function loadPreset(key, strategy = catalog.presets[key]) {
    const base = catalog.presets[key] || catalog.presets.original;
    const saved = strategy && typeof strategy === "object" ? strategy : {};
    strategy = {
      ...base, ...saved,
      schedule: {...base.schedule, ...saved.schedule},
      filters: Object.fromEntries(["eps", "roe"].map(id =>
        [id, {...base.filters[id], ...saved.filters?.[id]}])),
      ranking: Object.fromEntries(catalog.indicators.map(meta => [meta.key, {
        enabled: false, weight: 1, ascending: meta.ascending,
        ...base.ranking[meta.key], ...saved.ranking?.[meta.key],
      }])),
    };
    preset.value = key;
    $("#strategy-name").value = strategy.name;
    $("#save-current").disabled = catalog.builtin_keys.includes(key);
    input("engine").value = strategy.engine || catalog.presets[key]?.engine || "legacy";
    input("schedule_mode").value = strategy.schedule.mode || "weekday";
    input("market_filter").checked = !!strategy.market_filter;
    input("num").value = strategy.select_stock_num;
    input("include_st").checked = !strategy.exclude_st;
    for (const id of ["eps", "roe"]) {
      input(id + "_on").checked = strategy.filters[id].enabled;
      input(id).value = strategy.filters[id].min;
    }
    for (const day of ["buy", "sell"]) input(day + "_day").value = strategy.schedule[day + "_weekday"];
    for (const meta of catalog.indicators) {
      const rule = strategy.ranking[meta.key] || {enabled: false, weight: 1, ascending: meta.ascending};
      input(meta.key + "_on_rank").checked = rule.enabled;
      input(meta.key + "_weight").value = rule.weight;
      input(meta.key + "_direction").value = rule.ascending ? "low" : "high";
    }
    const spec = catalog.research.strategies.find(item => "research_" + item.id === key);
    $("#preset-description").textContent = spec ? spec.idea : "按当前筛选、排名和买卖安排计算，修改后可另存方案。";
    refreshSchedule();
  }

  function refreshSchedule() {
    const legacy = input("engine").value === "legacy";
    const mode = input("schedule_mode").value;
    const weekday = mode === "weekday";
    for (const element of document.querySelectorAll(".weekday-control")) element.hidden = !weekday;
    $("#tax-control").hidden = !legacy;
    $("#slippage-control").hidden = legacy;
    input("c_rate").max = legacy ? 9999 : 100;
    input("market_filter").disabled = legacy;
    for (const meta of catalog.indicators.filter(item => item.research_only)) {
      for (const suffix of ["_on_rank", "_weight", "_direction"]) input(meta.key + suffix).disabled = legacy;
    }
    const days = catalog.weekdays;
    let summary;
    if (legacy) summary = "每逢" + days[input("buy_day").value] + "买入记账，采用前一交易日收盘参考价；每逢" + days[input("sell_day").value] + "按当日收盘价卖出。遇休市等待下一次设定星期，缺报价或触发原方案限制时继续持有。";
    else if (weekday) summary = "每逢" + days[input("buy_day").value] + "收盘买入，每逢" + days[input("sell_day").value] + "收盘卖出。信号使用前一交易日数据；遇休市等待下一次设定星期。";
    else summary = (mode === "monthly" ? "每月" : "每周") + "首个交易日 15:00 收盘模拟调仓，区间首日也会建仓。按前一交易日选股，先卖出移出或超额的部分，再买入补足；继续入选的股票可以跨期持有。";
    if (!legacy) {
      if (input("market_filter").checked) summary += " 启用趋势防守后，计划检查日出现弱势信号会尝试卖出持仓。";
      summary += " 缺报价或跌停近似限制会阻止卖出，下一次计划调仓再检查。印花税按历史政策计收。";
    }
    $("#schedule-summary").textContent = summary;
  }

  function strategyFromForm() {
    const ranking = Object.fromEntries(catalog.indicators.map(({key}) => [key, {
      enabled: input(key + "_on_rank").checked,
      weight: Number(input(key + "_weight").value),
      ascending: input(key + "_direction").value === "low",
    }]));
    const filters = Object.fromEntries(["eps", "roe"].map(key => [key, {
      enabled: input(key + "_on").checked, min: Number(input(key).value),
    }]));
    return {
      name: $("#strategy-name").value.trim() || "我的方案",
      engine: input("engine").value, market_filter: input("market_filter").checked,
      select_stock_num: Number(input("num").value),
      exclude_st: !input("include_st").checked,
      filters, ranking,
      schedule: {mode: input("schedule_mode").value,
        buy_weekday: Number(input("buy_day").value), sell_weekday: Number(input("sell_day").value)},
    };
  }

  function remember() {
    const locationUrl = new URL(location.href);
    locationUrl.searchParams.set("preset", preset.value);
    history.replaceState(null, "", locationUrl);
    try {
      localStorage.setItem(draftKey, JSON.stringify({
        strategy: strategyFromForm(), key: preset.value, start: input("start").value, end: input("end").value,
        cash: input("cash").value, c_rate: input("c_rate").value, t_rate: input("t_rate").value,
        compare: input("compare").checked, followLatest: input("end").value === status?.unified_max_date,
        slippage: input("slippage").value, auto_run: input("auto_run").checked,
      }));
    } catch {
      // 可以在禁用浏览器存储的情况下继续回测和保存到服务端。
    }
  }

  function showPresets(key) {
    const keys = [...catalog.builtin_keys, ...Object.keys(catalog.presets).filter(id => !catalog.builtin_keys.includes(id))];
    selectOptions(preset, keys.map(id => [id, catalog.presets[id].name]), key);
  }

  async function save(key = null) {
    try {
      const strategy = strategyFromForm();
      if (!key && catalog.builtin_keys.includes(preset.value)) strategy.name += "（自定义）";
      const saved = await api("/api/strategies", {key, strategy});
      catalog.presets[saved.key] = saved.strategy;
      showPresets(saved.key);
      loadPreset(saved.key);
      remember();
      message("已保存「" + saved.strategy.name + "」");
      revision++;
      await run();
    } catch (error) {
      message(error.message);
    }
  }

  function setRange(months) {
    if (!status?.unified_max_date) return;
    const end = status.unified_max_date;
    let start = status.unified_min_date;
    if (months) {
      const [year, month, day] = end.split("-").map(Number);
      const target = new Date(Date.UTC(year, month - 1 - months, 1));
      const lastDay = new Date(Date.UTC(target.getUTCFullYear(), target.getUTCMonth() + 1, 0)).getUTCDate();
      target.setUTCDate(Math.min(day, lastDay));
      start = [start, target.toISOString().slice(0, 10)].sort().at(-1);
    }
    input("start").value = start;
    input("end").value = end;
    applyDateLimits();
  }

  function applyDateLimits() {
    const minimum = input("engine").value === "research" ? "2019-02-01" : status.unified_min_date;
    input("start").min = minimum;
    if (input("start").value && input("start").value < minimum) input("start").value = minimum;
  }

  async function loadStatus() {
    status = await api("/api/data/status");
    $("#data-status").textContent = status.unified_max_date ? "行情截至 " + status.unified_max_date : "暂无可用行情";
    $("#data-detail").textContent = status.unified_max_date ? [
      "行情范围  " + status.unified_min_date + " 至 " + status.unified_max_date,
      "行情行数  " + status.unified_rows.toLocaleString("zh-CN"),
      "增量缓存  " + (status.recent_exists ? "已就绪" : "待更新"),
      "历史文件  " + status.unified_path,
    ].join("\n") : status.error || "缺少历史数据";
    if (status.unified_max_date) {
      for (const key of ["start", "end"]) {
        input(key).min = status.unified_min_date;
        input(key).max = status.unified_max_date;
      }
    }
  }

  async function monitorUpdate(state) {
    const button = $("#btn-update-market");
    button.disabled = true;
    button.textContent = "更新中…";
    $("#update-message").textContent = "正在同步收盘行情和财报…";
    try {
      while (state.status === "running") {
        await new Promise(resolve => setTimeout(resolve, 1500));
        state = await api("/api/data/update");
      }
      if (state.status === "failed") throw new Error(state.detail);
      const oldEnd = status?.unified_max_date;
      await loadStatus();
      if (input("end").value === oldEnd && oldEnd !== status.unified_max_date) {
        input("end").value = status.unified_max_date;
      }
      revision++;
      await run();
      $("#update-message").textContent = state.rows ? "已补齐行情至 " + state.through : "本地已覆盖可更新的交易日";
    } catch (error) {
      $("#update-message").textContent = "更新失败，可再次点击续跑。 " + error.message;
      $("#data-status").textContent = "更新失败 · 行情截至 " + (status?.unified_max_date || "—");
    } finally {
      button.disabled = false;
      button.textContent = "更新数据";
    }
  }

  function metric(label, value, hint, tone) {
    const item = document.createElement("div");
    item.className = "metric-card";
    for (const [className, text] of [["label", label], ["value " + (tone || ""), value], ["hint", hint]]) {
      const node = document.createElement("div");
      node.className = className;
      node.textContent = text;
      item.append(node);
    }
    return item;
  }

  function render(result) {
    latest = result;
    const rows = result.asset_curve;
    const metrics = result.metrics;
    const comp = result.comparison;
    const delta = comp && metrics.累计收益率 != null && comp.metrics.累计收益率 != null
      ? metrics.累计收益率 - comp.metrics.累计收益率 : null;
    const gain = metrics.累计收益率;
    $("#result-title").textContent = "回测结果 · " + result.params.strategy.name;
    $(".results").classList.remove("pending");
    $("#execution-note").textContent = result.engine === "research" ?
      "信号来自前一交易日，买卖均按当日 15:00 收盘价加不利滑点模拟。图中三角标记对应实际发生的买入或卖出日。" :
      "原方案买入日按前一交易日收盘参考价记账，卖出按当日收盘价模拟。图中标记对应交易记账日。";
    $("#metrics").replaceChildren(
      metric("累计收益", percent(gain), delta === null ? "整个区间的资金变化" : "较原始方案 " + (delta * 100).toFixed(2) + " 个百分点",
        gain < 0 ? "negative" : gain > 0 ? "positive" : ""),
      metric("最大回撤", percent(metrics.最大回撤), "从前期高点跌得最深的幅度", "negative"),
      metric("期末资产", "¥" + money(rows.at(-1).total_asset), "起始资金 ¥" + money(result.params.init_cash)),
      metric("沪深 300 收益", percent(metrics.基准累计收益率), "同一区间的指数变化"),
    );
    const peak = metrics.回撤峰值日期;
    const trough = metrics.回撤最低日期;
    $("#drawdown-range").textContent = trough ?
      "最大回撤区间  " + peak + " 至 " + trough + "  ·  " +
        (metrics.回撤恢复日期 ? "恢复于 " + metrics.回撤恢复日期 : "区间结束时尚未恢复") :
      "本区间没有回撤";
    $("#backtest-meta").textContent = rows[0].date + " 至 " + rows.at(-1).date +
      "  ·  " + rows.length + " 个交易日  ·  用时 " + result.elapsed_seconds.toFixed(2) + " 秒";
    $("#export-trades").disabled = result.trades.length === 0;
    renderTrades();
    const container = $("#chart-backtest");
    if (!chart) chart = echarts.init(container, null, {renderer: "canvas"});
    const line = (name, data, color) => ({
      name, data, type: "line", showSymbol: false, itemStyle: {color}, lineStyle: {width: 2},
    });
    const current = line(result.params.strategy.name, rows.map(row => row.total_asset), "#286851");
    if (trough) current.markArea = {
      silent: true, itemStyle: {color: "rgba(185, 92, 66, 0.09)"},
      data: [[{xAxis: peak}, {xAxis: trough}]],
    };
    const series = [current];
    const assets = new Map(rows.map(row => [row.date, row.total_asset]));
    for (const [action, label, color] of [["buy", "买入日", "#3578a5"], ["sell", "卖出日", "#bc6248"]]) {
      const dates = [...new Set(result.trades.filter(trade => trade.action === action).map(trade => trade.date))];
      series.push({name: label, type: "scatter", symbol: "triangle", symbolRotate: action === "sell" ? 180 : 0,
        symbolSize: 9, itemStyle: {color}, data: dates.map(date => [date, assets.get(date)]), z: 5});
    }
    if (comp) series.push(line("原始方案", comp.asset_curve.map(row => row.total_asset), "#6279ba"));
    if (rows.some(row => row.bench_value != null)) {
      series.push(line("沪深 300", rows.map(row => row.bench_value), "#a66d36"));
    }
    series.push({
      ...line("回撤", rows.map(row => +(row.drawdown * 100).toFixed(2)), "#b54e42"),
      xAxisIndex: 1, yAxisIndex: 1, areaStyle: {opacity: 0.15},
    });
    const dates = rows.map(row => row.date);
    chart.setOption({
      animation: false, color: ["#286851", "#6279ba", "#a66d36", "#b54e42"],
      legend: {top: 3}, tooltip: {trigger: "axis", confine: true}, axisPointer: {link: [{xAxisIndex: "all"}]},
      grid: [{left: 66, right: 20, top: 50, height: "45%"}, {left: 66, right: 20, top: "65%", bottom: 66}],
      xAxis: [
        {type: "category", data: dates, axisLabel: {show: false}, gridIndex: 0},
        {type: "category", data: dates, gridIndex: 1, axisLabel: {hideOverlap: true}},
      ],
      yAxis: [
        {type: "value", name: "资产（元）", scale: true, gridIndex: 0},
        {type: "value", name: "回撤", axisLabel: {formatter: "{value}%"}, gridIndex: 1},
      ],
      dataZoom: [{type: "inside", xAxisIndex: [0, 1]}, {type: "slider", xAxisIndex: [0, 1], bottom: 12, height: 23}],
      series,
    }, true);
  }

  function renderTrades() {
    if (!latest) return;
    const action = $("#trade-action").value;
    const selected = latest.trades.filter(trade => action === "all" || trade.action === action);
    const sells = latest.trades.filter(trade => trade.action === "sell");
    $("#trades-count").textContent = selected.length + " 笔" + (selected.length > 200 ? " · 显示最近 200 笔，下载包含全部记录" : "");
    $("#trade-summary").textContent = sells.length ? "最近卖出日 " + sells.at(-1).date + " · 卖出共 " + sells.length + " 笔" : "本区间尚未发生卖出";
    $("#table-trades tbody").replaceChildren(...selected.slice(-200).reverse().map(trade => {
      const row = document.createElement("tr");
      const values = [trade.date, trade.action === "buy" ? "买入" : "卖出", trade.execution_time,
        trade.signal_date, trade.code, trade.name || "—", money(trade.price), trade.shares,
        money(trade.amount), money(trade.fee), money(trade.cash_after), trade.reason];
      values.forEach((value, i) => {
        const cell = row.insertCell();
        cell.textContent = value ?? "—";
        if (i === 1) cell.className = "action-" + trade.action;
      });
      return row;
    }));
  }

  async function run() {
    clearTimeout(autoTimer);
    if (running) { rerun = true; return; }
    if (!catalog || !form.reportValidity()) return;
    if (input("start").value > input("end").value) {
      message("开始日期应早于或等于结束日期");
      return;
    }
    running = true;
    const requestedRevision = revision;
    $("#run-backtest").disabled = true;
    $("#run-backtest").textContent = "正在计算…";
    message("");
    try {
      remember();
      const result = await api("/api/backtest", {
        strategy: strategyFromForm(), start: input("start").value, end: input("end").value,
        cash: Number(input("cash").value), c_rate: Number(input("c_rate").value) / 10000,
        t_rate: Number(input("t_rate").value) / 1000, compare_original: input("compare").checked,
        slippage: Number(input("slippage").value) / 10000,
      });
      if (requestedRevision === revision) render(result);
    } catch (error) {
      if (requestedRevision === revision) message(error.message);
    } finally {
      running = false;
      $("#run-backtest").disabled = false;
      $("#run-backtest").textContent = "运行回测";
      if (rerun) { rerun = false; run(); }
    }
  }

  function csvExport() {
    const keys = ["date", "action", "execution_time", "signal_date", "code", "name", "price", "shares", "amount", "fee", "cash_after", "reason"];
    const csv = [keys.join(","), ...latest.trades.map(row =>
      keys.map(key => '"' + String(row[key] ?? "").replaceAll('"', '""') + '"').join(","),
    )].join("\r\n");
    const url = URL.createObjectURL(new Blob(["\uFEFF", csv], {type: "text/csv;charset=utf-8"}));
    const link = document.createElement("a");
    link.href = url;
    link.download = "回测交易记录.csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function initialize() {
    const [source, research] = await Promise.all([api("/api/strategies"), api("/api/research/catalog"), loadStatus()]);
    catalog = {...source, research};
    const options = Object.entries(catalog.weekdays);
    for (const key of ["buy_day", "sell_day"]) selectOptions(input(key), options, 0);
    $("#factor-list").innerHTML = catalog.indicators.map(({key, label}) =>
      '<div class="factor-row"><label class="check-row"><input type="checkbox" name="' + key + '_on_rank"> ' + label +
      '</label><input type="number" name="' + key + '_weight" min="0" max="10000" step="any" aria-label="' + label +
      '的权重" required><select name="' + key + '_direction" aria-label="' + label +
      '排序方向"><option value="low">越低越好</option><option value="high">越高越好</option></select></div>'
    ).join("");
    let draft;
    try { draft = JSON.parse(localStorage.getItem(draftKey)); } catch {}
    if (!draft || typeof draft !== "object" || Array.isArray(draft)) draft = null;
    const requested = new URLSearchParams(location.search).get("preset");
    const key = catalog.presets[requested] ? requested : catalog.presets[draft?.key] ? draft.key : "original";
    showPresets(key);
    loadPreset(key, key === draft?.key ? draft.strategy : catalog.presets[key]);
    setRange(12);
    if (draft) {
      for (const field of ["start", "end", "cash", "c_rate", "t_rate", "slippage"]) {
        if (draft[field]) input(field).value = draft[field];
      }
      if (draft.followLatest) input("end").value = status.unified_max_date;
      input("compare").checked = draft.compare;
      input("auto_run").checked = draft.auto_run !== false;
    }
    applyDateLimits();
    refreshSchedule();
    if (status.unified_max_date) await run();
    const state = await api("/api/data/update");
    if (state.status === "running") await monitorUpdate(state);
  }

  form.addEventListener("submit", event => { event.preventDefault(); run(); });
  function changed(event) {
    if (!catalog || event.target === preset) return;
    if (event.target.name.endsWith("_on_rank") && event.target.checked) {
      const weight = input(event.target.name.replace("_on_rank", "_weight"));
      if (Number(weight.value) === 0) weight.value = 1;
    }
    if (event.target.name === "engine" && input("engine").value === "legacy") {
      input("schedule_mode").value = "weekday";
      input("market_filter").checked = false;
      for (const meta of catalog.indicators.filter(item => item.research_only)) input(meta.key + "_on_rank").checked = false;
      if (!catalog.indicators.some(meta => input(meta.key + "_on_rank").checked && Number(input(meta.key + "_weight").value) > 0)) {
        input("market_cap_on_rank").checked = true;
        input("market_cap_weight").value = 1;
      }
    }
    if (event.target.name === "schedule_mode" && input("schedule_mode").value !== "weekday") input("engine").value = "research";
    refreshSchedule();
    applyDateLimits();
    remember();
    revision++;
    $(".results").classList.add("pending");
    $("#result-title").textContent = "回测结果 · 等待按当前设置计算";
    $("#export-trades").disabled = true;
    clearTimeout(autoTimer);
    if (input("auto_run").checked) autoTimer = setTimeout(run, 450);
  }
  form.addEventListener("input", changed);
  preset.addEventListener("change", () => {
    clearTimeout(autoTimer);
    loadPreset(preset.value); applyDateLimits(); remember(); revision++;
    $(".results").classList.add("pending");
    $("#result-title").textContent = "回测结果 · 正在计算「" + $("#strategy-name").value + "」";
    $("#export-trades").disabled = true;
    run();
  });
  $("#save-new").addEventListener("click", () => save());
  $("#save-current").addEventListener("click", () => save(preset.value));
  $("#export-trades").addEventListener("click", csvExport);
  $("#trade-action").addEventListener("change", renderTrades);
  for (const button of document.querySelectorAll("[data-months]")) {
    button.addEventListener("click", () => { setRange(Number(button.dataset.months)); revision++; run(); });
  }
  $("#btn-update-market").addEventListener("click", async () => {
    try { await monitorUpdate(await api("/api/data/update", {})); }
    catch (error) { message(error.message); }
  });
  new ResizeObserver(() => chart?.resize()).observe($("#chart-backtest"));
  initialize().catch(error => message(error.message));
})();
