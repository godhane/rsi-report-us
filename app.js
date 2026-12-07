"use strict";

const BANDS = [
  { key: "<=10", title: "Stocks with RSI ≤ 10", id: "band-le10" },
  { key: "10-15", title: "Stocks with RSI 10–15", id: "band-10-15" },
  { key: "15-20", title: "Stocks with RSI 15–20", id: "band-15-20" },
  { key: "20-25", title: "Stocks with RSI 20–25", id: "band-20-25" },
];

function fmtVol(v) {
  if (v == null) return "";
  return "Vol " + v.toLocaleString("en-US");
}
function fmtChange(c) {
  if (c == null) return "";
  const cls = c < 0 ? "down" : c > 0 ? "up" : "";
  const sign = c > 0 ? "+" : "";
  return `<span class="change ${cls}">${sign}${c.toFixed(2)}%</span>`;
}

function fmtPrice(v) {
  return v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function fmtShortDate(iso) {
  if (!iso) return "";
  const [, m, d] = iso.split("-").map(Number);
  return `${MONTHS[m - 1]} ${d}`;
}
function rankLine(s) {
  if (s.isNew) return `<span class="rank-line rank-new"><span class="rank-dot">●</span>New today</span>`;
  if (s.rankedIn) return `<span class="rank-line">Ranked in ${fmtShortDate(s.rankedIn)} · Day ${s.daysListed || 1}</span>`;
  return "";
}
function niceStep(raw) {
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  const m = raw / p;
  if (m <= 1) return p;
  if (m <= 2) return 2 * p;
  if (m <= 2.5) return 2.5 * p;
  if (m <= 5) return 5 * p;
  return 10 * p;
}
function fmtDateTick(iso, kind, isFirst) {
  const [y, m, d] = iso.split("-").map(Number);
  if (kind === "weekly") return `${y}/${m}`;
  return isFirst ? `${y}/${m}/${d}` : `${m}/${d}`;
}

function drawChart(canvas, points, volumes, kind) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || points.length < 2) return;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  const closes = points.map(p => p[1]);
  const min = Math.min(...closes), max = Math.max(...closes);
  const pad = (max - min) * 0.08 || 1;
  const lo = min - pad, hi = max + pad;

  // --- layout: Y labels on the left, date labels along the bottom ---
  const axisFont = "10px 'Noto Sans Mono',monospace";
  ctx.font = axisFont;
  const yStep = niceStep((hi - lo) / 4);
  const yTicks = [];
  for (let v = Math.ceil(lo / yStep) * yStep; v <= hi; v += yStep) yTicks.push(v);
  if (!yTicks.length) yTicks.push(lo, hi);
  const yLabelW = Math.max(...yTicks.map(v => ctx.measureText(fmtPrice(v)).width));
  const padL = Math.ceil(yLabelW) + 8;   // room for price labels (never clipped)
  const padR = 6;
  const padT = 6;
  const xAxisH = 18;                      // room for date labels
  const plotW = w - padL - padR;
  const plotH = h - padT - xAxisH;
  const volH = volumes ? Math.round(plotH * 0.18) : 0;
  const priceH = plotH - volH;
  const plotBottom = padT + plotH;
  const X = i => padL + (i / (closes.length - 1)) * plotW;
  const Y = v => padT + (1 - (v - lo) / (hi - lo)) * priceH;

  // --- X ticks: ~5-6 evenly spaced points, first and last included ---
  const target = w < 480 ? 5 : 6;
  const tickCount = Math.min(target, closes.length);
  const xIdx = [];
  for (let k = 0; k < tickCount; k++) {
    const i = Math.round(k * (closes.length - 1) / (tickCount - 1));
    if (!xIdx.length || xIdx[xIdx.length - 1] !== i) xIdx.push(i);
  }

  // --- gridlines (behind everything) ---
  ctx.lineWidth = 1;
  // horizontal gridlines + price labels
  ctx.strokeStyle = "#e3e9f1";
  ctx.fillStyle = "#5b6b82";
  ctx.textAlign = "right"; ctx.textBaseline = "middle";
  for (const v of yTicks) {
    const y = Math.round(Y(v)) + 0.5;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(padL + plotW, y); ctx.stroke();
    ctx.fillText(fmtPrice(v), padL - 5, Y(v));
  }
  // vertical gridlines aligned with the date ticks
  ctx.strokeStyle = "#e9eef5";
  for (const i of xIdx) {
    const x = Math.round(X(i)) + 0.5;
    ctx.beginPath(); ctx.moveTo(x, padT); ctx.lineTo(x, plotBottom); ctx.stroke();
  }
  // baseline under the plot
  ctx.strokeStyle = "#c9d3e0";
  ctx.beginPath();
  ctx.moveTo(padL, plotBottom + 0.5); ctx.lineTo(padL + plotW, plotBottom + 0.5);
  ctx.stroke();

  // --- volume bars ---
  if (volumes) {
    const vmax = Math.max(...volumes.map(v => v || 0), 1);
    ctx.fillStyle = "rgba(37,99,235,.35)";
    const bw = Math.max(1, plotW / closes.length - 1);
    volumes.forEach((v, i) => {
      if (!v) return;
      const bh = (v / vmax) * volH;
      ctx.fillRect(X(i) - bw / 2, plotBottom - bh, bw, bh);
    });
  }

  // --- price line + light area fill ---
  const rising = closes[closes.length - 1] >= closes[0];
  const lineColor = rising ? "#059669" : "#dc2626";
  ctx.beginPath();
  closes.forEach((c, i) => { i ? ctx.lineTo(X(i), Y(c)) : ctx.moveTo(X(i), Y(c)); });
  ctx.strokeStyle = lineColor; ctx.lineWidth = 1.8; ctx.stroke();
  ctx.lineTo(X(closes.length - 1), padT + priceH);
  ctx.lineTo(X(0), padT + priceH);
  ctx.closePath();
  ctx.fillStyle = rising ? "rgba(5,150,105,.08)" : "rgba(220,38,38,.08)";
  ctx.fill();

  // --- date labels (clamped so they never clip at the edges) ---
  ctx.fillStyle = "#5b6b82";
  ctx.textAlign = "left"; ctx.textBaseline = "top";
  let prevLabel = "";
  xIdx.forEach((i, k) => {
    const label = fmtDateTick(points[i][0], kind, k === 0);
    if (label === prevLabel) return; // avoid duplicate labels (weekly)
    prevLabel = label;
    const tw = ctx.measureText(label).width;
    let x = X(i) - tw / 2;
    x = Math.max(0, Math.min(x, w - tw));
    ctx.fillText(label, x, plotBottom + 4);
  });
}

