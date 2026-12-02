// 回测记录：可排序 / 筛选 / 搜索的表格，勾选 2–4 条进入对比视图
import { api } from "./api.js";
import { loadEquity } from "./runmodel.js";
import { createCompareChart } from "./chart.js";
import { icon } from "./icons.js";
import { sparkline, toast } from "./ui.js";
import { esc, fmtReturn, fmtPct, fmtNum, fmtMult, fmtHours, pnlClass, parseTime } from "./format.js";
import { oosVerdict, OOS_INSIGHT } from "./insights.js";
import { t } from "./i18n.js";

const isNum = (v) => typeof v === "number" && Number.isFinite(v);
const COLORS = ["--c1", "--c2", "--c3", "--c4"];

function robustBadge(r) {
  if (!r.has_robustness) return '<span class="muted">—</span>';
  if (r.red_flags) return `<span class="badge danger">${t("runs.rb.flag")}</span>`;
  const v = oosVerdict({ is: r.oos_annual_is, oos: r.oos_annual_oos });
  if (v?.kind === "weak") {
    return `<span class="badge warn" title="${esc(t("runs.rb.decayTip"))}">${t("runs.rb.decay", { pct: v.pct })}</span>`;
  }
  if (v && OOS_INSIGHT[v.kind]?.[0] === "warn") {
    const p = { is: fmtPct(v.is, 1), oos: fmtPct(v.oos, 1) };
    return `<span class="badge warn" title="${esc(t(`ins.${OOS_INSIGHT[v.kind][1]}`, p))}">${t(`ins.${OOS_INSIGHT[v.kind][1]}.short`, p)}</span>`;
  }
  return `<span class="badge ok">${t("runs.rb.ok")}</span>`;
}

