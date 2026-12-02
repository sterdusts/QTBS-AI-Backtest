// 报告面板（图表终端）：指标 + 主图（框选区间统计）+ 底部停靠面板（成交 / 稳健性 / 代码与审查 / 参数）
import { api } from "./api.js";
import { loadRunModel } from "./runmodel.js";
import { createRunChart } from "./chart.js";
import { buildInsights, INSIGHT_ICON } from "./insights.js";
import { icon } from "./icons.js";
import { toast } from "./ui.js";
import { t } from "./i18n.js";
import {
  esc, fmtPct, fmtReturn, fmtMult, fmtMoney, fmtSignedMoney, fmtNum, fmtTime, fmtDate, fmtHours,
  parseTime, pnlClass, reason, side, paramLabel,
} from "./format.js";

const PRESETS = [
  { key: "all" },
  { key: "1y" },
  { key: "bear18", from: "2018-01-01", to: "2018-12-31" },
  { key: "bull21", from: "2020-03-13", to: "2021-11-10" },
  { key: "bear22", from: "2022-01-01", to: "2022-12-31" },
];
const PCT_METRICS = new Set(["total_return_pct", "annual_return_pct", "max_drawdown_pct", "net_win_rate"]);
const isNum = (v) => typeof v === "number" && Number.isFinite(v);

/**
 * @param {object} opts { tab, range, focus, onClose, onFocusToggle, onRerunCode(code, run), onRobustnessReady(run) }
 */
