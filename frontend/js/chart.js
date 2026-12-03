// 报告主图：价格 / 策略权益 vs 买入持有 / 回撤，三个分格共用一条时间轴（天然联动）。
// 单标的画 K 线 + 买卖点；多标的组合画各标的归一化收盘价（起点 = 1）。
// 用 lightweight-charts 5.x 的分格（pane）：每格有自己的价格轴，刻度只占本格高度，
// 十字光标的读数也跟着所在的格（4.x 只能把三层叠在一条价格轴上，价格刻度会贯穿全图）。
import { cssVar, alpha } from "./theme.js";
import { fmtTime, fmtNum, fmtMoney, fmtPct, fmtMult, parseTime } from "./format.js";
import { t, getLang } from "./i18n.js";

// 图表坐标刻度的语言（阿拉伯语保留拉丁数字，与界面其他数字一致）
const chartLocale = () => ({ zh: "zh-CN", en: "en-US", ko: "ko-KR", ja: "ja-JP", ru: "ru-RU", ar: "ar-u-nu-latn" }[getLang()] || "en-US");

const LWC = window.LightweightCharts;
const noLib = () => `<div class="empty">${t("chart.noLib")}</div>`;
const LINE_COLORS = ["--c1", "--c2", "--c3", "--c4"];

// 各分格的高度比例，以及格内的上下留白（占本格高度的比例）
const STRETCH = { price: 6, eq: 3, dd: 1.8 };
const MARGINS = {
  price: { top: 0.08, bottom: 0.04 },
  eq: { top: 0.2, bottom: 0.06 },
  dd: { top: 0.2, bottom: 0.04 },
};

function priceFmt(p) {
  const a = Math.abs(p);
  if (a >= 1e4) return Math.round(p).toLocaleString("en-US");
  if (a >= 1) return p.toFixed(2);
  return p.toPrecision(4);
}
// formatter 用于十字光标读数（精确）；ticks 收到整列刻度值，返回坐标轴上显示的文字（简短）
const fmt = (formatter, ticks, minMove = 0.01) => ({ type: "custom", formatter, minMove, tickmarksFormatter: ticks });
// 小数位取「让每个刻度文字都不重复」的最少位数：放大后刻度间距变小，固定 0 位会出现 −3% −3% −4%
function distinct(ps, f) {
  for (let d = 0; d <= 3; d++) {
    const out = ps.map((p) => f(p, d));
    if (new Set(out).size === out.length) return out;
  }
  return ps.map((p) => f(p, 3));
}
// 去掉小数末尾的 0：4.00万 → 4万，2.50万 → 2.5万（只动最后一个数字段，单位保留）
const trimZeros = (s) => s.replace(/(\.\d*?[1-9])0+(?=\D*$)|\.0+(?=\D*$)/, "$1");
const tickPrice = (ps) => ps.map((p) => (Math.abs(p) >= 1000 ? Math.round(p).toLocaleString("en-US") : priceFmt(p)));
const moneyFmt = (p) => fmtMoney(p);                                         // 权益：与图例一致（大数用 万 / K 等单位）
const tickMoney = (ps) => distinct(ps, (p, d) => trimZeros(fmtMoney(p, d))); // 刻度：4万 而不是 4.00万
const ddFmt = (p) => fmtPct(p, 1, false);                                    // 回撤：−32.1%
const tickDd = (ps) => distinct(ps, (p, d) => fmtPct(p, d, false));          // 刻度：−30%，放大后 −2.5%
const multFmt = (p) => "×" + fmtNum(p, 2);                                   // 组合：各标的归一化走势
const tickMult = (ps) => distinct(ps, (p, d) => "×" + fmtNum(p, Math.max(2, d)));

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
 *   bars：单标的 K 线 [[t,o,h,l,c,v]]；lines：多标的（组合）各自的 K 线。
 *   两者都没有数据时只画权益和回撤两格（买卖点标在权益线上），时间轴取权益的时间点。
 */
