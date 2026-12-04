// 报告面板（图表终端）：指标 + 主图（框选区间统计）+ 底部停靠面板（成交 / 稳健性 / 代码与审查 / 参数）
import { api } from "./api.js";
import { loadRunModel } from "./runmodel.js";
import { renderPortfolio } from "./portfolio.js";
import { researchView } from "./research-view.js";
import { createRunChart } from "./chart.js";
import { buildInsights, INSIGHT_ICON, SHOWN_IN_KPIS } from "./insights.js";
import { icon } from "./icons.js";
import { toast, closePopover, popover } from "./ui.js";
import { auditBadge, auditBanner, auditNote, openAuditDetails } from "./audit.js";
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
    model = await loadRunModel(runId, { record: opts.record });
  } catch (e) {
    el.innerHTML = `<div class="empty">${esc(t("rp.loadFailed", { msg: e.message }))}</div>`;
    return { destroy() {}, setRange() {}, openTab() {} };
  }
  let { run } = model;
  const { symbols, bars, equity } = model;
  const multi = symbols.length > 1;
  const m = run.metrics || {}, p = run.params || {};
  const trades = run.trades || [];
  const fills = run.fills || [];
  const portfolio = run.portfolio;
  const research = researchView(run);
  let disposePortfolio = null;
  const hasFiles = Boolean(run.artifacts?.length || run.notes || run.data_sources?.length);
  // 只有研究记录、没有任何指标和权益的外部条目：不摆一排「—」和空图，直接看来源文件
  const evidenceOnly = Boolean(run.external) && (run.kind === "evidence" || (hasFiles && !equity.length && !Object.values(m).some(isNum)));
  const defaultTab = evidenceOnly ? "files" : !trades.length && fills.length ? "fills" : "trades";
  const state = { tab: opts.tab || defaultTab, filter: "all", sort: { key: "idx", dir: 1 }, range: null, selectMode: false, log: true, active: null, editing: false };
  let destroyed = false, pollTimer = null;
  const start = parseTime(p.actual_start), end = parseTime(p.actual_end);
  const actualRange = start != null && end != null ? fmtDate(start) + " → " + fmtDate(end) : "";
  // 成本设置：报告头部写明这次回测用的手续费率和滑点；悬停可看整段实际付出的金额（服务端按完整成交明细合计）
  const pctText = (v) => (isNum(v) ? `${+v}%` : "—");
  const costTotals = run.cost_totals || null;
  const money = (v) => (isNum(v) ? `${fmtNum(v)}${p.currency ? " " + p.currency : run.external ? "" : " USDT"}` : "—");
  const costTip = !costTotals ? "" : costTotals.capped ? t("rp.costCapped", { kept: costTotals.kept, n: costTotals.trades })
    : t(costTotals.basis === "fills" ? "rp.costFillTip" : "rp.costTip", { fee: money(costTotals.fee), slip: money(costTotals.slippage), n: costTotals.trades });
  const hasCost = isNum(p.fee_rate_percent) || isNum(p.slippage_percent);
  const costHtml = (always) => (always || hasCost)
    ? `<span class="rp-cost"${costTip ? ` title="${esc(costTip)}"` : ""}>${esc(t("cfg.fee"))} ${pctText(p.fee_rate_percent)} · ${esc(t("cfg.slip"))} ${pctText(p.slippage_percent)}</span>` : "";
  const posText = isNum(p.position_size_percent) ? ` · ${esc(t("cfg.pos"))} ${pctText(p.position_size_percent)}` : "";
  // 由问询的实验草稿生成的版本：注明父报告，点开回到父报告
  const parent = run.lineage?.parent;
  const parentHref = parent?.ref?.kind === "run" ? "#/studio?run=" + encodeURIComponent(parent.ref.run_id)
    : parent?.ref?.kind === "library" ? "#/studio?" + new URLSearchParams({ source: parent.ref.source_id, report: parent.ref.report_id }) : "";
  const lineage = parent ? ` · <a class="rp-lineage" href="${esc(parentHref)}" title="${esc(t("inq.derivedTip"))}">${icon("sparkles")}${esc(t("inq.derived", { name: parent.title || parent.key }))}</a>` : "";
  const sourceMeta = [p.symbol, p.timeframe, actualRange,
    isNum(p.initial_cash) ? fmtMoney(p.initial_cash) + (p.currency ? " " + p.currency : "") : ""].filter(Boolean).join(" · ");

  // 版本徽标悬停：回测时间（头部的元信息行只留这次回测的设置）
  const ranAt = run.timestamp ? t("rp.ranAt", { ts: String(run.timestamp).slice(0, 16) }) : "";
  // 布局从上到下：标题与设置 → 指标 → 提示行 → 图表工具条 + 图表 → 停靠面板。工具条紧挨着它控制的图表
  el.innerHTML = `
    <div class="rp-head">
      <div class="rp-head-main">
        <div class="rp-title"><span class="t">${esc(run.title)}</span>${run.version != null ? `<span class="badge"${ranAt ? ` title="${esc(ranAt)}"` : ""}>v${run.version}</span>` : ""}${run.external ? "" : '<span class="rp-audit-slot"></span>'}
          ${run.external_validation ? '<span class="badge ' + (run.external_validation.status === "failed" ? "danger" : "muted") +
            '" title="' + esc(t("portfolio.externalTip")) + '">' + esc(t("portfolio.external." + run.external_validation.status)) + '</span>' : ""}
          ${isNum(run.review?.match_score) ? `<span class="badge ok" title="${esc(t("review.scoreTip"))}">${t("review.match", { n: Math.floor(run.review.match_score) })}</span>` : ""}</div>
        <div class="rp-meta">${run.external ? esc(sourceMeta || t(evidenceOnly ? "library.evidence" : "library.report")) + (hasCost ? " · " + costHtml(false) : "") : `${esc(p.symbol || "—")} · ${esc(p.timeframe || "—")} · <bdi dir="ltr">${esc(String(p.actual_start || "").slice(0, 10))} → ${esc(String(p.actual_end || "").slice(0, 10))}</bdi> · ${esc(p.leverage ?? "—")}x · ${t("rp.initial", { cash: fmtMoney(p.initial_cash) })}${posText} · ${costHtml(true)}`}${lineage}</div>
      </div>
      <div class="rp-actions">
        ${opts.onAsk ? `<button class="btn btn-sm rp-ask" data-act="ask" title="${esc(t("inq.askThisTip"))}">${icon("sparkles")}<span>${t("inq.askThis")}</span></button>` : ""}
        ${opts.onCollapse ? `<button class="btn btn-ghost btn-sm icon-btn rp-collapse" data-act="collapse" title="${esc(t("layout.collapseReport"))}" aria-label="${esc(t("layout.collapseReport"))}">${icon("panelRight")}</button>` : ""}
        <button class="btn btn-ghost btn-sm icon-btn" data-act="focus" title="${esc(t(opts.focus ? "rp.unfocus" : "rp.focus"))}">${icon(opts.focus ? "minimize" : "maximize")}</button>
        <button class="btn btn-ghost btn-sm icon-btn" data-act="close" title="${esc(t("rp.close"))}">${icon("x")}</button>
      </div>
    </div>
    <div class="rp-audit-wrap">${run.import_issues?.length ? `<div class="rp-audit warn" role="alert">
      ${icon("alert")}<div class="rp-audit-t"><span>${esc(run.import_issues.join(" · "))}</span></div></div>` : ""}</div>
    <div class="range-banner" hidden></div>
    <div class="kpis"></div>
    ${research?.summary || ""}
    <div class="rp-notes" hidden></div>
    <div class="rp-toolbar">
      <div class="seg seg-sm rp-presets" role="group">${PRESETS.map((pr) => `<button class="${pr.key === "all" ? "on" : ""}" data-preset="${pr.key}">${t(`rp.preset.${pr.key}`)}</button>`).join("")}</div>
      <div class="rp-tools">
        <button class="btn btn-ghost btn-sm rp-compare" data-act="compare" aria-haspopup="menu" title="${esc(t("rp.compareTip"))}">${icon("compare")}<span data-compare-label></span>${icon("chevronDown")}</button>
        <span class="sep"></span>
        <button class="btn btn-ghost btn-sm" data-act="select" title="${esc(t("rp.selectTip"))}">${icon("scan")}<span>${t("rp.select")}</span></button>
        <button class="btn btn-ghost btn-sm on" data-act="log" title="${esc(t("rp.logTip"))}">${t("rp.log")}</button>
        <button class="btn btn-ghost btn-sm icon-btn" data-act="fit" title="${esc(t("rp.fit"))}">${icon("reset")}</button>
        <span class="sep" data-pane-sep hidden></span>
        <span class="pane-toggles" role="group" title="${esc(t("rp.panesTip"))}"></span>
      </div>
    </div>
    <div class="insight warn rp-note" hidden></div>
    <div class="chart-wrap" dir="ltr"></div>
    <div class="dock-resizer" title="${esc(t("rp.resize"))}"></div>
    <div class="dock">
      <div class="dock-tabs">
        ${evidenceOnly ? "" : `<button class="dock-tab" data-tab="trades">${t(run.contract_version === 2 ? "rp.tab.episodes" : "rp.tab.trades")} <span class="badge num">${m.trade_count ?? (run.external && !trades.length ? "—" : trades.length)}</span></button>
        ${fills.length ? '<button class="dock-tab" data-tab="fills">' + t("portfolio.fills") + ' <span class="badge num">' +
          esc(String(m.fill_count ?? fills.length)) + '</span></button>' : ""}
        ${portfolio ? '<button class="dock-tab" data-tab="portfolio">' + icon("compare") + t("portfolio.tab") + '</button>' : ""}
        <button class="dock-tab" data-tab="robust">${icon("shield")}${t("rp.tab.robust")}<span data-robust-flag></span></button>
        <button class="dock-tab" data-tab="code">${icon("code")}${t("rp.tab.code")}</button>
        <button class="dock-tab" data-tab="params">${t("rp.tab.params")}</button>`}
        ${hasFiles ? `<button class="dock-tab" data-tab="files">${icon("file")}${t("library.files")}</button>` : ""}
        <div class="dock-tools"></div>
      </div>
      <div class="dock-body"></div>
    </div>`;

  const $ = (s) => el.querySelector(s);
  const kpisEl = $(".kpis"), bannerEl = $(".range-banner"), dockBody = $(".dock-body"), dockTools = $(".dock-tools");

  // ---------- 提示行：核验提醒 + 指标格里没写到的判读（样本外、稳健性红旗、交易太少、连亏……），一行小字 ----------
  function renderNotes() {
    const ins = buildInsights(m, { bh: model.bh, leverage: p.leverage, robustness: run.robustness?.available ? run.robustness : null })
      .filter((i) => !SHOWN_IN_KPIS.has(i.key));
    const notes = $(".rp-notes");
    notes.innerHTML = (run.external ? "" : auditNote(run.audit)) +
      ins.map((i) => `<span class="rp-note-item ${i.level}" title="${esc(i.text)}">${icon(INSIGHT_ICON[i.level])}<span class="t">${esc(i.short)}</span></span>`).join("");
    notes.hidden = !notes.children.length;
    const flag = $("[data-robust-flag]");
    if (flag) flag.innerHTML = run.robustness_pending ? ` ${icon("loader", "spin")}` : "";
  }
  const renderInsights = renderNotes;

  // ---------- 二次审核：徽标；未通过时醒目提示条、指标格变灰，有提醒时进提示行 ----------
  function renderAudit() {
    if (run.external) return;
    const slot = $(".rp-audit-slot");
    if (slot) slot.innerHTML = auditBadge(run.audit?.status, { act: run.audit ? "audit" : "audit-run" });
    $(".rp-audit-wrap").innerHTML = auditBanner(run.audit, { canRerun: Boolean(opts.onRerunCode && run.code && !p.data_binding_version) });
    kpisEl.classList.toggle("distrust", run.audit?.status === "failed");
    renderNotes();
  }

  async function runAudit() {
    closePopover();
    const slot = $(".rp-audit-slot");
    if (slot) slot.innerHTML = `<span class="badge audit-badge">${icon("loader", "spin")}<span>${esc(t("audit.running"))}</span></span>`;
    try {
      const res = await api.auditRun(run.id);
      if (destroyed) return;
      run = { ...run, audit: res.audit };
      renderAudit();
      opts.onAudited?.(res.audit);
    } catch (err) {
      if (!destroyed) { toast(err.message); renderAudit(); }
    }
  }

  // ---------- 主图 ----------
  let chart = null;
  const wrap = $(".chart-wrap");
  // 有带时间的权益曲线就画图；K 线只是锦上添花（本地缺数据、外部只交付了权益和成交时也要能看）
  const canChart = equity.length > 0;
  if (canChart) {
    const initialCash = p.initial_cash || m.initial_cash || equity[0][1];
    const drawdown = run.drawdown_series;
    const drawdownLabel = t(drawdown?.length && p.drawdown_basis === "intrabar_envelope" ? "rp.envelopeDd" :
      drawdown?.length && p.drawdown_basis !== "close" ? "chart.drawdown" : "rp.closeDd");
    const onSelect = (from, to) => { setRange({ from, to }, "custom", false); toggleSelect(false); };
    const lines = portfolio ? Object.entries(portfolio.assets).map(([symbol, asset]) => ({ symbol, closes: asset.close }))
      : multi ? symbols.filter((s) => bars.get(s)?.length).map((s) => ({ symbol: s, bars: bars.get(s) })) : undefined;
    // 持有线优先用留档里和权益逐点对齐的序列（回测时用同一份 K 线算的；旧记录在核验重跑一致后补上），
    // 没有时才在本地价格可信的情况下现算（deriveBenchmark）
    const storedHold = (run.benchmark_series || []).filter(([, v]) => isNum(v));
    const benchmark = portfolio?.benchmark_equity || (storedHold.length ? storedHold : undefined);
    const benchmarkLabel = run.external && benchmark?.length ? String(p.benchmark_id) : t(multi ? "kpi.ewHold" : "kpi.hold");
    // 组合：各标的实际仓位画成主图里的「仓位」格；十字光标移动时「组合」页的持仓构成跟着变
    const exposures = portfolio ? Object.entries(portfolio.assets).map(([symbol, asset]) => ({ symbol, data: asset.exposure_pct || [] }))
      .filter((x) => x.data.length) : undefined;
    const onCrosshair = portfolio ? (tm) => disposePortfolio?.setTime?.(tm) : undefined;
    chart = createRunChart(wrap, { lines, bars: bars.get(symbols[0]) || [], equity, drawdown, drawdownLabel,
      trades, initialCash, onSelect, benchmark, benchmarkLabel, exposures, onCrosshair,
      heldUnknownTimes: research?.times,
      deriveBenchmark: !portfolio && !run.external && !model.detachedPrices && !model.approximatePrices &&
        bars.size === symbols.length && isNum(model.bh) });
    const missing = symbols.filter((s) => !bars.get(s)?.length && !portfolio?.assets[s]?.close.length);
    if (model.detachedPrices || model.approximatePrices || (missing.length && (portfolio || (!run.external && !p.data_binding_version) || model.klineError))) {
      const note = $(".rp-note");
      note.hidden = false;
      const why = model.detachedPrices ? t("rp.detachedPrices") : model.approximatePrices ? t("rp.approximatePrices")
        : model.klineError && !model.klineNoReply ? t("rp.noKline", { msg: model.klineError })
        : t("rp.noKlineData", { symbols: missing.join(", ") });
      note.innerHTML = `${icon("alert")}<span>${esc(why)}</span>`;
    }
  } else {
    wrap.style.flex = "0 0 auto";
    wrap.style.minHeight = "0";
    const why = model.klineError ? esc(t("rp.klineFailed", { msg: model.klineError }))
      : esc(run.external ? t("library.noEquity") : t("rp.legacy", { v: run.record_version || "run_v1" }));
    if (evidenceOnly) {
      wrap.style.display = "none";
      kpisEl.style.display = "none";
    } else wrap.innerHTML = `<div class="empty" style="padding:24px">${why}</div>`;
    $(".dock-resizer").hidden = true;
    $(".rp-toolbar").hidden = true;
    $(".dock").style.flex = "1";
    $(".dock").style.height = "auto";
  }

  // ---------- 图格开关：K 线 / 权益 / 回撤可以单独看，也可以任意组合（记在本机，下次打开报告沿用） ----------
  const PANES_KEY = "qtbs.panes";
  let paneVis = {};
  try { paneVis = JSON.parse(localStorage.getItem(PANES_KEY) || "{}") || {}; } catch { paneVis = {}; }
  function renderPaneToggles() {
    const box = $(".pane-toggles");
    const keys = chart?.panes?.() || [];
    if (!box || keys.length < 2) return;
    $("[data-pane-sep]").hidden = false;
    // 多标的时第一格是各标的的归一化走势，不是 K 线
    const label = (k) => t(k === "price" && (multi || portfolio) ? "rp.pane.prices" : `rp.pane.${k}`);
    box.innerHTML = keys.map((k) => `<button class="${paneVis[k] !== false ? "on" : ""}" data-pane="${k}" aria-pressed="${paneVis[k] !== false}"><i></i>${label(k)}</button>`).join("");
  }
  function togglePane(k) {
    const keys = chart?.panes?.() || [];
    const next = { ...paneVis, [k]: paneVis[k] === false };
    if (!keys.some((x) => next[x] !== false)) { toast(t("rp.paneLast")); return; }
    paneVis = next;
    try { localStorage.setItem(PANES_KEY, JSON.stringify(paneVis)); } catch { /* 隐私模式：本次有效即可 */ }
    chart.setPanes(paneVis);
    renderPaneToggles();
  }
  if (chart?.setPanes) {
    if (Object.values(paneVis).includes(false)) chart.setPanes(paneVis);
    renderPaneToggles();
  }

  // ---------- 权益格的对比对象：默认买入持有，也可以换成另一条策略 ----------
  // 对齐：从两条权益都有值的第一个时点起，把对方按本策略当时的权益等比换算，之后两者的比值就是相对表现；
  // 买入持有本身就和权益逐点对齐（留档的 benchmark_series），另一条策略按「此刻或之前最近一点」取值
  const holdName = t(multi ? "kpi.ewHold" : "kpi.hold");
  let compare = null;   // null = 买入持有；否则 { id, name }
  function renderCompareLabel() {
    const label = $("[data-compare-label]");
    if (label) label.textContent = t("rp.compareWith", { name: compare ? compare.name : holdName });
  }
  const asOf = (series, tm) => { const i = floorAt(series.map((x) => x[0]), tm); return series[Math.max(0, i)]?.[1]; };
  async function useCompare(id) {
    closePopover();
    if (!chart?.setBenchmark) return;
    if (!id) { compare = null; chart.setBenchmark(null); renderCompareLabel(); return; }
    try {
      const other = await api.run(id);
      const theirs = (other.equity_series || []).filter(([, v]) => isNum(v));
      if (destroyed) return;
      if (!theirs.length || !equity.length) { toast(t("rp.compareEmpty")); return; }
      const start = Math.max(equity[0][0], theirs[0][0]), end = equity[equity.length - 1][0];
      const a = asOf(equity, start), b = asOf(theirs, start);
      if (!(start < end) || !isNum(a) || !isNum(b) || b <= 0) { toast(t("rp.compareEmpty")); return; }
      const points = theirs.filter(([tm]) => tm >= start && tm <= end).map(([tm, v]) => [tm, (v * a) / b]);
      if (points[0]?.[0] !== start) points.unshift([start, a]);
      compare = { id, name: `${other.title}${other.version != null ? ` · v${other.version}` : ""}` };
      chart.setBenchmark(points, { name: compare.name });
      renderCompareLabel();
    } catch (err) { if (!destroyed) toast(err.message); }
  }
  async function openCompareMenu(anchor) {
    let list = [];
    try { list = (await api.runs()).runs || []; } catch (err) { toast(err.message); return; }
    if (destroyed) return;
    const t0 = equity[0]?.[0], t1 = equity[equity.length - 1]?.[0];
    const overlaps = (r) => { const a = parseTime(r.start), b = parseTime(r.end); return a != null && b != null && a < t1 && b > t0; };
    const cands = list.filter((r) => r.id !== run.id && r.has_detail && overlaps(r));
    const item = (r) => {
      const ret = fmtReturn(r.total_return_pct);
      return `<button class="menu-item${compare?.id === r.id ? " on" : ""}" role="menuitemradio" aria-checked="${compare?.id === r.id}" data-cmp="${esc(r.id)}">${icon("trend")}
        <span>${esc(r.title)}${r.version != null ? ` · v${r.version}` : ""}<small><bdi dir="ltr">${esc(String(r.symbol || ""))} · ${esc(String(r.start || "").slice(0, 10))} → ${esc(String(r.end || "").slice(0, 10))}</bdi> · ${esc(ret.main)}</small></span></button>`;
    };
    const same = cands.filter((r) => r.thread && r.thread === run.thread), others = cands.filter((r) => !r.thread || r.thread !== run.thread);
    const hold = chart.hasHold();
    const html = `<div class="menu cmp-menu" role="menu">
      <button class="menu-item${!compare ? " on" : ""}" role="menuitemradio" aria-checked="${!compare}" data-cmp=""${hold ? "" : " disabled"}>${icon("candles")}
        <span>${esc(holdName)}<small>${esc(t(hold ? "rp.compareHoldSub" : "rp.compareNoHold"))}</small></span></button>
      ${same.length ? `<div class="menu-head">${esc(t("rp.compareSame"))}</div>${same.map(item).join("")}` : ""}
      ${others.length ? `<div class="menu-head">${esc(t("rp.compareOther"))}</div>${others.slice(0, 40).map(item).join("")}` : ""}
      ${cands.length ? "" : `<div class="menu-note">${esc(t("rp.compareNone"))}</div>`}
    </div>`;
    popover(anchor, html, (pop) => pop.addEventListener("click", (e) => {
      const b = e.target.closest("[data-cmp]");
      if (b && !b.disabled) useCompare(b.dataset.cmp);
    }), { cls: "popover-menu cmp-pop", align: "end" });
  }
  renderCompareLabel();
  if (!chart?.setBenchmark) $('[data-act="compare"]')?.setAttribute("hidden", "");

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
    return rets.length === symbols.length && rets.length ? (rets.reduce((a, x) => a + x, 0) / rets.length) * 100 : null;
  }
  // 普通区间按平仓时间归入；最大回撤区间取这段时间里持有过的交易（开仓在谷底前、平仓在峰值后）
  function tradeInRange(tr, r) {
    if (r.kind === "mdd") {
      const a = parseTime(tr.entry_time), b = parseTime(tr.exit_time) ?? Infinity;
      return a != null && a <= r.to && b >= r.from;
    }
    const x = parseTime(tr.exit_time);
    return x != null && x >= r.from && x <= r.to;
  }
  const tradePnl = (tr) => tr.net_pnl ?? tr.pnl ?? 0;

  const completeTrades = isNum(m.trade_count) && m.trade_count === trades.length;

  function rangeStats(r) {
    const { from, to } = r;
    const e0 = valAt(from), e1 = valAt(to);
    let peak = -Infinity, mdd = null;
    for (const [ts, v] of equity) {
      if (ts < from || ts > to || !isNum(v)) continue;
      peak = Math.max(peak, v);
      if (peak > 0) mdd = Math.min(mdd ?? 0, (v / peak - 1) * 100);
    }
    const idx = trades.map((tr, i) => i).filter((i) => tradeInRange(trades[i], r));
    const netValid = (tr) => isNum(tr.net_pnl ?? tr.pnl);
    const hasTotals = completeTrades && idx.every((i) => netValid(trades[i]));
    const wins = hasTotals ? idx.filter((i) => tradePnl(trades[i]) > 0).length : null;
    return {
      ret: isNum(e0) && isNum(e1) && e0 > 0 ? (e1 / e0 - 1) * 100 : null,
      bh: model.detachedPrices || model.approximatePrices ? null : holdReturn(from, to),
      mdd, n: completeTrades ? idx.length : null, win: wins != null && idx.length ? wins / idx.length * 100 : null,
      pnl: hasTotals ? idx.reduce((sum, i) => sum + tradePnl(trades[i]), 0) : null, idx,
    };
  }

  // ---------- 最大回撤区间 ----------
  // 新回测的指标里有精确起止（按完整权益曲线、盘中口径算）；旧记录只能从抽样曲线估，可能差几根、错过谷底
  const ddWin = (() => {
    const pt = parseTime(m.max_drawdown_peak_time), tt = parseTime(m.max_drawdown_trough_time);
    if (pt != null && tt != null && tt >= pt) {
      return { from: pt, to: tt, recovered: parseTime(m.max_drawdown_recovery_time), peakEq: m.max_drawdown_peak_equity,
        troughEq: m.max_drawdown_trough_equity, pct: m.max_drawdown_pct, approx: false };
    }
    if (equity.length < 2 || !isNum(m.max_drawdown_pct) || m.max_drawdown_pct >= 0) return null;
    let peak = -Infinity, pi = 0, depth = 0, a = -1, b = -1;
    equity.forEach(([, v], i) => {
      if (v > peak) { peak = v; pi = i; }
      const d = peak > 0 ? v / peak - 1 : 0;
      if (d < depth) { depth = d; a = pi; b = i; }
    });
    if (b <= a) return null;
    const back = equity.findIndex(([, v], i) => i > b && v >= equity[a][1]);
    return { from: equity[a][0], to: equity[b][0], recovered: back > 0 ? equity[back][0] : null,
      peakEq: equity[a][1], troughEq: equity[b][1], pct: m.max_drawdown_pct, approx: true };
  })();
  const canMarkDd = Boolean(ddWin && chart);

  function toggleDrawdown() {
    if (!canMarkDd) return;
    if (state.range?.kind === "mdd") { setRange(null, "all"); return; }
    setRange({ ...ddWin, kind: "mdd" }, "mdd");
  }

  // 副标题在窄格里会被省略号截断（如回撤起止日期），悬停时给出全文
  const plain = (html) => String(html).replace(/<[^>]*>/g, "").replace(/&nbsp;/g, " ").trim();
  const kpi = (k, v, s = "", cls = "", attrs = "") => `<div class="kpi${attrs ? " kpi-act" : ""}"${attrs ? " " + attrs : ""}><div class="k">${k}</div><div class="v ${cls}">${v}</div><div class="s"${s ? ` title="${esc(plain(s))}"` : ""}>${s || "&nbsp;"}</div></div>`;
  const holdLabel = run.external && p.benchmark_id ? esc(String(p.benchmark_id)) : t(multi && !run.external ? "kpi.ewHold" : "kpi.hold");
  const ddSpan = (w) => `<bdi dir="ltr">${fmtDate(w.from)} → ${fmtDate(w.to)}</bdi>`;

  function renderDrawdownKpis() {
    const w = state.range;
    const r = rangeStats(w);
    const change = !w.approx && isNum(w.peakEq) && isNum(w.troughEq) ? w.troughEq - w.peakEq : null;
    // 估算的区间（旧记录）起止权益取自抽样曲线，和指标里的回撤幅度对不上，不显示金额
    const money = !w.approx && isNum(w.peakEq) && isNum(w.troughEq) ? `<bdi dir="ltr">${fmtMoney(w.peakEq)} → ${fmtMoney(w.troughEq)}</bdi>` : "";
    kpisEl.innerHTML = [
      kpi(t("kpi.ddDepth"), fmtPct(w.pct, 1), money, "down"),
      kpi(t("kpi.ddFall"), fmtHours((w.to - w.from) / 3600), w.recovered != null ? t("kpi.ddBack", { d: fmtHours((w.recovered - w.to) / 3600) }) : t("kpi.ddNotBack")),
      kpi(t("kpi.rangeHold"), fmtPct(r.bh, 1), t("kpi.holdSub"), pnlClass(r.bh)),
      kpi(t("kpi.ddTrades"), r.n == null ? "—" : String(r.n), r.n == null ? t("rp.rangeIncompleteTrades") : ""),
      kpi(t("rp.ddEquityChange"), isNum(change) ? fmtSignedMoney(change) : "—", t("rp.ddEnvelopeNote"), pnlClass(change)),
    ].join("");
    bannerEl.hidden = false;
    bannerEl.innerHTML = `${icon("trendDown")}<span>${t("rp.ddBanner", { span: ddSpan(w), pct: fmtPct(w.pct, 1) })}</span>${w.approx ? `<span class="muted" style="font-size:11.5px">${t("rp.ddApprox")}</span>` : ""}
      <button class="btn btn-sm" data-act="clear-range">${t("rp.clear")}</button>`;
  }

  function renderKpis() {
    if (state.range?.kind === "mdd") { renderDrawdownKpis(); return; }
    if (state.range) {
      const r = rangeStats(state.range);
      const ex = isNum(r.ret) && isNum(r.bh) ? r.ret - r.bh : null;
      kpisEl.innerHTML = [
        kpi(t("kpi.rangeRet"), fmtPct(r.ret, 1), t("kpi.strategy"), pnlClass(r.ret)),
        kpi(t("kpi.rangeHold"), fmtPct(r.bh, 1), t("kpi.holdSub"), pnlClass(r.bh)),
        kpi(t("kpi.vsHold"), ex == null ? "—" : (ex >= 0 ? "+" : "−") + fmtNum(Math.abs(ex), 1) + " pp", ex == null ? "" : t(ex >= 0 ? "kpi.beat" : "kpi.lag"), pnlClass(ex)),
        kpi(t("rp.rangeCloseDd"), fmtPct(r.mdd, 1), t("rp.rangePreview"), "down"),
        kpi(t("kpi.closed"), r.n == null ? "—" : String(r.n), r.win == null ? "" : t("kpi.winrateN", { v: fmtPct(r.win, 1, false) })),
        kpi(t("kpi.closedPnl"), !isNum(r.pnl) ? "—" : fmtSignedMoney(r.pnl), t("kpi.closedPnlSub"), pnlClass(r.pnl)),
      ].join("");
      bannerEl.hidden = false;
      const approx = `<span class="muted" style="font-size:11.5px">${t("rp.rangePreview")}</span>`;
      bannerEl.innerHTML = `${icon("scan")}<span>${t("rp.rangeBanner", { from: fmtDate(state.range.from), to: fmtDate(state.range.to) })}</span>${approx}
        <button class="btn btn-sm" data-act="clear-range">${t("rp.clear")}</button>`;
      return;
    }
    bannerEl.hidden = true;
    const tr = fmtReturn(m.total_return_pct), bh = fmtReturn(model.bh);
    const sm = 1 + (m.total_return_pct ?? 0) / 100, bm = 1 + (model.bh ?? 0) / 100;
    const vs = isNum(m.total_return_pct) && isNum(model.bh) && bm > 0 ? (sm >= bm ? t("kpi.timesHold", { k: fmtMult(sm / bm).slice(1) }) : t("kpi.lagHold")) : "";
    kpisEl.innerHTML = [
      kpi(t("kpi.total"), tr.main, tr.sub || `<bdi dir="ltr">${fmtMoney(p.initial_cash)} → ${fmtMoney(m.final_equity)}</bdi>`, pnlClass(m.total_return_pct)),
      kpi(run.benchmark_symbol ? esc(run.benchmark_symbol) + " · " + holdLabel : holdLabel, bh.main, vs, pnlClass(model.bh)),
      kpi(t("kpi.annual"), fmtPct(m.annual_return_pct, 1), "", pnlClass(m.annual_return_pct)),
      kpi(t(p.drawdown_basis === "close" ? "library.closeDrawdown" : p.drawdown_basis === "intrabar_envelope" ? "rp.envelopeDd" : "kpi.mdd") + (canMarkDd ? icon("scan") : ""), fmtPct(m.max_drawdown_pct, 1),
        isNum(run.research_metrics?.max_drawdown_bound) ? t("library.drawdownBound", { pct: fmtPct(run.research_metrics.max_drawdown_bound * 100, 1, false) })
          : canMarkDd ? ddSpan(ddWin) : "", "down",
        canMarkDd ? `data-act="mdd" role="button" tabindex="0" title="${esc(t("kpi.mddTip"))}"` : ""),
      kpi(t("kpi.sharpe"), fmtNum(m.sharpe_ratio, 2), isNum(m.profit_factor) ? `PF ${fmtNum(m.profit_factor, 2)}` : ""),
      kpi(t("kpi.winrate"), fmtPct(m.net_win_rate ?? m.win_rate, 1, false), isNum(m.payoff_ratio) ? t("kpi.payoffN", { v: fmtNum(m.payoff_ratio, 2) }) : ""),
      kpi(t(run.contract_version === 2 ? "rp.tab.episodes" : "kpi.trades"), String(m.trade_count ?? "—"), isNum(m.avg_holding_hours) ? t("kpi.avgHoldN", { v: fmtHours(m.avg_holding_hours) }) : ""),
    ].join("");
  }

  function setRange(range, key, zoom = true) {
    state.range = range;
    el.querySelectorAll("[data-preset]").forEach((b) => b.classList.toggle("on", b.dataset.preset === key));
    if (chart) {
      if (range) chart.setSelection(range.from, range.to, { zoom, kind: range.kind }); else { chart.clearSelection(); chart.fit(); }
      chart.markDrawdown?.(range?.kind === "mdd" ? { ...range, trades: rangeStats(range).idx } : null);
    }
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
    if (state.range) rows = rows.filter(({ tr }) => tradeInRange(tr, state.range));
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
    if (!trades.length) {
      dockTools.innerHTML = "";
      const emptyKey = run.contract_version === 2
        ? (m.trade_count === 0 ? "rp.noEpisodes" : "rp.missingEpisodes")
        : fills.length ? "rp.missingTradeSummary"
          : run.external && m.trade_count !== 0 ? "library.noTradeDetails" : "rp.noTrades";
      const action = fills.length ? '<button class="btn btn-sm" type="button" data-tab="fills">' +
        t("rp.openFills", { n: m.fill_count ?? fills.length }) + '</button>' : "";
      dockBody.innerHTML = '<div class="empty"><p>' + t(emptyKey) + '</p>' + action + '</div>';
      return;
    }
    const rows = visibleTrades();
    const capped = (m.trade_count ?? 0) > trades.length ? ` ${t("rp.capped", { n: trades.length })}` : "";
    dockTools.innerHTML = `
      <span class="num">${t("rp.tradesN", { n: rows.length, total: trades.length })}${capped}</span>
      <div class="seg">${["all", "win", "loss"].map((k) => `<button data-filter="${k}" class="${state.filter === k ? "on" : ""}">${t(`rp.filter.${k}`)}</button>`).join("")}</div>`;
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
    dockTools.innerHTML = `<button class="btn btn-sm" data-act="copy">${icon("copy")}${t("code.copy")}</button>${opts.onRerunCode && !p.data_binding_version ? `<button class="btn btn-sm" data-act="edit">${icon("edit")}${t("code.edit")}</button>` : ""}`;
    const rules = run.rules?.length ? `<div><h4 style="margin:0 0 6px;font-size:13px">${t("code.rules")}</h4><dl class="rules">${run.rules.map((r) => `<dt>${esc(r.label)}</dt><dd>${esc(r.value)}</dd>`).join("")}</dl></div>` : "";
    dockBody.innerHTML = `<div class="dock-pad" style="display:flex;flex-direction:column;gap:14px">${reviewBlock()}${rules}</div>
      ${run.code ? `<pre class="code-block" dir="ltr">${esc(run.code)}</pre>` : `<div class="empty">${t("code.none")}</div>`}`;
  }

  function renderParams() {
    dockTools.innerHTML = "";
    const paramValue = (v) => Array.isArray(v) ? v.join(", ") :
      v && typeof v === "object" ? Object.entries(v).map(([key, value]) => `${key} ${value}`).join(" · ") : v;
    const rows = Object.entries(p).map(([k, v]) => `<dt>${esc(paramLabel(k))}</dt><dd>${esc(paramValue(v))}</dd>`).join("");
    // 参数页把整段回测实际付出的手续费和滑点成本也列出来（成交明细被截断时不合计）
    const paid = costTotals && !costTotals.capped
      ? `<dt>${esc(t("rp.feePaid"))}</dt><dd>${esc(money(costTotals.fee))}</dd><dt>${esc(t("rp.slipPaid"))}</dt><dd>${esc(money(costTotals.slippage))}</dd>`
      : costTotals?.capped ? `<dt>${esc(t("rp.feePaid"))}</dt><dd class="muted">${esc(t("rp.costCapped", { kept: costTotals.kept, n: costTotals.trades }))}</dd>` : "";
    const prompt = run.prompt ? `<h4 style="margin:18px 0 6px;font-size:13px">${t("params.prompt")}</h4><pre class="prompt-pre">${esc(run.prompt)}</pre>` : "";
    dockBody.innerHTML = `<div class="dock-pad"><dl class="kv">${rows}${paid}</dl>${prompt}</div>`;
  }

  function renderFiles() {
    dockTools.innerHTML = "";
    const files = (run.artifacts || []).map((item) => {
      const url = item.url?.startsWith("/api/library/") ? item.url
        : "/api/runs/" + encodeURIComponent(run.id) + "/files/" + encodeURIComponent(item.key);
      return '<li><a class="btn btn-sm" href="' + esc(url) + '" download>' + icon("file") + esc(item.name) + '</a></li>';
    }).join("");
    const sources = (run.data_sources || []).filter(item => item.dataset_id).map(item =>
      '<li><a class="btn btn-sm" href="#/data?dataset=' + encodeURIComponent(item.dataset_id) + '">' +
      esc([item.symbol, item.kind, item.interval].filter(Boolean).join(" · ") || item.dataset_id) + '</a>' +
      (item.sha256 ? ' <code>' + esc(item.sha256) + '</code>' : '') + '</li>'
    ).join("");
    const metrics = Object.entries(run.research_metrics || {}).map(([name, value]) =>
      "<dt>" + esc(t("library.metric." + name)) + "</dt><dd>" +
      esc(name === "max_drawdown_bound" && isNum(value) ? fmtPct(value * 100, 2) : String(value)) + "</dd>").join("");
    dockBody.innerHTML = '<div class="dock-pad library-files">' + (research?.details || '') +
      (run.source_path ? '<p class="muted" dir="ltr">' + esc(run.source_path) + '</p>' : '') +
      (files ? '<ul class="library-file-links">' + files + '</ul>' : '') +
      (sources ? '<h4>' + t("dataLib.title") + '</h4><ul class="library-file-links">' + sources + '</ul>' : '') +
      (run.import_issues?.length ? '<p role="alert">' + esc(run.import_issues.join(" · ")) + '</p>' : '') +
      (metrics ? '<dl class="kv">' + metrics + '</dl>' : '') +
      (run.notes_html ? '<article class="prompt-pre library-note markdown-note">' + run.notes_html + '</article>'
        : run.notes ? '<pre class="prompt-pre library-note">' + esc(run.notes) + '</pre>' : '') +
      (run.json_preview ? '<details class="library-note"' + (run.notes ? '' : ' open') + ' data-json-preview><summary>' +
        t("library.jsonPreview") + '</summary><pre class="code-block" dir="ltr">' + esc(run.json_preview) + '</pre></details>' : '') + '</div>';
  }

  function renderFills() {
    dockTools.innerHTML = "";
    const capped = m.fill_count > fills.length ? '<p class="muted">' + t("rp.capped", { n: fills.length }) + '</p>' : "";
    const headings = ["portfolio.fillTime", "tr.symbol", "tr.side", "portfolio.fillQty", "portfolio.fillPrice", "cfg.fee"];
    const rows = fills.map(f => '<tr><td>' + esc(fmtTime(parseTime(f.time)) || "—") + '</td><td>' + esc(f.symbol) +
      '</td><td>' + t(f.side === "buy" ? "portfolio.buy" : "portfolio.sell") +
      '</td><td class="num">' + fmtNum(f.qty, 6) +
      '</td><td class="num">' + fmtNum(f.price, 8) + '</td><td class="num">' + esc(money(f.fee)) + '</td></tr>');
    dockBody.innerHTML = '<div class="dock-pad portfolio-scroll">' + capped + '<table class="tbl"><thead><tr>' +
      headings.map(k => '<th scope="col">' + t(k) + '</th>').join("") +
      '</tr></thead><tbody>' + rows.join("") + '</tbody></table></div>';
  }

  function renderDock() {
    disposePortfolio?.();
    disposePortfolio = null;
    el.querySelectorAll(".dock-tab").forEach((b) => b.classList.toggle("on", b.dataset.tab === state.tab));
    if (state.tab === "portfolio" && portfolio) {
      dockTools.innerHTML = "";
      disposePortfolio = renderPortfolio(dockBody, portfolio, p.currency || (!run.external ? "USDT" : ""));
      return;
    }
    ({ trades: renderTrades, fills: renderFills, robust: renderRobust, code: renderCode, params: renderParams, files: renderFiles }[state.tab] || renderTrades)();
  }

  // ---------- 稳健性还在算：轮询进度直到算完 ----------
  function pollRobustness() {
    if (run.external || !run.robustness_pending || destroyed) return;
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
    const tg = e.target.closest("button, tr[data-trade], th[data-sort], .kpi-act");
    if (!tg || !el.contains(tg)) return;
    if (tg.dataset.preset) return applyPreset(tg.dataset.preset);
    if (tg.dataset.tab) { state.tab = tg.dataset.tab; return renderDock(); }
    if (tg.dataset.filter) { state.filter = tg.dataset.filter; return renderTrades(); }
    if (tg.dataset.pane) return togglePane(tg.dataset.pane);
    if (tg.dataset.sort) {
      const k = tg.dataset.sort;
      state.sort = { key: k, dir: state.sort.key === k ? -state.sort.dir : k === "idx" || k === "entry" || k === "exit" ? 1 : -1 };
      return renderTrades();
    }
    if (tg.dataset.trade != null) {
      state.active = +tg.dataset.trade;
      chart?.focusTrade(state.active);
      el.querySelectorAll("tr[data-trade]").forEach((r) => r.classList.toggle("active", +r.dataset.trade === state.active));
      // 从指标格点过来时（回撤区间里亏得最多的一笔），把表里那一行滚到眼前
      if (tg.tagName !== "TR") el.querySelector(`tr[data-trade="${state.active}"]`)?.scrollIntoView({ block: "nearest" });
      opts.onTradeSelect?.();
      return;
    }
    switch (tg.dataset.act) {
      case "mdd": return toggleDrawdown();
      case "research-date": return chart?.focusDate(+tg.dataset.time);
      case "close": return opts.onClose?.();
      case "collapse": return opts.onCollapse?.();
      case "compare": return openCompareMenu(tg);
      case "ask": return opts.onAsk?.();
      case "audit": return run.audit ? openAuditDetails(tg, run.audit, { onRecheck: runAudit }) : runAudit();
      case "audit-run": return runAudit();
      case "audit-rerun": return opts.onRerunCode?.(run.code, run, { corrected: true });
      case "focus": return opts.onFocusToggle?.();
      case "select": return toggleSelect();
      case "fit": state.active = null; chart?.focusTrade(-1); chart?.fit(); opts.onTradeSelect?.(); return;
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
  kpisEl.addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && e.target.classList?.contains("kpi-act")) { e.preventDefault(); e.target.click(); }
  });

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
  renderAudit();
  renderDock();
  if (opts.range && opts.range !== "all") applyPreset(opts.range);
  pollRobustness();

  return {
    run,
    destroy() {
      if (destroyed) return;
      destroyed = true; clearTimeout(pollTimer); disposePortfolio?.(); chart?.destroy(); document.removeEventListener("keydown", onKey);
    },
    setRange: (key) => applyPreset(key),
    getRange: () => (state.range ? { ...state.range } : null),
    // 成交表里选中的那一笔：index 与表里的 # 一致（从 1 起）
    getActiveTrade: () => (state.active != null && trades[state.active] ? { index: state.active + 1, trade: trades[state.active] } : null),
    focusRange: (range) => { if (canChart && range) setRange(range, "custom"); },
    openTab: (tab) => { state.tab = tab; renderDock(); },
  };
}
