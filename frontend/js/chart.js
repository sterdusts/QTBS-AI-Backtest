// 报告主图：价格 / 策略权益 vs 买入持有 / 回撤，三个分格共用一条时间轴（天然联动）。
// 单标的画 K 线 + 买卖点；多标的组合画各标的归一化收盘价（起点 = 1）。
// 用 lightweight-charts 5.x 的分格（pane）：每格有自己的价格轴，刻度只占本格高度，
// 十字光标的读数也跟着所在的格（4.x 只能把三层叠在一条价格轴上，价格刻度会贯穿全图）。
import { cssVar, alpha } from "./theme.js";
import { fmtTime, fmtNum, fmtMoney, fmtPct, fmtMult, parseTime, esc } from "./format.js";
import { t, getLang } from "./i18n.js";

// 图表坐标刻度的语言（阿拉伯语保留拉丁数字，与界面其他数字一致）
const chartLocale = () => ({ zh: "zh-CN", en: "en-US", ko: "ko-KR", ja: "ja-JP", ru: "ru-RU", ar: "ar-u-nu-latn" }[getLang()] || "en-US");

const LWC = window.LightweightCharts;
const noLib = () => `<div class="empty">${t("chart.noLib")}</div>`;
const LINE_COLORS = ["--c1", "--c2", "--c3", "--c4"];

// 各分格的高度比例，以及格内的上下留白（占本格高度的比例）
const STRETCH = { price: 6, exp: 2.8, eq: 3, dd: 1.8 };
const MARGINS = {
  price: { top: 0.08, bottom: 0.04 },
  exp: { top: 0.22, bottom: 0.08 },
  eq: { top: 0.2, bottom: 0.06 },
  dd: { top: 0.2, bottom: 0.04 },
};