function drawSpark(canvas, values) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || values.length < 2) return;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const ctx = canvas.getContext("2d"); ctx.scale(dpr, dpr);
  const min = Math.min(...values), max = Math.max(...values), span = (max - min) || 1;
  ctx.strokeStyle = "#059669"; ctx.lineWidth = 1.6; ctx.beginPath();
  values.forEach((v, i) => {
    const x = (i / (values.length - 1)) * (w - 4) + 2;
    const y = 3 + (1 - (v - min) / span) * (h - 6);
    i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
  });
  ctx.stroke();
}

function escHtml(v) {
  return String(v == null ? "" : v)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function profileHtml(s) {
  const p = s.profile;
  if (!p || !p.summary) return "";
  const meta = [];
  // The industry fallback summary already names the industry/sector,
  // so the meta line then only adds exchange and headcount.
  if (p.source !== "fallback") {
    if (p.industry) meta.push(p.industry);
    else if (p.sector) meta.push(p.sector);
  }
  if (p.exchange) meta.push(p.exchange);
  if (p.employees) meta.push(`${Number(p.employees).toLocaleString("en-US")} employees`);
  const metaLine = meta.length
    ? `<p class="profile-meta">${meta.map(escHtml).join(" · ")}</p>` : "";
  return `<h4>Company profile</h4><p class="profile-summary">${escHtml(p.summary)}</p>${metaLine}`;
}

function stockDetail(s) {
  const shape = s.shape
    ? `<h4>Chart shape: ${s.shape.label}</h4><p>5-day change ${s.shape.change5}% / 20-day change ${s.shape.change20}% / rebound from 20-day low ${s.shape.rebound_from_low}%</p>`
    : `<h4>Chart shape</h4><p class="nodata">Price history could not be retrieved, so the shape badge and charts are unavailable for this stock.</p>`;
  const chart = (s.daily && s.daily.length > 1)
    ? `<div class="tabs"><button class="tab active" data-t="daily">Daily (~6M)</button><button class="tab" data-t="weekly">Weekly (~2Y)</button></div><canvas class="chart"></canvas><p class="stats mono"></p>`
    : "";
  return `${profileHtml(s)}<h4>Risk assessment: ${s.risk.label}</h4><p>${s.risk.basis}</p>${shape}${chart}`;
}

const RISK_FILTERS = [
  { value: "all", label: "All", level: "all" },
  { value: "No major red flags", label: "No major red flags", level: "ok" },
  { value: "Financial caution", label: "Financial caution", level: "caution" },
  { value: "Weak earnings", label: "Weak earnings", level: "bad" },
  { value: "Survival risk", label: "Survival risk", level: "delist" },
];
const SHAPE_FILTERS = [
  { value: "all", label: "All", level: "all" },
  { value: "Sharp drop", label: "Sharp drop", level: "shape" },
  { value: "Downtrend", label: "Downtrend", level: "shape" },
  { value: "Stabilizing", label: "Stabilizing", level: "shape" },
  { value: "Bottoming rebound", label: "Bottoming rebound", level: "shape" },
  { value: "Recovering", label: "Recovering", level: "shape" },
  { value: "Sideways", label: "Sideways", level: "shape" },
];
const RISK_RANK = { "No major red flags": 0, "Financial caution": 1, "Weak earnings": 2, "Survival risk": 3 };
const SORT_LABELS = { rsi: "RSI", change: "Change %", volume: "Volume", risk: "Risk", newest: "Newest first", longest: "Longest listed" };

let allData = null;
const viewState = { risk: "all", shape: "all", sort: "rsi" };

function matchesFilters(s) {
  if (viewState.risk !== "all" && s.risk.label !== viewState.risk) return false;
  if (viewState.shape !== "all" && (!s.shape || s.shape.label !== viewState.shape)) return false;
  return true;
}

function sortStocks(list) {
  const arr = list.slice();
  const num = (v, fallback) => (v == null ? fallback : v);
  if (viewState.sort === "change") {
    arr.sort((a, b) => num(a.change, Infinity) - num(b.change, Infinity) || a.rsi - b.rsi);
  } else if (viewState.sort === "volume") {
    arr.sort((a, b) => num(b.volume, -1) - num(a.volume, -1) || a.rsi - b.rsi);
  } else if (viewState.sort === "risk") {
    arr.sort((a, b) => (RISK_RANK[a.risk.label] ?? 9) - (RISK_RANK[b.risk.label] ?? 9) || a.rsi - b.rsi);
  } else if (viewState.sort === "newest") {
    arr.sort((a, b) => {
      const da = a.daysListed, db = b.daysListed;
      if (da == null && db == null) return a.rsi - b.rsi;
      if (da == null) return 1;
      if (db == null) return -1;
      return da - db || a.rsi - b.rsi;
    });
  } else if (viewState.sort === "longest") {
    arr.sort((a, b) => {
      const da = a.daysListed, db = b.daysListed;
      if (da == null && db == null) return a.rsi - b.rsi;
      if (da == null) return 1;
      if (db == null) return -1;
      return db - da || a.rsi - b.rsi;
    });
  } else {
    arr.sort((a, b) => a.rsi - b.rsi);
  }
  return arr;
}

function buildChips(containerId, defs, stateKey, countOf) {
  const box = document.getElementById(containerId);
  box.innerHTML = "";
  for (const def of defs) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "chip" + (viewState[stateKey] === def.value ? " active" : "");
    btn.dataset.value = def.value;
    btn.dataset.level = def.level;
    btn.setAttribute("aria-pressed", viewState[stateKey] === def.value ? "true" : "false");
    btn.textContent = `${def.label} (${countOf(def.value)})`;
    btn.addEventListener("click", () => {
      viewState[stateKey] = def.value;
      box.querySelectorAll(".chip").forEach(c => {
        const on = c.dataset.value === def.value;
        c.classList.toggle("active", on);
        c.setAttribute("aria-pressed", on ? "true" : "false");
      });
      renderBands();
    });
    box.appendChild(btn);
  }
}

