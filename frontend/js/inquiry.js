// 问询页：工作台中栏的第二个页签。附上报告 → 提问 → 带依据的回答 / 实验草稿 → 运行新版本。
//
// 会话存在服务端（Past_data/inquiry.sqlite3）。还没问过问题的会话只在本地（draft），
// 第一次提问时才建到服务端，免得每点开一份报告就在历史里留一条空会话。
import { api } from "./api.js";
import { icon } from "./icons.js";
import { popover, closePopover, toast } from "./ui.js";
import { esc, fmtReturn, fmtPct, fmtNum, relTime, side as sideLabel, reason as reasonLabel } from "./format.js";
import { t } from "./i18n.js";

const isNum = (v) => typeof v === "number" && Number.isFinite(v);
export const refKey = (ref) => (ref.kind === "run" ? `run:${ref.run_id}` : `lib:${ref.source_id}:${ref.report_id}`);
const plain = (ref) => (ref.kind === "run" ? { kind: "run", run_id: ref.run_id } : { kind: "library", source_id: ref.source_id, report_id: ref.report_id });
const TYPE_ICON = { backtest: "candles", historical_model: "trend", conditional_replay: "trend", cash_only: "trend", evidence: "file", report: "candles" };
const day = (sec) => new Date(sec * 1000).toISOString().slice(0, 10);
const CFG_LABEL = { symbol: "cfg.symbol", timeframe: "cfg.tf", start: "cfg.start", end: "cfg.end", initial_cash: "cfg.cash",
  leverage: "cfg.lev", position_size_percent: "cfg.pos", fee_rate_percent: "cfg.fee", slippage_percent: "cfg.slip" };
const PCT_CFG = new Set(["position_size_percent", "fee_rate_percent", "slippage_percent"]);
const METRIC = {
  total_return_pct: ["kpi.total", (v) => fmtReturn(v).main, 1], annual_return_pct: ["kpi.annual", (v) => fmtPct(v, 1), 1],
  max_drawdown_pct: ["kpi.mdd", (v) => fmtPct(v, 1), 1], sharpe_ratio: ["kpi.sharpe", (v) => fmtNum(v, 2), 1],
  net_win_rate: ["kpi.winrate", (v) => fmtPct(v, 1, false), 1], trade_count: ["kpi.trades", (v) => String(v), 0],
  profit_factor: ["kpi.pf", (v) => fmtNum(v, 2), 1],
  bh_return_pct: ["kpi.hold", (v) => fmtReturn(v).main, 0],
};

function cfgValue(key, v) {
  if (v == null || v === "") return key === "end" ? t("cfg.today") : "—";
  if (PCT_CFG.has(key)) return `${+v}%`;
  if (key === "leverage") return `${v}x`;
  if (key === "initial_cash") return `${Number(v).toLocaleString("en-US")} USDT`;
  return String(v);
}

/**
 * @param {HTMLElement} pane   中栏里问询页的容器
 * @param {HTMLElement} tools  中栏顶部右侧的工具位（历史、新问询）
 * @param {object} hooks { current(), openRef(ref, opts), openRun(runId, threadId), toBacktest(threadId, text), onRunLanded(), onChange() }
 * @param {object} initial { id, refs, scope }：刷新前的状态
 */