export function renderRuns(view) {
  view.innerHTML = `<div class="page"><div class="page-inner">
    <div class="page-head"><div><h1>${t("runs.title")}</h1><p>${t("runs.sub")}</p></div><div class="grow"></div>
      <button class="btn btn-primary" data-act="compare">${icon("compare")}${t("runs.compare")}</button></div>
    <div class="toolbar">
      <label class="search">${icon("search")}<input class="input" type="search" placeholder="${esc(t("runs.search"))}" aria-label="${esc(t("runs.search"))}"></label>
      <div class="seg" data-seg="filter"><button data-f="all" class="on">${t("runs.f.all")}</button><button data-f="detail">${t("runs.f.detail")}</button><button data-f="robust">${t("runs.f.robust")}</button></div>
      <span class="muted" style="font-size:12.5px" data-count></span>
    </div>
    <div class="card table-card"><div style="overflow:auto"><table class="tbl" data-table></table></div></div>
  </div></div>`;

  const st = { q: "", f: "all", sort: { key: "timestamp", dir: -1 }, sel: new Set() };
  let runs = [];
  const table = view.querySelector("[data-table]");
  const countEl = view.querySelector("[data-count]");
  const cmpBtn = view.querySelector('[data-act="compare"]');

  const COLS = [
    ["", null], [t("runs.col.time"), "timestamp"], [t("runs.col.strategy"), "title"], [t("runs.col.symbolTf"), null], [t("runs.col.range"), "start"],
    [t("kpi.total"), "total_return_pct", "r"], [t("kpi.hold"), "bh_return_pct", "r"], [t("kpi.annual"), "annual_return_pct", "r"],
    [t("kpi.mdd"), "max_drawdown_pct", "r"], [t("kpi.sharpe"), "sharpe_ratio", "r"], [t("kpi.trades"), "trade_count", "r"],
    [t("runs.col.robust"), null], [t("runs.col.curve"), null], ["", null],
  ];

  function rows() {
    const q = st.q.toLowerCase();
    let rs = runs.filter((r) => !q || `${r.title} ${r.prompt_head} ${r.turn_text} ${r.symbol}`.toLowerCase().includes(q));
    if (st.f === "detail") rs = rs.filter((r) => r.has_detail);
    if (st.f === "robust") rs = rs.filter((r) => r.has_robustness);
    const { key, dir } = st.sort;
    rs.sort((a, b) => {
      const x = a[key], y = b[key];
      if (typeof x === "string" || typeof y === "string") return String(x ?? "").localeCompare(String(y ?? "")) * dir;
      return ((isNum(x) ? x : -Infinity) - (isNum(y) ? y : -Infinity)) * dir;
    });
    return rs;
  }

  function render() {
    const rs = rows();
    countEl.textContent = t("runs.count", { n: rs.length }) + (st.sel.size ? ` · ${t("runs.selected", { n: st.sel.size })}` : "");
    cmpBtn.innerHTML = `${icon("compare")}${t("runs.compare")}${st.sel.size ? ` (${st.sel.size})` : ""}`;
    table.innerHTML = `<thead><tr>${COLS.map(([l, k, c]) => k
      ? `<th class="sortable ${c || ""}" data-sort="${k}">${l}<span class="sort">${st.sort.key === k ? (st.sort.dir > 0 ? "▲" : "▼") : ""}</span></th>`
      : `<th class="${c || ""}">${l}</th>`).join("")}</tr></thead>
      <tbody>${rs.map((r) => {
        const ret = fmtReturn(r.total_return_pct), bh = fmtReturn(r.bh_return_pct);
        return `<tr class="clickable${st.sel.has(r.id) ? " active" : ""}" data-id="${r.id}">
          <td><input type="checkbox" data-check="${r.id}" ${st.sel.has(r.id) ? "checked" : ""} aria-label="${esc(t("runs.pick"))}"></td>
          <td class="muted">${esc(String(r.timestamp || "").slice(0, 16))}</td>
          <td class="title-cell" title="${esc(r.turn_text || r.prompt_head)}"><b>${esc(r.title)}</b> <span class="badge">v${r.version}</span></td>
          <td>${esc(r.symbol)} · ${esc(r.timeframe)}</td>
          <td class="muted"><bdi dir="ltr">${esc(String(r.start || "").slice(0, 10))} → ${esc(String(r.end || "").slice(0, 10))}</bdi></td>
          <td class="r ${pnlClass(r.total_return_pct)}" title="${esc(ret.sub)}">${ret.main}</td>
          <td class="r muted">${bh.main}</td>
          <td class="r ${pnlClass(r.annual_return_pct)}">${fmtPct(r.annual_return_pct, 1)}</td>
          <td class="r down">${fmtPct(r.max_drawdown_pct, 1)}</td>
          <td class="r">${fmtNum(r.sharpe_ratio, 2)}</td>
          <td class="r">${r.trade_count ?? "—"}</td>
          <td>${r.robustness_pending ? `<span class="badge">${icon("loader", "spin")}</span>` : robustBadge(r)}</td>
          <td style="width:110px">${r.spark?.length ? sparkline(r.spark, { w: 100, h: 24, cls: "" }).replace("<svg", '<svg width="100" height="24"') : '<span class="muted">—</span>'}</td>
          <td><a class="btn btn-ghost btn-sm" href="#/studio/${r.thread}?run=${encodeURIComponent(r.id)}" title="${esc(t("runs.openInStudio"))}">${icon("open")}</a></td>
        </tr>`;
      }).join("")}</tbody>`;
  }

  view.addEventListener("input", (e) => { if (e.target.type === "search") { st.q = e.target.value; render(); } });
  view.addEventListener("click", (e) => {
    const tg = e.target;
    if (tg.dataset.check) {
      if (tg.checked && st.sel.size >= 4) { tg.checked = false; toast(t("runs.max4")); return; }
      tg.checked ? st.sel.add(tg.dataset.check) : st.sel.delete(tg.dataset.check);
      render();
      return;
    }
    const b = tg.closest("button, th[data-sort], tr[data-id]");
    if (!b || b.closest("a")) return;
    if (b.dataset.f) { st.f = b.dataset.f; view.querySelectorAll("[data-f]").forEach((x) => x.classList.toggle("on", x === b)); render(); return; }
    if (b.dataset.sort) { const k = b.dataset.sort; st.sort = { key: k, dir: st.sort.key === k ? -st.sort.dir : -1 }; render(); return; }
    if (b.dataset.act === "compare") {
      if (st.sel.size < 2) { toast(t("runs.pick2")); return; }
      const ids = [...st.sel];
      const legacy = ids.filter((id) => !runs.find((r) => r.id === id)?.has_detail);
      if (legacy.length) toast(t("runs.legacyNoCurve", { n: legacy.length }));
      location.hash = `#/runs/compare?ids=${ids.map(encodeURIComponent).join(",")}`;
      return;
    }
    if (b.dataset.id) {
      const r = runs.find((x) => x.id === b.dataset.id);
      if (r) location.hash = `#/studio/${r.thread}?run=${encodeURIComponent(r.id)}`;
    }
  });

  api.runs().then((res) => { runs = res.runs.slice(); render(); }).catch((e) => { table.innerHTML = `<tbody><tr><td class="empty">${esc(e.message)}</td></tr></tbody>`; });
  return { name: "runs", destroy() {} };
}

