(() => {
  "use strict";

  const $ = selector => document.querySelector(selector);
  const form = $("#compare-form");
  const input = name => form.elements.namedItem(name);
  const published = document.body.dataset.mode === "published";
  const percent = value => value == null ? "—" : (value * 100).toFixed(2) + "%";
  const number = value => value == null ? "—" : Number(value).toLocaleString("zh-CN", {maximumFractionDigits: 2});
  const colors = ["#386a50", "#b07829", "#4b7da0", "#9c5381", "#bd5745", "#5564a8", "#62813d", "#6e756f"];
  let library, current, archive;
  let visible = new Set(["small_cap", "low_vol", "balanced", "trend_guard", "benchmark"]);
  let chart;

  function node(tag, text, className) {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (className) element.className = className;
    return element;
  }

  async function api(url, body) {
    const response = await fetch(url, body === undefined ? {} : {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) {
      const detail = Array.isArray(data.detail) ? data.detail.map(item => item.msg).join("，") : data.detail;
      throw new Error(detail || "请求失败");
    }
    return data;
  }

  function list(element, values) {
    element.replaceChildren(...values.map(value => node("li", value)));
  }

  function renderLibrary() {
    $("#focus-strategy").replaceChildren(...library.strategies.map(strategy => new Option(strategy.name, strategy.id)));
    $("#strategy-cards").replaceChildren(...library.strategies.map((strategy, index) => {
      const card = node("article", undefined, "strategy");
      card.id = "strategy-" + strategy.id;
      const title = node("h3", strategy.name);
      title.style.color = colors[index];
      const rules = node("ul");
      list(rules, strategy.rules);
      const references = node("div", undefined, "source-links");
      for (const sourceId of strategy.sources) {
        const source = library.sources.find(item => item.id === sourceId);
        const link = node("a", source.title.replace("Kenneth French · ", ""));
        link.href = source.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.title = source.title;
        references.append(link);
      }
      card.append(node("span", strategy.family, "family"), title, node("p", strategy.idea, "idea"), rules,
        node("p", strategy.observe, "muted"), node("p", strategy.risk, "risk"));
      if (strategy.implementation) card.append(node("p", strategy.implementation, "muted"));
      card.append(node("p", "计算后显示本区间收益与回撤", "performance"), references);
      return card;
    }));
    $("#glossary").replaceChildren(...library.glossary.map(item => {
      const group = node("div");
      group.append(node("dt", item.term), node("dd", item.text));
      return group;
    }));
    list($("#data-limits"), library.data_limits);
    list($("#deferred"), library.deferred.map(item => item.name + "。" + item.reason));
    $("#sources").replaceChildren(...library.sources.map(source => {
      const paragraph = node("p");
      paragraph.append(node("strong", source.title), node("br"), document.createTextNode(source.finding), node("br"));
      const link = node("a", "阅读原文");
      link.href = source.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      paragraph.append(link, document.createTextNode(" · 核对日期 " + source.checked));
      return paragraph;
    }));
  }

  function allResults() {
    return [...current.strategies, {id: "benchmark", name: "沪深 300（参照）", ...current.benchmark}];
  }

  function renderChart() {
    if (!current) return;
    if (!chart) chart = echarts.init($("#comparison-chart"));
    const selected = allResults().filter(item => visible.has(item.id));
    const series = selected.flatMap((item, index) => {
      const identity = item.id === "benchmark" ? 7 : library.strategies.findIndex(strategy => strategy.id === item.id);
      const color = colors[identity];
      return [
        {name: item.name, type: "line", data: item.curve.map(row => row.total_asset),
          showSymbol: false, itemStyle: {color}, lineStyle: {width: 2, type: item.id === "benchmark" ? "dashed" : "solid"}},
        {name: item.name + " 回撤", type: "line", data: item.curve.map(row => +(row.drawdown * 100).toFixed(2)),
          showSymbol: false, xAxisIndex: 1, yAxisIndex: 1, itemStyle: {color}, lineStyle: {width: 1.3}},
      ];
    });
    const dates = current.benchmark.curve.map(row => row.date);
    const focused = current.strategies.find(item => item.id === $("#focus-strategy").value);
    if (focused && visible.has(focused.id)) {
      const assets = new Map(focused.curve.map(row => [row.date, row.total_asset]));
      for (const [key, name, color] of [["buys", "所选策略买入日", "#3578a5"], ["sells", "所选策略卖出日", "#bc6248"]]) {
        series.push({name, type: "scatter", symbol: "triangle", symbolRotate: key === "sells" ? 180 : 0,
          symbolSize: 8, itemStyle: {color}, z: 5,
          data: (focused.events || []).filter(event => event[key] > 0).map(event => [event.date, assets.get(event.date)])});
      }
    }
    chart.setOption({
      animation: false, tooltip: {trigger: "axis", confine: true},
      grid: [{left: 68, right: 18, top: 48, height: "43%"}, {left: 68, right: 18, top: "64%", bottom: 66}],
      legend: {top: 2, type: "scroll", data: selected.map(item => item.name)},
      xAxis: [
        {type: "category", gridIndex: 0, data: dates, axisLabel: {show: false}},
        {type: "category", gridIndex: 1, data: dates, axisLabel: {hideOverlap: true}},
      ],
      yAxis: [
        {type: "value", name: "资产（元）", gridIndex: 0, scale: true},
        {type: "value", name: "回撤", gridIndex: 1, axisLabel: {formatter: "{value}%"}},
      ],
      axisPointer: {link: [{xAxisIndex: "all"}]},
      dataZoom: [{type: "inside", xAxisIndex: [0, 1]}, {type: "slider", xAxisIndex: [0, 1], bottom: 12, height: 22}],
      series,
    }, true);
  }

  function render(result) {
    current = result;
    const settings = result.settings;
    const timing = published ? "已发布的回测快照" : (result.cached ? "读取本地缓存" : "计算") + "用时 " + result.elapsed_seconds + " 秒";
    $("#result-meta").textContent = result.start + " 至 " + result.end + " · " + result.trading_days + " 个交易日 · " + timing +
      (result.end_note ? " · " + result.end_note : "");
    $("#comparison tbody").replaceChildren(...allResults().map(item => {
      const row = node("tr");
      const checkCell = row.insertCell();
      const check = node("input");
      check.type = "checkbox";
      check.checked = visible.has(item.id);
      check.setAttribute("aria-label", "显示" + item.name + "曲线");
      check.addEventListener("change", () => {
        if (check.checked) visible.add(item.id);
        else visible.delete(item.id);
        renderChart();
      });
      checkCell.append(check);
      const titleCell = row.insertCell();
      const link = node("a", item.name);
      link.href = item.id === "benchmark" ? "#methodology" : "#strategy-" + item.id;
      titleCell.append(link);
      const metrics = item.metrics;
      const values = [
        [percent(metrics.累计收益率), metrics.累计收益率],
        [percent(metrics.最大回撤), -1],
        ["¥" + number(metrics.期末总资产)],
        [percent(metrics.年化收益率), metrics.年化收益率],
        [percent(metrics.年化波动)],
        [item.id === "benchmark" ? "—" : percent(metrics.平均股票仓位)],
        [item.id === "benchmark" ? "—" : "¥" + number(metrics.费用与滑点)],
      ];
      for (const [value, signed] of values) {
        const cell = row.insertCell();
        cell.textContent = value;
        if (signed !== undefined && signed !== null) cell.className = signed > 0 ? "positive" : signed < 0 ? "negative" : "";
      }
      return row;
    }));
    const years = [...new Set(allResults().flatMap(item => item.annual.map(entry => entry.year)))].sort();
    const header = node("tr");
    for (const value of ["策略", ...years]) header.append(node("th", value));
    $("#annual thead").replaceChildren(header);
    $("#annual tbody").replaceChildren(...allResults().map(item => {
      const row = node("tr");
      row.append(node("td", item.name));
      for (const year of years) {
        const value = item.annual.find(entry => entry.year === year)?.return;
        row.append(node("td", percent(value), value > 0 ? "positive" : value < 0 ? "negative" : ""));
      }
      return row;
    }));
    for (const item of result.strategies) {
      const box = $("#strategy-" + item.id + " .performance");
      box.textContent = "本区间收益 " + percent(item.metrics.累计收益率) + " · 最大回撤 " + percent(item.metrics.最大回撤);
    }
    list($("#methodology"), [
      "本次手续费为成交金额的万分之 " + number(settings.commission * 10000) +
        "，买入和卖出各设万分之 " + number(settings.slippage * 10000) + " 的不利滑点。",
      ...result.methodology,
    ]);
    $("#export-summary").disabled = false;
    if (published) {
      input("cash").value = settings.cash;
      input("count").value = settings.count;
      input("frequency").value = settings.frequency;
    }
    renderChart();
    renderFocused();
  }

  function renderFocused() {
    const id = $("#focus-strategy").value;
    const strategy = library.strategies.find(item => item.id === id);
    const result = current.strategies.find(item => item.id === id);
    $("#focus-description").textContent = strategy.idea + " " + strategy.rules.join("。");
    $("#focus-performance").textContent = strategy.name + " · 累计收益 " + percent(result.metrics.累计收益率) +
      " · 最大回撤 " + percent(result.metrics.最大回撤) + " · 期末资产 ¥" + number(result.metrics.期末总资产);
    $("#focus-schedule").textContent = (current.settings.frequency === "monthly" ? "每月" : "每周") +
      "首个交易日 15:00 收盘模拟调仓，区间首日也会建仓。信号来自前一交易日，先卖出超额或移出的部分，再买入补足。缺报价或触发跌停限制时等待后续计划调仓。";
    $("#edit-focused").href = published ? "https://github.com/LittleCxwx/quant-cta-trend#多策略研究" : "/?preset=research_" + id;
    $("#edit-focused").textContent = published ? "查看本地调整与重算方法" : "调整这套策略的指标和买卖安排";
    const events = result.events || [];
    $("#trade-calendar tbody").replaceChildren(...events.slice(-100).reverse().map(event => {
      const row = node("tr");
      for (const value of [event.date, event.signal_date, event.execution_time, event.buys, event.sells,
        strategy.market_filter ? event.defensive ? "转为现金" : "允许持股" : "按选股规则持股"]) row.append(node("td", value));
      return row;
    }));
    $("#calendar-count").textContent = "本区间共 " + events.length + " 个计划调仓日" +
      (events.length > 100 ? "，显示最近 100 个" : "") + "。单只股票的卖出原因与逐笔记录可在本地策略回测页查看。";
  }

  async function run() {
    if (!form.reportValidity()) return;
    const button = $("#compare-run");
    button.disabled = true;
    button.textContent = "正在计算…";
    $("#run-message").textContent = "正在读取本地指标缓存并比较七种策略…";
    try {
      const settings = {
        start: input("start").value, end: input("end").value,
        cash: Number(input("cash").value), count: Number(input("count").value),
        frequency: input("frequency").value, commission: Number(input("commission").value) / 10000,
        slippage: Number(input("slippage").value) / 10000,
      };
      render(await api("/api/research/compare", settings));
      try { localStorage.setItem("quant-research-settings-v1", JSON.stringify(settings)); } catch {}
      $("#run-message").textContent = "";
    } catch (error) {
      $("#run-message").textContent = error.message;
    } finally {
      button.disabled = false;
      button.textContent = "比较七种策略";
    }
  }

  function exportSummary() {
    const headings = ["策略", "累计收益率", "最大回撤", "期末总资产", "年化收益率", "年化波动", "平均股票仓位", "费用与滑点"];
    const rates = new Set(["累计收益率", "最大回撤", "年化收益率", "年化波动", "平均股票仓位"]);
    const rows = [headings, ...allResults().map(item => [item.name, ...headings.slice(1).map(key => {
      const value = item.metrics[key];
      return value == null ? "" : rates.has(key) ? percent(value) : value;
    })])];
    const csv = rows.map(row => row.map(value => '"' + String(value).replaceAll('"', '""') + '"').join(",")).join("\r\n");
    const url = URL.createObjectURL(new Blob(["\uFEFF", csv], {type: "text/csv;charset=utf-8"}));
    const link = node("a");
    link.href = url;
    link.download = "多策略对比-" + current.start + "-" + current.end + ".csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function initialize() {
    if (published) {
      archive = await api("./research-data.json");
      library = archive.catalog;
      $("#page-meta").textContent = "行情截至 " + archive.through + " · 七种策略及逐年收益 · 更新于 " + archive.generated_at.slice(0, 10);
      for (const control of document.querySelectorAll(".live-control")) control.hidden = true;
      for (const name of ["cash", "count", "frequency"]) input(name).disabled = true;
      $("#local-editor").href = "https://github.com/LittleCxwx/quant-cta-trend#多策略研究";
      $("#local-editor").textContent = "本地重算方法";
      $("#published-period").hidden = false;
      const select = $("#period");
      select.replaceChildren(...Object.entries(archive.periods).map(([key, period]) => new Option(period.label, key)));
      select.addEventListener("change", () => render(archive.periods[select.value].result));
      renderLibrary();
      render(archive.periods[select.value].result);
      $("#report-footer").textContent = "公开报告包含汇总资金曲线与策略说明。任意日期、资金和调仓频率可在本地项目中重新计算。";
    } else {
      const [source, status] = await Promise.all([api("/api/research/catalog"), api("/api/data/status")]);
      library = source;
      renderLibrary();
      if (!status.unified_max_date) throw new Error(status.error || "本地行情尚未就绪");
      $("#page-meta").textContent = "本地行情截至 " + status.unified_max_date + " · 七种策略使用同一交易口径";
      const end = status.unified_max_date;
      const begin = new Date(end + "T12:00:00Z");
      begin.setUTCFullYear(begin.getUTCFullYear() - 1);
      input("start").value = begin.toISOString().slice(0, 10);
      input("end").value = end;
      for (const field of ["start", "end"]) input(field).max = end;
      let saved;
      try { saved = JSON.parse(localStorage.getItem("quant-research-settings-v1")); } catch {}
      if (saved) {
        for (const name of ["cash", "count", "frequency"]) input(name).value = saved[name];
        input("commission").value = saved.commission * 10000;
        input("slippage").value = saved.slippage * 10000;
      }
      await run();
    }
  }

  form.addEventListener("submit", event => { event.preventDefault(); if (!published) run(); });
  $("#focus-strategy").addEventListener("change", () => {
    visible = new Set([$("#focus-strategy").value, "benchmark"]);
    render(current);
  });
  $("#export-summary").addEventListener("click", exportSummary);
  new ResizeObserver(() => chart?.resize()).observe($("#comparison-chart"));
  initialize().catch(error => { $("#run-message").textContent = error.message; });
})();