// 不透明的混色：仓位格按层叠画面积，半透明会让下面一层的颜色透上来
function toRgb(c) {
  const s = String(c || "").trim();
  if (s.startsWith("#")) {
    let h = s.slice(1);
    if (h.length === 3) h = h.split("").map((x) => x + x).join("");
    const n = parseInt(h.slice(0, 6), 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }
  const m = s.match(/rgba?\(([^)]+)\)/);
  return m ? m[1].split(",").slice(0, 3).map((x) => parseFloat(x)) : [128, 128, 128];
}
function mix(color, base, w) {
  const a = toRgb(color), b = toRgb(base);
  return `rgb(${a.map((x, i) => Math.round(x * w + b[i] * (1 - w))).join(", ")})`;
}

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
const expFmt = (p) => fmtPct(p, 1, false);                                   // 仓位：占权益 %，空头为负
const tickExp = (ps) => distinct(ps, (p, d) => fmtPct(p, d, false));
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
export function createRunChart(wrap, { bars, lines, equity, drawdown, drawdownLabel, trades, initialCash, onSelect,
  benchmark, benchmarkLabel, deriveBenchmark = true, exposures, onCrosshair, heldUnknownTimes = [] }) {
  if (!LWC) { wrap.innerHTML = noLib(); return null; }

  // ---- 数据 ----
  const t0 = equity.length ? equity[0][0] : -Infinity;
  const t1 = equity.length ? equity[equity.length - 1][0] : Infinity;
  const inRange = (b) => b[0] >= t0 && b[0] <= t1;

  let candles = [], lineSets = [];
  if (Array.isArray(lines) && lines.length) {
    lineSets = lines.map((l, i) => {
      const b = (l.bars || []).filter(inRange);
      const prices = l.closes?.filter(inRange) ?? b.map(x => [x[0], x[4]]);
      const base = (l.closes ? prices[0]?.[1] : b[0]?.[1]) || 1;
      return { symbol: l.symbol, colorVar: LINE_COLORS[i % LINE_COLORS.length], closeOnly: Boolean(l.closes),
        data: prices.map(([time, value]) => ({ time, value: value / base })), times: prices.map(x => x[0]) };
    }).filter(l => l.data.length);
  } else {
    const kb = (bars || []).filter(inRange);
    candles = kb.map((b) => ({ time: b[0], open: b[1], high: b[2], low: b[3], close: b[4] }));
  }
  const multi = lineSets.length > 0;
  const hasPrice = multi || candles.length > 0;
  const allUsdt = multi && lineSets.every((l) => /.USDT$/.test(l.symbol));

  // 组合的实际仓位（占权益 %）：多头从 0 往上叠、空头从 0 往下叠，颜色和走势格里同一标的的线一致
  const expSets = (exposures || []).map((x, i) => {
    const line = lineSets.find((l) => l.symbol === x.symbol);
    const pts = (x.data || []).filter(([tm, v]) => tm >= t0 && tm <= t1 && Number.isFinite(v));
    return { symbol: x.symbol, colorVar: line?.colorVar || LINE_COLORS[i % LINE_COLORS.length], map: new Map(pts) };
  }).filter((x) => x.map.size);
  const hasExp = expSets.length > 0;
  const expTimes = [...new Set(expSets.flatMap((x) => [...x.map.keys()]))].sort((a, b) => a - b);
  const posData = expSets.map(() => []), negData = expSets.map(() => []), netData = [];
  let anyShort = false;
  for (const tm of expTimes) {
    let up = 0, dn = 0;
    expSets.forEach((x, k) => {
      const v = x.map.get(tm) ?? 0;
      if (v > 0) up += v; else dn += v;
      posData[k].push({ time: tm, value: up });
      negData[k].push({ time: tm, value: dn });
    });
    if (dn < 0) anyShort = true;
    netData.push({ time: tm, value: up + dn });
  }

  const paneOrder = [hasPrice && "price", hasExp && "exp", "eq", "dd"].filter(Boolean);
  const PANE = Object.fromEntries(paneOrder.map((k, i) => [k, i]));
  // 有仓位格时走势格让出一些高度：组合里看的是相对走势，不是 K 线细节
  const stretch = { ...STRETCH, ...(hasExp ? { price: 4.2 } : {}) };
  const candleTimes = candles.map(c => c.time);
  const times = [...new Set([...lineSets.flatMap(l => l.times), ...candleTimes, ...expTimes,
    ...equity.map(e => e[0]), ...(drawdown || []).map(e => e[0]), ...(benchmark || []).map(e => e[0])])].sort((a, b) => a - b);
  const hasBenchmark = Boolean(benchmark?.length || deriveBenchmark && hasPrice);
  const holdName = benchmarkLabel || t(multi ? "kpi.ewHold" : "kpi.hold");
  let benchmarkName = holdName, benchKind = "hold";   // 权益格的对比线：默认买入持有，可以换成另一条策略（setBenchmark）
  if (!times.length) { wrap.innerHTML = `<div class="empty">${t("chart.noBars")}</div>`; return null; }

  wrap.innerHTML = `
    <div class="chart-host"></div>
    <div class="chart-legend"></div>
    <div class="pane-label" data-pane="eq"><span title="${t("chart.retTip")}"><i style="border-color:var(--accent)"></i>${t("chart.equity")}<b class="eq-ret"></b></span><span class="bench-name"${hasBenchmark ? "" : " hidden"}><i style="border-color:var(--text-3);border-top-style:dashed"></i><span>${esc(holdName)}</span><b class="bench-ret"></b></span><span class="scale-tag"></span><span class="eq-ratio" title="${t("chart.vsHoldTip")}"></span></div>
    <div class="pane-label" data-pane="dd">${drawdownLabel || t("chart.drawdown")}</div>
    ${hasExp ? `<div class="pane-label" data-pane="exp"><span>${t("chart.exposure")}</span><span class="exp-sum"></span></div>` : ""}
    <div class="sel-layer"><div class="sel-band" hidden></div></div>`;
  const host = wrap.querySelector(".chart-host");
  const legend = wrap.querySelector(".chart-legend");
  const layer = wrap.querySelector(".sel-layer");
  const band = wrap.querySelector(".sel-band");
  const ratioEl = wrap.querySelector(".eq-ratio");
  const eqRetEl = wrap.querySelector(".eq-ret"), benchRetEl = wrap.querySelector(".bench-ret");
  const expSumEl = wrap.querySelector(".exp-sum");
  const markerTag = document.createElement("span");
  markerTag.className = "muted";

  // 买入持有：单标的 = 首根开盘买入；组合 = 各标的归一化收盘价的等权平均
  let bhData = (benchmark || []).map(([time, value]) => ({ time, value }));
  if (deriveBenchmark && !bhData.length && multi) {
    for (const [tm] of equity) {
      const vals = lineSets.map(l => { const i = floorIdx(l.times, tm); return l.times[i] === tm ? l.data[i].value : null; });
      if (vals.every(Number.isFinite)) bhData.push({ time: tm, value: initialCash * vals.reduce((a, x) => a + x, 0) / vals.length });
    }
  } else if (deriveBenchmark && !bhData.length && candles.length) {
    const closeAt = new Map(candles.map((c) => [c.time, c.close]));
    const base = candles[0].open || candles[0].close;
    for (const [tm] of equity) if (closeAt.has(tm)) bhData.push({ time: tm, value: initialCash * closeAt.get(tm) / base });
  }
  const eqData = equity.map(([tm, v]) => ({ time: tm, value: v }));
  const equityStamps = new Set(equity.map(([time]) => time));
  const unknownHolding = new Set(heldUnknownTimes.filter(time => equityStamps.has(time)));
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
  // 仓位格（要在权益、回撤之前建：图表库按建系列的顺序追加分格，先建后面的格会把下标挤错）：每个标的一层面积（多头一层、有空头时再一层），按累计值画、从最外层往里叠，
  // 后加的盖在先加的上面，所以每层露出来的就是这个标的自己的那一段
  const expLayers = [];
  let netS = null;
  if (hasExp) {
    const withZero = (orig) => {
      const r = orig();
      if (!r) return r;
      return { ...r, priceRange: { minValue: Math.min(0, r.priceRange.minValue), maxValue: Math.max(0, r.priceRange.maxValue) } };
    };
    const opts = { baseValue: { type: "price", price: 0 }, lineWidth: 1, lineType: LWC.LineType.WithSteps, priceLineVisible: false,
      lastValueVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: withZero, priceFormat: fmt(expFmt, tickExp) };
    for (let k = expSets.length - 1; k >= 0; k--) {
      const s = chart.addSeries(LWC.BaselineSeries, opts, PANE.exp);
      s.setData(posData[k]);
      expLayers.push({ s, k, dir: 1 });
      if (anyShort) {
        const n = chart.addSeries(LWC.BaselineSeries, opts, PANE.exp);
        n.setData(negData[k]);
        expLayers.push({ s: n, k, dir: -1 });
      }
    }
    // 有空头时再画一条净敞口虚线：多空相抵后的方向一眼能看出来
    if (anyShort) {
      netS = chart.addSeries(LWC.LineSeries, { lineWidth: 1, lineStyle: LWC.LineStyle.Dashed, lineType: LWC.LineType.WithSteps,
        priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: withZero,
        priceFormat: fmt(expFmt, tickExp) }, PANE.exp);
      netS.setData(netData);
    }
    expLayers[0].s.priceScale().applyOptions({ scaleMargins: MARGINS.exp });
  }

  const eqS = chart.addSeries(LWC.LineSeries, { lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerRadius: 3, priceFormat: fmt(moneyFmt, tickMoney) }, PANE.eq);
  // 对比线总是建好（没有买入持有时先空着），换成另一条策略时直接换数据
  const bhS = chart.addSeries(LWC.LineSeries, { lineWidth: 1, lineStyle: LWC.LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, priceFormat: fmt(moneyFmt, tickMoney) }, PANE.eq);
  const ddS = chart.addSeries(LWC.BaselineSeries, { baseValue: { type: "price", price: 0 }, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, priceFormat: fmt(ddFmt, tickDd) }, PANE.dd);
  eqS.setData(eqData);
  bhS.setData(bhData);
  const holdData = bhData.slice();   // 换回「买入持有」时用
  ddS.setData(ddData);

  const priceS = cS || lineSeries[0]?.s || null;
  priceS?.priceScale().applyOptions({ scaleMargins: MARGINS.price, mode: LWC.PriceScaleMode.Logarithmic });
  eqS.priceScale().applyOptions({ scaleMargins: MARGINS.eq, mode: LWC.PriceScaleMode.Logarithmic });
  ddS.priceScale().applyOptions({ scaleMargins: MARGINS.dd });
  const panes = chart.panes();
  for (const k of paneOrder) panes[PANE[k]].setStretchFactor(stretch[k]);

  // ---- 单独查看某几格：关掉的格压到几乎没有高度、隐藏其中的线（分格本身不删，打开时原样恢复）。
  // 价格轴不能关：图表库按第一格的右轴决定整张图有没有右轴，其他格的轴被关掉后排版时会抛
  // 「Value is null」，分格高度就停在出错前的样子（关回撤后再开 K 线，K 线格一直被压扁）。
  // 压扁的格只有 2px，轴上本来也画不出刻度。
  const paneSeries = { price: cS ? [cS] : lineSeries.map((l) => l.s), exp: [...expLayers.map((x) => x.s), netS].filter(Boolean),
    eq: [eqS, bhS].filter(Boolean), dd: [ddS] };
  const paneKeys = paneOrder.slice();
  let paneVis = Object.fromEntries(paneKeys.map((k) => [k, true]));
  function setPanes(vis) {
    paneVis = Object.fromEntries(paneKeys.map((k) => [k, vis?.[k] !== false]));
    if (!paneKeys.some((k) => paneVis[k])) paneVis[paneKeys[0]] = true;
    const ps = chart.panes();
    for (const k of paneKeys) {
      const on = paneVis[k];
      ps[PANE[k]].setStretchFactor(on ? stretch[k] : 0.0001);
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
    const none = "rgba(0,0,0,0)";
    expLayers.forEach(({ s, k, dir }) => {
      const c = cssVar(expSets[k].colorVar), fill = mix(c, surface, 0.38);
      s.applyOptions(dir > 0
        ? { topLineColor: c, topFillColor1: fill, topFillColor2: fill, bottomLineColor: none, bottomFillColor1: none, bottomFillColor2: none }
        : { bottomLineColor: c, bottomFillColor1: fill, bottomFillColor2: fill, topLineColor: none, topFillColor1: none, topFillColor2: none });
    });
    netS?.applyOptions({ color: cssVar("--text-2") });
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
    // 仓位取这一时刻（或之前最近一根）的值：仓位在两根之间不变
    const ei2 = hasExp ? floorIdx(expTimes, tm) : -1;
    const expAt = (sym) => {
      if (ei2 < 0) return null;
      const x = expSets.find((e) => e.symbol === sym);
      return x ? x.map.get(expTimes[ei2]) ?? 0 : null;
    };
    if (multi) {
      // 所有标的都以 USDT 计价时图例省掉后缀（BTC 而不是 BTCUSDT），三四个标的加上仓位也放得进一行
      const nameOf = (s) => (allUsdt ? s.replace(/USDT$/, "") : s);
      price = lineSets.map((l) => {
        const i = floorIdx(l.times, tm);
        const value = i >= 0 && (!l.closeOnly || l.times[i] === tm) ? "×" + fmtNum(l.data[i].value, 2) : "—";
        const w = expAt(l.symbol);
        const wTxt = w == null ? "" : ` <span class="legend-w${w < 0 ? " short" : ""}">${fmtPct(w, 1, false)}</span>`;
        return `<span data-chart-symbol="${esc(l.symbol)}" title="${esc(l.symbol)}"><i class="legend-dot" style="background:var(${l.colorVar})"></i> ${esc(nameOf(l.symbol))} <b>${value}</b>${wTxt}</span>`;
      }).join("");
    } else if (hasPrice) {
      const idx = floorIdx(candleTimes, tm);
      if (candleTimes[idx] === tm) {
        const c = candles[idx], chg = (c.close / c.open - 1) * 100;
        price = `<span>${t("chart.o")} <b>${priceFmt(c.open)}</b> ${t("chart.h")} <b>${priceFmt(c.high)}</b> ${t("chart.l")} <b>${priceFmt(c.low)}</b> ${t("chart.c")} <b class="${chg >= 0 ? "up" : "down"}">${priceFmt(c.close)}</b></span>`;
      }
    }
    const hold = bhData.length ? `<span>${esc(benchmarkName)} <b>${fmtMoney(bv)}</b></span>` : "";
    legend.innerHTML = `<span>${fmtTime(tm)}</span>${price}
      <span>${t("chart.eq")} <b>${fmtMoney(ev)}</b></span>${hold}<span>${drawdownLabel || t("chart.drawdown")} <b class="down">${dv == null ? "—" : fmtPct(dv, 1)}</b></span>`;
    if (unknownHolding.has(tm)) {
      const coverageTag = document.createElement("span");
      coverageTag.className = "rp-coverage-point";
      coverageTag.textContent = t("research.unknownAtCrosshair");
      legend.appendChild(coverageTag);
    }
    legend.appendChild(markerTag);
    // 权益格标签：两条线各自到此刻的累计收益率（策略按初始资金算；买入持有同样从初始资金起，
    // 换成别的策略对比时从那条线在图上的起点算——它已按本策略的资金对齐）
    const retHtml = (v, base) => {
      if (!Number.isFinite(v) || !(base > 0)) return "";
      const r = (v / base - 1) * 100;
      return `<span class="${r >= 0 ? "up" : "down"}">${fmtPct(r, Math.abs(r) >= 1000 ? 0 : 1)}</span>`;
    };
    if (eqRetEl) eqRetEl.innerHTML = retHtml(ev, initialCash);
    if (benchRetEl) benchRetEl.innerHTML = retHtml(bv, benchKind === "hold" ? initialCash : bhData[0]?.value);
    // 权益格里标出两条线此刻的差距：策略权益是持有的几倍、高出 / 落后多少
    if (ratioEl) {
      const k = Number.isFinite(ev) && Number.isFinite(bv) && bv > 0 ? ev / bv : null;
      ratioEl.innerHTML = k == null ? "" : `${t(benchKind === "hold" ? "chart.vsHold" : "chart.vsCompare")} <b class="${k >= 1 ? "up" : "down"}">${fmtMult(k)}</b> <span>${fmtPct((k - 1) * 100, k >= 10 ? 0 : 1)}</span>`;
    }
    // 仓位格标签：此刻的总敞口和净敞口
    if (expSumEl) {
      const ws = ei2 >= 0 ? expSets.map((x) => x.map.get(expTimes[ei2]) ?? 0) : [];
      expSumEl.innerHTML = ws.length ? `${t("chart.gross")} <b>${fmtPct(ws.reduce((a, x) => a + Math.abs(x), 0), 1, false)}</b> · ${t("chart.net")} <b>${fmtPct(ws.reduce((a, x) => a + x, 0), 1)}</b>` : "";
    }
  }
  legendAt(times.length - 1);
  chart.subscribeCrosshairMove((p) => {
    if (p.time == null) { legendAt(times.length - 1); onCrosshair?.(null); return; }
    const i = floorIdx(times, p.time);
    legendAt(i);
    onCrosshair?.(times[Math.max(0, i)]);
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
    if (hasExp) put('[data-pane="exp"]', labelTop("exp"));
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
  let ddLine = null, ddWindow = null;
  function paintEquityMarkers() {
    const ms = [...unknownHolding].map(time => ({
      time, position: "aboveBar", shape: "square", color: cssVar("--warn"), size: 0.8,
    }));
    const win = ddWindow;
    if (win) {
      const up = cssVar("--up"), down = cssVar("--down");
      const at = (tm) => { const i = floorIdx(eqTimes, tm); return i >= 0 ? eqTimes[i] : null; };
      ms.push(
        { time: at(win.from), position: "aboveBar", shape: "arrowDown", color: down, text: t("chart.ddPeak") },
        { time: at(win.to), position: "belowBar", shape: "arrowUp", color: down, text: `${t("chart.ddTrough")} ${fmtPct(win.pct, 1)}` },
      );
      if (win.recovered != null) ms.push({ time: at(win.recovered), position: "aboveBar", shape: "circle",
                                          color: up, text: t("chart.ddRecover") });
    }
    ddMarkApi.setMarkers(ms.filter(x => x.time != null).sort((a, b) => a.time - b.time));
    if (unknownHolding.size) wrap.dataset.researchMarks = String(unknownHolding.size);
  }
  paintEquityMarkers();

  function markDrawdown(win) {
    if (ddLine) { eqS.removePriceLine(ddLine); ddLine = null; }
    highlight = win?.trades ? new Set(win.trades) : null;
    markers();
    ddWindow = win;
    paintEquityMarkers();
    if (!win) return;
    const down = cssVar("--down");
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

  /** 换权益格的对比线：points 为空 = 换回买入持有；否则 [[t, 权益], ...]（调用方已按本策略的资金对齐好） */
  function setBenchmark(points, { name, kind = "run" } = {}) {
    const useHold = !points;
    bhData = useHold ? holdData.slice() : points.filter(([, v]) => Number.isFinite(v)).map(([time, value]) => ({ time, value }));
    benchmarkName = useHold ? holdName : name || "";
    benchKind = useHold ? "hold" : kind;
    bhS.setData(bhData);
    const tag = wrap.querySelector(".bench-name");
    if (tag) { tag.hidden = !bhData.length; tag.querySelector("span").textContent = benchmarkName; tag.title = benchmarkName; }
    ratioEl?.setAttribute("title", t(benchKind === "hold" ? "chart.vsHoldTip" : "chart.vsCompareTip"));
    legendAt(times.length - 1);
  }

  const onTheme = () => { applyTheme(); paintEquityMarkers(); };
  window.addEventListener("qtbs:theme", onTheme);
  let disposed = false;

  return {
    range: () => ({ from: times[0], to: times[times.length - 1] }),
    setSelectMode, setSelection, focusTrade, setLog, markDrawdown, setPanes,
    focusDate(time) {
      const i = floorIdx(times, time);
      if (times[i] === time) {
        ts.setVisibleLogicalRange({ from: i - 9, to: i + 9 });
        legendAt(i);
      }
    }, setBenchmark,
    hasHold: () => holdData.length > 0,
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

/**
 * 两个标的的关系：上格价比（起点 = 1），下格滚动相关（固定 −1 到 1，0 处一条基线）。
 * @param {{ratio:{time:number,value:number}[], corr:{time:number,value:number}[]}} data
 */
export function createPairChart(host, { ratio, corr }) {
  if (!LWC) { host.innerHTML = noLib(); return null; }
  const chart = LWC.createChart(host, {
    autoSize: true,
    layout: { fontFamily: getComputedStyle(document.body).fontFamily, fontSize: 11, panes: { enableResize: false } },
    rightPriceScale: { borderVisible: false },
    timeScale: { borderVisible: false, timeVisible: true, secondsVisible: false, minBarSpacing: 0.01 },
    crosshair: { mode: LWC.CrosshairMode.Normal },
    localization: { locale: chartLocale(), timeFormatter: (s) => fmtTime(s) },
  });
  const ratioS = chart.addSeries(LWC.LineSeries, { lineWidth: 1.5, priceLineVisible: false, lastValueVisible: true,
    priceFormat: fmt(multFmt, tickMult, 0.0001) }, 0);
  ratioS.setData(ratio);
  const corrS = chart.addSeries(LWC.BaselineSeries, { baseValue: { type: "price", price: 0 }, lineWidth: 1.5, priceLineVisible: false,
    lastValueVisible: true, autoscaleInfoProvider: () => ({ priceRange: { minValue: -1, maxValue: 1 } }),
    priceFormat: { type: "custom", minMove: 0.01, formatter: (p) => fmtNum(p, 2) } }, 1);
  corrS.setData(corr);
  ratioS.priceScale().applyOptions({ scaleMargins: { top: 0.12, bottom: 0.08 } });
  corrS.priceScale().applyOptions({ scaleMargins: { top: 0.1, bottom: 0.1 } });
  const panes = chart.panes();
  panes[0].setStretchFactor(1.4);
  panes[1]?.setStretchFactor(1);
  function applyTheme() {
    const grid = cssVar("--chart-grid"), acc = cssVar("--accent"), neg = cssVar("--c2"), border = cssVar("--border-strong");
    chart.applyOptions({
      layout: { background: { type: "solid", color: cssVar("--surface") }, textColor: cssVar("--text-3"),
        panes: { separatorColor: cssVar("--border") } },
      grid: { vertLines: { color: grid }, horzLines: { color: grid } },
      crosshair: { vertLine: { color: border, labelBackgroundColor: cssVar("--text-2") }, horzLine: { color: border, labelBackgroundColor: cssVar("--text-2") } },
    });
    ratioS.applyOptions({ color: cssVar("--text") });
    // 相关性的正负不是好坏：正相关用强调蓝，负相关用橙，不用涨跌色
    corrS.applyOptions({ topLineColor: acc, topFillColor1: alpha(acc, 0.28), topFillColor2: alpha(acc, 0.04),
      bottomLineColor: neg, bottomFillColor1: alpha(neg, 0.04), bottomFillColor2: alpha(neg, 0.28) });
  }
  applyTheme();
  const ro = new ResizeObserver(() => chart.timeScale().fitContent());
  ro.observe(host);
  window.addEventListener("qtbs:theme", applyTheme);
  let disposed = false;
  return { destroy() { if (disposed) return; disposed = true; ro.disconnect(); window.removeEventListener("qtbs:theme", applyTheme); chart.remove(); } };
}
