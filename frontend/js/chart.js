// 报告主图：价格 / 策略权益 vs 买入持有 / 回撤，三层共用一条时间轴（天然联动）。
// 单标的画 K 线 + 买卖点；多标的组合画各标的归一化收盘价（起点 = 1）。
// 用 lightweight-charts 4.x 的「叠加价格轴 + scaleMargins」把三层摞在一张图里。
import { cssVar, alpha } from "./theme.js";
import { fmtTime, fmtNum, fmtMoney, fmtPct, parseTime } from "./format.js";
import { t, getLang } from "./i18n.js";

// 图表坐标刻度的语言（阿拉伯语保留拉丁数字，与界面其他数字一致）
const chartLocale = () => ({ zh: "zh-CN", en: "en-US", ko: "ko-KR", ja: "ja-JP", ru: "ru-RU", ar: "ar-u-nu-latn" }[getLang()] || "en-US");

const LWC = window.LightweightCharts;
const noLib = () => `<div class="empty">${t("chart.noLib")}</div>`;
const LINE_COLORS = ["--c1", "--c2", "--c3", "--c4"];

const PANES = {
  price: { top: 0.04, bottom: 0.40 },
  eq: { top: 0.63, bottom: 0.13 },
  dd: { top: 0.90, bottom: 0.0 },
};

function priceFmt(p) {
  const a = Math.abs(p);
  if (a >= 1e4) return Math.round(p).toLocaleString("en-US");
  if (a >= 1) return p.toFixed(2);
  return p.toPrecision(4);
}

// 在升序数组里找 ≤ x 的最后一个下标
function floorIdx(arr, x, key = (v) => v) {
  let lo = 0, hi = arr.length - 1, ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (key(arr[mid]) <= x) { ans = mid; lo = mid + 1; } else hi = mid - 1;
  }
  return ans;
}

/**
 * @param {HTMLElement} wrap .chart-wrap
 * @param {{bars?:number[][], lines?:{symbol:string,bars:number[][]}[], equity:number[][], trades:object[],
 *          initialCash:number, onSelect:(from:number,to:number)=>void}} opts
 *   bars：单标的 K 线 [[t,o,h,l,c,v]]；lines：多标的（组合）各自的 K 线
 */