const BAR_SEC = { m: 60, h: 3600, d: 86400, w: 7 * 86400, M: 30 * 86400 };
const barSec = (tf) => { const m = /^(\d+)([mhdwM])$/.exec(String(tf ?? "")); return m ? +m[1] * BAR_SEC[m[2]] : 0; };
const numOrNaN = (v) => (v == null || v === "" ? NaN : Number(v));
const spread = (xs) => Math.max(...xs) - Math.min(...xs);

/**
 * 几条记录的指标能不能直接比高低：基准（标的 + 现货/合约）、时间窗、成本口径（手续费 + 滑点）都一致才行。
 * 时间窗按起点、终点分别比，各自的差不能超过 max(1 天, 最粗的一根 K 线, 窗口长度的 0.2%)：
 * 容得下同一天先后跑到「今天」、4h / 1d 周期的终点差、九年窗口里数据晚更新一天；
 * 一年窗口起点差七天（1.9%）就不算同窗。
 * 缺字段不当作「一致」：两条都没写手续费时 NaN === NaN 的拼接会被误判为相同，这里单独标成缺失。
 * @returns {{diff:string[], missing:string[]}} 维度：symbol / range / cost
 */
export function comparability(runs) {
  const diff = [], missing = [];
  const syms = runs.map((r) => (r.route_symbols?.length ? r.route_symbols : [r.params?.symbol ?? r.symbol]).filter(Boolean));
  if (syms.some((s) => !s.length)) missing.push("symbol");
  else if (new Set(runs.map((r, i) => `${[...syms[i]].sort().join("+")}|${r.market_data || "spot"}`)).size > 1) diff.push("symbol");

  const starts = runs.map((r) => parseTime(r.params?.actual_start ?? r.start));
  const ends = runs.map((r) => parseTime(r.params?.actual_end ?? r.end));
  if ([...starts, ...ends].some((x) => x == null)) missing.push("range");
  else {
    const span = Math.min(...ends.map((e, i) => e - starts[i]));
    const tol = Math.max(86400, 0.002 * span, ...runs.map((r) => barSec(r.params?.timeframe ?? r.timeframe)));
    if (spread(starts) > tol || spread(ends) > tol) diff.push("range");
  }

  const costs = runs.map((r) => [numOrNaN(r.params?.fee_rate_percent ?? r.fee_rate_percent), numOrNaN(r.params?.slippage_percent ?? r.slippage_percent)]);
  if (costs.some((c) => !c.every(Number.isFinite))) missing.push("cost");
  else if (new Set(costs.map((c) => c.join("|"))).size > 1) diff.push("cost");
  return { diff, missing };
}