function updateFilterButton(shown) {
  const label = document.getElementById("filters-toggle-label");
  const btn = document.getElementById("filters-toggle");
  const parts = [];
  if (viewState.risk !== "all") parts.push(viewState.risk);
  if (viewState.shape !== "all") parts.push(viewState.shape);
  let text = parts.length
    ? `Filters: ${parts.join(" × ")} (${shown} ${shown === 1 ? "stock" : "stocks"})`
    : "Filters & Sort";
  if (viewState.sort !== "rsi") text += ` · Sort: ${SORT_LABELS[viewState.sort]}`;
  label.textContent = text;
  btn.classList.toggle("has-active", parts.length > 0 || viewState.sort !== "rsi");
}

function resetFilters() {
  viewState.risk = "all";
  viewState.shape = "all";
  viewState.sort = "rsi";
  for (const id of ["risk-chips", "shape-chips"]) {
    document.getElementById(id).querySelectorAll(".chip").forEach(c => {
      const on = c.dataset.value === "all";
      c.classList.toggle("active", on);
      c.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }
  document.getElementById("sort-select").value = "rsi";
  renderBands();
}

function buildControls(data) {
  buildChips("risk-chips", RISK_FILTERS, "risk",
    v => v === "all" ? data.stocks.length : data.stocks.filter(s => s.risk.label === v).length);
  buildChips("shape-chips", SHAPE_FILTERS, "shape",
    v => v === "all" ? data.stocks.length : data.stocks.filter(s => s.shape && s.shape.label === v).length);
  const sel = document.getElementById("sort-select");
  sel.value = viewState.sort;
  sel.addEventListener("change", () => { viewState.sort = sel.value; renderBands(); });
  const toggle = document.getElementById("filters-toggle");
  const panel = document.getElementById("filters-panel");
  toggle.addEventListener("click", () => {
    const open = panel.classList.toggle("open");
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
  });
  document.getElementById("filters-reset").addEventListener("click", resetFilters);
}

function buildStockEl(s) {
  const el = document.createElement("div");
  el.className = "stock";
  const shapeBadge = s.shape ? `<span class="badge shape">${s.shape.label}</span>` : "";
  el.innerHTML = `
        <button class="stock-row" aria-expanded="false">
          <span class="code">${s.code}</span>
          <span class="name-wrap"><span class="name">${s.name}</span>${rankLine(s)}</span>
          <span class="badge ${s.risk.level}">${s.risk.label}</span>
          ${shapeBadge}
          <span class="rsi"><small>RSI</small> ${s.rsi}</span>
          <span class="price">${s.close != null ? "$" + s.close.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : "-"}</span>
          ${fmtChange(s.change)}
          <span class="vol">${fmtVol(s.volume)}</span>
          <span class="caret">▾</span>
        </button>
        <div class="detail">${stockDetail(s)}</div>`;
  const row = el.querySelector(".stock-row");
  const detail = el.querySelector(".detail");
  row.addEventListener("click", () => {
    const open = detail.classList.toggle("open");
    row.setAttribute("aria-expanded", open);
    el.querySelector(".caret").textContent = open ? "▴" : "▾";
    if (open) setupChart(el, s);
  });
  return el;
}

function renderBands() {
  const data = allData;
  const wrap = document.getElementById("bands");
  wrap.innerHTML = "";
  let shown = 0;
  for (const band of BANDS) {
    const bandAll = data.stocks.filter(s => s.band === band.key);
    if (!bandAll.length) continue;
    const list = sortStocks(bandAll.filter(matchesFilters));
    shown += list.length;
    const sec = document.createElement("section");
    sec.className = "band";
    sec.id = band.id;
    const countLabel = list.length === bandAll.length
      ? `${list.length} stocks`
      : `${list.length} of ${bandAll.length} stocks`;
    sec.innerHTML = `<h2>${band.title} <span class="count">${countLabel}</span></h2>`;
    if (!list.length) {
      const empty = document.createElement("div");
      empty.className = "empty no-matches";
      empty.textContent = "No matches for the selected filters.";
      sec.appendChild(empty);
    }
    for (const s of list) sec.appendChild(buildStockEl(s));
    wrap.appendChild(sec);
  }
  document.getElementById("showing").textContent =
    `Showing ${shown} of ${data.stocks.length} stocks`;
  updateFilterButton(shown);
}

function render(data) {
  allData = data;
  document.getElementById("meta").textContent =
    `Report date: ${data.report_date} / ${data.count} stocks / Generated: ${data.generated_at.replace("T", " ").slice(0, 16)} ET`;
  buildControls(data);
  renderBands();
  renderRebounds(data);
}

function setupChart(el, s) {
  const canvas = el.querySelector("canvas.chart");
  if (!canvas) return;
  const stats = el.querySelector(".stats");
  const show = (kind) => {
    if (kind === "daily") {
      drawChart(canvas, s.daily, s.daily.map(p => p[2]), "daily");
      const f = s.daily[0], l = s.daily[s.daily.length - 1];
      stats.textContent = `${f[0]} – ${l[0]} / range change ${(((l[1] / f[1]) - 1) * 100).toFixed(2)}%`;
    } else {
      drawChart(canvas, s.weekly, null, "weekly");
      const f = s.weekly[0], l = s.weekly[s.weekly.length - 1];
      stats.textContent = s.weekly.length > 1 ? `${f[0]} – ${l[0]} / range change ${(((l[1] / f[1]) - 1) * 100).toFixed(2)}%` : "No weekly data";
    }
    el.querySelectorAll(".tab").forEach(b => b.classList.toggle("active", b.dataset.t === kind));
  };
  el.querySelectorAll(".tab").forEach(b => b.addEventListener("click", () => show(b.dataset.t)));
  requestAnimationFrame(() => show("daily"));
}

function reboundDetail(r) {
  if (r.daily && r.daily.length > 1) {
    return `<div class="tabs"><button class="tab active" data-t="daily">Daily (~6M)</button><button class="tab" data-t="weekly">Weekly (~2Y)</button></div><canvas class="chart"></canvas><p class="stats mono"></p>`;
  }
  return `<p class="nodata">Chart data could not be retrieved for this stock.</p>`;
}

function renderRebounds(data) {
  const box = document.getElementById("rebounds");
  if (!data.rebounds || !data.rebounds.length) {
    box.innerHTML = `<div class="empty">Currently tracking ${data.tracking_count} stocks. Stocks that rebound 5% or more from their bottom will be recorded here (there may be none while tracking is still in its early days).</div>`;
    return;
  }
  box.innerHTML = "";
  for (const r of data.rebounds) {
    if (!r.weekly) r.weekly = [];
    const el = document.createElement("div");
    el.className = "rebound-item";
    el.innerHTML = `
      <button class="stock-row rebound-row" aria-expanded="false">
        <span class="code">${r.code}</span>
        <span class="name">${r.name}</span>
        <span class="rise">+${r.max_rise_pct}%</span>
        <span class="mono">Bottom ${r.bottom_date} $${r.bottom_close.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} (RSI ${r.bottom_rsi}) → High $${r.peak_close.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</span>
        <span class="mono">Now ${r.latest_change_pct}% / ${r.days_recorded} sessions recorded / ${r.status}</span>
        <canvas class="spark"></canvas>
        <span class="caret">▾</span>
      </button>
      <div class="rebound-progress"><div class="progress"><i style="width:${r.progress_pct}%"></i></div></div>
      <div class="detail">${reboundDetail(r)}</div>`;
    const row = el.querySelector(".rebound-row");
    const detail = el.querySelector(".detail");
    row.addEventListener("click", () => {
      const open = detail.classList.toggle("open");
      row.setAttribute("aria-expanded", open);
      el.querySelector(".caret").textContent = open ? "▴" : "▾";
      if (open) setupChart(el, r);
    });
    box.appendChild(el);
    requestAnimationFrame(() => drawSpark(el.querySelector("canvas.spark"), r.spark));
  }
}

fetch("data/data.json")
  .then(r => r.json())
  .then(render)
  .catch(e => { document.getElementById("meta").textContent = "Failed to load data: " + e; });
