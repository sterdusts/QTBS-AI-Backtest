// 组合报告的「组合」页：持仓构成（跟随主图十字光标）、标的关系（相关热力图 + 选中一对的价比和滚动相关）、因子。
// 颜色与主图一致：第 i 个标的用 --c(i+1)；相关性的正负不是好坏，用强调蓝 / 橙，不用涨跌色。
import { createPairChart } from "./chart.js";
import { esc, fmtDate, fmtNum, fmtPct, fmtSignedMoney, fmtTime, pnlClass } from "./format.js";
import { t } from "./i18n.js";

const finite = Number.isFinite;
const COLORS = ["--c1", "--c2", "--c3", "--c4"];
const colorOf = (i) => COLORS[i % COLORS.length];
const short = (s) => String(s).replace(/(USDT|USDC|BUSD|USD)$/, "") || String(s);

function floorIdx(arr, x) {
  let lo = 0, hi = arr.length - 1, ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (arr[mid] <= x) { ans = mid; lo = mid + 1; } else hi = mid - 1;
  }
  return ans;
}

function pearson(xs, ys) {
  const n = xs.length;
  if (n < 3) return null;
  let mx = 0, my = 0;
  for (let i = 0; i < n; i++) { mx += xs[i]; my += ys[i]; }
  mx /= n; my /= n;
  let sxy = 0, sxx = 0, syy = 0;
  for (let i = 0; i < n; i++) {
    const dx = xs[i] - mx, dy = ys[i] - my;
    sxy += dx * dy; sxx += dx * dx; syy += dy * dy;
  }
  return sxx > 0 && syy > 0 ? sxy / Math.sqrt(sxx * syy) : null;
}

/** 两个标的同一时点的相邻收益（和服务端的全窗相关同一口径：两边都有本根和上一根，缺口不跨越） */
function syncReturns(a, b, step) {
  const A = new Map(a), B = new Map(b), out = [];
  for (const [tm, va] of a) {
    const pa = A.get(tm - step), vb = B.get(tm), pb = B.get(tm - step);
    if (finite(va) && finite(pa) && finite(vb) && finite(pb) && pa > 0 && pb > 0) out.push([tm, va / pa - 1, vb / pb - 1]);
  }
  return out;
}