export function createInquiry(pane, tools, hooks, initial = {}) {
  pane.innerHTML = `
    <div class="inq-context"></div>
    <div class="chat-scroll inq-scroll"><div class="chat-inner inq-thread"></div></div>
    <div class="composer-wrap"><div class="composer inq-composer">
      <div class="inq-target" role="radiogroup" aria-label="${esc(t("inq.target"))}" hidden></div>
      <div class="inq-trade" hidden></div>
      <textarea rows="2" aria-label="${esc(t("inq.inputLabel"))}"></textarea>
      <div class="composer-foot">
        <span class="inq-foot-actions"><button type="button" class="inq-deep" data-inq="deep" aria-pressed="false">${icon("scan")}<span>${esc(t("inq.deep"))}</span></button>
        <button class="btn btn-primary send-btn" data-inq="send" title="${esc(t("studio.send"))}">${icon("send")}</button></span></div>
    </div><div class="composer-hint">${esc(t("inq.hint"))}</div></div>`;
  tools.innerHTML = `
    <button class="btn btn-ghost btn-sm" data-inq="history" aria-haspopup="dialog">${icon("history")}<span>${esc(t("inq.history"))}</span></button>
    <button class="btn btn-sm" data-inq="new">${icon("plus")}<span>${esc(t("inq.new"))}</span></button>`;

  const ctxEl = pane.querySelector(".inq-context");
  const scrollEl = pane.querySelector(".inq-scroll");
  const threadEl = pane.querySelector(".inq-thread");
  const ta = pane.querySelector("textarea");
  const targetEl = pane.querySelector(".inq-target");
  const tradeEl = pane.querySelector(".inq-trade");
  let tradeDropped = null;               // 用户点了 × 不想附带的那笔成交（报告键#编号）
  let session = { id: null, title: "", scope: initial.scope || "attached", refs: initial.refs || [], messages: [] };
  let pending = null;          // { text, started }：正在等回答
  let failure = null;          // { text, message }：上一问失败
  let related = null;          // 关于当前材料的历史会话（空会话时显示）
  let destroyed = false, visible = false, pollTimer = null, tickTimer = null, loadToken = 0;
  let loading = false, offered = null;
  let focusKey = initial.focus || null;   // 这次问题只针对的那份材料；null = 全部附上的材料
  let deepOn = Boolean(initial.deep);      // 深入核对：模型先推演核对再回答，更准但要一分钟左右
  const deepEl = pane.querySelector(".inq-deep");
  // 与服务端一致：问到具体日期（2018年9月1日 / 2018-09）或成交编号（#18 / 第18笔）时自动深入核对
  const hintsTrade = (text) => /20\d{2}\s*[年/\-.]\s*\d{1,2}|#\s*\d+|第\s*\d+\s*(?:笔|号|个)/.test(text || "");
  let outdated = false;                  // 前端已更新、后台服务还是旧版本（没有问询接口），要重启服务
  // 旧服务没有 /api/inquiries：POST 落到静态页面上是 405，GET 是静态 404
  const missingApi = (err) => err?.status === 405 || (err?.status === 404 && err.message === "Not Found");   // 正在读取保存的会话；读取期间要求「以某报告起会话」的，读完再处理
  ta.value = initial.input || "";

  const activeRefs = () => session.refs.filter((r) => r.active !== false);
  const hasRef = (key) => activeRefs().some((r) => r.key === key);

  function state() {
    return { id: session.id, refs: session.id ? [] : session.refs, scope: session.scope, input: ta.value, focus: focusKey, deep: deepOn };
  }
  const changed = () => hooks.onChange?.();

  // ---------------- 顶部：标题、材料、范围、右侧报告提示 ----------------
  function refChip(ref) {
    const cur = hooks.current();
    const on = cur && cur.key === ref.key;
    const rng = ref.range ? `<span class="inq-ref-range" dir="ltr">${day(ref.range.from)} → ${day(ref.range.to)}</span>` : "";
    return `<span class="inq-ref${on ? " on" : ""}" data-type="${esc(ref.report_type || "report")}" title="${esc(ref.title)}${ref.source_title ? " · " + esc(ref.source_title) : ""}">
      <button class="inq-ref-open" data-open-ref="${esc(ref.key)}">${icon(TYPE_ICON[ref.report_type] || "candles")}<span class="inq-ref-t">${esc(ref.title)}</span>${rng}</button>
      <button class="inq-ref-x" data-remove-ref="${esc(ref.key)}" aria-label="${esc(t("inq.removeRef", { name: ref.title }))}" title="${esc(t("inq.removeRef", { name: ref.title }))}">${icon("x")}</button></span>`;
  }

  function nudge() {
    const cur = hooks.current();
    if (!cur || hasRef(cur.key)) return "";
    const withRange = cur.range ? ` <span class="muted" dir="ltr">${day(cur.range.from)} → ${day(cur.range.to)}</span>` : "";
    return `<div class="inq-nudge">${icon("info")}<span class="inq-nudge-t">${t("inq.viewing", { name: `<b>${esc(cur.title)}</b>` })}${withRange}</span>
      <span class="inq-nudge-a"><button class="btn btn-sm" data-inq="attach-current">${icon("plus")}${esc(t("inq.attach"))}</button>
      ${session.messages.length || activeRefs().length ? `<button class="btn btn-sm btn-ghost" data-inq="new-current">${esc(t("inq.newWith"))}</button>` : ""}</span></div>`;
  }

  const SCOPE_ICON = { attached: "file", versions: "history", library: "search" };

  // 问询框上方的材料选择：默认针对全部附上的材料，也可以只问其中一份（附了两份以上才显示）
  function renderTarget() {
    const refs = activeRefs();
    if (focusKey && !loading && !hasRef(focusKey)) focusKey = null;   // 保存的会话还在读取时先不判断
    targetEl.hidden = refs.length < 2;
    if (refs.length < 2) { targetEl.innerHTML = ""; updatePlaceholder(); return; }
    const chip = (key, ico, label, title, type) => {
      const on = (focusKey || "") === key;
      return `<button type="button" class="inq-tgt${on ? " on" : ""}" role="radio" aria-checked="${on}" data-target="${esc(key)}"
        ${type ? `data-type="${esc(type)}"` : ""} title="${esc(title)}">${icon(ico)}<span>${esc(label)}</span></button>`;
    };
    targetEl.innerHTML = `<span class="inq-target-k">${esc(t("inq.target"))}</span>` +
      chip("", "list", t("inq.targetAll", { n: refs.length }), t("inq.targetAllTip"), "") +
      refs.map((r) => chip(r.key, TYPE_ICON[r.report_type] || "candles", r.title, t("inq.onlyAbout", { name: r.title }), r.report_type || "report")).join("");
    updatePlaceholder();
  }

  // 右侧报告里选中了一笔成交、且这份报告在材料里：提问时附带它（问「这笔」时 AI 知道是哪笔）
  function currentTrade() {
    const cur = hooks.current();
    if (!cur?.trade || !hasRef(cur.key)) return null;
    const id = `${cur.key}#${cur.trade.index}`;
    return tradeDropped === id ? null : { key: cur.key, index: cur.trade.index, id, trade: cur.trade };
  }

  const tradeText = (n, tr) => t("inq.tradeLabel", { n, time: String(tr.entry_time || "").slice(0, 16), side: sideLabel(tr.side) });

  function renderDeep() {
    const auto = !deepOn && (Boolean(currentTrade()) || hintsTrade(ta.value));
    const on = deepOn || auto;
    deepEl.classList.toggle("on", on);
    deepEl.classList.toggle("auto", auto);
    deepEl.setAttribute("aria-pressed", String(deepOn));
    deepEl.title = t(auto ? "inq.deepAuto" : "inq.deepTip");
  }

  function renderTradeChip() {
    renderDeep();
    const sel = currentTrade();
    tradeEl.hidden = !sel;
    if (!sel) { tradeEl.innerHTML = ""; return; }
    const tr = sel.trade;
    tradeEl.innerHTML = `<span class="inq-trade-k">${esc(t("inq.tradeAttach"))}</span>
      <span class="inq-trade-chip" title="${esc(t("inq.tradeTip"))}">${icon("candles")}<span>${esc(tradeText(sel.index, tr))}</span>
        ${isNum(tr.pct) ? `<b class="num ${tr.pct >= 0 ? "up" : "down"}">${fmtPct(tr.pct, 1)}</b>` : ""}${tr.reason ? `<span class="muted">${esc(reasonLabel(tr.reason))}</span>` : ""}
        <button type="button" class="inq-trade-x" data-inq="drop-trade" title="${esc(t("inq.tradeDrop"))}" aria-label="${esc(t("inq.tradeDrop"))}">${icon("x")}</button></span>`;
  }

  function updatePlaceholder() {
    const target = focusKey ? activeRefs().find((r) => r.key === focusKey) : null;
    ta.placeholder = target ? t("inq.phFocus", { name: target.title })
      : t(activeRefs().length ? "inq.ph" : session.scope === "library" ? "inq.phSearch" : "inq.phNoRef");
  }

  function renderContext() {
    const refs = activeRefs();
    const count = session.messages.filter((m) => m.role === "user").length;
    ctxEl.innerHTML = `
      <div class="inq-title"><h2 title="${esc(session.title)}">${esc(session.title || t("inq.untitled"))}</h2>
        ${count ? `<span class="badge">${t("inq.turns", { n: count })}</span>` : session.id ? "" : `<span class="badge">${esc(t("inq.unsaved"))}</span>`}</div>
      <div class="inq-refs" role="group" aria-label="${esc(t("inq.materials"))}">${refs.map(refChip).join("")}
        <button class="chip inq-add" data-inq="add" aria-haspopup="dialog">${icon("plus")}${esc(t("inq.add"))}</button>
        <button class="chip inq-scope" data-inq="scope" aria-haspopup="menu" title="${esc(t("inq.scope") + " · " + t(`inq.scope.${session.scope}.tip`))}">
          ${icon(SCOPE_ICON[session.scope])}<span>${esc(t(`inq.scope.${session.scope}`))}</span>${icon("chevronDown")}</button></div>
      ${nudge()}`;
    renderTarget();
    renderTradeChip();
    if (outdated) ctxEl.insertAdjacentHTML("afterbegin", `<div class="insight warn inq-outdated" role="alert">${icon("alert")}<span>${esc(t("inq.needRestart"))}</span></div>`);
  }

  function scopeMenu(anchor) {
    popover(anchor, `<div class="menu" role="menu" aria-label="${esc(t("inq.scope"))}">${["attached", "versions", "library"].map((s) =>
      `<button class="menu-item${session.scope === s ? " on" : ""}" role="menuitemradio" aria-checked="${session.scope === s}" data-scope="${s}">${icon(SCOPE_ICON[s])}
        <span>${esc(t(`inq.scope.${s}`))}<small>${esc(t(`inq.scope.${s}.tip`))}</small></span>${session.scope === s ? icon("check", "menu-check") : ""}</button>`).join("")}</div>`,
    (pop) => pop.addEventListener("click", (e) => {
      const b = e.target.closest("[data-scope]");
      if (!b) return;
      closePopover();
      setScope(b.dataset.scope);
    }), { cls: "popover-menu", align: "end" });
  }

  // ---------------- 对话 ----------------
  function starters() {
    const refs = activeRefs();
    if (!refs.length) return session.scope === "library" ? ["inq.q.search"] : [];
    if (refs.length > 1) return ["inq.q.same", "inq.q.diff", "inq.q.which"];
    if (refs[0].report_type === "evidence") return ["inq.q.evidence", "inq.q.missing", "inq.q.next"];
    return ["inq.q.reliable", "inq.q.where", "inq.q.cost", "inq.q.next"];
  }

  function emptyState() {
    const refs = activeRefs();
    const title = refs.length ? t("inq.emptyTitle") : session.scope === "library" ? t("inq.emptySearch") : t("inq.emptyNoRef");
    const qs = starters();
    const rel = (related || []).filter((s) => s.id !== session.id && s.messages > 0).slice(0, 4);
    return `<div class="inq-empty">
      <div class="inq-empty-mark">${icon("sparkles")}</div>
      <h2>${esc(title)}</h2><p>${esc(t(refs.length ? "inq.emptySub" : "inq.emptySubNoRef"))}</p>
      ${qs.length ? `<div class="inq-starters">${qs.map((k) => `<button class="inq-starter" data-ask="${esc(t(k))}">${icon("sparkles")}<span>${esc(t(k))}</span></button>`).join("")}</div>` : ""}
      ${!refs.length && session.scope !== "library" ? `<button class="btn btn-sm" data-inq="add">${icon("plus")}${esc(t("inq.add"))}</button>` : ""}
      ${rel.length ? `<div class="inq-related"><div class="inq-sec-h">${icon("history")}${esc(t("inq.related"))}</div>${rel.map(histRow).join("")}</div>` : ""}
    </div>`;
  }

  function userBubble(text, focus, trade) {
    const tags = [focus ? `${icon("scan")}<span dir="auto">${esc(t("inq.onlyAbout", { name: focus }))}</span>` : "",
      trade ? `${icon("candles")}<span>${esc(trade)}</span>` : ""].filter(Boolean);
    return `${tags.length ? `<div class="msg-focus">${tags.join("")}</div>` : ""}<div class="msg-user" dir="auto">${esc(text)}</div>`;
  }

  const sortedCites = (m) => (m.citations || []).slice().sort((a, b) => (a.n || 99) - (b.n || 99));

  // 依据：按材料分组（同一份报告引用几处只列一次标题），每处引用一行，可点开到对应页签 / 区间
  function citeList(m) {
    const cites = sortedCites(m);
    if (!cites.length) return "";
    const groups = new Map();
    cites.forEach((c, i) => {
      if (!groups.has(c.m)) groups.set(c.m, { c, items: [] });
      if (c.label || c.range) groups.get(c.m).items.push([c, i]);
    });
    return `<div class="inq-sec"><div class="inq-sec-h">${esc(t("inq.sources"))}</div><div class="inq-srcs">${[...groups].map(([mid, { c, items }]) => {
      const tags = [c.origin && c.origin !== "attached" ? `<span class="badge">${esc(t(`inq.origin.${c.origin}`))}</span>` : "",
        c.stale ? `<span class="badge warn" title="${esc(t("inq.staleTip"))}">${esc(t("inq.stale"))}</span>` : ""].join("");
      return `<div class="inq-src" data-m="${esc(mid)}">
        <button class="inq-src-head" data-cite-src="${esc(m.id)}:${esc(mid)}"><span class="inq-n">${c.n ?? "·"}</span>
          <span class="inq-src-title" dir="auto">${esc(c.title || mid)}</span>${tags}${icon("open", "inq-cite-go")}</button>
        ${items.length ? `<ul class="inq-cites">${items.map(([x, i]) => `<li><button class="inq-cite" data-cite="${esc(m.id)}:${i}">
          <span class="inq-cite-label" dir="auto">${esc(x.label || "")}</span>${x.range ? `<span class="inq-cite-range" dir="ltr">${esc(x.range.from)} → ${esc(x.range.to)}</span>` : ""}</button></li>`).join("")}</ul>` : ""}
      </div>`;
    }).join("")}</div></div>`;
  }

  function unknownList(m) {
    if (!m.unknowns?.length) return "";
    return `<div class="inq-sec inq-unknown"><div class="inq-sec-h">${icon("alert")}${esc(t("inq.unknowns"))}</div>
      <ul>${m.unknowns.map((u) => `<li dir="auto">${esc(u)}</li>`).join("")}</ul></div>`;
  }

  function deltaRow(key, now, base) {
    const [label, fmt] = METRIC[key] || [];
    if (!label || !isNum(now)) return "";
    const diff = isNum(base) ? now - base : null;
    const unit = key.endsWith("_pct") || key === "net_win_rate" ? " pp" : "";
    const sign = diff > 0 ? "+" : diff < 0 ? "−" : "±";
    // 这些指标都是越大越好（回撤是负数，数值变大 = 回撤变浅）；交易次数、买入持有不分好坏
    const cls = diff == null || diff === 0 || !METRIC[key][2] ? "" : diff > 0 ? "up" : "down";
    return `<div class="inq-delta"><span class="k">${esc(t(label))}</span><b class="num">${fmt(now)}</b>
      ${isNum(base) ? `<span class="muted num">${esc(t("inq.wasParent", { v: fmt(base) }))}</span><span class="num ${cls}">${sign}${fmtNum(Math.abs(diff), 2)}${unit}</span>` : ""}</div>`;
  }

  function draftCard(m) {
    const d = m.draft;
    if (!d) return "";
    const status = { draft: d.runnable ? ["ok", "inq.d.ready"] : ["warn", "inq.d.notReady"], submitted: ["", "inq.d.running"],
      done: ["ok", "inq.d.done"], failed: ["danger", "inq.d.failed"], lost: ["warn", "inq.d.lost"] }[d.status] || ["", "inq.d.ready"];
    const changes = Object.entries(d.changes || {}).map(([k, c]) =>
      `<span class="inq-chg"><span class="k">${esc(t(CFG_LABEL[k] || k))}</span><s dir="ltr">${esc(cfgValue(k, c.from))}</s>${icon("chevronRight", "inq-arrow")}<b dir="ltr">${esc(cfgValue(k, c.to))}</b></span>`).join("");
    // 沿用：父报告的运行配置里这次没改的部分
    const base = d.base || {}, changed = d.changes || {};
    const keep = (key, text) => (changed[key] || !text ? "" : text);
    const kept = [keep("symbol", base.symbol), keep("timeframe", base.timeframe),
      changed.start || changed.end ? "" : `${base.start || "—"} → ${base.end || t("cfg.today")}`,
      keep("initial_cash", isNum(base.initial_cash) && cfgValue("initial_cash", base.initial_cash)),
      keep("leverage", isNum(base.leverage) && `${base.leverage}x`),
      keep("position_size_percent", isNum(base.position_size_percent) && `${t("cfg.pos")} ${base.position_size_percent}%`),
      keep("fee_rate_percent", isNum(base.fee_rate_percent) && `${t("cfg.fee")} ${base.fee_rate_percent}%`),
      keep("slippage_percent", isNum(base.slippage_percent) && `${t("cfg.slip")} ${base.slippage_percent}%`)].filter(Boolean).join(" · ");
    const compare = (d.compare || []).map((k) => `<span class="chip static">${esc(t(METRIC[k]?.[0] || `inq.metric.${k}`))}</span>`).join("");
    const steps = d.job?.steps?.length ? `<div class="steps inq-steps">${d.job.steps.map((s) => {
      const ic = s.status === "done" ? icon("check") : s.status === "running" ? icon("loader", "spin") : s.status === "error" ? icon("alert") : `<svg class="ico" viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/></svg>`;
      return `<div class="step ${{ done: "done", running: "run", error: "error", skipped: "skipped" }[s.status] || ""}">${ic}<span>${esc(t(`job.step.${s.key}`))}</span></div>`;
    }).join("")}</div>` : "";
    const keys = d.compare?.length ? d.compare.filter((k) => METRIC[k]) : ["total_return_pct", "max_drawdown_pct", "sharpe_ratio"];
    const result = d.status === "done" && d.result ? `<div class="inq-result">
        <div class="inq-result-head">${icon("check")}<span>${esc(t("inq.d.newVersion", { v: d.result.version ?? "?" }))}</span>
          ${d.result.robustness_pending ? `<span class="badge">${icon("loader", "spin")}${esc(t("studio.rbRunning"))}</span>` : ""}</div>
        ${keys.map((k) => deltaRow(k, d.result[k], d.parent_result?.[k])).join("")}</div>` : "";
    const missing = !d.runnable && d.status === "draft" ? `<div class="insight warn">${icon("alert")}<span>${esc(
      d.missing?.length ? t("inq.d.missing", { what: d.missing.map((x) => t(`inq.miss.${x}`)).join(t("cmp.sep")) }) : t("inq.d.noChange"))}</span></div>` : "";
    const parentNative = d.parent?.ref?.kind === "run";
    let actions = "";
    if (d.status === "draft" && d.runnable) actions += `<button class="btn btn-sm btn-primary" data-run-draft="${esc(m.id)}">${icon("play")}${esc(t("inq.d.run"))}</button>`;
    if (d.status === "draft" && d.strategy_change && parentNative) actions += `<button class="btn btn-sm" data-draft-backtest="${esc(m.id)}">${icon("edit")}${esc(t("inq.d.toBacktest"))}</button>`;
    if (d.status === "draft" && !d.runnable) actions += `<button class="btn btn-sm" data-copy-task="${esc(m.id)}">${icon("copy")}${esc(t("inq.d.copyTask"))}</button>`;
    if (d.status === "done" && d.run_id) {
      actions += `<button class="btn btn-sm btn-primary" data-open-run="${esc(d.run_id)}" data-run-thread="${esc(d.thread_id || "")}">${icon("candles")}${esc(t("inq.d.open"))}</button>`;
      if (parentNative) actions += `<a class="btn btn-sm" href="#/runs/compare?ids=${encodeURIComponent(d.parent.ref.run_id)},${encodeURIComponent(d.run_id)}">${icon("compare")}${esc(t("inq.d.compare"))}</a>`;
    }
    if (d.status === "failed" || d.status === "lost") actions += `<button class="btn btn-sm" data-run-draft="${esc(m.id)}" data-retry="1">${icon("refresh")}${esc(t("common.retry"))}</button>`;
    return `<div class="inq-draft" data-status="${esc(d.status)}">
      <div class="inq-draft-head"><span class="inq-draft-mark">${icon("sliders")}</span><b>${esc(t("inq.d.title"))}</b>
        ${d.title ? `<span class="inq-draft-name">${esc(d.title)}</span>` : ""}<span class="grow"></span>
        <span class="badge ${status[0]}">${d.status === "submitted" ? icon("loader", "spin") : ""}${esc(t(status[1]))}</span></div>
      ${d.hypothesis ? `<p class="inq-draft-hyp" dir="auto">${esc(d.hypothesis)}</p>` : ""}
      <dl class="inq-kv">
        <dt>${esc(t("inq.d.parent"))}</dt><dd><button class="inq-link" data-open-key="${esc(d.parent.key)}">${esc(d.parent.title)}</button></dd>
        ${changes ? `<dt>${esc(t("inq.d.changes"))}</dt><dd class="inq-chgs">${changes}</dd>` : ""}
        ${d.strategy_change ? `<dt>${esc(t("inq.d.logic"))}</dt><dd>${esc(d.strategy_change)}</dd>` : ""}
        ${kept ? `<dt>${esc(t("inq.d.kept"))}</dt><dd class="muted"><bdi dir="ltr">${esc(kept)}</bdi></dd>` : ""}
        ${compare ? `<dt>${esc(t("inq.d.compareKeys"))}</dt><dd class="inq-chgs">${compare}</dd>` : ""}
      </dl>
      ${missing}${steps}${result}
      ${d.status === "failed" && d.error ? `<div class="insight danger">${icon("alert")}<span>${esc(d.error)}</span></div>` : ""}
      ${d.status === "lost" ? `<div class="insight warn">${icon("alert")}<span>${esc(t("job.lost"))}</span></div>` : ""}
      ${actions ? `<div class="card-actions">${actions}</div>` : ""}
    </div>`;
  }

  function answer(m) {
    const used = (m.materials || []).length;
    const stale = (m.materials || []).some((x) => x.stale);
    const when = relTime(m.created);
    return `<div class="ai inq-msg" data-msg="${esc(m.id)}">
      <div class="ai-label"><span class="ai-dot">${icon("sparkles")}</span>${esc(t("inq.assistant"))}
        <span class="inq-meta">· ${esc(t("inq.basedOn", { n: used }))}${when ? " · " + esc(when) : ""}</span>
        ${m.deep ? `<span class="badge accent" title="${esc(t("inq.deepTip"))}">${icon("scan")}${esc(t("inq.deep"))}</span>` : ""}
        ${stale ? `<span class="badge warn" title="${esc(t("inq.staleTip"))}">${esc(t("inq.stale"))}</span>` : ""}</div>
      <div class="ai-card inq-answer">
        <div class="inq-body markdown-note" dir="auto">${m.html || esc(m.text)}</div>
        ${citeList(m)}${unknownList(m)}${draftCard(m)}
      </div></div>`;
  }

  function thinking() {
    const secs = Math.round((Date.now() - pending.started) / 1000);
    return `${userBubble(pending.text, pending.focus, pending.trade)}<div class="ai inq-msg"><div class="ai-label"><span class="ai-dot">${icon("sparkles")}</span>${esc(t("inq.assistant"))}</div>
      <div class="ai-card inq-thinking"><div class="step run">${icon("loader", "spin")}<span data-phase>${esc(t(pending.deep ? "inq.checking" : secs < 4 ? "inq.reading" : "inq.writing"))}</span><span class="muted num" data-elapsed>${secs}s</span></div>
      <div class="inq-skel"><i></i><i></i><i></i></div></div></div>`;
  }

  function failCard() {
    return `${userBubble(failure.text, failure.focus, failure.trade)}<div class="ai"><div class="ai-card err"><div class="insight danger">${icon("alert")}<span>${esc(failure.message)}</span></div>
      <div class="card-actions"><button class="btn btn-sm" data-inq="retry">${icon("refresh")}${esc(t("common.retry"))}</button>
      <button class="btn btn-sm btn-ghost" data-inq="dismiss">${esc(t("common.close"))}</button></div></div></div>`;
  }

  function renderThread({ keepScroll = false } = {}) {
    const top = scrollEl.scrollTop;
    let html = "";
    if (!session.messages.length && !pending && !failure) html = emptyState();
    for (const m of session.messages) {
      html += m.role === "user" ? userBubble(m.text, m.focus?.title, m.trade ? tradeText(m.trade.index, m.trade) : null)
        : m.role === "assistant" ? answer(m) : "";
    }
    if (pending) html += thinking();
    else if (failure) html += failCard();
    threadEl.innerHTML = html;
    if (keepScroll) scrollEl.scrollTop = top;
  }

  function render(opts) {
    renderContext();
    renderThread(opts);
    updatePlaceholder();
    schedulePoll();
  }

  const scrollBottom = () => requestAnimationFrame(() => { scrollEl.scrollTop = scrollEl.scrollHeight; });

  // ---------------- 数据 ----------------
  async function loadRelated() {
    const keys = activeRefs().map((r) => r.key);
    related = null;
    if (!keys.length) return;
    const token = loadToken;
    try {
      const { sessions } = await api.inquiries(keys[0]);
      if (destroyed || token !== loadToken) return;
      related = sessions;
      if (!session.messages.length && !pending) renderThread();
    } catch { /* 只是少了历史提示 */ }
  }

  function adopt(data, opts) {
    session = data;
    session.refs = (data.refs || []).filter((r) => r.active !== false);
    changed();
    render(opts);
  }

  async function open(id, keepFocus = false) {
    const token = ++loadToken;
    if (!keepFocus) focusKey = null;
    pending = failure = null;
    loading = true;
    threadEl.innerHTML = `<div class="empty">${icon("loader", "spin")}</div>`;
    try {
      const data = await api.inquiry(id);
      if (destroyed || token !== loadToken) return;
      adopt(data);
      scrollBottom();
    } catch (err) {
      if (token !== loadToken) return;
      toast(err.message);
      startDraft(hooks.current() ? [hooks.current()] : []);
    } finally {
      if (token === loadToken) {
        loading = false;
        if (offered) { const ref = offered; offered = null; offer(ref); }
      }
    }
  }

  // 打开外部报告时：还没开始聊就以它起一个空会话；已经在聊别的就只在顶部提示
  function offer(ref) {
    if (!ref) return;
    if (loading) { offered = ref; return; }
    const key = ref.key || refKey(ref);
    // 还没问过、最多只附了一份（多半是上一份自动带上的）：换成这份；手动凑了几份材料的不动，只提示
    if (!session.messages.length && !pending && activeRefs().length <= 1) {
      if (!hasRef(key)) startDraft([ref], session.scope);
      else renderContext();
    } else renderContext();
  }

  function startDraft(refs = [], scope = "attached") {
    loadToken++;
    focusKey = null;
    pending = failure = null;
    related = null;
    session = { id: null, title: "", scope, refs: refs.map((r) => ({ ...r, key: r.key || refKey(r) })), messages: [] };
    changed();
    render();
    loadRelated();
  }

  async function ensureSession() {
    if (session.id) return session.id;
    const data = await api.inquiryCreate(activeRefs().map((r) => ({ ...plain(r), range: r.range })), session.scope);
    if (destroyed) return null;
    session = { ...data, refs: data.refs.filter((r) => r.active !== false) };
    changed();
    return session.id;
  }

  async function ask(text) {
    text = String(text || "").trim();
    if (!text || pending) return;
    if (!activeRefs().length && session.scope !== "library") { toast(t("inq.needRef")); return; }
    const focus = focusKey && hasRef(focusKey) ? focusKey : null;
    const focusTitle = focus ? activeRefs().find((r) => r.key === focus)?.title : null;
    const sel = currentTrade();
    const trade = sel ? { key: sel.key, index: sel.index } : null;
    const tradeTag = sel ? tradeText(sel.index, sel.trade) : null;
    const deep = deepOn || Boolean(trade) || hintsTrade(text);
    pending = { text, started: Date.now(), focus: focusTitle, trade: tradeTag, deep };
    failure = null;
    ta.value = "";
    autosize();
    renderThread();
    scrollBottom();
    clearInterval(tickTimer);
    // 回答常要十几到几十秒：只更新计时和阶段文字，不重画整段对话
    tickTimer = setInterval(() => {
      if (!pending) return;
      const secs = Math.round((Date.now() - pending.started) / 1000);
      const el = threadEl.querySelector("[data-elapsed]"), phase = threadEl.querySelector("[data-phase]");
      if (el) el.textContent = `${secs}s`;
      if (phase) phase.textContent = t(pending.deep ? "inq.checking" : secs < 4 ? "inq.reading" : "inq.writing");
    }, 1000);
    try {
      const id = await ensureSession();
      if (!id) return;
      const data = await api.inquiryAsk(id, text, { focus, trade, deep: deepOn });
      if (destroyed) return;
      pending = null;
      adopt(data);
      scrollToLast();
    } catch (err) {
      if (destroyed) return;
      if (missingApi(err)) outdated = true;
      failure = { text, focus: focusTitle, trade: tradeTag, message: missingApi(err) ? t("inq.needRestart") : err.message };
      pending = null;
      render({ keepScroll: true });
      scrollBottom();
    } finally {
      clearInterval(tickTimer);
    }
  }

  function scrollToLast() {
    requestAnimationFrame(() => {
      const last = threadEl.querySelectorAll(".msg-user");
      const el = last[last.length - 1];
      if (el) scrollEl.scrollTop = el.offsetTop - 12; else scrollBottom();
    });
  }

  async function addRef(ref) {
    ref = { ...ref, key: ref.key || refKey(ref) };
    if (session.id) {
      try { adopt(await api.inquiryAddRef(session.id, { ...plain(ref), range: ref.range }), { keepScroll: true }); }
      catch (err) { toast(err.message); }
      return;
    }
    session.refs = [...session.refs.filter((r) => r.key !== ref.key), ref];
    changed();
    render({ keepScroll: true });
    loadRelated();
  }

  async function removeRef(key) {
    if (session.id) {
      try { adopt(await api.inquiryRemoveRef(session.id, key), { keepScroll: true }); }
      catch (err) { toast(err.message); }
      return;
    }
    session.refs = session.refs.filter((r) => r.key !== key);
    changed();
    render({ keepScroll: true });
  }

  async function setScope(scope) {
    if (scope === session.scope) return;
    session.scope = scope;
    render({ keepScroll: true });
    changed();
    if (session.id) {
      try { await api.inquiryUpdate(session.id, { scope }); } catch (err) { toast(err.message); }
    }
  }

  // ---------------- 草稿 → 回测 ----------------
  async function runDraft(messageId) {
    try {
      adopt(await api.inquiryRunDraft(session.id, messageId), { keepScroll: true });
    } catch (err) { toast(err.message); }
  }

  function schedulePoll() {
    clearTimeout(pollTimer);
    const running = session.id && session.messages.some((m) => m.draft?.status === "submitted");
    if (!running || destroyed) return;
    pollTimer = setTimeout(async () => {
      if (!visible) { schedulePoll(); return; }
      const before = session.messages.filter((m) => m.draft?.status === "done").length;
      try {
        const data = await api.inquiry(session.id);
        if (destroyed || data.id !== session.id) return;
        const landed = data.messages.filter((m) => m.draft?.status === "done").length > before;
        adopt(data, { keepScroll: true });
        if (landed) hooks.onRunLanded?.();
      } catch { schedulePoll(); }
    }, 1500);
  }

  function copyTask(messageId) {
    const m = session.messages.find((x) => x.id === messageId);
    const d = m?.draft;
    if (!d) return;
    const task = {
      kind: "qtbs-experiment-request", parent: { ...d.parent.ref, title: d.parent.title, version: d.parent.version },
      hypothesis: d.hypothesis, changes: Object.fromEntries(Object.entries(d.changes || {}).map(([k, c]) => [k, c.to])),
      strategy_change: d.strategy_change || undefined, compare: d.compare, missing: d.missing,
      deliver: "qtbs-report-v1 via POST /api/agent/reports",
    };
    navigator.clipboard?.writeText(JSON.stringify(task, null, 2)).then(() => toast(t("inq.d.copied")), () => toast(t("code.copyFailed")));
  }

  // ---------------- 浮层：历史、添加材料 ----------------
  function histRow(s) {
    const refs = (s.refs || []).map((r) => r.title).filter(Boolean);
    return `<div class="inq-hist-row${s.id === session.id ? " on" : ""}">
      <button class="inq-hist-open" data-session="${esc(s.id)}"><b>${esc(s.title || t("inq.untitled"))}</b>
        <span class="inq-hist-meta">${esc(refs.slice(0, 2).join(" · "))}${refs.length > 2 ? ` +${refs.length - 2}` : ""}</span>
        <span class="inq-hist-meta">${esc(t("inq.turns", { n: Math.ceil(s.messages / 2) }))} · ${esc(relTime(s.updated) || "")}</span></button>
      <button class="btn btn-ghost btn-sm icon-btn inq-hist-del" data-delete-session="${esc(s.id)}" title="${esc(t("inq.delete"))}" aria-label="${esc(t("inq.delete"))}">${icon("x")}</button></div>`;
  }

  function historyPop(anchor) {
    const keys = activeRefs().map((r) => r.key);
    let filter = keys.length ? "related" : "all", all = null, rel = null;
    popover(anchor, `<div class="inq-pop"><div class="inq-pop-head"><h4>${esc(t("inq.history"))}</h4>
      ${keys.length ? `<div class="seg seg-sm"><button data-f="related" class="on">${esc(t("inq.hRelated"))}</button><button data-f="all">${esc(t("inq.hAll"))}</button></div>` : ""}</div>
      <div class="inq-pop-list"><div class="empty">${icon("loader", "spin")}</div></div></div>`, (pop) => {
      const list = pop.querySelector(".inq-pop-list");
      const draw = () => {
        const rows = (filter === "related" ? rel : all) || [];
        const shown = rows.filter((s) => s.messages > 0 || s.id === session.id);
        list.innerHTML = shown.length ? shown.map(histRow).join("") : `<div class="empty">${esc(t("inq.hEmpty"))}</div>`;
      };
      const load = async () => {
        try {
          if (filter === "related" && !rel) {
            const lists = await Promise.all(keys.map((k) => api.inquiries(k)));
            const seen = new Map();
            for (const s of lists.flat().flatMap((x) => x.sessions)) seen.set(s.id, s);
            rel = [...seen.values()].sort((a, b) => b.updated - a.updated);
          }
          if (filter === "all" && !all) all = (await api.inquiries()).sessions;
          draw();
        } catch (err) { list.innerHTML = `<div class="empty">${esc(err.message)}</div>`; }
      };
      pop.addEventListener("click", async (e) => {
        const b = e.target.closest("button");
        if (!b) return;
        if (b.dataset.f) { filter = b.dataset.f; pop.querySelectorAll("[data-f]").forEach((x) => x.classList.toggle("on", x === b)); draw(); load(); return; }
        if (b.dataset.session) { closePopover(); open(b.dataset.session); return; }
        if (b.dataset.deleteSession) {
          if (!confirm(t("inq.deleteConfirm"))) return;
          try { await api.inquiryDelete(b.dataset.deleteSession); } catch (err) { toast(err.message); return; }
          rel = rel?.filter((s) => s.id !== b.dataset.deleteSession) || null;
          all = all?.filter((s) => s.id !== b.dataset.deleteSession) || null;
          if (b.dataset.deleteSession === session.id) startDraft(activeRefs());
          draw();
        }
      });
      load();
    }, { cls: "inq-pop-wrap", align: "end" });
  }

  function pickerPop(anchor) {
    let token = 0, timer = null;
    popover(anchor, `<div class="inq-pop inq-picker"><label class="lib-search">${icon("search")}<input type="search" placeholder="${esc(t("inq.pickSearch"))}" aria-label="${esc(t("inq.pickSearch"))}"></label>
      <div class="inq-pop-list"><div class="empty">${icon("loader", "spin")}</div></div></div>`, (pop) => {
      const input = pop.querySelector("input"), list = pop.querySelector(".inq-pop-list");
      const load = async () => {
        const my = ++token;
        try {
          const { materials } = await api.inquiryMaterials(input.value.trim());
          if (my !== token) return;
          const groups = new Map();
          for (const doc of materials) {
            const g = doc.ref.kind === "run" ? t("library.history") : doc.source_title || t("library.report");
            if (!groups.has(g)) groups.set(g, []);
            groups.get(g).push(doc);
          }
          list.innerHTML = materials.length ? [...groups].map(([g, docs]) => `<div class="inq-pick-group">${esc(g)}</div>${docs.map((doc) => {
            const key = doc.ref.key || refKey(doc.ref);
            const added = hasRef(key);
            const ret = isNum(doc.total_return_pct) ? `<span class="num ${doc.total_return_pct >= 0 ? "up" : "down"}">${fmtReturn(doc.total_return_pct).main}</span>` : "";
            return `<button class="inq-pick" data-pick="${esc(key)}" ${added ? "disabled" : ""} data-type="${esc(doc.report_type)}">
              ${icon(TYPE_ICON[doc.report_type] || "candles")}<span class="inq-pick-t">${esc(doc.title)}</span>${added ? icon("check") : ret}</button>`;
          }).join("")}`).join("") : `<div class="empty">${esc(t("library.noMatch"))}</div>`;
          list._docs = new Map(materials.map((d) => [d.ref.key || refKey(d.ref), d]));
        } catch (err) { list.innerHTML = `<div class="empty">${esc(err.message)}</div>`; }
      };
      input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(load, 180); });
      pop.addEventListener("click", (e) => {
        const b = e.target.closest("[data-pick]");
        if (!b || b.disabled) return;
        const doc = list._docs?.get(b.dataset.pick);
        if (!doc) return;
        addRef({ ...plain(doc.ref), key: b.dataset.pick, title: doc.title, report_type: doc.report_type, source_title: doc.source_title });
        b.disabled = true;
        b.lastElementChild?.replaceWith(Object.assign(document.createElement("span"), { innerHTML: icon("check") }));
      });
      load();
    }, { cls: "inq-pop-wrap" });
  }

  // ---------------- 事件 ----------------
  function autosize() { ta.style.height = "auto"; ta.style.height = `${Math.min(180, ta.scrollHeight)}px`; }
  ta.addEventListener("input", () => { autosize(); renderDeep(); changed(); });
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); ask(ta.value); }
  });

  function onClick(e) {
    if (destroyed) return;
    const b = e.target.closest("button");
    if (!b) return;
    if (b.classList.contains("cite")) return openCitation(b.closest("[data-msg]")?.dataset.msg, b.dataset.m);
    if (b.dataset.cite) { const [mid, i] = b.dataset.cite.split(":"); return openCitationAt(mid, +i); }
    if (b.dataset.citeSrc) { const [mid, m] = b.dataset.citeSrc.split(":"); return openCitation(mid, m); }
    if (b.dataset.ask) return ask(b.dataset.ask);
    if (b.classList.contains("inq-tgt")) {
      focusKey = b.dataset.target || null;
      renderTarget();
      changed();
      ta.focus();
      return;
    }
    if (b.dataset.scope) return setScope(b.dataset.scope);
    if (b.dataset.openRef) return openKey(b.dataset.openRef);
    if (b.dataset.openKey) return openKey(b.dataset.openKey);
    if (b.dataset.removeRef) return removeRef(b.dataset.removeRef);
    if (b.dataset.session) return open(b.dataset.session);
    if (b.dataset.runDraft) return runDraft(b.dataset.runDraft);
    if (b.dataset.copyTask) return copyTask(b.dataset.copyTask);
    if (b.dataset.openRun) return hooks.openRun(b.dataset.openRun, b.dataset.runThread || null);
    if (b.dataset.draftBacktest) {
      const d = session.messages.find((x) => x.id === b.dataset.draftBacktest)?.draft;
      if (d) hooks.toBacktest(d.thread_id, d.strategy_change);
      return;
    }
    switch (b.dataset.inq) {
      case "send": return ask(ta.value);
      case "history": return historyPop(b);
      case "new": return startDraft(hooks.current() ? [hooks.current()] : []);
      case "add": return pickerPop(b);
      case "scope": return scopeMenu(b);
      case "drop-trade": tradeDropped = currentTrade()?.id || null; return renderTradeChip();
      case "deep": deepOn = !deepOn; renderDeep(); changed(); return;
      case "attach-current": { const cur = hooks.current(); if (cur) addRef(cur); return; }
      case "new-current": { const cur = hooks.current(); if (cur) startDraft([cur]); return; }
      case "retry": { const text = failure?.text; failure = null; return ask(text); }
      case "dismiss": failure = null; return render({ keepScroll: true });
    }
  }
  pane.addEventListener("click", onClick);
  tools.addEventListener("click", onClick);

  function refByKey(key) {
    for (const m of session.messages) for (const x of m.materials || []) if (x.key === key) return x.ref;
    const r = session.refs.find((x) => x.key === key);
    return r ? plain(r) : null;
  }

  function openKey(key) {
    const ref = refByKey(key);
    const own = session.refs.find((x) => x.key === key);
    if (ref) hooks.openRef(ref, { range: own?.range });
  }

  function openCitationAt(messageId, i) {
    const m = session.messages.find((x) => x.id === messageId);
    const c = m ? sortedCites(m)[i] : null;
    if (!c?.ref) return;
    hooks.openRef(c.ref, { tab: c.tab, range: c.range ? { from: Date.parse(c.range.from) / 1000, to: Date.parse(c.range.to) / 1000 + 86399 } : null });
  }

  function openCitation(messageId, mid) {
    const m = session.messages.find((x) => x.id === messageId);
    const material = (m?.materials || []).find((x) => x.id === mid);
    const row = threadEl.querySelector(`[data-msg="${CSS.escape(messageId)}"] .inq-src[data-m="${CSS.escape(mid)}"]`);
    if (row) { row.classList.remove("flash"); void row.offsetWidth; row.classList.add("flash"); }
    if (material?.ref) hooks.openRef(material.ref, {});
  }

  // ---------------- 启动 ----------------
  api.config().then((c) => { if (!destroyed && c && !c.models?.inquiry) { outdated = true; renderContext(); } }).catch(() => {});
  if (initial.id) open(initial.id, true);
  else { render(); loadRelated(); }
  autosize();

  return {
    get session() { return session; },
    state,
    show() { visible = true; renderContext(); schedulePoll(); },
    hide() { visible = false; closePopover(); },
    /** 右侧报告换了：刷新「右侧正在看」提示和材料高亮 */
    syncCurrent() { renderContext(); },
    /** 「问这份报告」：当前会话里已有就沿用（更新区间），空会话就加进去，否则新开一个 */
    askAbout(ref) {
      const key = ref.key || refKey(ref);
      if (hasRef(key)) { if (ref.range) addRef(ref); else renderContext(); }
      else if (!session.messages.length) addRef(ref);
      else startDraft([ref]);
      setTimeout(() => ta.focus(), 0);
    },
    offer,
    async startWith(refs) {
      try {
        const data = await api.inquiryCreate(refs.map(plain), "attached");
        if (!destroyed) { adopt(data); loadRelated(); }
      } catch (err) { toast(err.message); }
    },
    focus() { ta.focus(); },
    destroy() { destroyed = true; clearTimeout(pollTimer); clearInterval(tickTimer); closePopover(); },
  };
}