export function createRunChart(wrap, { bars, lines, equity, trades, initialCash, onSelect }) {
  if (!LWC) { wrap.innerHTML = noLib(); return null; }
  const multi = Array.isArray(lines) && lines.length > 0;
  wrap.innerHTML = `
    <div class="chart-host"></div>
    <div class="chart-legend"></div>
    <div class="pane-sep" data-sep="eq"></div>
    <div class="pane-label" data-pane="eq"><span><i style="border-color:var(--accent)"></i>${t("chart.equity")}</span><span><i style="border-color:var(--text-3);border-top-style:dashed"></i>${multi ? t("kpi.ewHold") : t("kpi.hold")}</span><span class="scale-tag"></span></div>
    <div class="pane-sep" data-sep="dd"></div>
    <div class="pane-label" data-pane="dd">${t("chart.drawdown")}</div>
    <div class="sel-layer"><div class="sel-band" hidden></div></div>`;
  const host = wrap.querySelector(".chart-host");
  const legend = wrap.querySelector(".chart-legend");
  const layer = wrap.querySelector(".sel-layer");
  const band = wrap.querySelector(".sel-band");
  const markerTag = document.createElement("span");
  markerTag.className = "muted";

  // ---- 数据 ----
  const t0 = equity.length ? equity[0][0] : -Infinity;
  const t1 = equity.length ? equity[equity.length - 1][0] : Infinity;
  const inRange = (b) => b[0] >= t0 && b[0] <= t1;

  let times, candles = [], lineSets = [];
  if (multi) {
    lineSets = lines.map((l, i) => {
      const b = l.bars.filter(inRange);
      const base = b.length ? b[0][1] || b[0][4] : 1;
      return { symbol: l.symbol, colorVar: LINE_COLORS[i % LINE_COLORS.length], bars: b,
        data: b.map((x) => ({ time: x[0], value: x[4] / base })), times: b.map((x) => x[0]) };
    });
    times = [...new Set(lineSets.flatMap((l) => l.times))].sort((a, b) => a - b);
  } else {
    const kb = (bars || []).filter(inRange);
    candles = kb.map((b) => ({ time: b[0], open: b[1], high: b[2], low: b[3], close: b[4] }));
    times = candles.map((c) => c.time);
  }
  if (!times.length) { wrap.innerHTML = `<div class="empty">${t("chart.noBars")}</div>`; return null; }

  // 买入持有：单标的 = 首根开盘买入；组合 = 各标的归一化收盘价的等权平均
  const bhData = [];
  if (multi) {
    for (const [tm] of equity) {
      const vals = lineSets.map((l) => { const i = floorIdx(l.times, tm); return i >= 0 ? l.data[i].value : null; }).filter((v) => v != null);
      if (vals.length) bhData.push({ time: tm, value: initialCash * vals.reduce((a, x) => a + x, 0) / vals.length });
    }
  } else {
    const closeAt = new Map(candles.map((c) => [c.time, c.close]));
    const base = candles[0].open || candles[0].close;
    for (const [tm] of equity) if (closeAt.has(tm)) bhData.push({ time: tm, value: initialCash * closeAt.get(tm) / base });
  }
  const eqData = equity.map(([tm, v]) => ({ time: tm, value: v }));
  let peak = -Infinity;
  const ddData = equity.map(([tm, v]) => { peak = Math.max(peak, v); return { time: tm, value: peak > 0 ? (v / peak - 1) * 100 : 0 }; });
  const snap = (tm) => { const i = floorIdx(times, tm); return i >= 0 ? times[i] : null; };

  // ---- 图表 ----
  const chart = LWC.createChart(host, {
    autoSize: true,
    layout: { fontFamily: getComputedStyle(document.body).fontFamily, fontSize: 11 },
    rightPriceScale: { borderVisible: false, mode: LWC.PriceScaleMode.Logarithmic, scaleMargins: PANES.price },
    // 默认 minBarSpacing=0.5px 时上万根 K 线塞不进一屏，fitContent 只能显示最后一段
    timeScale: { borderVisible: false, timeVisible: true, secondsVisible: false, rightOffset: 6, minBarSpacing: 0.01 },
    crosshair: { mode: LWC.CrosshairMode.Normal },
    localization: { locale: chartLocale(), timeFormatter: (s) => fmtTime(s), priceFormatter: priceFmt },
  });
  let cS = null;
  const lineSeries = [];
  if (multi) {
    for (const l of lineSets) {
      const s = chart.addLineSeries({ priceScaleId: "right", lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false });
      s.setData(l.data);
      lineSeries.push({ s, colorVar: l.colorVar });
    }
  } else {
    cS = chart.addCandlestickSeries({ priceScaleId: "right", borderVisible: false, priceLineVisible: false });
    cS.setData(candles);
  }
  const eqS = chart.addLineSeries({ priceScaleId: "eq", lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerRadius: 3 });
  const bhS = chart.addLineSeries({ priceScaleId: "eq", lineWidth: 1, lineStyle: LWC.LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
  const ddS = chart.addBaselineSeries({ priceScaleId: "dd", baseValue: { type: "price", price: 0 }, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
  chart.priceScale("eq").applyOptions({ scaleMargins: PANES.eq, mode: LWC.PriceScaleMode.Logarithmic });
  chart.priceScale("dd").applyOptions({ scaleMargins: PANES.dd });
  eqS.setData(eqData);
  bhS.setData(bhData);
  ddS.setData(ddData);

  // ---- 买卖点（仅单标的）：全景时几百个点会糊成一片，可见 K 线超过阈值就只画聚焦的那一笔 ----
  let focusIdx = null;
  const MARKER_MAX_BARS = 1600;
  let dense = true;
  function markers() {
    if (!cS) return;
    const up = cssVar("--up"), down = cssVar("--down"), acc = cssVar("--accent");
    if (dense && (focusIdx == null || focusIdx < 0)) { cS.setMarkers([]); return; }
    const ms = [];
    trades.forEach((tr, i) => {
      if (dense && i !== focusIdx) return;
      const et = snap(parseTime(tr.entry_time)), xt = snap(parseTime(tr.exit_time));
      const long = tr.side !== "short";
      const f = i === focusIdx;
      const pnl = tr.net_pnl ?? tr.pnl ?? 0;
      if (et != null) ms.push({ time: et, position: long ? "belowBar" : "aboveBar", shape: long ? "arrowUp" : "arrowDown", color: f ? acc : long ? up : down, size: f ? 2 : 1, text: f ? `#${i + 1} ${t(long ? "chart.openLong" : "chart.openShort")}` : "" });
      if (xt != null) ms.push({ time: xt, position: long ? "aboveBar" : "belowBar", shape: "circle", color: f ? acc : pnl >= 0 ? up : down, size: f ? 1.5 : 0.6, text: f ? `${t("chart.close")} ${fmtPct(tr.net_pnl_pct ?? tr.pnl_pct, 1)}` : "" });
    });
    ms.sort((a, b) => a.time - b.time);
    cS.setMarkers(ms);
  }

  function applyTheme() {
    const surface = cssVar("--surface"), t3 = cssVar("--text-3"), grid = cssVar("--chart-grid");
    const up = cssVar("--up"), down = cssVar("--down"), acc = cssVar("--accent"), border = cssVar("--border-strong");
    chart.applyOptions({
      layout: { background: { type: "solid", color: surface }, textColor: t3 },
      grid: { vertLines: { color: grid }, horzLines: { color: grid } },
      crosshair: { vertLine: { color: border, labelBackgroundColor: cssVar("--text-2") }, horzLine: { color: border, labelBackgroundColor: cssVar("--text-2") } },
    });
    cS?.applyOptions({ upColor: up, downColor: down, wickUpColor: up, wickDownColor: down });
    lineSeries.forEach(({ s, colorVar }) => s.applyOptions({ color: cssVar(colorVar) }));
    eqS.applyOptions({ color: acc });
    bhS.applyOptions({ color: t3 });
    ddS.applyOptions({
      topLineColor: "rgba(0,0,0,0)", topFillColor1: "rgba(0,0,0,0)", topFillColor2: "rgba(0,0,0,0)",
      bottomLineColor: alpha(down, 0.9), bottomFillColor1: alpha(down, 0.12), bottomFillColor2: alpha(down, 0.4),
    });
    markers();
  }
  applyTheme();

  // ---- 图例（十字光标读数） ----
  const eqTimes = eqData.map((d) => d.time);
  function legendAt(idx) {
    const tm = times[Math.max(0, Math.min(times.length - 1, idx))];
    const ei = floorIdx(eqTimes, tm);
    const ev = ei >= 0 ? eqData[ei].value : null;
    const bi = floorIdx(bhData, tm, (d) => d.time);
    const bv = bi >= 0 ? bhData[bi].value : null;
    const dv = ei >= 0 ? ddData[ei].value : null;
    let price = "";
    if (multi) {
      price = lineSets.map((l) => {
        const i = floorIdx(l.times, tm);
        return `<span><i class="legend-dot" style="background:var(${l.colorVar})"></i> ${l.symbol.replace("USDT", "")} <b>${i >= 0 ? "×" + fmtNum(l.data[i].value, 2) : "—"}</b></span>`;
      }).join("");
    } else {
      const c = candles[floorIdx(times, tm)];
      const chg = (c.close / c.open - 1) * 100;
      price = `<span>${t("chart.o")} <b>${priceFmt(c.open)}</b> ${t("chart.h")} <b>${priceFmt(c.high)}</b> ${t("chart.l")} <b>${priceFmt(c.low)}</b> ${t("chart.c")} <b class="${chg >= 0 ? "up" : "down"}">${priceFmt(c.close)}</b></span>`;
    }
    legend.innerHTML = `<span>${fmtTime(tm)}</span>${price}
      <span>${t("chart.eq")} <b>${fmtMoney(ev)}</b></span><span>${t("chart.holdShort")} <b>${fmtMoney(bv)}</b></span><span>${t("chart.drawdown")} <b class="down">${dv == null ? "—" : fmtPct(dv, 1)}</b></span>`;
    legend.appendChild(markerTag);
  }
  legendAt(times.length - 1);
  chart.subscribeCrosshairMove((p) => {
    if (p.time == null) { legendAt(times.length - 1); return; }
    legendAt(floorIdx(times, p.time));
  });

  // ---- 分层标签 / 分隔线 / 选择层尺寸 ----
  const ts = chart.timeScale();
  let fitted = false;
  function layout() {
    const H = host.clientHeight, axisH = ts.height() || 26, paneH = H - axisH;
    // autoSize 的首帧宽度为 0 时 fitContent 无效，等真正有尺寸后再铺满全区间
    if (!fitted && host.clientWidth > 0) { fitted = true; ts.fitContent(); }
    const rightW = chart.priceScale("right").width() || 60;
    const put = (sel, frac, dy = 0) => { const el = wrap.querySelector(sel); if (el) el.style.top = `${Math.round(paneH * frac + dy)}px`; };
    put('[data-sep="eq"]', 0.615);
    put('[data-pane="eq"]', 0.615, 3);
    put('[data-sep="dd"]', 0.885);
    put('[data-pane="dd"]', 0.885, 3);
    wrap.querySelectorAll(".pane-sep").forEach((el) => (el.style.right = `${rightW}px`));
    wrap.querySelectorAll(".pane-label").forEach((el) => (el.style.right = `${rightW + 8}px`));
    layer.style.right = `${rightW}px`;
    layer.style.bottom = `${axisH}px`;
    positionBand();
  }
  const ro = new ResizeObserver(() => requestAnimationFrame(layout));
  ro.observe(host);

  // ---- 框选区间（sel 存的是时间轴下标） ----
  let sel = null;
  const clampIdx = (l) => Math.max(0, Math.min(times.length - 1, Math.round(l)));
  function positionBand(tmp) {
    const s = tmp || sel;
    if (!s) { band.hidden = true; return; }
    const x1 = ts.logicalToCoordinate(s.from), x2 = ts.logicalToCoordinate(s.to);
    if (x1 == null || x2 == null) { band.hidden = true; return; }
    const w = layer.clientWidth;
    const l = Math.max(0, Math.min(x1, x2)), r = Math.min(w, Math.max(x1, x2));
    if (r <= 0 || l >= w) { band.hidden = true; return; }
    band.hidden = false;
    band.style.left = `${l}px`;
    band.style.width = `${Math.max(2, r - l)}px`;
  }

  // 容器变宽/变窄（专注模式、拖动面板）时保持原来看的那段时间，而不是保持柱宽把左边留空
  let lastRange = null, lastW = 0;
  ts.subscribeVisibleLogicalRangeChange((lr) => {
    const w = host.clientWidth;
    if (lr && lastRange && lastW && w !== lastW) { lastW = w; ts.setVisibleLogicalRange(lastRange); return; }
    lastW = w;
    lastRange = lr;
    positionBand();
    if (!lr || !cS) return;
    const nowDense = lr.to - lr.from > MARKER_MAX_BARS;
    if (nowDense !== dense) { dense = nowDense; markers(); }
    markerTag.textContent = dense ? `· ${t("chart.zoomForMarkers")}` : "";
  });

  let drag = null, hint = null;
  layer.addEventListener("pointerdown", (e) => {
    if (!layer.classList.contains("active")) return;
    layer.setPointerCapture(e.pointerId);
    drag = { start: clampIdx(ts.coordinateToLogical(e.offsetX) ?? 0) };
  });
  layer.addEventListener("pointermove", (e) => {
    if (!drag) return;
    positionBand({ from: drag.start, to: clampIdx(ts.coordinateToLogical(e.offsetX) ?? 0) });
  });
  layer.addEventListener("pointerup", (e) => {
    if (!drag) return;
    const end = clampIdx(ts.coordinateToLogical(e.offsetX) ?? 0);
    const a = Math.min(drag.start, end), b = Math.max(drag.start, end);
    drag = null;
    if (b - a < 2) { positionBand(); return; }
    sel = { from: a, to: b };
    positionBand();
    onSelect?.(times[a], times[b]);
  });

  function setSelectMode(on) {
    layer.classList.toggle("active", on);
    if (on && !hint) {
      hint = document.createElement("div");
      hint.className = "sel-hint";
      hint.textContent = t("chart.dragHint");
      layer.appendChild(hint);
    } else if (!on && hint) { hint.remove(); hint = null; }
  }

  function setSelection(from, to, { zoom = true } = {}) {
    const a = Math.max(0, floorIdx(times, from)), b = Math.max(0, floorIdx(times, to));
    sel = { from: Math.min(a, b), to: Math.max(a, b) };
    if (zoom) {
      const pad = Math.max(10, Math.round((sel.to - sel.from) * 0.08));
      ts.setVisibleLogicalRange({ from: sel.from - pad, to: sel.to + pad });
    }
    positionBand();
  }

  function focusTrade(i) {
    focusIdx = i;
    markers();
    const tr = trades[i];
    if (!tr) return;
    const a = floorIdx(times, parseTime(tr.entry_time)), b = floorIdx(times, parseTime(tr.exit_time) ?? parseTime(tr.entry_time));
    if (a < 0) return;
    const pad = Math.max(30, Math.max(b - a, 1) * 1.2);
    ts.setVisibleLogicalRange({ from: a - pad, to: b + pad });
  }

  function setLog(on) {
    const mode = on ? LWC.PriceScaleMode.Logarithmic : LWC.PriceScaleMode.Normal;
    chart.priceScale("right").applyOptions({ mode });
    chart.priceScale("eq").applyOptions({ mode });
    wrap.querySelector(".scale-tag").textContent = on ? `· ${t("chart.logScale")}` : "";
  }
  setLog(true);

  const onTheme = () => applyTheme();
  window.addEventListener("qtbs:theme", onTheme);
  let disposed = false;

  return {
    range: () => ({ from: times[0], to: times[times.length - 1] }),
    setSelectMode, setSelection, focusTrade, setLog,
    clearSelection() { sel = null; positionBand(); },
    fit: () => ts.fitContent(),
    destroy() {
      if (disposed) return;   // 可重复调用：图表库对已移除的图再 remove 会抛错
      disposed = true;
      ro.disconnect(); window.removeEventListener("qtbs:theme", onTheme); chart.remove();
    },
  };
}

/** 回测记录对比图：多条净值倍数曲线（对数坐标） */
export function createCompareChart(host, series) {
  if (!LWC) { host.innerHTML = noLib(); return null; }
  const chart = LWC.createChart(host, {
    autoSize: true,
    layout: { fontFamily: getComputedStyle(document.body).fontFamily, fontSize: 11 },
    rightPriceScale: { borderVisible: false, mode: LWC.PriceScaleMode.Logarithmic },
    timeScale: { borderVisible: false, minBarSpacing: 0.01 },
    localization: { locale: chartLocale(), timeFormatter: (s) => fmtTime(s), priceFormatter: (p) => "×" + fmtNum(p, p >= 100 ? 0 : 2) },
  });
  const lines = series.map((s) => {
    const l = chart.addLineSeries({ lineWidth: 2, priceLineVisible: false, lastValueVisible: true });
    l.setData(s.data);
    return { l, colorVar: s.colorVar };
  });
  function applyTheme() {
    const grid = cssVar("--chart-grid");
    chart.applyOptions({
      layout: { background: { type: "solid", color: cssVar("--surface") }, textColor: cssVar("--text-3") },
      grid: { vertLines: { color: grid }, horzLines: { color: grid } },
    });
    lines.forEach(({ l, colorVar }) => l.applyOptions({ color: cssVar(colorVar) }));
  }
  applyTheme();
  const ro = new ResizeObserver(() => chart.timeScale().fitContent());
  ro.observe(host);
  window.addEventListener("qtbs:theme", applyTheme);
  let disposed = false;
  return { destroy() { if (disposed) return; disposed = true; ro.disconnect(); window.removeEventListener("qtbs:theme", applyTheme); chart.remove(); } };
}