export function renderPortfolio(host, portfolio, currency) {
  const { assets, relationships = [], factors = [], net_pnl: pnl } = portfolio;
  const symbols = Object.keys(assets);
  const times = [...new Set(symbols.flatMap((s) => (assets[s].exposure_pct || []).map(([tm]) => tm)))].sort((a, b) => a - b);
  const positions = new Map(symbols.map((s) => [s, new Map(assets[s].exposure_pct || [])]));
  const allW = symbols.flatMap((s) => [...positions.get(s).values()].filter(finite));
  const anyShort = allW.some((w) => w < 0);
  const scaleMax = Math.max(100, ...allW.map(Math.abs));   // 条形按「占权益」画：满格 = 100%（加杠杆时按最大值）
  const points = symbols.map((s) => assets[s].close_points);
  const samePoints = points.every((n) => n === points[0]);
  const dot = (i) => `<i class="legend-dot" style="background:var(${colorOf(i)})"></i>`;

  // ---------- 持仓构成 ----------
  const holdings = `<section class="pf-card pf-hold">
    <header class="pf-head"><h3>${t("portfolio.holdings")}</h3>
      ${times.length ? `<label class="pf-when">${t("portfolio.snapshot")}<select class="input" data-exposure-time>${times.slice().reverse()
        .map((tm) => `<option value="${tm}">${esc(fmtTime(tm))} UTC</option>`).join("")}</select></label>` : ""}</header>
    <p class="pf-sub">${esc(t("portfolio.exposureBasis"))} ${times.length ? esc(t("portfolio.followHint")) : ""}</p>
    <table class="tbl pf-legs"><thead><tr><th>${t("tr.symbol")}</th><th colspan="2" class="r">${t("portfolio.weight")}</th>
      ${pnl ? `<th class="r">${t("portfolio.netPnl")}${currency ? ` (${esc(currency)})` : ""}</th>` : ""}</tr></thead>
      <tbody data-exposure></tbody><tfoot data-exposure-total></tfoot></table>
  </section>`;

  // ---------- 标的关系：下三角热力图 ----------
  const nOf = relationships.flatMap((row, i) => row.filter((_, j) => j < i).map((c) => c.n));
  const sameN = nOf.length && nOf.every((n) => n === nOf[0]);
  const cell = (i, j) => {
    const c = relationships[i]?.[j];
    if (!c || !finite(c.r) || !c.n) return `<td class="pf-cell empty">—</td>`;
    const w = Math.round(Math.min(1, Math.abs(c.r)) * 62);
    const label = t("portfolio.openPair", { left: symbols[i], right: symbols[j], r: fmtNum(c.r, 2), n: c.n });
    return `<td class="pf-cell"><button type="button" class="pf-corr ${c.r < 0 ? "neg" : "pos"}" style="--w:${w}%" data-pair="${i}:${j}"
      aria-pressed="false" aria-label="${esc(label)}" title="${esc(label)}"><b>${fmtNum(c.r, 2)}</b>${sameN ? "" : `<small>n=${c.n}</small>`}</button></td>`;
  };
  const matrix = symbols.length > 1 ? `<table class="pf-matrix"><thead><tr><th></th>${symbols.slice(0, -1)
      .map((s, j) => `<th scope="col" title="${esc(s)}">${dot(j)}${esc(short(s))}</th>`).join("")}</tr></thead><tbody>${symbols.slice(1)
      .map((s, k) => { const i = k + 1; return `<tr><th scope="row" title="${esc(s)}">${dot(i)}${esc(short(s))}</th>${symbols.slice(0, -1)
        .map((_, j) => (j < i ? cell(i, j) : `<td class="pf-cell void"></td>`)).join("")}</tr>`; }).join("")}</tbody></table>` : "";
  const relations = symbols.length > 1 ? `<section class="pf-card pf-rel">
    <header class="pf-head"><h3>${t("portfolio.relations")}</h3></header>
    <p class="pf-sub">${esc(t("portfolio.correlationBasis", { start: fmtDate(portfolio.start), end: fmtDate(portfolio.end), interval: portfolio.interval_seconds }))}
      ${samePoints && finite(points[0]) ? esc(t("portfolio.pointsAll", { n: points[0] })) : ""}</p>
    <div class="pf-matrix-wrap">${matrix}
      <div class="pf-scale" aria-hidden="true"><span>${t("portfolio.corrNeg")}</span><i></i><span>${t("portfolio.corrPos")}</span></div>
      ${symbols.length > 2 ? `<p class="pf-sub">${t("portfolio.pickPair")}</p>` : ""}</div>
  </section>
  <section class="pf-card pf-pair" data-pair-view hidden>
    <div class="pf-pair-head"><b data-pair-title></b><span class="pf-pair-stats" data-pair-stats></span></div>
    <div class="pf-pair-legend"><span><i class="ln"></i>${t("portfolio.ratio")}</span><span><i class="ar"></i><span data-rolling-label></span></span></div>
    <div class="pf-pair-chart" data-ratio dir="ltr"></div>
    <p class="pf-sub" data-pair-basis></p>
  </section>` : "";

  // ---------- 因子 ----------
  const fMax = Math.max(0, ...factors.map((f) => Math.abs(f.weight)).filter(finite)) || 1;
  const factorHtml = factors.length ? `<section class="pf-card pf-factors">
    <header class="pf-head"><h3>${t("portfolio.factors")}</h3></header>
    <table class="tbl"><thead><tr><th>${t("portfolio.factor")}</th><th colspan="2" class="r">${t("portfolio.factorWeight")}</th><th>${t("portfolio.factorDefinition")}</th></tr></thead>
    <tbody>${factors.map((f) => `<tr><td>${esc(f.name)}</td>
      <td class="pf-bar-cell"><div class="pf-bar"><i style="left:0;width:${(Math.abs(f.weight) / fMax) * 100}%;background:var(--accent)"></i></div></td>
      <td class="r num">${fmtNum(f.weight, 3)}</td><td class="dim">${esc(f.description)}</td></tr>`).join("")}</tbody></table>
  </section>` : "";

  host.innerHTML = `<div class="dock-pad pf">${holdings}${relations}${factorHtml}</div>`;

  // ---------- 持仓构成：按时点刷新 ----------
  const bar = (w, color) => {
    if (!finite(w)) return "";
    const frac = Math.min(1, Math.abs(w) / scaleMax);
    const geo = anyShort ? (w >= 0 ? `left:50%;width:${frac * 50}%` : `left:${50 - frac * 50}%;width:${frac * 50}%`) : `left:0;width:${frac * 100}%`;
    return `<i style="${geo};background:var(${color})"></i>`;
  };
  const select = host.querySelector("[data-exposure-time]");
  let shown = null;
  function setExposure(tm) {
    if (tm === shown) return;
    shown = tm;
    const values = symbols.map((s) => positions.get(s).get(tm));
    host.querySelector("[data-exposure]").innerHTML = values.map((w, i) => {
      const s = symbols[i], profit = pnl?.[s];
      return `<tr><th scope="row" title="${esc(t("portfolio.pricePoints"))} ${points[i] ?? "—"}"><span class="pf-sym">${dot(i)}${esc(s)}</span></th>
        <td class="pf-bar-cell"><div class="pf-bar${anyShort ? " div" : ""}">${bar(w, colorOf(i))}</div></td>
        <td class="r num">${finite(w) ? fmtPct(w, 2, false) : "—"}</td>
        ${pnl ? `<td class="r num ${pnlClass(profit)}">${finite(profit) ? fmtSignedMoney(profit) : "—"}</td>` : ""}</tr>`;
    }).join("");
    const ok = values.every(finite);
    const total = pnl ? Object.values(pnl).filter(finite).reduce((a, x) => a + x, 0) : null;
    host.querySelector("[data-exposure-total]").innerHTML = `<tr class="pf-total"><th scope="row">${t("portfolio.grossNet")}</th><td></td>
      <td class="r num">${ok ? `${fmtPct(values.reduce((v, x) => v + Math.abs(x), 0), 2, false)} / ${fmtPct(values.reduce((v, x) => v + x, 0), 2)}` : "—"}</td>
      ${pnl ? `<td class="r num ${pnlClass(total)}">${fmtSignedMoney(total)}</td>` : ""}</tr>`;
    if (select && select.value !== String(tm)) select.value = String(tm);
  }
  const latest = times[times.length - 1];
  if (times.length) setExposure(latest);
  else host.querySelector("[data-exposure]").innerHTML = symbols.map((s, i) => `<tr><th scope="row"><span class="pf-sym">${dot(i)}${esc(s)}</span></th>
    <td></td><td class="r num">—</td>${pnl ? `<td class="r num ${pnlClass(pnl[s])}">${finite(pnl[s]) ? fmtSignedMoney(pnl[s]) : "—"}</td>` : ""}</tr>`).join("");
  select?.addEventListener("change", (e) => setExposure(+e.target.value));

  // ---------- 选中一对：价比 + 滚动相关 ----------
  let chart = null;
  const step = portfolio.interval_seconds;
  function openPair(i, j) {
    chart?.destroy();
    chart = null;
    host.querySelectorAll("[data-pair]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.pair === `${i}:${j}`)));
    const view = host.querySelector("[data-pair-view]");
    if (!view) return;
    view.hidden = false;
    const a = symbols[i], b = symbols[j];
    view.querySelector("[data-pair-title]").innerHTML = `${dot(i)}${esc(a)} <span class="muted">/</span> ${dot(j)}${esc(b)}`;
    const plot = view.querySelector("[data-ratio]");
    plot.replaceChildren();
    const closeA = assets[a].close || [], right = new Map(assets[b].close || []);
    const both = closeA.filter(([tm, v]) => finite(v) && finite(right.get(tm)) && right.get(tm) > 0);
    const base = both.length ? both[0][1] / right.get(both[0][0]) : null;
    if (!finite(base) || base <= 0 || both.length < 2) {
      plot.innerHTML = `<div class="empty">${t("portfolio.noPair")}</div>`;
      view.querySelector("[data-pair-stats]").textContent = "";
      return;
    }
    const ratio = both.map(([time, v]) => ({ time, value: v / right.get(time) / base }));
    const rets = finite(step) && step > 0 ? syncReturns(closeA, assets[b].close || [], step) : [];
    const win = Math.max(10, Math.min(60, Math.round(rets.length / 6)));
    const corr = [];
    for (let k = win - 1; k < rets.length; k++) {
      const seg = rets.slice(k - win + 1, k + 1);
      const r = pearson(seg.map((x) => x[1]), seg.map((x) => x[2]));
      if (finite(r)) corr.push({ time: rets[k][0], value: r });
    }
    const c = relationships[i]?.[j];
    const vals = corr.map((x) => x.value);
    const stats = [
      c && finite(c.r) ? t("portfolio.fullCorr", { r: fmtNum(c.r, 2), n: c.n }) : "",
      vals.length ? t("portfolio.rollingNow", { r: fmtNum(vals[vals.length - 1], 2), lo: fmtNum(Math.min(...vals), 2), hi: fmtNum(Math.max(...vals), 2) }) : "",
      t("portfolio.ratioChange", { pct: fmtPct((ratio[ratio.length - 1].value - 1) * 100, 1) }),
    ].filter(Boolean);
    view.querySelector("[data-pair-stats]").innerHTML = stats.map((s) => `<span>${esc(s)}</span>`).join("");
    view.querySelector("[data-rolling-label]").textContent = t("portfolio.rolling", { n: win });
    view.querySelector("[data-pair-basis]").textContent = `${t("portfolio.ratioBasis")} ${t("portfolio.rollingBasis", { n: win })}`;
    chart = createPairChart(plot, { ratio, corr });
  }
  host.querySelectorAll("[data-pair]").forEach((btn) => btn.addEventListener("click", () => {
    const [i, j] = btn.dataset.pair.split(":").map(Number);
    openPair(i, j);
  }));
  // 默认打开第一对（两腿对冲时就是唯一的一对），不用先点才看得到
  const first = host.querySelector("[data-pair]");
  if (first) { const [i, j] = first.dataset.pair.split(":").map(Number); openPair(i, j); }

  const dispose = () => chart?.destroy();
  /** 主图十字光标移动时调用：tm 为空 = 回到最新时点 */
  dispose.setTime = (tm) => {
    if (!times.length) return;
    if (tm == null) { setExposure(latest); return; }
    const k = floorIdx(times, tm);
    setExposure(times[Math.max(0, k)]);
  };
  return dispose;
}