export async function renderReport(el, runId, opts = {}) {
  el.innerHTML = `<div class="empty">${icon("loader", "spin")} ${t("rp.loading")}<div class="muted" style="margin-top:6px;font-size:12px">${t("rp.loadingSub")}</div></div>`;
  let model;
  try {
    model = await loadRunModel(runId);
  } catch (e) {
    el.innerHTML = `<div class="empty">${esc(t("rp.loadFailed", { msg: e.message }))}</div>`;
    return { destroy() {}, setRange() {}, openTab() {} };
  }
  let { run } = model;
  const { symbols, bars, equity } = model;
  const multi = symbols.length > 1;
  const m = run.metrics || {}, p = run.params || {};
  const trades = run.trades || [];
  const state = { tab: opts.tab || "trades", filter: "all", sort: { key: "idx", dir: 1 }, range: null, selectMode: false, log: true, active: null, editing: false };
  let destroyed = false, pollTimer = null;

  el.innerHTML = `
    <div class="rp-head">
      <div style="min-width:0">
        <div class="rp-title"><span class="t">${esc(run.title)}</span><span class="badge">v${run.version ?? "?"}</span>
          ${isNum(run.review?.match_score) ? `<span class="badge ok" title="${esc(t("review.scoreTip"))}">${t("review.match", { n: Math.floor(run.review.match_score) })}</span>` : ""}</div>
        <div class="rp-meta">${esc(p.symbol || "—")} · ${esc(p.timeframe || "—")} · <bdi dir="ltr">${esc(String(p.actual_start || "").slice(0, 10))} → ${esc(String(p.actual_end || "").slice(0, 10))}</bdi> · ${esc(p.leverage ?? "—")}x · ${t("rp.initial", { cash: fmtMoney(p.initial_cash) })} · ${t("rp.ranAt", { ts: esc(String(run.timestamp || "").slice(0, 16)) })}</div>
      </div>
      <div class="rp-actions">
        <button class="btn btn-ghost btn-sm icon-btn" data-act="focus" title="${esc(t(opts.focus ? "rp.unfocus" : "rp.focus"))}">${icon(opts.focus ? "minimize" : "maximize")}</button>
        <button class="btn btn-ghost btn-sm icon-btn" data-act="close" title="${esc(t("rp.close"))}">${icon("x")}</button>
      </div>
    </div>
    <div class="rp-toolbar">
      ${PRESETS.map((pr) => `<button class="chip${pr.key === "all" ? " on" : ""}" data-preset="${pr.key}">${t(`rp.preset.${pr.key}`)}</button>`).join("")}
      <span class="sep"></span>
      <button class="btn btn-ghost btn-sm" data-act="select" title="${esc(t("rp.selectTip"))}">${icon("scan")}${t("rp.select")}</button>
      <button class="btn btn-ghost btn-sm on" data-act="log" title="${esc(t("rp.logTip"))}">${t("rp.log")}</button>
      <button class="btn btn-ghost btn-sm icon-btn" data-act="fit" title="${esc(t("rp.fit"))}">${icon("reset")}</button>
    </div>
    <div class="range-banner" hidden></div>
    <div class="kpis"></div>
    <div class="rp-insights"></div>
    <div class="insight warn rp-note" hidden></div>
    <div class="chart-wrap" dir="ltr"></div>
    <div class="dock-resizer" title="${esc(t("rp.resize"))}"></div>
    <div class="dock">
      <div class="dock-tabs">
        <button class="dock-tab" data-tab="trades">${t("rp.tab.trades")} <span class="badge num">${m.trade_count ?? trades.length}</span></button>
        <button class="dock-tab" data-tab="robust">${icon("shield")}${t("rp.tab.robust")}<span data-robust-flag></span></button>
        <button class="dock-tab" data-tab="code">${icon("code")}${t("rp.tab.code")}</button>
        <button class="dock-tab" data-tab="params">${t("rp.tab.params")}</button>
        <div class="dock-tools"></div>
      </div>
      <div class="dock-body"></div>
    </div>`;

  const $ = (s) => el.querySelector(s);
  const kpisEl = $(".kpis"), bannerEl = $(".range-banner"), dockBody = $(".dock-body"), dockTools = $(".dock-tools");

  function renderInsights() {
    const ins = buildInsights(m, { bh: model.bh, leverage: p.leverage, robustness: run.robustness?.available ? run.robustness : null });
    $(".rp-insights").innerHTML = ins.map((i) => `<span class="pill ${i.level}" title="${esc(i.text)}">${icon(INSIGHT_ICON[i.level])}${esc(i.short)}</span>`).join("");
    $("[data-robust-flag]").innerHTML = run.robustness_pending ? ` ${icon("loader", "spin")}` : "";
  }

  // ---------- 主图 ----------
  let chart = null;
  const wrap = $(".chart-wrap");
  // 有带时间的权益曲线就画图；K 线只是锦上添花（本地缺数据、外部只交付了权益和成交时也要能看）
  const canChart = equity.length > 0;
  if (canChart) {
    const initialCash = p.initial_cash || m.initial_cash || 1000;
    const onSelect = (from, to) => { setRange({ from, to }, "custom", false); toggleSelect(false); };
    chart = multi
      ? createRunChart(wrap, { lines: symbols.filter((s) => bars.get(s)?.length).map((s) => ({ symbol: s, bars: bars.get(s) })), equity, trades, initialCash, onSelect })
      : createRunChart(wrap, { bars: bars.get(symbols[0]) || [], equity, trades, initialCash, onSelect });
    const missing = symbols.filter((s) => !bars.get(s)?.length);
    if (missing.length) {
      const note = $(".rp-note");
      note.hidden = false;
      note.innerHTML = `${icon("alert")}<span>${esc(model.klineError && !model.klineNoReply
        ? t("rp.noKline", { msg: model.klineError })
        : t("rp.noKlineData", { symbols: missing.join(", ") }))}</span>`;
    }
  } else {
    wrap.style.flex = "0 0 auto";
    wrap.style.minHeight = "0";
    const why = model.klineError ? esc(t("rp.klineFailed", { msg: model.klineError })) : esc(t("rp.legacy", { v: run.record_version || "run_v1" }));
    wrap.innerHTML = `<div class="empty" style="padding:24px">${why}</div>`;
    $(".dock-resizer").hidden = true;
    $(".rp-toolbar").hidden = true;
    $(".dock").style.flex = "1";
    $(".dock").style.height = "auto";
  }

  // ---------- 区间统计 ----------
  const eqT = equity.map((e) => e[0]);
  const floorAt = (arr, x) => { let lo = 0, hi = arr.length - 1, ans = -1; while (lo <= hi) { const mid = (lo + hi) >> 1; if (arr[mid] <= x) { ans = mid; lo = mid + 1; } else hi = mid - 1; } return ans; };
  const valAt = (x) => equity[Math.max(0, floorAt(eqT, x))]?.[1];
  function holdReturn(from, to) {
    const rets = [];
    for (const s of symbols) {
      const b = bars.get(s);
      if (!b?.length) continue;
      const ts = b.map((x) => x[0]);
      let i0 = floorAt(ts, from); if (i0 < 0 || b[i0][0] < from) i0 += 1;
      const i1 = floorAt(ts, to);
      if (i0 >= 0 && i1 >= i0 && b[i0][1]) rets.push(b[i1][4] / b[i0][1] - 1);
    }
    return rets.length ? (rets.reduce((a, x) => a + x, 0) / rets.length) * 100 : null;
  }
  function rangeStats(from, to) {
    const e0 = valAt(from), e1 = valAt(to);
    let peak = -Infinity, mdd = 0;
    for (const [ts, v] of equity) { if (ts < from || ts > to) continue; peak = Math.max(peak, v); mdd = Math.min(mdd, (v / peak - 1) * 100); }
    const inR = trades.filter((tr) => { const x = parseTime(tr.exit_time); return x != null && x >= from && x <= to; });
    const wins = inR.filter((tr) => (tr.net_pnl ?? tr.pnl ?? 0) > 0).length;
    return {
      ret: isNum(e0) && isNum(e1) && e0 > 0 ? (e1 / e0 - 1) * 100 : null,
      bh: holdReturn(from, to), mdd, n: inR.length, win: inR.length ? (wins / inR.length) * 100 : null,
      pnl: inR.reduce((s, tr) => s + (tr.net_pnl ?? tr.pnl ?? 0), 0),
    };
  }

  const kpi = (k, v, s = "", cls = "") => `<div class="kpi"><div class="k">${k}</div><div class="v ${cls}">${v}</div><div class="s">${s || "&nbsp;"}</div></div>`;
  const holdLabel = t(multi ? "kpi.ewHold" : "kpi.hold");

  function renderKpis() {
    if (state.range) {
      const r = rangeStats(state.range.from, state.range.to);
      const ex = isNum(r.ret) && isNum(r.bh) ? r.ret - r.bh : null;
      kpisEl.innerHTML = [
        kpi(t("kpi.rangeRet"), fmtPct(r.ret, 1), t("kpi.strategy"), pnlClass(r.ret)),
        kpi(t("kpi.rangeHold"), fmtPct(r.bh, 1), t("kpi.holdSub"), pnlClass(r.bh)),
        kpi(t("kpi.vsHold"), ex == null ? "—" : (ex >= 0 ? "+" : "−") + fmtNum(Math.abs(ex), 1) + " pp", ex == null ? "" : t(ex >= 0 ? "kpi.beat" : "kpi.lag"), pnlClass(ex)),
        kpi(t("kpi.rangeMdd"), fmtPct(r.mdd, 1), "", "down"),
        kpi(t("kpi.closed"), String(r.n), r.win == null ? "" : t("kpi.winrateN", { v: fmtPct(r.win, 1, false) })),
        kpi(t("kpi.closedPnl"), fmtSignedMoney(r.pnl), t("kpi.closedPnlSub"), pnlClass(r.pnl)),
      ].join("");
      bannerEl.hidden = false;
      const approx = run.equity_series?.length ? "" : `<span class="muted" style="font-size:11.5px">${t("rp.approx")}</span>`;
      bannerEl.innerHTML = `${icon("scan")}<span>${t("rp.rangeBanner", { from: fmtDate(state.range.from), to: fmtDate(state.range.to) })}</span>${approx}
        <button class="btn btn-sm" data-act="clear-range">${t("rp.clear")}</button>`;
      return;
    }
    bannerEl.hidden = true;
    const tr = fmtReturn(m.total_return_pct), bh = fmtReturn(model.bh);
    const sm = 1 + (m.total_return_pct ?? 0) / 100, bm = 1 + (model.bh ?? 0) / 100;
    const vs = isNum(model.bh) && bm > 0 ? (sm >= bm ? t("kpi.timesHold", { k: fmtMult(sm / bm).slice(1) }) : t("kpi.lagHold")) : "";
    kpisEl.innerHTML = [
      kpi(t("kpi.total"), tr.main, tr.sub || `<bdi dir="ltr">${fmtMoney(p.initial_cash)} → ${fmtMoney(m.final_equity)}</bdi>`, pnlClass(m.total_return_pct)),
      kpi(holdLabel, bh.main, vs, pnlClass(model.bh)),
      kpi(t("kpi.annual"), fmtPct(m.annual_return_pct, 1), "", pnlClass(m.annual_return_pct)),
      kpi(t("kpi.mdd"), fmtPct(m.max_drawdown_pct, 1), "", "down"),
      kpi(t("kpi.sharpe"), fmtNum(m.sharpe_ratio, 2), isNum(m.profit_factor) ? `PF ${fmtNum(m.profit_factor, 2)}` : ""),
      kpi(t("kpi.winrate"), fmtPct(m.net_win_rate ?? m.win_rate, 1, false), isNum(m.payoff_ratio) ? t("kpi.payoffN", { v: fmtNum(m.payoff_ratio, 2) }) : ""),
      kpi(t("kpi.trades"), String(m.trade_count ?? "—"), isNum(m.avg_holding_hours) ? t("kpi.avgHoldN", { v: fmtHours(m.avg_holding_hours) }) : ""),
    ].join("");
  }

  function setRange(range, key, zoom = true) {
    state.range = range;
    el.querySelectorAll("[data-preset]").forEach((b) => b.classList.toggle("on", b.dataset.preset === key));
    if (chart) { if (range) chart.setSelection(range.from, range.to, { zoom }); else { chart.clearSelection(); chart.fit(); } }
    renderKpis();
    if (state.tab === "trades") renderDock();
  }

  function applyPreset(key) {
    if (!chart) return;
    if (key === "all") { setRange(null, "all"); return; }
    const full = chart.range();
    let from, to;
    if (key === "1y") { to = full.to; from = to - 365 * 86400; }
    else { const pr = PRESETS.find((x) => x.key === key); from = parseTime(pr.from); to = parseTime(pr.to) + 86399; }
    from = Math.max(from, full.from); to = Math.min(to, full.to);
    if (to <= from) { toast(t("rp.notInRange")); return; }
    setRange({ from, to }, key);
  }

  function toggleSelect(on) {
    state.selectMode = on ?? !state.selectMode;
    chart?.setSelectMode(state.selectMode);
    el.querySelector('[data-act="select"]')?.classList.toggle("on", state.selectMode);
  }

  // ---------- 底部停靠面板 ----------
  function visibleTrades() {
    let rows = trades.map((tr, i) => ({ tr, i }));
    if (state.range) rows = rows.filter(({ tr }) => { const x = parseTime(tr.exit_time); return x != null && x >= state.range.from && x <= state.range.to; });
    if (state.filter === "win") rows = rows.filter(({ tr }) => (tr.net_pnl ?? tr.pnl ?? 0) > 0);
    if (state.filter === "loss") rows = rows.filter(({ tr }) => (tr.net_pnl ?? tr.pnl ?? 0) <= 0);
    const { key, dir } = state.sort;
    const val = ({ tr, i }) => ({
      idx: i, entry: parseTime(tr.entry_time), exit: parseTime(tr.exit_time), pnl: tr.net_pnl ?? tr.pnl,
      pct: tr.net_pnl_pct ?? tr.pnl_pct, hold: tr.holding_hours, notional: tr.entry_notional,
    }[key] ?? 0);
    rows.sort((a, b) => (val(a) - val(b)) * dir);
    return rows;
  }

  const th = (label, key, cls = "") => {
    const on = state.sort.key === key;
    return `<th class="sortable ${cls}" data-sort="${key}">${label}<span class="sort">${on ? (state.sort.dir > 0 ? "▲" : "▼") : ""}</span></th>`;
  };

  function renderTrades() {
    const rows = visibleTrades();
    const capped = (m.trade_count ?? 0) > trades.length ? ` ${t("rp.capped", { n: trades.length })}` : "";
    dockTools.innerHTML = `
      <span class="num">${t("rp.tradesN", { n: rows.length, total: trades.length })}${capped}</span>
      <div class="seg">${["all", "win", "loss"].map((k) => `<button data-filter="${k}" class="${state.filter === k ? "on" : ""}">${t(`rp.filter.${k}`)}</button>`).join("")}</div>`;
    if (!trades.length) { dockBody.innerHTML = `<div class="empty">${t("rp.noTrades")}</div>`; return; }
    dockBody.innerHTML = `<table class="tbl"><thead><tr>
        ${th("#", "idx")}${multi ? `<th>${t("tr.symbol")}</th>` : ""}<th>${t("tr.side")}</th>${th(t("tr.entry"), "entry")}<th class="r">${t("tr.entryPx")}</th>${th(t("tr.exit"), "exit")}<th class="r">${t("tr.exitPx")}</th>
        ${th(t("tr.notional"), "notional", "r")}${th(t("tr.pnl"), "pnl", "r")}${th(t("tr.pct"), "pct", "r")}<th>${t("tr.reason")}</th>${th(t("tr.hold"), "hold", "r")}
      </tr></thead><tbody>${rows.map(({ tr, i }) => {
        const pnl = tr.net_pnl ?? tr.pnl, pct = tr.net_pnl_pct ?? tr.pnl_pct;
        return `<tr class="clickable${state.active === i ? " active" : ""}" data-trade="${i}">
          <td class="muted">${i + 1}</td>${multi ? `<td>${esc(String(tr.symbol || "").replace("USDT", ""))}</td>` : ""}
          <td><span class="badge ${tr.side === "short" ? "down" : "up"}">${esc(side(tr.side))}</span></td>
          <td>${fmtTime(parseTime(tr.entry_time))}</td><td class="r">${fmtNum(tr.entry_price, 2)}</td>
          <td>${tr.exit_time ? fmtTime(parseTime(tr.exit_time)) : `<span class="muted">${t("tr.open")}</span>`}</td><td class="r">${fmtNum(tr.exit_price, 2)}</td>
          <td class="r">${fmtMoney(tr.entry_notional)}</td>
          <td class="r ${pnlClass(pnl)}">${fmtSignedMoney(pnl)}</td>
          <td class="r ${pnlClass(pct)}">${fmtPct(pct, 1)}</td>
          <td>${tr.liquidated ? `<span class="badge danger">${t("reason.liquidation")}</span>` : esc(reason(tr.exit_reason))}</td>
          <td class="r">${fmtHours(tr.holding_hours)}</td></tr>`;
      }).join("")}</tbody></table>`;
  }

  function heatColor(v, lo, hi) {
    if (!isNum(v)) return "transparent";
    const k = hi > lo ? (v - lo) / (hi - lo) : 0.5;
    return `color-mix(in srgb, var(--accent) ${Math.round(8 + k * 62)}%, transparent)`;
  }

  function renderRobust() {
    dockTools.innerHTML = "";
    const rb = run.robustness;
    if (run.robustness_pending) {
      const pr = run.robustness_progress || {};
      const pct = pr.total ? Math.round((pr.done / pr.total) * 100) : 0;
      dockBody.innerHTML = `<div class="dock-pad rb">
        <div class="queue-row">${icon("loader", "spin")}<b>${t("rb.running")}</b>${pr.total ? `<span class="muted num">${t("rb.progress", { done: pr.done, total: pr.total })}</span>` : ""}</div>
        <div class="progress"><i style="width:${pct}%"></i></div>
        <div class="muted" style="font-size:12.5px">${t("rb.runningSub")}</div>
        <div><button class="btn btn-sm" data-act="stop-robust">${icon("x")}${t("rb.stop")}</button></div>
      </div>`;
      return;
    }
    if (!rb) { dockBody.innerHTML = `<div class="empty">${t("rb.none")}</div>`; return; }
    if (!rb.available) {
      const why = rb.reason_key ? t(`rb.reason.${rb.reason_key}`) : rb.reason || t("rb.unavailable");
      dockBody.innerHTML = `<div class="empty">${esc(why)}</div>`;
      return;
    }
    const metricName = (r) => (r.key ? t(`metric.${r.key}`) : r.name);
    // 外 / 内比值只在样本内为正时有意义（回撤两段都是负数，比值表示放大了几倍）。
    // 样本内为负时两段都亏比值也是正数，例如 −26.6 / −18.7 = 1.42，会把变差读成变好
    const ratioOk = (r) => isNum(r.ratio) && isNum(r.is) && (r.key === "max_drawdown_pct" ? r.is < 0 : r.is > 0);
    const ratioColor = (r) => {
      if (!ratioOk(r) || r.key === "max_drawdown_pct" || r.key === "total_return_pct") return "var(--text-3)";
      return r.ratio >= 0.7 ? "var(--green)" : r.ratio >= 0.4 ? "var(--warn)" : "var(--red)";
    };
    const flags = rb.red_flags?.length
      ? rb.red_flags.map((f, i) => `<div class="insight danger">${icon("alert")}<span>${esc(rb.red_flag_keys?.[i] ? t(`rb.flag.${rb.red_flag_keys[i]}`) : f)}</span></div>`).join("")
      : `<div class="insight good">${icon("check")}<span>${t("rb.noFlags")}</span></div>`;
    const isoos = (rb.is_oos || []).map((r) => {
      const note = r.key === "total_return_pct" ? `<span class="muted" title="${esc(t("rb.note.totalTip"))}">${t("rb.note.total")}</span>`
        : r.key === "max_drawdown_pct" ? `<span class="muted">${t("rb.note.mdd")}</span>` : "";
      const ok = ratioOk(r);
      const w = ok ? Math.max(0, Math.min(1.2, r.ratio)) / 1.2 * 100 : 0;
      const pctLike = r.key ? PCT_METRICS.has(r.key) : r.pct;
      const f = (v) => (pctLike ? fmtPct(v, 1, false) : fmtNum(v, 2));
      const na = !ok && isNum(r.ratio) ? ` title="${esc(t("rb.ratioNA"))}"` : "";
      return `<tr><td>${esc(metricName(r))} ${note}</td><td class="r">${f(r.is)}</td><td class="r">${f(r.oos)}</td>
        <td><div class="ratio"${na}><div class="ratio-bar"><i style="width:${w}%;background:${ratioColor(r)}"></i></div><span class="num${ok ? "" : " muted"}" style="width:36px;text-align:end">${ok ? fmtNum(r.ratio, 2) : "—"}</span></div></td></tr>`;
    }).join("");

    const agg = rb.wfo_agg || {};
    const aggCell = (k, fmt) => (agg[k] != null ? `<div class="mini-kpi"><div class="k">${t(`rb.agg.${k}`)}</div><div class="v">${fmt(agg[k])}</div></div>` : "");
    const aggHtml = [
      aggCell("total_windows", (v) => String(v)),
      aggCell("positive_window_ratio", (v) => fmtPct(v * 100, 0, false)),
      aggCell("mean_out_return", (v) => fmtPct(v, 1)),
      aggCell("mean_out_sharpe", (v) => fmtNum(v, 2)),
      aggCell("worst_window_drawdown", (v) => fmtPct(v, 1)),
    ].join("");
    const sampled = rb.sampled ? `<div class="muted" style="font-size:12.5px;margin-top:6px">${icon("info")} ${t("rb.sampled", { total: rb.candidates_total, used: rb.candidates_used })}</div>` : "";
    const windows = rb.wfo_windows || [];
    const winTable = windows.length ? `<h4>${t("rb.windows")} <span class="muted">${t(rb.optimized ? "rb.windowsOpt" : "rb.windowsFixed")}</span></h4>
      <div class="card" style="overflow:auto"><table class="tbl"><thead><tr><th>${t("rb.window")}</th><th>${t("rb.oosRange")}</th><th class="r">${t("rb.ret")}</th><th class="r">${t("kpi.sharpe")}</th><th class="r">${t("rb.dd")}</th><th class="r">${t("kpi.trades")}</th></tr></thead>
      <tbody>${windows.map((w) => `<tr><td class="muted">#${w.index}</td><td><bdi dir="ltr">${esc(String(w.test_start || "").slice(0, 10))} → ${esc(String(w.test_end || "").slice(0, 10))}</bdi></td>
        ${w.insufficient ? `<td colspan="4" class="muted">${t("rb.insufficient")}</td>` : `<td class="r ${pnlClass(w.ret)}">${fmtPct(w.ret, 1)}</td><td class="r">${fmtNum(w.sharpe, 2)}</td><td class="r down">${fmtPct(w.mdd, 1)}</td><td class="r">${w.trades ?? "—"}${w.empty ? ` <span class="badge">${t("rb.emptyWin")}</span>` : ""}</td>`}</tr>`).join("")}</tbody></table></div>` : "";

    let drift = "";
    if (rb.wfo_params?.length) {
      const keys = Object.keys(rb.wfo_params[0].params);
      const mode = {};
      keys.forEach((k) => {
        const cnt = new Map();
        rb.wfo_params.forEach((w) => cnt.set(String(w.params[k]), (cnt.get(String(w.params[k])) || 0) + 1));
        mode[k] = [...cnt.entries()].sort((a, b) => b[1] - a[1])[0][0];
      });
      const changing = keys.filter((k) => rb.wfo_params.some((w) => String(w.params[k]) !== mode[k]));
      drift = `<h4>${t("rb.params")} <span class="muted">${t("rb.paramsSub", { n: changing.length, total: keys.length })}</span></h4>
        <div class="card" style="overflow:auto"><table class="tbl mono-head"><thead><tr><th>${t("rb.window")}</th>${keys.map((k) => `<th class="r">${esc(k)}</th>`).join("")}</tr></thead>
        <tbody>${rb.wfo_params.map((w) => `<tr><td class="muted">#${w.window}</td>${keys.map((k) => `<td class="r ${String(w.params[k]) !== mode[k] ? "drift" : ""}">${esc(w.params[k])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
    }

    let hm = "";
    const H = rb.heatmap;
    if (H?.matrix?.length) {
      const flat = H.matrix.flat().filter(isNum);
      const lo = Math.min(...flat), hi = Math.max(...flat);
      const ys = H.y_values || [null];
      hm = `<h4>${t("rb.heatmap")} <span class="muted">${esc(H.metric || "")} · ${t("rb.heatmapSub")}</span></h4>
        <div class="card" style="overflow:auto" dir="ltr"><table class="tbl heat"><thead><tr><th>${esc(H.y_param || "")}${H.y_param ? " \\ " : ""}${esc(H.x_param)}</th>${H.x_values.map((x) => `<th class="r">${esc(x)}</th>`).join("")}</tr></thead>
        <tbody>${H.matrix.map((row, yi) => `<tr><td class="muted">${esc(ys[yi] ?? "")}</td>${row.map((v) => `<td class="r" style="background:${heatColor(v, lo, hi)}">${fmtNum(v, 2)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
    } else if (H?.best) {
      hm = `<h4>${t("rb.heatmap")} <span class="muted">${esc(H.metric || "")}</span></h4><div class="dim" style="font-size:13px">${t("rb.best")} <span class="mono">${esc(typeof H.best === "object" ? Object.entries(H.best).map(([k, v]) => `${k}=${v}`).join(" · ") : H.best)}</span> <bdi dir="ltr">→ <b>${fmtNum(H.value, 3)}</b></bdi>
        <span class="muted">${t("rb.bestOnly")}</span></div>`;
    }

    const degr = rb.degradation_reason_key ? t(`rb.reason.${rb.degradation_reason_key}`) : rb.degradation_reason;
    dockBody.innerHTML = `<div class="dock-pad rb">
      <div>${flags}</div>
      ${isoos ? `<div><h4>${t("rb.isoos")} <span class="muted">${t("rb.isoosSub", { pct: rb.is_pct ?? 70, split: esc(rb.split || "—") })}</span></h4>
        <div class="card"><table class="tbl"><thead><tr><th>${t("rb.metric")}</th><th class="r">${t("rb.is")}</th><th class="r">${t("rb.oos")}</th><th>${t("rb.ratio")}</th></tr></thead><tbody>${isoos}</tbody></table></div></div>`
        : degr ? `<div class="muted">${esc(degr)}</div>` : ""}
      ${aggHtml ? `<div><h4>${t("rb.wfo")}</h4><div class="wfo-kpis">${aggHtml}</div>${sampled}</div>` : ""}
      ${winTable ? `<div>${winTable}</div>` : ""}
      ${drift ? `<div>${drift}</div>` : ""}
      ${hm ? `<div>${hm}</div>` : ""}
      ${rb.raw ? `<details class="raw"><summary>${t("rb.raw")}</summary><pre dir="ltr">${esc(rb.raw)}</pre></details>` : ""}
    </div>`;
  }

  function reviewBlock() {
    const rv = run.review;
    if (!rv) return `<div class="muted" style="font-size:12.5px">${t("review.none")}</div>`;
    const b = rv.behavior || {};
    const facts = b.ok
      ? t("review.behaviorOk", { bars: b.synthetic_bars ?? "—", n: b.trade_count ?? 0 })
        + (b.used_short ? t("review.usedShort") : "") + (b.deterministic === false ? ` <b>${t("review.nondeterministic")}</b>` : "")
      : b.error ? esc(t("review.behaviorFail", { msg: b.error })) : "";
    const summary = rv.summary_key
      ? t(`review.${rv.summary_key}`) + (rv.match_summary ? `: ${rv.match_summary}` : "")
      : rv.match_summary || "";
    return `<div class="review-box">
      <div class="review-score">${isNum(rv.match_score) ? `<b>${Math.floor(rv.match_score)}</b><span>${t("review.matchLabel")}</span>` : `<b>—</b><span>${t("review.notReviewed")}</span>`}</div>
      <div class="review-text"><div>${esc(summary)}</div>${facts ? `<div class="muted" style="margin-top:4px">${facts}</div>` : ""}</div>
    </div>`;
  }

  function renderCode() {
    if (state.editing) {
      dockTools.innerHTML = `<button class="btn btn-sm" data-act="edit-cancel">${t("common.cancel")}</button><button class="btn btn-sm btn-primary" data-act="edit-run">${icon("play")}${t("code.runThis")}</button>`;
      dockBody.innerHTML = `<div class="dock-pad" style="height:100%;display:flex;flex-direction:column;gap:8px">
        <div class="muted" style="font-size:12px">${t("code.editNote")}</div>
        <textarea class="code-edit" spellcheck="false" dir="ltr">${esc(run.code || "")}</textarea></div>`;
      return;
    }
    dockTools.innerHTML = `<button class="btn btn-sm" data-act="copy">${icon("copy")}${t("code.copy")}</button>${opts.onRerunCode ? `<button class="btn btn-sm" data-act="edit">${icon("edit")}${t("code.edit")}</button>` : ""}`;
    const rules = run.rules?.length ? `<div><h4 style="margin:0 0 6px;font-size:13px">${t("code.rules")}</h4><dl class="rules">${run.rules.map((r) => `<dt>${esc(r.label)}</dt><dd>${esc(r.value)}</dd>`).join("")}</dl></div>` : "";
    dockBody.innerHTML = `<div class="dock-pad" style="display:flex;flex-direction:column;gap:14px">${reviewBlock()}${rules}</div>
      ${run.code ? `<pre class="code-block" dir="ltr">${esc(run.code)}</pre>` : `<div class="empty">${t("code.none")}</div>`}`;
  }

  function renderParams() {
    dockTools.innerHTML = "";
    const rows = Object.entries(p).map(([k, v]) => `<dt>${esc(paramLabel(k))}</dt><dd>${esc(Array.isArray(v) ? v.join(", ") : v)}</dd>`).join("");
    const prompt = run.prompt ? `<h4 style="margin:18px 0 6px;font-size:13px">${t("params.prompt")}</h4><pre class="prompt-pre">${esc(run.prompt)}</pre>` : "";
    dockBody.innerHTML = `<div class="dock-pad"><dl class="kv">${rows}</dl>${prompt}</div>`;
  }

  function renderDock() {
    el.querySelectorAll(".dock-tab").forEach((b) => b.classList.toggle("on", b.dataset.tab === state.tab));
    ({ trades: renderTrades, robust: renderRobust, code: renderCode, params: renderParams }[state.tab] || renderTrades)();
  }

  // ---------- 稳健性还在算：轮询进度直到算完 ----------
  function pollRobustness() {
    if (!run.robustness_pending || destroyed) return;
    pollTimer = setTimeout(async () => {
      try {
        const fresh = await api.run(run.id);
        if (destroyed) return;
        run = { ...run, robustness: fresh.robustness, robustness_pending: fresh.robustness_pending, robustness_progress: fresh.robustness_progress,
          red_flags: fresh.red_flags, oos_annual_ratio: fresh.oos_annual_ratio };
        if (!fresh.robustness_pending) {
          renderInsights();
          if (state.tab === "robust") renderDock();
          opts.onRobustnessReady?.(fresh);
          return;
        }
        if (state.tab === "robust") renderDock();
      } catch { /* 网络抖动：下一轮再试 */ }
      pollRobustness();
    }, 2500);
  }

  // ---------- 事件 ----------
  el.addEventListener("click", (e) => {
    const tg = e.target.closest("button, tr[data-trade], th[data-sort]");
    if (!tg || !el.contains(tg)) return;
    if (tg.dataset.preset) return applyPreset(tg.dataset.preset);
    if (tg.dataset.tab) { state.tab = tg.dataset.tab; return renderDock(); }
    if (tg.dataset.filter) { state.filter = tg.dataset.filter; return renderTrades(); }
    if (tg.dataset.sort) {
      const k = tg.dataset.sort;
      state.sort = { key: k, dir: state.sort.key === k ? -state.sort.dir : k === "idx" || k === "entry" || k === "exit" ? 1 : -1 };
      return renderTrades();
    }
    if (tg.dataset.trade != null) {
      state.active = +tg.dataset.trade;
      chart?.focusTrade(state.active);
      el.querySelectorAll("tr[data-trade]").forEach((r) => r.classList.toggle("active", +r.dataset.trade === state.active));
      return;
    }
    switch (tg.dataset.act) {
      case "close": return opts.onClose?.();
      case "focus": return opts.onFocusToggle?.();
      case "select": return toggleSelect();
      case "fit": state.active = null; chart?.focusTrade(-1); chart?.fit(); return;
      case "clear-range": return setRange(null, "all");
      case "log": state.log = !state.log; chart?.setLog(state.log); tg.classList.toggle("on", state.log); return;
      case "copy":
        navigator.clipboard?.writeText(run.code || "").then(() => toast(t("code.copied")), () => toast(t("code.copyFailed")));
        return;
      case "edit": state.editing = true; return renderCode();
      case "edit-cancel": state.editing = false; return renderCode();
      case "edit-run": {
        const code = el.querySelector(".code-edit")?.value || "";
        if (!code.trim()) { toast(t("code.empty")); return; }
        state.editing = false;
        renderCode();
        return opts.onRerunCode?.(code, run);
      }
      case "stop-robust":
        tg.disabled = true;
        api.stopRobustness(run.id).then((r) => toast(t(r.stopped ? "rb.stopping" : "rb.stopGone"))).catch((err) => toast(err.message));
        return;
    }
  });

  const onKey = (e) => { if (e.key === "Escape" && state.selectMode) toggleSelect(false); };
  document.addEventListener("keydown", onKey);

  // 拖动调整停靠面板高度
  const resizer = $(".dock-resizer"), dock = $(".dock");
  resizer.addEventListener("pointerdown", (e) => {
    resizer.setPointerCapture(e.pointerId);
    const startY = e.clientY, startH = dock.offsetHeight;
    const max = el.clientHeight - 260;
    const move = (ev) => { dock.style.height = `${Math.max(120, Math.min(max, startH - (ev.clientY - startY)))}px`; };
    const up = () => { resizer.removeEventListener("pointermove", move); resizer.removeEventListener("pointerup", up); };
    resizer.addEventListener("pointermove", move);
    resizer.addEventListener("pointerup", up);
  });

  renderKpis();
  renderInsights();
  renderDock();
  if (opts.range && opts.range !== "all") applyPreset(opts.range);
  pollRobustness();

  return {
    run,
    destroy() {
      if (destroyed) return;
      destroyed = true; clearTimeout(pollTimer); chart?.destroy(); document.removeEventListener("keydown", onKey);
    },
    setRange: (key) => applyPreset(key),
    openTab: (tab) => { state.tab = tab; renderDock(); },
  };
}
