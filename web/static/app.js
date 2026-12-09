/* ====================================================================
 * 量化策略前端 - Vanilla JS (无构建工具,无 npm)
 * 与 FastAPI 后端通信,渲染 4 个标签页: 选股 / 回测 / 信号 / 数据
 * ==================================================================== */

(function () {
  "use strict";

  // ===== 工具 =====
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  function fmtPct(v) {
    if (v === null || v === undefined || v === "" || isNaN(v)) return "-";
    return (v * 100).toFixed(2) + "%";
  }
  function fmtNum(v, digits = 2) {
    if (v === null || v === undefined || v === "" || isNaN(v)) return "-";
    return Number(v).toFixed(digits);
  }
  function fmtYi(v) {
    if (!v) return "-";
    return (Number(v) / 1e8).toFixed(2);
  }
  function escapeHtml(s) {
    return String(s ?? "").replace(/[&<>"']/g, c => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    }[c]));
  }

  async function apiGet(path) {
    const r = await fetch(path);
    if (!r.ok) {
      let detail = "请求失败";
      try { detail = (await r.json()).detail || detail; } catch (_) {}
      throw new Error(detail);
    }
    return r.json();
  }
  async function apiPost(path, body) {
    const r = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!r.ok) {
      let detail = "请求失败";
      try { detail = (await r.json()).detail || detail; } catch (_) {}
      throw new Error(detail);
    }
    return r.json();
  }

  // ===== 标签页切换 =====
  $$(".tab").forEach(btn => {
    btn.addEventListener("click", () => {
      $$(".tab").forEach(b => b.classList.remove("active"));
      $$(".tab-panel").forEach(p => p.classList.remove("active"));
      btn.classList.add("active");
      $(`#tab-${btn.dataset.tab}`).classList.add("active");
    });
  });

  // ===== 默认日期 =====
  function setDefaultDates() {
    const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
    $$('#form-select input[type="date"], #form-signals input[type="date"]').forEach(i => {
      if (!i.value) i.value = today;
    });
  }

  // ===== 1. 选股 =====
  $("#form-select").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const params = new URLSearchParams({
      date: fd.get("date"),
      num: fd.get("num"),
      roe: fd.get("roe"),
      eps: fd.get("eps"),
      include_st: fd.get("include_st") ? "true" : "false",
    });
    const btn = e.target.querySelector("button");
    btn.disabled = true; btn.textContent = "运行中…";
    try {
      const res = await apiGet(`/api/select?${params}`);
      $("#select-meta").textContent = `(${res.picks.length} 只)`;
      const tbody = $("#table-select tbody");
      tbody.innerHTML = res.picks.map((p, i) => `
        <tr>
          <td>${i + 1}</td>
          <td>${escapeHtml(p.股票代码)}</td>
          <td>${escapeHtml(p.名称)}</td>
          <td>${fmtNum(p.收盘)}</td>
          <td>${fmtNum(p.EPSJB)}</td>
          <td>${fmtNum(p.ROEJQ)}</td>
          <td>${fmtYi(p.流通市值)}</td>
          <td>${fmtPct(p.选股权重)}</td>
        </tr>
      `).join("") || '<tr><td colspan="8" style="text-align:center;color:#9ca3af;">无符合条件股票</td></tr>';
    } catch (err) {
      alert("选股失败:" + err.message);
    } finally {
      btn.disabled = false; btn.textContent = "运行选股";
    }
  });

  // ===== 3. 交易信号 =====
  $("#form-signals").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const params = new URLSearchParams({
      date: fd.get("date"),
      num: fd.get("num"),
      budget: fd.get("budget"),
    });
    if (fd.get("holdings")) params.set("holdings", fd.get("holdings"));
    const btn = e.target.querySelector("button");
    btn.disabled = true; btn.textContent = "生成中…";
    try {
      const s = await apiGet(`/api/signals?${params}`);
      $("#signal-meta").textContent = `(${s.action_type.toUpperCase()})`;
      $("#signal-summary").textContent = s.summary;
      const renderRows = (arr) => arr.length
        ? arr.map(a => `
          <tr>
            <td>${escapeHtml(a.code)}</td>
            <td>${escapeHtml(a.name || "-")}</td>
            <td>${a.price != null ? fmtNum(a.price) : "-"}</td>
            <td>${a.shares}</td>
            <td>${a.amount ? fmtNum(a.amount, 0) : "-"}</td>
            <td>${escapeHtml(a.reason)}</td>
          </tr>
        `).join("")
        : '<tr><td colspan="6" style="text-align:center;color:#9ca3af;">无</td></tr>';
      $("#table-buy tbody").innerHTML = renderRows(s.buy_list);
      $("#table-sell tbody").innerHTML = renderRows(s.sell_list);
      $("#table-hold tbody").innerHTML = (s.hold_list || []).map(a => `
        <tr>
          <td>${escapeHtml(a.code)}</td>
          <td>${escapeHtml(a.name || "-")}</td>
          <td>${a.price != null ? fmtNum(a.price) : "-"}</td>
          <td>${a.shares}</td>
          <td>${escapeHtml(a.reason)}</td>
        </tr>
      `).join("") || '<tr><td colspan="5" style="text-align:center;color:#9ca3af;">无</td></tr>';
    } catch (err) {
      alert("生成信号失败:" + err.message);
    } finally {
      btn.disabled = false; btn.textContent = "生成信号";
    }
  });

  // ===== 启动 =====
  setDefaultDates();

})();