export function renderCompare(view, ids) {
  view.innerHTML = `<div class="page"><div class="page-inner">
    <div class="page-head"><div><a href="#/runs" class="btn btn-ghost btn-sm back-link">${t("runs.back")}</a><h1>${t("cmp.title")}</h1><p>${t("cmp.sub")}</p></div></div>
    <div class="cmp-head"></div>
    <div class="insight warn cmp-warn" hidden></div>
    <div class="card"><div class="cmp-chart" dir="ltr"></div></div>
    <div class="card table-card"><div style="overflow:auto"><table class="tbl" data-table></table></div></div>
  </div></div>`;
  let chart = null;

  const chartBox = view.querySelector(".cmp-chart");
  chartBox.innerHTML = `<div class="empty">${icon("loader", "spin")} ${t("common.loading")}</div>`;
  Promise.all(ids.map((id) => loadEquity(id).catch(() => null))).then((loaded) => {
    loaded = loaded.filter(Boolean);
    const runs = loaded.map((x) => ({ ...x.run, equity: x.equity, bh_return_pct: x.run.bh_return_pct ?? x.bh }));
    chartBox.innerHTML = "";
    const head = view.querySelector(".cmp-head");
    head.innerHTML = runs.map((r, i) => `<span class="chip static"><span class="legend-dot" style="background:var(${COLORS[i]})"></span>${esc(r.title)} · v${r.version} · ${esc(String(r.timestamp || "").slice(0, 10))}</span>`).join("");

    // 图表的横轴按「点」等距排列：各条记录的点密度不同会把短区间拉宽。
    // 先把所有曲线重采样到同一条等距时间网格上，横轴才是线性时间。
    const raw = runs.map((r, i) => {
      const c = r.params?.initial_cash || r.metrics?.initial_cash || 1;
      return { colorVar: COLORS[i], pts: (r.equity || []).filter((e) => Array.isArray(e) && e[1] > 0).map(([tm, v]) => [tm, v / c]) };
    }).filter((s) => s.pts.length);
    let series = [];
    if (raw.length) {
      const lo = Math.min(...raw.map((s) => s.pts[0][0])), hi = Math.max(...raw.map((s) => s.pts[s.pts.length - 1][0]));
      const N = 900, step = Math.max(1, Math.floor((hi - lo) / N));
      series = raw.map((s) => {
        const data = [];
        let j = 0;
        const a = s.pts[0][0], b = s.pts[s.pts.length - 1][0];
        for (let tm = lo; tm <= hi; tm += step) {
          if (tm < a || tm > b) continue;
          while (j + 1 < s.pts.length && s.pts[j + 1][0] <= tm) j++;
          data.push({ time: tm, value: s.pts[j][1] });
        }
        if (data.length && data[data.length - 1].time < b) data.push({ time: b, value: s.pts[s.pts.length - 1][1] });
        return { colorVar: s.colorVar, data };
      });
    }
    if (series.length) chart = createCompareChart(chartBox, series);
    else chartBox.innerHTML = `<div class="empty">${t("cmp.noCurve")}</div>`;

    // 指标行：更好的那个高亮（仅在可比时）；参数行：不同的高亮
    const cmp = runs.length > 1 ? comparability(runs) : { diff: [], missing: [] };
    const issues = [...cmp.diff, ...cmp.missing];
    if (issues.length) {
      const what = (ks) => ks.map((k) => t(`cmp.dim.${k}`)).join(t("cmp.sep"));
      const warn = view.querySelector(".cmp-warn");
      warn.hidden = false;
      warn.innerHTML = `${icon("alert")}<span>${[
        cmp.diff.length ? t("cmp.diff", { what: what(cmp.diff) }) : "",
        cmp.missing.length ? t("cmp.missing", { what: what(cmp.missing) }) : "",
        t("cmp.noRank"),
      ].filter(Boolean).join(t("cmp.sentenceSep"))}</span>`;
    }
    const vsHold = (r) => {
      const ret = r.metrics?.total_return_pct, bh = r.bh_return_pct;
      return isNum(ret) && isNum(bh) && bh > -100 ? (1 + ret / 100) / (1 + bh / 100) : null;
    };
    const M = [
      ["kpi.total", (r) => r.metrics?.total_return_pct, (v) => fmtReturn(v).main, 1],
      ["kpi.hold", (r) => r.bh_return_pct, (v) => fmtReturn(v).main, 0],
      ["cmp.vsHold", vsHold, (v) => fmtMult(v), 1],
      ["kpi.annual", (r) => r.metrics?.annual_return_pct, (v) => fmtPct(v, 1), 1],
      ["kpi.mdd", (r) => r.metrics?.max_drawdown_pct, (v) => fmtPct(v, 1), 1],
      ["kpi.sharpe", (r) => r.metrics?.sharpe_ratio, (v) => fmtNum(v, 2), 1],
      ["kpi.winrate", (r) => r.metrics?.net_win_rate, (v) => fmtPct(v, 1, false), 1],
      ["kpi.payoff", (r) => r.metrics?.payoff_ratio, (v) => fmtNum(v, 2), 1],
      ["kpi.pf", (r) => r.metrics?.profit_factor, (v) => fmtNum(v, 2), 1],
      ["kpi.trades", (r) => r.metrics?.trade_count, (v) => (v ?? "—"), 0],
      ["kpi.avgHold", (r) => r.metrics?.avg_holding_hours, (v) => fmtHours(v), 0],
      ["kpi.maxLosses", (r) => r.metrics?.max_consecutive_losses, (v) => (v ?? "—"), -1],
    ];
    const P = [
      ["param.symbol", (r) => r.params?.symbol], ["param.timeframe", (r) => r.params?.timeframe],
      ["runs.col.range", (r) => `${String(r.params?.actual_start || "").slice(0, 10)} → ${String(r.params?.actual_end || "").slice(0, 10)}`],
      ["param.leverage", (r) => r.params?.leverage], ["param.position_size_percent", (r) => r.params?.position_size_percent],
      ["param.fee_rate_percent", (r) => r.params?.fee_rate_percent], ["param.slippage_percent", (r) => r.params?.slippage_percent],
    ];
    const metricRows = M.map(([key, get, fmt, better]) => {
      const vals = runs.map(get);
      const finite = vals.filter(isNum);
      const best = issues.length || better === 0 || finite.length < 2 ? null : better > 0 ? Math.max(...finite) : Math.min(...finite);
      return `<tr><td class="muted">${t(key)}</td>${vals.map((v) => `<td class="r">${isNum(v) && v === best ? `<span class="best">${fmt(v)}</span>` : fmt(v)}</td>`).join("")}</tr>`;
    }).join("");
    const paramRows = P.map(([key, get]) => {
      const vals = runs.map((r) => String(get(r) ?? "—"));
      const diff = new Set(vals).size > 1;
      return `<tr><td class="muted">${t(key)}</td>${vals.map((v) => `<td class="r ${diff ? "diffcell" : ""}"><bdi dir="ltr">${esc(v)}</bdi></td>`).join("")}</tr>`;
    }).join("");
    view.querySelector("[data-table]").innerHTML = `<thead><tr><th></th>${runs.map((r, i) => `<th class="r"><span class="legend-dot" style="background:var(${COLORS[i]})"></span> v${r.version}</th>`).join("")}</tr></thead>
      <tbody>${metricRows}<tr><td colspan="${runs.length + 1}" class="muted" style="font-size:11.5px;padding-top:14px">${t("cmp.paramsNote")}</td></tr>${paramRows}</tbody>`;
  });

  return { name: "compare", destroy() { chart?.destroy(); } };
}
