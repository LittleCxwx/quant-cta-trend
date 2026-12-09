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
    if (!strategy) return;
    preset.value = key;
    $("#strategy-name").value = strategy.name;
    $("#save-current").disabled = key === "original";
    input("num").value = strategy.select_stock_num;
    input("include_st").checked = !strategy.exclude_st;
    for (const id of ["eps", "roe"]) {
      input(id + "_on").checked = strategy.filters[id].enabled;
      input(id).value = strategy.filters[id].min;
    }
    for (const day of ["buy", "sell"]) input(day + "_day").value = strategy.schedule[day + "_weekday"];
    for (const meta of catalog.indicators) {
      const rule = strategy.ranking[meta.key];
      input(meta.key + "_on_rank").checked = rule.enabled;
      input(meta.key + "_weight").value = rule.weight;
      input(meta.key + "_direction").value = rule.ascending ? "low" : "high";
    }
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
      select_stock_num: Number(input("num").value),
      exclude_st: !input("include_st").checked,
      filters, ranking,
      schedule: {buy_weekday: Number(input("buy_day").value), sell_weekday: Number(input("sell_day").value)},
    };
  }

  function remember() {
    try {
      localStorage.setItem(draftKey, JSON.stringify({
        strategy: strategyFromForm(), key: preset.value, start: input("start").value, end: input("end").value,
        cash: input("cash").value, c_rate: input("c_rate").value, t_rate: input("t_rate").value,
        compare: input("compare").checked, followLatest: input("end").value === status?.unified_max_date,
      }));
    } catch {
      // 可以在禁用浏览器存储的情况下继续回测和保存到服务端。
    }
  }

  function showPresets(key) {
    const keys = ["original", ...Object.keys(catalog.presets).filter(id => id !== "original")];
    selectOptions(preset, keys.map(id => [id, catalog.presets[id].name]), key);
  }

  async function save(key = null) {
    try {
      const strategy = strategyFromForm();
      if (!key && strategy.name === catalog.presets.original.name) strategy.name = "我的方案";
      const saved = await api("/api/strategies", {key, strategy});
      catalog.presets[saved.key] = saved.strategy;
      showPresets(saved.key);
      loadPreset(saved.key);
      remember();
      message("已保存「" + saved.strategy.name + "」");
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
        await run();
      }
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
    $("#trades-count").textContent = result.trades.length + " 笔" + (result.trades.length > 200 ? " · 显示最近 200 笔" : "");
    $("#export-trades").disabled = result.trades.length === 0;
    $("#table-trades tbody").replaceChildren(...result.trades.slice(-200).reverse().map(trade => {
      const row = document.createElement("tr");
      const values = [trade.date, trade.action === "buy" ? "买入" : "卖出", trade.code, trade.name || "—",
        money(trade.price), trade.shares, money(trade.amount), money(trade.fee), money(trade.cash_after)];
      values.forEach((value, i) => {
        const cell = row.insertCell();
        cell.textContent = value;
        if (i === 1) cell.className = "action-" + trade.action;
      });
      return row;
    }));
    const container = $("#chart-backtest");
    if (!chart) chart = echarts.init(container, null, {renderer: "canvas"});
    const line = (name, data, color) => ({
      name, data, type: "line", showSymbol: false, itemStyle: {color}, lineStyle: {width: 2},
    });
    const current = line("当前方案", rows.map(row => row.total_asset), "#286851");
    if (trough) current.markArea = {
      silent: true, itemStyle: {color: "rgba(185, 92, 66, 0.09)"},
      data: [[{xAxis: peak}, {xAxis: trough}]],
    };
    const series = [current];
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

  async function run() {
    if (running || !catalog || !form.reportValidity()) return;
    if (input("start").value > input("end").value) {
      message("开始日期应早于或等于结束日期");
      return;
    }
    running = true;
    $("#run-backtest").disabled = true;
    $("#run-backtest").textContent = "正在计算…";
    message("");
    try {
      remember();
      const result = await api("/api/backtest", {
        strategy: strategyFromForm(), start: input("start").value, end: input("end").value,
        cash: Number(input("cash").value), c_rate: Number(input("c_rate").value) / 10000,
        t_rate: Number(input("t_rate").value) / 1000, compare_original: input("compare").checked,
      });
      render(result);
    } catch (error) {
      message(error.message);
    } finally {
      running = false;
      $("#run-backtest").disabled = false;
      $("#run-backtest").textContent = "运行回测";
    }
  }

  function csvExport() {
    const keys = ["date", "action", "code", "name", "price", "shares", "amount", "fee", "cash_after"];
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
    [catalog] = await Promise.all([api("/api/strategies"), loadStatus()]);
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
    const key = catalog.presets[draft?.key] ? draft.key : "original";
    showPresets(key);
    loadPreset(key, draft?.strategy || catalog.presets[key]);
    setRange(12);
    if (draft) {
      for (const field of ["start", "end", "cash", "c_rate", "t_rate"]) {
        if (draft[field]) input(field).value = draft[field];
      }
      if (draft.followLatest) input("end").value = status.unified_max_date;
      input("compare").checked = draft.compare;
    }
    if (status.unified_max_date) await run();
    const state = await api("/api/data/update");
    if (state.status === "running") await monitorUpdate(state);
  }

  form.addEventListener("submit", event => { event.preventDefault(); run(); });
  form.addEventListener("change", () => { if (catalog) remember(); });
  preset.addEventListener("change", () => { loadPreset(preset.value); remember(); });
  $("#save-new").addEventListener("click", () => save());
  $("#save-current").addEventListener("click", () => save(preset.value));
  $("#export-trades").addEventListener("click", csvExport);
  for (const button of document.querySelectorAll("[data-months]")) {
    button.addEventListener("click", () => { setRange(Number(button.dataset.months)); run(); });
  }
  $("#btn-update-market").addEventListener("click", async () => {
    try { await monitorUpdate(await api("/api/data/update", {})); }
    catch (error) { message(error.message); }
  });
  new ResizeObserver(() => chart?.resize()).observe($("#chart-backtest"));
  initialize().catch(error => message(error.message));
})();