export function createRunChart(wrap, { bars, lines, equity, drawdown, drawdownLabel, trades, initialCash, onSelect }) {
  if (!LWC) { wrap.innerHTML = noLib(); return null; }

  // ---- 数据 ----
  const t0 = equity.length ? equity[0][0] : -Infinity;
  const t1 = equity.length ? equity[equity.length - 1][0] : Infinity;
  const inRange = (b) => b[0] >= t0 && b[0] <= t1;

  let candles = [], lineSets = [];
  if (Array.isArray(lines) && lines.length) {
    lineSets = lines.map((l, i) => {
      const b = (l.bars || []).filter(inRange);
      const base = b.length ? b[0][1] || b[0][4] : 1;
      return { symbol: l.symbol, colorVar: LINE_COLORS[i % LINE_COLORS.length], bars: b,
        data: b.map((x) => ({ time: x[0], value: x[4] / base })), times: b.map((x) => x[0]) };
    }).filter((l) => l.bars.length);
  } else {
    const kb = (bars || []).filter(inRange);
    candles = kb.map((b) => ({ time: b[0], open: b[1], high: b[2], low: b[3], close: b[4] }));
  }
  const multi = lineSets.length > 0;
  const hasPrice = multi || candles.length > 0;
  const PANE = hasPrice ? { price: 0, eq: 1, dd: 2 } : { eq: 0, dd: 1 };
  const times = multi ? [...new Set(lineSets.flatMap((l) => l.times))].sort((a, b) => a - b)
    : hasPrice ? candles.map((c) => c.time) : equity.map((e) => e[0]);
  if (!times.length) { wrap.innerHTML = `<div class="empty">${t("chart.noBars")}</div>`; return null; }

  wrap.innerHTML = `
    <div class="chart-host"></div>
    <div class="chart-legend"></div>
    <div class="pane-label" data-pane="eq"><span><i style="border-color:var(--accent)"></i>${t("chart.equity")}</span>${hasPrice ? `<span><i style="border-color:var(--text-3);border-top-style:dashed"></i>${multi ? t("kpi.ewHold") : t("kpi.hold")}</span>` : ""}<span class="scale-tag"></span>${hasPrice ? `<span class="eq-ratio" title="${t("chart.vsHoldTip")}"></span>` : ""}</div>
    <div class="pane-label" data-pane="dd">${drawdownLabel || t("chart.drawdown")}</div>
    <div class="sel-layer"><div class="sel-band" hidden></div></div>`;
  const host = wrap.querySelector(".chart-host");
  const legend = wrap.querySelector(".chart-legend");
  const layer = wrap.querySelector(".sel-layer");
  const band = wrap.querySelector(".sel-band");
  const ratioEl = wrap.querySelector(".eq-ratio");
  const markerTag = document.createElement("span");
  markerTag.className = "muted";

  // 买入持有：单标的 = 首根开盘买入；组合 = 各标的归一化收盘价的等权平均
  const bhData = [];
  if (multi) {
    for (const [tm] of equity) {
      const vals = lineSets.map((l) => { const i = floorIdx(l.times, tm); return i >= 0 ? l.data[i].value : null; }).filter((v) => v != null);
      if (vals.length) bhData.push({ time: tm, value: initialCash * vals.reduce((a, x) => a + x, 0) / vals.length });
    }
  } else if (hasPrice) {
    const closeAt = new Map(candles.map((c) => [c.time, c.close]));
    const base = candles[0].open || candles[0].close;
    for (const [tm] of equity) if (closeAt.has(tm)) bhData.push({ time: tm, value: initialCash * closeAt.get(tm) / base });
  }
  const eqData = equity.map(([tm, v]) => ({ time: tm, value: v }));
  let peak = initialCash;
  const ddData = drawdown?.length ? drawdown.map(([time, value]) => ({ time, value }))
    : equity.map(([tm, v]) => { peak = Math.max(peak, v); return { time: tm, value: peak > 0 ? (v / peak - 1) * 100 : 0 }; });
  const snap = (tm) => { const i = floorIdx(times, tm); return i >= 0 ? times[i] : null; };

  // ---- 图表：每个分格一条右侧价格轴 ----
  const chart = LWC.createChart(host, {
    autoSize: true,
    // 分格高度不开放拖动：格标签按分格高度定位，拖动后没有事件可以跟着改
    layout: { fontFamily: getComputedStyle(document.body).fontFamily, fontSize: 11, panes: { enableResize: false } },
    rightPriceScale: { borderVisible: false },
    // 默认 minBarSpacing=0.5px 时上万根 K 线塞不进一屏，fitContent 只能显示最后一段
    timeScale: { borderVisible: false, timeVisible: true, secondsVisible: false, rightOffset: 6, minBarSpacing: 0.01 },
    crosshair: { mode: LWC.CrosshairMode.Normal },
    localization: { locale: chartLocale(), timeFormatter: (s) => fmtTime(s) },
  });
  let cS = null;
  const lineSeries = [];
  if (multi) {
    for (const l of lineSets) {
      const s = chart.addSeries(LWC.LineSeries, { lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false, priceFormat: fmt(multFmt, tickMult, 0.0001) }, PANE.price);
      s.setData(l.data);
      lineSeries.push({ s, colorVar: l.colorVar });
    }
  } else if (hasPrice) {
    cS = chart.addSeries(LWC.CandlestickSeries, { borderVisible: false, priceLineVisible: false, priceFormat: fmt(priceFmt, tickPrice, 1e-8) }, PANE.price);
    cS.setData(candles);
  }
  const eqS = chart.addSeries(LWC.LineSeries, { lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerRadius: 3, priceFormat: fmt(moneyFmt, tickMoney) }, PANE.eq);
  const bhS = hasPrice ? chart.addSeries(LWC.LineSeries, { lineWidth: 1, lineStyle: LWC.LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, priceFormat: fmt(moneyFmt, tickMoney) }, PANE.eq) : null;
  const ddS = chart.addSeries(LWC.BaselineSeries, { baseValue: { type: "price", price: 0 }, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, priceFormat: fmt(ddFmt, tickDd) }, PANE.dd);
  eqS.setData(eqData);
  bhS?.setData(bhData);
  ddS.setData(ddData);

  const priceS = cS || lineSeries[0]?.s || null;
  priceS?.priceScale().applyOptions({ scaleMargins: MARGINS.price, mode: LWC.PriceScaleMode.Logarithmic });
  eqS.priceScale().applyOptions({ scaleMargins: MARGINS.eq, mode: LWC.PriceScaleMode.Logarithmic });
  ddS.priceScale().applyOptions({ scaleMargins: MARGINS.dd });
  const panes = chart.panes();
  if (hasPrice) panes[PANE.price].setStretchFactor(STRETCH.price);
  panes[PANE.eq].setStretchFactor(STRETCH.eq);
  panes[PANE.dd].setStretchFactor(STRETCH.dd);

  // ---- 单独查看某几格：关掉的格压到几乎没有高度、隐藏其中的线（分格本身不删，打开时原样恢复）。
  // 价格轴不能关：图表库按第一格的右轴决定整张图有没有右轴，其他格的轴被关掉后排版时会抛
  // 「Value is null」，分格高度就停在出错前的样子（关回撤后再开 K 线，K 线格一直被压扁）。
  // 压扁的格只有 2px，轴上本来也画不出刻度。
  const paneSeries = { price: cS ? [cS] : lineSeries.map((l) => l.s), eq: [eqS, bhS].filter(Boolean), dd: [ddS] };
  const paneKeys = Object.keys(PANE);
  let paneVis = Object.fromEntries(paneKeys.map((k) => [k, true]));
  function setPanes(vis) {
    paneVis = Object.fromEntries(paneKeys.map((k) => [k, vis?.[k] !== false]));
    if (!paneKeys.some((k) => paneVis[k])) paneVis[paneKeys[0]] = true;
    const ps = chart.panes();
    for (const k of paneKeys) {
      const on = paneVis[k];
      ps[PANE[k]].setStretchFactor(on ? STRETCH[k] : 0.0001);
      paneSeries[k].forEach((s) => s.applyOptions({ visible: on }));
      wrap.querySelector(`[data-pane="${k}"]`)?.toggleAttribute("hidden", !on);
    }
    // 图表库下一帧才按新比例重排分格，标签位置要等它排完再量
    requestAnimationFrame(() => requestAnimationFrame(layout));
  }

  // ---- 买卖点（单标的画在 K 线上，没有 K 线时画在权益线上；组合不画）：
  // 全景时几百个点会糊成一片，可见点数超过阈值就只画聚焦的那一笔 ----
  const markS = trades.length ? cS || (hasPrice ? null : eqS) : null;
  const markApi = markS ? LWC.createSeriesMarkers(markS, []) : null;
  let focusIdx = null;
  const MARKER_MAX_BARS = 1600;
  let dense = true;
  let highlight = null;   // 标出最大回撤区间时：这段时间里持有过的交易，缩放到全景也照样画买卖点
  function markers() {
    if (!markApi) return;
    const up = cssVar("--up"), down = cssVar("--down"), acc = cssVar("--accent");
    if (dense && !highlight && (focusIdx == null || focusIdx < 0)) { markApi.setMarkers([]); return; }
    const ms = [];
    trades.forEach((tr, i) => {
      if (highlight ? !highlight.has(i) && i !== focusIdx : dense && i !== focusIdx) return;
      const et = snap(parseTime(tr.entry_time)), xt = snap(parseTime(tr.exit_time));
      const long = tr.side !== "short";
      const f = i === focusIdx;
      const pnl = tr.net_pnl ?? tr.pnl ?? 0;
      if (et != null) ms.push({ time: et, position: long ? "belowBar" : "aboveBar", shape: long ? "arrowUp" : "arrowDown", color: f ? acc : long ? up : down, size: f ? 2 : 1, text: f ? `#${i + 1} ${t(long ? "chart.openLong" : "chart.openShort")}` : "" });
      if (xt != null) ms.push({ time: xt, position: long ? "aboveBar" : "belowBar", shape: "circle", color: f ? acc : pnl >= 0 ? up : down, size: f ? 1.5 : 0.6, text: f ? `${t("chart.close")} ${fmtPct(tr.net_pnl_pct ?? tr.pnl_pct, 1)}` : "" });
    });
    ms.sort((a, b) => a.time - b.time);
    markApi.setMarkers(ms);
  }

  function applyTheme() {
    const surface = cssVar("--surface"), t3 = cssVar("--text-3"), grid = cssVar("--chart-grid");
    const up = cssVar("--up"), down = cssVar("--down"), acc = cssVar("--accent"), border = cssVar("--border-strong");
    chart.applyOptions({
      layout: { background: { type: "solid", color: surface }, textColor: t3,
        panes: { separatorColor: cssVar("--border"), separatorHoverColor: alpha(acc, 0.2) } },
      grid: { vertLines: { color: grid }, horzLines: { color: grid } },
      crosshair: { vertLine: { color: border, labelBackgroundColor: cssVar("--text-2") }, horzLine: { color: border, labelBackgroundColor: cssVar("--text-2") } },
    });
    cS?.applyOptions({ upColor: up, downColor: down, wickUpColor: up, wickDownColor: down });
    lineSeries.forEach(({ s, colorVar }) => s.applyOptions({ color: cssVar(colorVar) }));
    eqS.applyOptions({ color: acc });
    bhS?.applyOptions({ color: t3 });
    ddS.applyOptions({
      topLineColor: "rgba(0,0,0,0)", topFillColor1: "rgba(0,0,0,0)", topFillColor2: "rgba(0,0,0,0)",
      bottomLineColor: alpha(down, 0.9), bottomFillColor1: alpha(down, 0.12), bottomFillColor2: alpha(down, 0.4),
    });
    markers();
  }
  applyTheme();

  // ---- 图例（十字光标读数） ----
  const eqTimes = eqData.map((d) => d.time);
  const ddTimes = ddData.map((d) => d.time);
  function legendAt(idx) {
    const tm = times[Math.max(0, Math.min(times.length - 1, idx))];
    const ei = floorIdx(eqTimes, tm);
    const ev = ei >= 0 ? eqData[ei].value : null;
    const bi = floorIdx(bhData, tm, (d) => d.time);
    const bv = bi >= 0 ? bhData[bi].value : null;
    const di = floorIdx(ddTimes, tm);
    const dv = di >= 0 ? ddData[di].value : null;
    let price = "";
    if (multi) {
      price = lineSets.map((l) => {
        const i = floorIdx(l.times, tm);
        return `<span><i class="legend-dot" style="background:var(${l.colorVar})"></i> ${l.symbol.replace("USDT", "")} <b>${i >= 0 ? "×" + fmtNum(l.data[i].value, 2) : "—"}</b></span>`;
      }).join("");
    } else if (hasPrice) {
      const c = candles[floorIdx(times, tm)];
      const chg = (c.close / c.open - 1) * 100;
      price = `<span>${t("chart.o")} <b>${priceFmt(c.open)}</b> ${t("chart.h")} <b>${priceFmt(c.high)}</b> ${t("chart.l")} <b>${priceFmt(c.low)}</b> ${t("chart.c")} <b class="${chg >= 0 ? "up" : "down"}">${priceFmt(c.close)}</b></span>`;
    }
    const hold = hasPrice ? `<span>${t("chart.holdShort")} <b>${fmtMoney(bv)}</b></span>` : "";
    legend.innerHTML = `<span>${fmtTime(tm)}</span>${price}
      <span>${t("chart.eq")} <b>${fmtMoney(ev)}</b></span>${hold}<span>${drawdownLabel || t("chart.drawdown")} <b class="down">${dv == null ? "—" : fmtPct(dv, 1)}</b></span>`;
    legend.appendChild(markerTag);
    // 权益格里标出两条线此刻的差距：策略权益是持有的几倍、高出 / 落后多少
    if (ratioEl) {
      const k = Number.isFinite(ev) && Number.isFinite(bv) && bv > 0 ? ev / bv : null;
      ratioEl.innerHTML = k == null ? "" : `${t("chart.vsHold")} <b class="${k >= 1 ? "up" : "down"}">${fmtMult(k)}</b> <span>${fmtPct((k - 1) * 100, k >= 10 ? 0 : 1)}</span>`;
    }
  }
  legendAt(times.length - 1);
  chart.subscribeCrosshairMove((p) => {
    if (p.time == null) { legendAt(times.length - 1); return; }
    legendAt(floorIdx(times, p.time));
  });

  // ---- 分格标签 / 选择层尺寸（按各分格的实际高度定位） ----
  const ts = chart.timeScale();
  let fitted = false;
  function layout() {
    // autoSize 的首帧宽度为 0 时 fitContent 无效，等真正有尺寸后再铺满全区间
    if (!fitted && host.clientWidth > 0) { fitted = true; ts.fitContent(); }
    const axisH = ts.height() || 26;
    const rightW = eqS.priceScale().width() || 60;
    const hs = chart.panes().map((p) => p.getHeight());
    const paneTop = (i) => hs.slice(0, i).reduce((a, h) => a + h + 1, 0);   // 分隔线 1px
    const put = (sel, y) => { const el = wrap.querySelector(sel); if (el) el.style.top = `${Math.round(y)}px`; };
    // 最上面一格（没有 K 线、或 K 线格被关掉时）的标签放到十字光标读数那一行下面，免得叠在一起
    const belowLegend = legend.offsetTop + legend.offsetHeight + 4;
    const labelTop = (k) => Math.max(paneTop(PANE[k]) + 4, paneTop(PANE[k]) < belowLegend ? belowLegend : 0);
    put('[data-pane="eq"]', labelTop("eq"));
    put('[data-pane="dd"]', labelTop("dd"));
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
    if (!lr || !markApi) return;
    const nowDense = lr.to - lr.from > MARKER_MAX_BARS;
    if (nowDense !== dense) { dense = nowDense; markers(); }
    markerTag.textContent = dense && !highlight ? `· ${t("chart.zoomForMarkers")}` : "";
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

  function setSelection(from, to, { zoom = true, kind = null } = {}) {
    const a = Math.max(0, floorIdx(times, from)), b = Math.max(0, floorIdx(times, to));
    sel = { from: Math.min(a, b), to: Math.max(a, b) };
    band.classList.toggle("dd", kind === "mdd");
    if (zoom) {
      const pad = Math.max(10, Math.round((sel.to - sel.from) * 0.08));
      ts.setVisibleLogicalRange({ from: sel.from - pad, to: sel.to + pad });
    }
    positionBand();
  }

  // ---- 最大回撤区间：权益线上标峰值、谷底、回到峰值，峰值权益画一条虚线；区间内持有过的交易画买卖点 ----
  // 标记挂在权益线上（没有 K 线、买卖点已经占了权益线时挂到回撤格），时间对齐到权益曲线上最近的点
  const ddMarkS = markS === eqS ? ddS : eqS;
  const ddMarkApi = LWC.createSeriesMarkers(ddMarkS, []);
  let ddLine = null;
  function markDrawdown(win) {
    if (ddLine) { eqS.removePriceLine(ddLine); ddLine = null; }
    highlight = win?.trades ? new Set(win.trades) : null;
    markers();
    if (!win) { ddMarkApi.setMarkers([]); return; }
    const up = cssVar("--up"), down = cssVar("--down");
    const at = (tm) => { const i = floorIdx(eqTimes, tm); return i >= 0 ? eqTimes[i] : null; };
    const ms = [
      { time: at(win.from), position: "aboveBar", shape: "arrowDown", color: down, text: t("chart.ddPeak") },
      { time: at(win.to), position: "belowBar", shape: "arrowUp", color: down, text: `${t("chart.ddTrough")} ${fmtPct(win.pct, 1)}` },
    ];
    if (win.recovered != null) ms.push({ time: at(win.recovered), position: "aboveBar", shape: "circle", color: up, text: t("chart.ddRecover") });
    ddMarkApi.setMarkers(ms.filter((x) => x.time != null).sort((a, b) => a.time - b.time));
    if (isFinite(win.peakEq)) {
      ddLine = eqS.createPriceLine({ price: win.peakEq, color: alpha(down, 0.7), lineWidth: 1, lineStyle: LWC.LineStyle.Dashed, axisLabelVisible: true, title: t("chart.ddPeak") });
    }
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
    priceS?.priceScale().applyOptions({ mode });
    eqS.priceScale().applyOptions({ mode });
    wrap.querySelector(".scale-tag").textContent = on ? `· ${t("chart.logScale")}` : "";
  }
  setLog(true);

  const onTheme = () => applyTheme();
  window.addEventListener("qtbs:theme", onTheme);
  let disposed = false;

  return {
    range: () => ({ from: times[0], to: times[times.length - 1] }),
    setSelectMode, setSelection, focusTrade, setLog, markDrawdown, setPanes,
    panes: () => paneKeys.slice(),
    clearSelection() { sel = null; band.classList.remove("dd"); positionBand(); },
    fit: () => ts.fitContent(),
    destroy() {
      if (disposed) return;   // 可重复调用：图表库对已移除的图再 remove 会抛错
      disposed = true;
      ro.disconnect(); window.removeEventListener("qtbs:theme", onTheme); chart.remove();
    },
  };
}

/** 回测记录对比图：多条净值倍数曲线（对数坐标） */
export function createCompareChart(host, series, { log = true } = {}) {
  if (!LWC) { host.innerHTML = noLib(); return null; }
  const chart = LWC.createChart(host, {
    autoSize: true,
    layout: { fontFamily: getComputedStyle(document.body).fontFamily, fontSize: 11 },
    rightPriceScale: { borderVisible: false, mode: log ? LWC.PriceScaleMode.Logarithmic : LWC.PriceScaleMode.Normal },
    timeScale: { borderVisible: false, minBarSpacing: 0.01 },
    localization: { locale: chartLocale(), timeFormatter: (s) => fmtTime(s), priceFormatter: (p) => "×" + fmtNum(p, p >= 100 ? 0 : 2) },
  });
  const lines = series.map((s) => {
    const l = chart.addSeries(LWC.LineSeries, { lineWidth: 2, priceLineVisible: false, lastValueVisible: true });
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
