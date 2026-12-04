// 工作台：左侧策略会话 / 中间对话流（理解确认 → 后台任务 → 结果卡 → 追问建议）/ 右侧报告终端
//
// 刷新 / 切页 / 换语言都会重建这个视图：对话里的本地消息（待确认的规则卡、进度卡……）存在
// sessionStorage，重建时恢复；正在跑的任务以服务端 /api/jobs 为准重新挂上进度卡。
import { api } from "./api.js";
import { renderReport } from "./report.js";
import { chooseLibraryPath } from "./library.js";
import { createInquiry, refKey } from "./inquiry.js";
import { auditBadge } from "./audit.js";
import { buildInsights, INSIGHT_ICON } from "./insights.js";
import { icon } from "./icons.js";
import { sparkline, popover, closePopover, toast } from "./ui.js";
import { esc, fmtReturn, fmtPct, fmtNum, relTime } from "./format.js";
import { t, getLang } from "./i18n.js";

const TEMPLATE_KEYS = ["ema", "rsi", "breakout", "hedge"];
// 后端 config_changes 键 → 前端运行配置键
const CHANGE_KEYS = { symbol: "symbol", timeframe: "tf", start: "start", end: "end", initial_cash: "cash", leverage: "lev", position_size_percent: "pos", fee_rate_percent: "fee", slippage_percent: "slip" };
const STORE_KEY = "qtbs.studio.v1";

let seq = 0;
const uid = (p = "i") => `${p}${Date.now().toString(36)}${(++seq).toString(36)}`;
const isNum = (v) => typeof v === "number" && Number.isFinite(v);
const looksLikeCode = (s) => /def\s+generate_signals\s*\(/.test(s);
// 非整数杠杆 → [整数杠杆, 仓位比例%]，名义仓位不变（与后端 split_leverage 同一算法）。
// 交易所只能设整数杠杆；引擎按全仓记账，结果只取决于 杠杆 × 仓位比例，所以 1.5x × 100% ≡ 2x × 75%。
// 杠杆向上取整，优先找仓位比例刚好两位小数的组合（2.5x → 4x × 62.5%）。
function splitLeverage(lev, pos = 100) {
  const exposure = lev * pos;
  const base = Math.max(1, Math.ceil(lev - 1e-9));
  for (let c = base; c <= Math.min(base + 10, 200); c++) {
    const p = exposure / c;
    if (Math.abs(p * 100 - Math.round(p * 100)) < 1e-6) return [c, Math.round(p * 100) / 100];
  }
  return [base, Math.round((exposure / base) * 100) / 100];
}
const fmtX = (x) => String(Math.round(x * 100) / 100);
const RUNNING = ["queued", "running"];
// 留档里的特殊「本轮消息」（不是用户原话）用标记存，显示时再翻译
const turnText = (s) => (s && s.startsWith("@@") ? t(`turn.${s.slice(2)}`) : s);

function insightsOf(r) {
  const rb = r.has_robustness ? { red_flags: r.red_flags ? ["x"] : [], is_oos: isNum(r.oos_annual_is) ? [{ key: "annual_return_pct", is: r.oos_annual_is, oos: r.oos_annual_oos }] : [] } : null;
  return buildInsights(r, { bh: r.bh_return_pct, leverage: r.leverage, robustness: rb });
}

function cfgFromRun(r, fallback) {
  return {
    symbol: r.symbol && !r.symbol.includes("+") ? r.symbol : fallback.symbol,
    tf: r.timeframe || fallback.tf,
    start: String(r.requested_start || r.start || fallback.start).slice(0, 10),
    end: r.requested_end && String(r.requested_end).slice(0, 10) !== String(r.timestamp || "").slice(0, 10) ? String(r.requested_end).slice(0, 10) : "",
    cash: r.initial_cash ?? fallback.cash, lev: r.leverage ?? fallback.lev, pos: r.position_size_percent ?? fallback.pos,
    fee: r.fee_rate_percent ?? fallback.fee, slip: r.slippage_percent ?? fallback.slip,
  };
}

const cfgPayload = (c) => ({
  symbol: c.symbol, timeframe: c.tf, start: c.start, end: c.end || "", initial_cash: c.cash, leverage: c.lev,
  position_size_percent: c.pos, fee_rate_percent: c.fee, slippage_percent: c.slip,
});

// 交给「理解」模型的上下文（数据块，不展示给用户，统一用英文字段名）
function runContext(r) {
  if (!r) return "";
  return [
    `symbol ${r.symbol}, timeframe ${r.timeframe}, range ${String(r.start || "").slice(0, 10)} -> ${String(r.end || "").slice(0, 10)}, leverage ${r.leverage}x`,
    `total return ${fmtPct(r.total_return_pct, 1)}, annual ${fmtPct(r.annual_return_pct, 1)}, max drawdown ${fmtPct(r.max_drawdown_pct, 1)}, sharpe ${fmtNum(r.sharpe_ratio, 2)}, trades ${r.trade_count ?? "-"}, win rate ${fmtPct(r.net_win_rate, 1, false)}`,
    isNum(r.bh_return_pct) ? `buy and hold over the same period ${fmtPct(r.bh_return_pct, 1)}` : "",
    r.has_robustness ? `robustness: annual return in-sample ${fmtPct(r.oos_annual_is, 1)}, out-of-sample ${fmtPct(r.oos_annual_oos, 1)}, overfitting red flags ${r.red_flags}` : "",
  ].filter(Boolean).join("\n");
}

function loadStore() {
  try { return JSON.parse(sessionStorage.getItem(STORE_KEY) || "null") || {}; } catch { return {}; }
}

// 侧栏分组的折叠状态跨会话保留（只是界面偏好，读不到就全部展开）
const COLLAPSE_KEY = "qtbs.library.collapsed";
function loadCollapsed() {
  try { return new Set(JSON.parse(localStorage.getItem(COLLAPSE_KEY) || "[]")); } catch { return new Set(); }
}
function saveCollapsed(set) {
  try { localStorage.setItem(COLLAPSE_KEY, JSON.stringify([...set])); } catch { /* 只在本次生效 */ }
}

// 工作台三栏的宽度、策略库是否收起：界面偏好，跨会话保留
const LAYOUT_KEY = "qtbs.layout";
function loadLayout() {
  try { return JSON.parse(localStorage.getItem(LAYOUT_KEY) || "null") || {}; } catch { return {}; }
}
function saveLayout(layout) {
  try { localStorage.setItem(LAYOUT_KEY, JSON.stringify(layout)); } catch { /* 只在本次生效 */ }
}
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

// 研究目录里的报告按「研究 · 阶段」命名（A04 正资金费… · 主期），同一研究的几期收在一起
function studyGroups(reports) {
  const map = new Map();
  for (const entry of reports) {
    const cut = entry.title.indexOf(" · ");
    const head = cut > 0 ? entry.title.slice(0, cut) : entry.title;
    if (!map.has(head)) map.set(head, []);
    map.get(head).push({ ...entry, phase: cut > 0 ? entry.title.slice(cut + 3) : "" });
  }
  return [...map].map(([head, list]) => ({ head, list }));
}

const folderName = (path) => String(path).replace(/[\\/]+$/, "").split(/[\\/]/).pop() || path;

export function renderStudio(view, opts = {}) {
  view.innerHTML = `
    <div class="studio">
      <aside class="threads">
        <div class="threads-head">
          <h2>${t("library.title")}</h2>
          <div class="lib-head-actions">
            <button class="btn btn-ghost btn-sm icon-btn library-collapse" data-act="library-collapse" title="${esc(t("library.collapse"))}" aria-label="${esc(t("library.collapse"))}">${icon("panelLeft")}</button>
            <button class="btn btn-ghost btn-sm icon-btn" data-act="library-add" aria-haspopup="menu" title="${esc(t("library.addSource"))}" aria-label="${esc(t("library.addSource"))}">${icon("folderPlus")}</button>
            <button class="btn btn-sm" data-act="new">${icon("plus")}${t("studio.new")}</button>
            <button class="btn btn-ghost btn-sm icon-btn library-mobile-close" data-act="library-close" aria-label="${esc(t("common.close"))}">${icon("x")}</button>
          </div>
        </div>
        <label class="lib-search">${icon("search")}<input type="search" class="library-search" aria-label="${esc(t("library.search"))}" placeholder="${esc(t("library.search"))}"></label>
        <div class="threads-list lib-tree"><div class="empty">${icon("loader", "spin")}</div></div>
        <div class="col-resizer" data-resize="side" role="separator" aria-orientation="vertical" tabindex="0" aria-label="${esc(t("layout.resizeSide"))}" title="${esc(t("layout.resizeTip"))}"></div>
      </aside>
      <button type="button" class="col-rail rail-chat" data-act="chat-expand" title="${esc(t("layout.expandChat"))}" aria-label="${esc(t("layout.expandChat"))}">${icon("panelLeft")}<span>${esc(t("layout.chat"))}</span></button>
      <section class="chat">
        <div class="chat-bar">
          <button class="btn btn-ghost btn-sm icon-btn library-expand" data-act="library-expand" title="${esc(t("library.expand"))}" aria-label="${esc(t("library.expand"))}">${icon("panelLeft")}</button>
          <button class="btn btn-sm library-mobile" data-act="library-toggle" aria-expanded="false" aria-label="${esc(t("library.title"))}">${icon("folder")}<span>${t("library.title")}</span></button>
          <div class="seg mode-seg" role="tablist" aria-label="${esc(t("mode.label"))}">
            <button role="tab" data-mode="backtest" aria-selected="true" class="on">${icon("candles")}<span>${t("mode.backtest")}</span></button>
            <button role="tab" data-mode="inquiry" aria-selected="false">${icon("sparkles")}<span>${t("mode.inquiry")}</span></button>
          </div>
          <div class="chat-bar-tools" hidden></div>
          <button class="btn btn-ghost btn-sm icon-btn chat-collapse" data-act="chat-collapse" title="${esc(t("layout.collapseChat"))}" aria-label="${esc(t("layout.collapseChat"))}">${icon("panelLeft")}</button>
        </div>
        <div class="mode-pane pane-backtest">
        <div class="chat-scroll"><div class="chat-inner"></div></div>
        <div class="composer-wrap">
          <div class="composer">
            <textarea rows="2" aria-label="${esc(t("studio.inputLabel"))}"></textarea>
            <div class="composer-foot">
              <div class="composer-chips"></div>
              <button class="btn btn-primary send-btn" data-act="send" title="${esc(t("studio.send"))}">${icon("send")}</button>
            </div>
          </div>
          <div class="composer-hint">${t("studio.hint")}</div>
        </div>
        </div>
        <div class="mode-pane pane-inquiry" hidden></div>
        <div class="col-resizer" data-resize="chat" role="separator" aria-orientation="vertical" tabindex="0" aria-label="${esc(t("layout.resizeChat"))}" title="${esc(t("layout.resizeTip"))}"></div>
      </section>
      <button type="button" class="col-rail rail-report" data-act="report-expand" title="${esc(t("layout.expandReport"))}" aria-label="${esc(t("layout.expandReport"))}">${icon("panelRight")}<span data-rail-title>${esc(t("layout.report"))}</span></button>
    </div>`;

  const studioEl = view.querySelector(".studio");
  const listEl = view.querySelector(".threads-list");
  const chatScroll = view.querySelector(".chat-scroll");
  const chatEl = view.querySelector(".chat-inner");
  const chipsEl = view.querySelector(".composer-chips");
  const ta = view.querySelector("textarea");
  const composerWrap = view.querySelector(".composer-wrap");
  const librarySearch = view.querySelector(".library-search");
  const threadsEl = view.querySelector(".threads");
  const chatSection = view.querySelector(".chat");

  // ---------------- 三栏宽度：拖动侧栏 / 中栏右缘调宽，双击恢复默认；策略库可以收起 ----------------
  const layout = loadLayout();
  const SIDE = [180, 440], CHAT_MIN = 320, REPORT_MIN = 380;   // 与 styles.css 里 clamp 的 320 / 380 一致
  function applyLayout() {
    if (layout.side) studioEl.style.setProperty("--side-w", `${layout.side}px`); else studioEl.style.removeProperty("--side-w");
    if (layout.chat) studioEl.style.setProperty("--chat-w", `${layout.chat}px`); else studioEl.style.removeProperty("--chat-w");
    studioEl.classList.toggle("chat-sized", Boolean(layout.chat));
    studioEl.classList.toggle("lib-collapsed", Boolean(layout.collapsed));
    // 对话栏 / 图表栏折叠成窄条（只在打开报告、宽屏时生效，见 styles.css），两者不同时折叠
    studioEl.classList.toggle("chat-collapsed", Boolean(layout.chatCollapsed));
    studioEl.classList.toggle("report-collapsed", Boolean(layout.reportCollapsed));
  }
  function setCollapsed(on) {
    layout.collapsed = on;
    applyLayout();
    saveLayout(layout);
    (on ? view.querySelector('[data-act="library-expand"]') : view.querySelector('[data-act="library-collapse"]'))?.focus();
  }
  function setPanelCollapsed(which, on) {
    layout[which === "chat" ? "chatCollapsed" : "reportCollapsed"] = on;
    if (on) layout[which === "chat" ? "reportCollapsed" : "chatCollapsed"] = false;
    applyLayout();
    saveLayout(layout);
    const target = on ? view.querySelector(which === "chat" ? '[data-act="chat-expand"]' : '[data-act="report-expand"]')
      : which === "chat" ? view.querySelector('[data-act="chat-collapse"]') : null;
    target?.focus();
  }
  function resizeTo(which, width) {
    const total = studioEl.clientWidth;
    if (which === "side") layout.side = Math.round(clamp(width, SIDE[0], Math.min(SIDE[1], total - CHAT_MIN)));
    else {
      const side = layout.collapsed ? 0 : threadsEl.offsetWidth;
      layout.chat = Math.round(clamp(width, CHAT_MIN, Math.max(CHAT_MIN, total - side - REPORT_MIN)));
    }
    applyLayout();
  }
  for (const handle of view.querySelectorAll(".col-resizer")) {
    const which = handle.dataset.resize;
    const column = which === "side" ? threadsEl : chatSection;
    handle.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      handle.setPointerCapture(e.pointerId);
      const rtl = document.documentElement.dir === "rtl";
      const startX = e.clientX, startW = column.offsetWidth;
      studioEl.classList.add("resizing");
      handle.classList.add("active");
      const move = (ev) => resizeTo(which, startW + (ev.clientX - startX) * (rtl ? -1 : 1));
      const up = () => {
        handle.removeEventListener("pointermove", move);
        handle.removeEventListener("pointerup", up);
        handle.removeEventListener("pointercancel", up);
        studioEl.classList.remove("resizing");
        handle.classList.remove("active");
        saveLayout(layout);
      };
      handle.addEventListener("pointermove", move);
      handle.addEventListener("pointerup", up);
      handle.addEventListener("pointercancel", up);
    });
    handle.addEventListener("dblclick", () => { delete layout[which]; applyLayout(); saveLayout(layout); });
    handle.addEventListener("keydown", (e) => {
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault();
      const rtl = document.documentElement.dir === "rtl";
      const step = (e.key === "ArrowRight") !== rtl ? 16 : -16;
      resizeTo(which, column.offsetWidth + step);
      saveLayout(layout);
    });
  }
  applyLayout();

  const DEFAULT_CFG = { symbol: "BTCUSDT", tf: "4h", start: "2017-01-01", end: "", cash: 1000, lev: 1, pos: 100, fee: 0.05, slip: 0 };
  const saved = loadStore();
  // st.source 是侧栏里「当前所在」的分组：history / parent:<目录> / 外部来源 id。新策略默认存到所在的目录分组。
  const st = { threadId: opts.thread || null, runId: null, reportOpen: false, focus: false, showAll: false,
    source: opts.source || saved.source || "history", external: null, cfg: { ...DEFAULT_CFG },
    mode: opts.ask ? "inquiry" : saved.mode === "inquiry" ? "inquiry" : "backtest" };
  let inquiry = null;                 // 中栏的问询页（createInquiry），启动时创建
  let sources = [], defaultDestination = "";
  let externalRequest = 0, closePicker = null;
  const sourceIndex = new Map();      // 来源 id → { pending, error, reports, token }
  let externalStats = null, statsToken = 0;   // "来源:报告" → 摘要（总收益），侧栏行尾显示
  let revealActive = true;            // 下次渲染侧栏时把当前条目滚进视野
  const collapsed = loadCollapsed();
  const parentKey = (folder) => "parent:" + folder;
  const selectedParent = () => st.source.startsWith("parent:") ? st.source.slice(7) : "";
  const sourceById = (id) => sources.find((source) => source.id === id);
  let config = null, threads = [], report = null, reportEl = null, openToken = 0, destroyed = false;
  let baseCfg = { ...DEFAULT_CFG };   // 新会话的起始配置（启动后用服务端默认值覆盖）
  const drafts = new Map((saved.drafts || []).map((d) => [d.id, d]));     // 还没跑出结果的新会话
  const details = new Map();           // threadId → api.thread 详情
  const items = new Map(Object.entries(saved.items || {}));               // threadId → 本地消息
  const cfgByThread = new Map(Object.entries(saved.cfg || {}));            // 会话里改过、还没跑的配置
  const pollers = new Set();
  const polling = new Set();           // 正在轮询的任务 id（避免恢复时重复挂）
  if (saved.input) ta.value = saved.input;

  const current = () => threads.find((x) => x.id === st.threadId) || drafts.get(st.threadId) || null;
  const itemsOf = (id) => { if (!items.has(id)) items.set(id, []); return items.get(id); };
  const runsOf = (id) => details.get(id)?.runs || [];
  const lastRun = (id) => runsOf(id).slice(-1)[0] || null;
  const busy = (id) => itemsOf(id).some((it) => (it.type === "job" && RUNNING.includes(it.job?.status) && !it.job?.run_id) || it.type === "thinking");

  function save() {
    try {
      const out = { drafts: [...drafts.values()], items: {}, cfg: Object.fromEntries(cfgByThread), input: ta.value, threadId: st.threadId, source: st.source,
        mode: st.mode, inquiry: inquiry?.state() || saved.inquiry || null };
      for (const [tid, list] of items) {
        const keep = list.filter((it) => it.type !== "thinking");
        if (keep.length) out.items[tid] = keep;
      }
      sessionStorage.setItem(STORE_KEY, JSON.stringify(out));
    } catch { /* 存不下就算了：只影响刷新后的恢复 */ }
  }

  function syncHash() {
    if (st.external) {
      const q = new URLSearchParams({ source: st.external.source, report: st.external.id });
      history.replaceState(null, "", "#/studio?" + q);
      return;
    }
    const q = st.reportOpen && st.runId ? `?run=${encodeURIComponent(st.runId)}` : "";
    history.replaceState(null, "", `#/studio/${st.threadId && !drafts.has(st.threadId) ? st.threadId : ""}${q}`);
  }

  async function refreshThreads() {
    const res = await api.threads();
    threads = res.threads;
    for (const th of threads) drafts.delete(th.id);
  }

  async function loadDetail(id, force = false) {
    if (!id || drafts.has(id)) return null;
    if (!force && details.has(id)) return details.get(id);
    const d = await api.thread(id);
    details.set(id, d);
    return d;
  }

  // ---------------- 侧栏：策略库 ----------------
  // 每个来源一个可折叠分组，像剪辑软件的素材箱：QTBS 历史回测、新策略的保存目录、
  // 添加进来的研究文件夹或单个结果文件。研究目录里同一研究的几期收在研究名下面。
  function setMobileLibrary(open) {
    studioEl.classList.toggle("library-visible", open);
    view.querySelector(".library-mobile").setAttribute("aria-expanded", String(open));
  }

  function libraryGroups() {
    const parents = [...new Set(threads.map((thread) => thread.parent).filter(Boolean))];
    return [
      { key: "history", kind: "history", title: t("library.history") },
      ...parents.map((path) => ({ key: parentKey(path), kind: "parent", path,
        title: path === defaultDestination ? t("library.defaultFolder") : folderName(path) })),
      ...sources.map((source) => ({ key: source.id, kind: source.kind, path: source.path, title: source.title, source })),
    ];
  }

  function threadRow(th) {
    const runs = th.runs || [], last = runs[runs.length - 1];
    const running = items.get(th.id)?.some((it) => it.type === "job" && RUNNING.includes(it.job?.status));
    const active = th.id === st.threadId && !st.external;
    return `<button class="thread${active ? " active" : ""}" data-thread="${th.id}"${active ? ' aria-current="true"' : ""}>
      <span class="thread-title">${esc(th.title || t("studio.newStrategy"))}</span>
      <span class="thread-meta"><span>${running ? `${icon("loader", "spin")} ${t("studio.running")}` : runs.length ? `${t("studio.versions", { n: runs.length })} · ${esc(relTime(last?.timestamp) || "")}` : t("studio.draft")}</span>
      <span class="num ${last ? (last.total_return_pct >= 0 ? "up" : "down") : ""}">${last ? fmtReturn(last.total_return_pct).main : ""}</span></span></button>`;
  }

  // 外部报告行尾：有收益就显示收益，只有证据的标「研究证据」
  function reportTail(sourceId, entry) {
    if (entry.kind === "evidence") return `<span class="lib-ev" title="${esc(t("library.evidence"))}">${icon("file")}</span>`;
    const ret = externalStats?.get(sourceId + ":" + entry.id)?.total_return_pct;
    return isNum(ret) ? `<span class="num ${ret >= 0 ? "up" : "down"}">${fmtReturn(ret).main}</span>` : "";
  }

  // 一行一个报告：研究下的分期缩进显示（leaf），没有分期的研究直接一行
  function reportRow(sourceId, entry, label, leaf = false) {
    const active = st.external?.source === sourceId && st.external.id === entry.id;
    return `<button class="thread lib-row${leaf ? " lib-leaf" : ""}${active ? " active" : ""}" data-library-source="${esc(sourceId)}" data-library-report="${esc(entry.id)}" title="${esc(entry.title)}"${active ? ' aria-current="true"' : ""}>
      <span class="thread-title">${esc(label)}</span>${reportTail(sourceId, entry)}</button>`;
  }

  const libNote = (text, { warn = false, spin = false } = {}) =>
    `<div class="lib-note${warn ? " warn" : ""}">${spin ? icon("loader", "spin") : warn ? icon("alert") : ""}<span>${esc(text)}</span></div>`;

  // 返回 { body, count, hits }：hits 为 false 时搜索状态下整组隐藏
  function sourceBody(source, search) {
    if (source.missing) {
      return { body: libNote(t("library.sourceMissing"), { warn: true }) +
        `<button class="btn btn-sm lib-note-btn" data-act="library-relink" data-source-id="${esc(source.id)}">${icon("search")}${t("library.relink")}</button>`, count: null, hits: !search };
    }
    const idx = sourceIndex.get(source.id);
    if (!idx || (idx.pending && !idx.reports.length)) return { body: libNote(t("common.loading"), { spin: true }), count: null, hits: !search };
    if (idx.error) return { body: libNote(idx.error, { warn: true }), count: null, hits: !search };
    const reports = search ? idx.reports.filter((entry) => (entry.title + " " + entry.path).toLowerCase().includes(search)) : idx.reports;
    if (!reports.length) return { body: libNote(t("library.noReports")), count: 0, hits: !search };
    const body = studyGroups(reports).map(({ head, list }) => list.length === 1 && !list[0].phase
      ? reportRow(source.id, list[0], head)
      : `<div class="lib-study" role="group" aria-label="${esc(head)}"><div class="lib-study-head" title="${esc(head)}">${esc(head)}</div><div class="lib-study-items">${
        list.map((entry) => reportRow(source.id, entry, entry.phase || t(entry.kind === "evidence" ? "library.studyNotes" : "library.report"), true)).join("")}</div></div>`).join("");
    return { body, count: idx.reports.length, hits: true };
  }

  function groupHtml(group, search) {
    let body, count, hits = true;
    if (group.source) ({ body, count, hits } = sourceBody(group.source, search));
    else {
      const parent = group.kind === "parent" ? group.path : "";
      const all = [...drafts.values(), ...threads].filter((thread) => (thread.parent || "") === parent);
      const list = search ? all.filter((thread) => (thread.title || "").toLowerCase().includes(search)) : all;
      count = all.length;
      hits = !search || list.length > 0;
      body = list.length ? list.map(threadRow).join("") : libNote(t(group.kind === "history" ? "studio.noThreads" : "library.emptyGroup"));
    }
    if (!hits) return "";
    const open = Boolean(search) || !collapsed.has(group.key);
    // 折叠起来的分组里有当前打开的条目时，标题用强调色提示
    const hasActive = group.source ? st.external?.source === group.source.id
      : !st.external && (current()?.parent || "") === (group.kind === "parent" ? group.path : "") && Boolean(st.threadId);
    const missing = group.source?.missing;
    const pending = group.source && sourceIndex.get(group.source.id)?.pending;
    const ico = { history: "history", parent: "folder", folder: "folder", file: "file" }[group.kind];
    const tail = missing ? `<span class="lib-tag warn">${t("library.missing")}</span>`
      : pending ? icon("loader", "spin lib-count") : count != null ? `<span class="lib-count">${count}</span>` : "";
    return `<section class="lib-group${open ? " open" : ""}${hasActive ? " has-active" : ""}">
      <div class="lib-group-head">
        <button class="lib-toggle" data-group="${esc(group.key)}" aria-expanded="${open}" title="${esc(group.path || group.title)}">
          ${icon("chevronRight", "lib-chevron")}${icon(ico, "lib-kind")}<span class="lib-group-title">${esc(group.title)}</span>${tail}
        </button>${group.source ? `<button class="btn btn-ghost btn-sm icon-btn lib-more" data-group-menu="${esc(group.key)}" aria-haspopup="menu" aria-label="${esc(t("library.sourceMenu"))}" title="${esc(t("library.sourceMenu"))}">${icon("more")}</button>` : ""}
      </div>${open ? `<div class="lib-items">${body}</div>` : ""}
    </section>`;
  }

  function renderThreads() {
    const search = librarySearch.value.trim().toLowerCase();
    const groups = libraryGroups();
    if (!groups.some((group) => group.key === st.source)) st.source = "history";
    listEl.innerHTML = groups.map((group) => groupHtml(group, search)).join("") ||
      `<div class="empty">${esc(t("library.noMatch"))}</div>`;
    // 从地址栏或别处打开的条目，列表渲染出来后滚到看得见的位置（来源可能还在读取，读完再滚）
    if (revealActive) {
      const row = listEl.querySelector('[aria-current="true"]');
      if (row) { revealActive = false; row.scrollIntoView({ block: "nearest" }); }
    }
  }

  function toggleGroup(key) {
    st.source = key;
    save();
    if (librarySearch.value.trim()) return;   // 搜索时分组固定展开
    if (collapsed.has(key)) collapsed.delete(key); else collapsed.add(key);
    saveCollapsed(collapsed);
    renderThreads();
    listEl.querySelector(`[data-group="${CSS.escape(key)}"]`)?.focus();
  }

  function revealGroup(key) {
    if (collapsed.delete(key)) saveCollapsed(collapsed);
  }

  async function refreshSources() {
    const result = await api.librarySources();
    sources = result.sources;
    defaultDestination = result.default_destination;
  }

  async function indexSource(id) {
    const prev = sourceIndex.get(id);
    const token = (prev?.token || 0) + 1;
    sourceIndex.set(id, { pending: true, error: "", reports: prev?.reports || [], token });
    renderThreads();
    let next;
    try {
      const result = await api.librarySource(id);
      sources = sources.map((item) => item.id === id ? result.source : item);
      next = { pending: false, error: "", reports: result.reports, token };
    } catch (err) {
      next = { pending: false, error: err.message, reports: [], token };
    }
    if (destroyed || sourceIndex.get(id)?.token !== token) return;
    sourceIndex.set(id, next);
    renderThreads();
  }

  // 外部报告的收益只用来在侧栏行尾显示，读不到不影响打开报告
  async function loadStats() {
    const token = ++statsToken;
    if (!sources.length) { externalStats = null; return; }
    try {
      const { runs } = await api.libraryRuns();
      if (destroyed || token !== statsToken) return;
      externalStats = new Map(runs.map((run) => [run.source_id + ":" + run.report_id, run]));
      renderThreads();
    } catch { /* 只是少了收益数字 */ }
  }

  function indexAll() {
    for (const source of sources) if (!sourceIndex.has(source.id)) indexSource(source.id);
    loadStats();
  }

  async function openExternal(sourceId, id, tab, { reveal = false, keepMode = false, span = null } = {}) {
    const source = sourceById(sourceId);
    if (!source || !id) return;
    const token = ++externalRequest;
    try {
      const record = await api.libraryReport(source.id, id);
      if (token !== externalRequest || destroyed) return;
      st.threadId = null;
      st.source = source.id;
      st.external = { source: source.id, id, record };
      if (reveal) revealActive = true;
      setMobileLibrary(false);
      renderThreads();
      renderChat();
      await openReport(id, { tab: tab || (record.notes && !record.equity_series?.length ? "files" : undefined), record, span });
      if (!keepMode && token === externalRequest && !destroyed) { setMode("inquiry"); inquiry.offer(currentRef()); }
    } catch (err) {
      if (token === externalRequest && !destroyed) toast(err.message);
    }
  }

  function leaveExternal() {
    if (!st.external) return;
    externalRequest++;
    st.external = null;
    closeReport();
    renderChat();
  }

  function sourcePicker(kind, existing = null) {
    closePicker?.();
    closePicker = chooseLibraryPath({
      kind, title: t(existing ? "library.relink" : kind === "file" ? "library.addFile" : "library.addFolder"),
      submit: async ({ path }) => {
        const source = await (existing ? api.libraryRelink(existing.id, path) : api.libraryAdd(kind, path));
        if (destroyed) return;
        await refreshSources();
        st.source = source.id;
        revealGroup(source.id);
        sourceIndex.delete(source.id);
        await indexSource(source.id);
        loadStats();
        if (source.kind === "file") {
          const reports = sourceIndex.get(source.id)?.reports || [];
          const first = reports.find((entry) => entry.id === "full") ?? reports[0];
          if (first) await openExternal(source.id, first.id, undefined, { reveal: true });
        } else listEl.querySelector(`[data-group="${CSS.escape(source.id)}"]`)?.closest(".lib-group")?.scrollIntoView({ block: "start" });
        save();
      },
    });
  }

  async function removeSource(source) {
    try { await api.libraryRemove(source.id); } catch (err) { toast(err.message); return; }
    if (destroyed) return;
    sourceIndex.delete(source.id);
    if (st.external?.source === source.id) leaveExternal();
    if (st.source === source.id) st.source = "history";
    try { await refreshSources(); } catch (err) { toast(err.message); }
    if (destroyed) return;
    renderThreads();
    loadStats();
    save();
    toast(t("library.removed", { name: source.title }));
  }

  // 侧栏里的两个小菜单：添加来源、单个来源的操作
  function menu(anchor, html, onPick) {
    popover(anchor, `<div class="menu" role="menu">${html}</div>`, (pop) => pop.addEventListener("click", (e) => {
      const b = e.target.closest("[data-menu]");
      if (!b) return;
      closePopover();
      onPick(b.dataset.menu);
    }), { cls: "popover-menu", align: "end" });
  }
  const menuItem = (key, ico, label, hint = "", cls = "") =>
    `<button class="menu-item${cls ? " " + cls : ""}" role="menuitem" data-menu="${key}">${icon(ico)}<span>${esc(label)}${hint ? `<small>${esc(hint)}</small>` : ""}</span></button>`;

  function addSourceMenu(anchor) {
    menu(anchor, menuItem("folder", "folder", t("library.addFolder"), t("library.addFolderHint")) +
      menuItem("file", "file", t("library.addFile"), t("library.addFileHint")), (kind) => sourcePicker(kind));
  }

  function sourceMenu(anchor, source) {
    menu(anchor, `<div class="menu-path" dir="ltr" title="${esc(source.path)}">${esc(source.path)}</div>` +
      menuItem("refresh", "refresh", t("library.refresh")) +
      menuItem("relink", "search", t("library.relink"), t("library.relinkHint")) +
      '<div class="menu-sep" role="separator"></div>' +
      menuItem("remove", "x", t("library.remove"), t("library.removeHint"), "danger"), (act) => {
      if (act === "refresh") { indexSource(source.id); loadStats(); }
      if (act === "relink") sourcePicker(source.kind, source);
      if (act === "remove") removeSource(source);
    });
  }

  async function createStrategy(title, parent) {
    const strategy = await api.libraryCreateStrategy(title, parent);
    if (destroyed) return null;
    threads = [strategy, ...threads.filter((thread) => thread.id !== strategy.id)];
    details.set(strategy.id, { ...strategy, runs: [] });
    st.cfg = { ...baseCfg };
    st.source = parentKey(strategy.parent);
    revealGroup(st.source);
    revealActive = true;
    await selectThread(strategy.id);
    return strategy;
  }

  function newStrategyPicker() {
    closePicker?.();
    closePicker = chooseLibraryPath({ title: t("studio.new"), strategy: true,
      initial: selectedParent(), defaultPath: defaultDestination, submit: async ({ title, path }) => {
        await createStrategy(title, path);
        ta.focus();
      } });
  }

  librarySearch.addEventListener("input", renderThreads);
  librarySearch.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && librarySearch.value) { e.preventDefault(); librarySearch.value = ""; renderThreads(); }
  });

  // ---------------- 对话流 ----------------
  const aiLabel = (extra = "") => `<div class="ai-label"><span class="ai-dot">${icon("sparkles")}</span>${t("studio.assistant")}${extra ? ` · ${esc(extra)}` : ""}</div>`;

  function resultCard(r) {
    const ret = fmtReturn(r.total_return_pct), bh = fmtReturn(r.bh_return_pct);
    const ins = insightsOf(r).slice(0, 3);
    const selected = st.reportOpen && st.runId === r.id;
    const range = `${String(r.start || "").slice(0, 10)} → ${String(r.end || "").slice(0, 10)}`;
    const multi = (r.route_symbols || []).length > 1;
    // 实时进度在报告的稳健性页（会轮询）；卡片只是会话列表刷新时的快照，不显示百分比免得前后对不上
    const pending = r.robustness_pending ? `<span class="badge">${icon("loader", "spin")}${t("studio.rbRunning")}</span>` : "";
    return `<div class="ai">${aiLabel(`v${r.version} · ${String(r.timestamp || "").slice(0, 16)}`)}
      <div class="ai-card${selected ? " selected" : ""}" data-run="${r.id}">
        <div class="card-head">
          <h3>${t("studio.done")} <span class="badge">v${r.version}</span>${isNum(r.review_score) ? `<span class="badge ok" title="${esc(t("review.scoreTip"))}">${t("review.match", { n: Math.floor(r.review_score) })}</span>` : ""}${r.audit_status ? auditBadge(r.audit_status) : ""}${pending}</h3>
          <span class="muted" style="font-size:12px">${esc(r.symbol || "")} · ${esc(r.timeframe || "")} · <bdi dir="ltr">${esc(range)}</bdi> · ${esc(r.leverage ?? "—")}x</span>
        </div>
        <div class="mini-kpis">
          <div class="mini-kpi"><div class="k">${t("kpi.total")}</div><div class="v ${r.total_return_pct >= 0 ? "up" : "down"}">${ret.main}</div><div class="s">${ret.sub || "&nbsp;"}</div></div>
          <div class="mini-kpi"><div class="k">${t(multi ? "kpi.ewHold" : "kpi.hold")}</div><div class="v">${bh.main}</div><div class="s">${t("kpi.holdSub")}</div></div>
          <div class="mini-kpi"><div class="k">${t("kpi.mdd")}</div><div class="v down">${fmtPct(r.max_drawdown_pct, 1)}</div><div class="s">&nbsp;</div></div>
          <div class="mini-kpi"><div class="k">${t("kpi.sharpe")}</div><div class="v">${fmtNum(r.sharpe_ratio, 2)}</div><div class="s">${t("studio.tradesN", { n: r.trade_count ?? "—" })}</div></div>
        </div>
        ${r.spark?.length ? sparkline(r.spark) : `<div class="muted" style="font-size:12px">${t("studio.legacyNoCurve")}</div>`}
        ${ins.length ? `<div class="insights">${ins.map((i) => `<div class="insight ${i.level}">${icon(INSIGHT_ICON[i.level])}<span>${esc(i.text)}</span></div>`).join("")}</div>` : ""}
        <div class="card-actions">
          <button class="btn btn-sm" data-act="open" data-run="${r.id}">${icon("candles")}${t(selected ? "studio.reportOpen" : "studio.openReport")}</button>
          <button class="btn btn-sm btn-ghost" data-act="code" data-run="${r.id}">${icon("code")}${t("rp.tab.code")}</button>
          ${r.has_robustness ? `<button class="btn btn-sm btn-ghost" data-act="robust" data-run="${r.id}">${icon("shield")}${t("rp.tab.robust")}</button>` : ""}
        </div>
      </div></div>`;
  }

  function userBubble(text) {
    const codey = /"""|^\s*(import|from|def|class)\s/m.test(text);
    const long = text.length > 320 || text.split("\n").length > 7;
    return `<div class="msg-user${codey ? " codey" : ""}${long ? " clamped" : ""}" ${codey ? 'dir="ltr"' : 'dir="auto"'}>${esc(text)}</div>
      ${long ? `<button class="msg-expand" data-act="expand">${t("studio.expand")}</button>` : ""}`;
  }

  function changeList(changes) {
    const show = (x) => (x === "@today" || x === "" ? t("cfg.today") : x ?? "—");
    return Object.entries(changes).map(([k, v]) => `<dt>${esc(t(`cfg.${k}`))}</dt><dd><span class="badge accent">${t("studio.changed")}</span> <bdi dir="ltr">${esc(show(v.from))} → <b>${esc(show(v.to))}</b></bdi></dd>`).join("");
  }

  // 用户说了小数杠杆（1.5 倍）→ 后端换成整数杠杆 × 仓位比例；卡片上讲清楚为什么杠杆和仓位比例都变了
  function levSplitNote(s) {
    if (!s || !isNum(s.requested) || !isNum(s.leverage) || !isNum(s.position_size_percent)) return "";
    return `<div class="interp-note">${icon("info")}<span>${esc(t("studio.levSplit", { req: fmtX(s.requested), lev: s.leverage, pos: fmtX(s.position_size_percent), x: fmtX(isNum(s.exposure) ? s.exposure : s.leverage * s.position_size_percent / 100) }))}</span></div>`;
  }

  function interpCard(it) {
    const pending = it.status === "pending";
    const done = `<div class="muted" style="font-size:12px">${icon("check")} ${t("studio.confirmed")}</div>`;
    if (it.kind === "rules") {
      const rows = it.data.rules.map((r) => `<dt>${esc(r.label)}</dt><dd class="${r.assumed ? "missing" : ""}">${r.assumed ? icon("alert") : ""}${r.changed ? `<span class="badge accent">${t("studio.changed")}</span> ` : ""}${esc(r.value)}</dd>`).join("");
      const cfgRows = Object.keys(it.changes).length ? `<div class="muted" style="font-size:12px;margin-top:2px">${t("studio.cfgAlso")}</div><dl class="rules">${changeList(it.changes)}</dl>` : "";
      return `<div class="ai">${aiLabel()}<div class="ai-card">
        <h3>${t(it.data.intent === "modify_strategy" ? "studio.modifyTitle" : "studio.rulesTitle")}${it.data.title ? ` <span class="badge">${esc(it.data.title)}</span>` : ""}</h3>
        <div class="dim" style="font-size:12.5px">${t("studio.rulesSub")}</div>
        <dl class="rules">${rows}</dl>${cfgRows}${cfgRows ? levSplitNote(it.levSplit) : ""}
        <details class="raw"><summary>${t("studio.fullDesc")}</summary><pre class="prompt-pre" dir="auto">${esc(it.data.description)}</pre></details>
        ${pending ? `<div class="card-actions"><button class="btn btn-sm btn-primary" data-act="confirm" data-item="${it.id}">${icon("check")}${t("studio.confirmRun")}</button><button class="btn btn-sm" data-act="revise" data-item="${it.id}">${icon("edit")}${t("studio.revise")}</button></div>` : done}
      </div></div>`;
    }
    if (it.kind === "rerun") {
      return `<div class="ai">${aiLabel()}<div class="ai-card">
        <h3>${t("studio.rerunTitle")}</h3><div class="dim" style="font-size:12.5px">${t("studio.rerunSub")}</div>
        <dl class="rules">${changeList(it.changes)}</dl>${levSplitNote(it.levSplit)}
        ${pending ? `<div class="card-actions"><button class="btn btn-sm btn-primary" data-act="confirm" data-item="${it.id}">${icon("play")}${t("studio.rerun")}</button><button class="btn btn-sm" data-act="dismiss" data-item="${it.id}">${t("studio.never")}</button></div>` : done}
      </div></div>`;
    }
    if (it.kind === "code") {
      return `<div class="ai">${aiLabel()}<div class="ai-card">
        <h3>${t("studio.codeTitle")}</h3><div class="dim" style="font-size:12.5px">${t("studio.codeSub")}</div>
        ${pending ? `<div class="card-actions"><button class="btn btn-sm btn-primary" data-act="confirm" data-item="${it.id}">${icon("play")}${t("studio.runCode")}</button><button class="btn btn-sm" data-act="dismiss" data-item="${it.id}">${t("studio.never")}</button></div>` : done}
      </div></div>`;
    }
    if (it.kind === "answer") {
      const text = it.textKey ? t(it.textKey) : it.text;
      return `<div class="ai">${aiLabel()}<div class="ai-card"><div class="ai-text" style="white-space:pre-wrap" dir="auto">${esc(text)}</div></div></div>`;
    }
    return `<div class="ai">${aiLabel()}<div class="ai-card err">
      <div class="insight danger">${icon("alert")}<span>${esc(it.text)}</span></div>
      <div class="card-actions">${it.retry ? `<button class="btn btn-sm" data-act="retry" data-item="${it.id}">${icon("refresh")}${t("common.retry")}</button>` : ""}<button class="btn btn-sm btn-ghost" data-act="dismiss" data-item="${it.id}">${t("common.close")}</button></div>
    </div></div>`;
  }

  function stepDetail(d) {
    if (!d) return "";
    if (typeof d === "string") return d;
    if (d.key === "check_failed") return t("job.d.check_failed", { text: d.text });
    if (d.key === "progress") return d.total ? t("job.d.progress", { done: d.done ?? d.n, total: d.total }) : "";
    return t(`job.d.${d.key}`, d);
  }

  function jobCard(it) {
    const j = it.job || { steps: [], status: "queued" };
    const steps = (j.steps || []).map((s) => {
      const ic = s.status === "done" ? icon("check") : s.status === "running" ? icon("loader", "spin")
        : s.status === "error" ? icon("alert") : `<svg class="ico" viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/></svg>`;
      const cls = { done: "done", running: "run", error: "error", skipped: "skipped" }[s.status] || "";
      const det = stepDetail(s.detail);
      return `<div class="step ${cls}">${ic}<span>${esc(t(`job.step.${s.key}`))}</span>${det ? `<span class="muted step-detail">${esc(det)}</span>` : ""}</div>`;
    }).join("");
    const running = RUNNING.includes(j.status) && !j.run_id;
    const finished = ["error", "cancelled", "lost"].includes(j.status);
    return `<div class="ai">${aiLabel()}<div class="ai-card">
      <div class="steps">${steps || `<div class="step run">${icon("loader", "spin")}${t("job.queued")}</div>`}</div>
      ${j.status === "error" ? `<div class="insight danger">${icon("alert")}<span>${esc(j.error)}</span></div>` : ""}
      ${j.status === "lost" ? `<div class="insight warn">${icon("alert")}<span>${t("job.lost")}</span></div>` : ""}
      ${j.status === "cancelled" ? `<div class="muted" style="font-size:12.5px">${t("job.cancelled")}</div>` : ""}
      <div class="card-actions">
        ${running ? `<button class="btn btn-sm btn-ghost" data-act="cancel-job" data-item="${it.id}">${t("common.cancel")}</button>` : ""}
        ${finished && it.retryPayload ? `<button class="btn btn-sm" data-act="retry-job" data-item="${it.id}">${icon("refresh")}${t("common.retry")}</button>` : ""}
        ${finished ? `<button class="btn btn-sm btn-ghost" data-act="dismiss" data-item="${it.id}">${t("common.close")}</button>` : ""}
      </div>
    </div></div>`;
  }

  function suggestions(last) {
    if (!last || busy(st.threadId)) return "";
    const s = [];
    if (Object.keys(pendingCfg(st.threadId)).length) s.push(["rerun-cfg", "sug.rerunCfg"]);
    if (last.has_detail && String(last.start) < "2022-06-01" && String(last.end) > "2022-06-01") s.push(["range", "sug.bear22"]);
    if (last.has_robustness) s.push(["robust", "sug.oos"]);
    s.push(["say", "sug.stop"]);
    if (last.symbol === "BTCUSDT") s.push(["eth", "sug.eth"]);
    if ((last.leverage ?? 1) > 1) s.push(["lev1", "sug.lev1"]);
    return `<div class="suggests">${s.map(([k, key]) => `<button class="chip${k === "rerun-cfg" ? " go" : ""}" data-suggest="${k}" data-text="${esc(t(key))}">${k === "rerun-cfg" ? icon("play") : ""}${esc(t(key))}</button>`).join("")}</div>`;
  }

  function renderChat({ keepScroll = false } = {}) {
    composerWrap.hidden = Boolean(st.external);
    if (st.external) {
      const record = st.external.record;
      const source = sourceById(st.external.source);
      const evidence = !isNum(record.total_return_pct) && !record.equity_series?.length;
      const kpi = (label, v, cls) => `<div class="mini-kpi"><div class="k">${label}</div><div class="v num ${cls}">${v}</div></div>`;
      const kpis = evidence ? "" : `<div class="mini-kpis">${[
        kpi(t("kpi.total"), fmtReturn(record.total_return_pct).main, record.total_return_pct >= 0 ? "up" : "down"),
        isNum(record.bh_return_pct) ? kpi(t("kpi.hold"), fmtReturn(record.bh_return_pct).main, record.bh_return_pct >= 0 ? "up" : "down") : "",
        isNum(record.annual_return_pct) ? kpi(t("kpi.annual"), fmtPct(record.annual_return_pct, 1), record.annual_return_pct >= 0 ? "up" : "down") : "",
        isNum(record.max_drawdown_pct) ? kpi(t("kpi.mdd"), fmtPct(record.max_drawdown_pct, 1), "down") : "",
      ].join("")}</div>`;
      const open = st.reportOpen && st.runId === st.external.id;
      chatEl.innerHTML = `<div class="ai-card lib-opened">
        <div class="lib-crumb">${icon(source?.kind === "file" ? "file" : "folder")}<span>${esc(record.source_title || source?.title || "")}</span>
          <span class="badge">${t(evidence ? "library.evidence" : "library.report")}</span></div>
        <h1>${esc(record.title)}</h1>
        ${record.summary_text ? `<p class="lib-summary">${esc(record.summary_text)}</p>` : ""}
        ${kpis}
        <div class="lib-path" dir="ltr" title="${esc(record.source_path || "")}">${esc(record.source_path || "")}</div>
        <div class="card-actions"><button class="btn btn-sm${open ? "" : " btn-primary"}" data-act="library-open">${icon(evidence ? "file" : "candles")}${t(open ? "studio.reportOpen" : "studio.openReport")}</button></div>
      </div>`;
      return;
    }
    const top = chatScroll.scrollTop;
    const th = current();
    const local = th ? itemsOf(th.id) : [];
    const runs = th ? runsOf(th.id) : [];
    let html = th ? "<div class=\"chat-title\">" + esc(th.title || t("studio.newStrategy")) +
      " <span class=\"badge\">" + (runs.length ? t("studio.versions", { n: runs.length }) : t("studio.draft")) + "</span></div>" : "";
    if (th?.folder) html += "<p class=\"library-source-path\" dir=\"ltr\" title=\"" + esc(th.folder) + "\">" + esc(th.folder) + "</p>";
    if (!th || (!runs.length && !local.length)) {
      const keyWarn = config && !config.api_key_configured
        ? `<div class="insight warn" style="margin-top:6px">${icon("alert")}<span>${t("studio.keyWarn")}</span></div>` : "";
      html += `<div class="welcome"><h1>${t("studio.welcome")}</h1><p>${t("studio.welcomeSub")}</p>${keyWarn}</div>
        <div class="templates">${TEMPLATE_KEYS.map((k) => `<button class="tpl" data-tpl="${esc(t(`tpl.${k}.d`))}"><b>${esc(t(`tpl.${k}.t`))}</b><span>${esc(t(`tpl.${k}.d`))}</span></button>`).join("")}</div>`;
    } else {
      const hidden = runs.length > 4 && !st.showAll ? runs.length - 3 : 0;
      if (hidden) {
        const first = runs[0];
        html += userBubble(turnText(first.turn_text) || first.prompt || first.prompt_head || "");
        html += `<button class="msg-system btn btn-ghost btn-sm" data-act="show-all">${icon("chevronDown")}${t("studio.showEarlier", { n: hidden })}</button>`;
      }
      runs.slice(hidden).forEach((r, i) => {
        const prev = hidden + i > 0 ? runs[hidden + i - 1] : null;
        if (r.turn_text) html += userBubble(turnText(r.turn_text));
        else if (!prev || (r.prompt && r.prompt !== prev.prompt)) html += userBubble(r.prompt || r.prompt_head || "");
        else html += `<div class="msg-system">${icon("refresh")}${t("studio.sameDesc")}</div>`;
        html += resultCard(r);
      });
      for (const it of local) {
        if (it.type === "user") html += userBubble(turnText(it.text));
        else if (it.type === "thinking") html += `<div class="ai">${aiLabel()}<div class="ai-card"><div class="step run">${icon("loader", "spin")}${t("studio.thinking")}</div></div></div>`;
        else if (it.type === "interp") html += interpCard(it);
        else if (it.type === "job") html += jobCard(it);
      }
      const lastItem = local[local.length - 1];
      if (!lastItem || (lastItem.type === "interp" && lastItem.kind === "answer")) html += suggestions(lastRun(th.id));
    }
    chatEl.innerHTML = html;
    if (keepScroll) chatScroll.scrollTop = top;
    save();
  }

  const scrollBottom = () => requestAnimationFrame(() => { chatScroll.scrollTop = chatScroll.scrollHeight; });

  // ---------------- 运行配置 chip ----------------
  function setCfg(next) {
    st.cfg = next;
    if (st.threadId) cfgByThread.set(st.threadId, next);
    renderChips();
    if (!st.external && current()) renderChat({ keepScroll: true });
  }

  function renderChips() {
    const th = current(), last = th ? lastRun(th.id) : null;
    const locked = last?.code_symbols;
    const c = st.cfg;
    // 改过、还没跑过的配置（与这个会话上一版不同）标出来，提示「下一次回测会用新值」
    const pend = th ? pendingCfg(th.id) : {};
    const mark = (...keys) => keys.some((k) => pend[k]) ? ` changed" title="${esc(t("cfg.changedTip"))}` : "";
    chipsEl.innerHTML = `
      <button class="chip${pend.symbol ? " changed" : ""}" data-cfg="symbol" title="${esc(t(pend.symbol ? "cfg.changedTip" : locked ? "cfg.lockedTip" : "cfg.symbol"))}">${locked ? icon("lock") : ""}${esc(c.symbol)}</button>
      <button class="chip${mark("tf")}" data-cfg="tf">${esc(c.tf)}</button>
      <button class="chip${mark("start", "end")}" data-cfg="range" dir="ltr">${esc(c.start)} → ${c.end ? esc(c.end) : esc(t("cfg.today"))}</button>
      <button class="chip${mark("cash", "pos", "lev")}" data-cfg="money">${Number(c.cash).toLocaleString("en-US")} USDT · ${c.pos}% · ${c.lev}x</button>
      <button class="chip${mark("fee", "slip")}" data-cfg="cost">${t("cfg.fee")} ${c.fee}% · ${t("cfg.slip")} ${c.slip}%</button>`;
    ta.placeholder = th && runsOf(th.id).length ? t("studio.phContinue") : t("studio.phNew");
    save();
  }

  function editCfg(anchor, key) {
    const c = { ...st.cfg };
    const symbols = config?.symbols?.length ? config.symbols : ["BTCUSDT", "ETHUSDT"];
    const tfs = config?.timeframes || ["1m", "5m", "15m", "1h", "4h", "1d"];
    const forms = {
      symbol: `<h4>${t("cfg.symbol")}</h4><select class="input" name="symbol">${[...new Set([...symbols, c.symbol])].map((s) => `<option ${s === c.symbol ? "selected" : ""}>${s}</option>`).join("")}</select>
        <label class="field">${t("cfg.symbolOther")}<input class="input" name="symbol_custom" placeholder="LINKUSDT" dir="ltr"></label>`,
      tf: `<h4>${t("cfg.tf")}</h4><div class="seg" data-seg="tf">${tfs.map((x) => `<button type="button" data-v="${x}" class="${x === c.tf ? "on" : ""}">${x}</button>`).join("")}</div>`,
      range: `<h4>${t("cfg.range")}</h4><div class="field-row"><label class="field">${t("cfg.start")}<input class="input" type="date" name="start" min="2017-01-01" value="${c.start}"></label>
        <label class="field">${t("cfg.endHint")}<input class="input" type="date" name="end" value="${c.end}"></label></div>
        <div style="display:flex;gap:6px"><button type="button" class="chip" data-quick="1">${t("cfg.q1")}</button><button type="button" class="chip" data-quick="3">${t("cfg.q3")}</button><button type="button" class="chip" data-quick="all">${t("cfg.qall")}</button></div>`,
      money: `<h4>${t("cfg.money")}</h4><div class="field-row"><label class="field">${t("cfg.cash")} (USDT)<input class="input" type="number" min="1" name="cash" value="${c.cash}"></label>
        <label class="field">${t("cfg.lev")}<input class="input" type="number" min="1" max="200" step="any" name="lev" value="${c.lev}" dir="ltr"></label></div>
        <label class="field">${t("cfg.pos")} (%)<input class="input" type="number" min="1" max="100" step="any" name="pos" value="${c.pos}" dir="ltr"></label>
        <div class="pop-hint" data-exposure></div>
        <div class="lev-split" hidden><span></span><button type="button" class="btn btn-sm" data-split></button></div>`,
      cost: `<h4>${t("cfg.cost")}</h4><div class="field-row"><label class="field">${t("cfg.fee")} (%)<input class="input" type="number" min="0" step="0.01" name="fee" value="${c.fee}"></label>
        <label class="field">${t("cfg.slip")} (%)<input class="input" type="number" min="0" step="0.01" name="slip" value="${c.slip}"></label></div>`,
    };
    popover(anchor, `${forms[key]}<div class="pop-error" style="font-size:12px;color:var(--red)"></div><div class="pop-actions"><button class="btn btn-sm" data-pop="cancel">${t("common.cancel")}</button><button class="btn btn-sm btn-primary" data-pop="ok">${t("common.apply")}</button></div>`, (pop) => {
      let tf = c.tf;
      const err = pop.querySelector(".pop-error");
      // 杠杆 / 仓位比例一改就重算：名义倍数一直可见；杠杆不是整数时给出等价的整数组合
      let split = null;
      const syncMoney = () => {
        const levIn = pop.querySelector('[name="lev"]'), posIn = pop.querySelector('[name="pos"]');
        if (!levIn) return;
        const lev = +levIn.value, pos = +posIn.value;
        const ok = lev > 0 && lev <= 200 && pos > 0 && pos <= 100;
        pop.querySelector("[data-exposure]").textContent = ok ? t("cfg.exposure", { x: fmtX(lev * pos / 100) }) : "";
        const box = pop.querySelector(".lev-split");
        split = ok && !Number.isInteger(lev) ? splitLeverage(lev, pos) : null;
        box.hidden = !split;
        if (split) {
          box.querySelector("span").textContent = t("cfg.levSplit", { req: fmtX(lev), lev: split[0], pos: fmtX(split[1]) });
          box.querySelector("button").textContent = t("cfg.levSplitApply", { lev: split[0], pos: fmtX(split[1]) });
          err.textContent = "";
        }
      };
      pop.addEventListener("input", syncMoney);
      syncMoney();
      pop.addEventListener("click", (e) => {
        const b = e.target.closest("button");
        if (!b) return;
        if (b.hasAttribute("data-split") && split) {
          pop.querySelector('[name="lev"]').value = split[0];
          pop.querySelector('[name="pos"]').value = split[1];
          syncMoney();
          return;
        }
        if (b.dataset.v) { tf = b.dataset.v; pop.querySelectorAll("[data-v]").forEach((x) => x.classList.toggle("on", x === b)); }
        if (b.dataset.quick) {
          const s = pop.querySelector('[name="start"]');
          pop.querySelector('[name="end"]').value = "";
          if (b.dataset.quick === "all") s.value = "2017-01-01";
          else { const d = new Date(); d.setUTCFullYear(d.getUTCFullYear() - +b.dataset.quick); s.value = d.toISOString().slice(0, 10); }
        }
        if (b.dataset.pop === "cancel") closePopover();
        if (b.dataset.pop === "ok") {
          const v = (n) => pop.querySelector(`[name="${n}"]`)?.value?.trim();
          if (key === "symbol") {
            let s = (v("symbol_custom") || v("symbol") || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
            if (s && !s.endsWith("USDT")) s += "USDT";
            if (!/^[A-Z0-9]{2,20}USDT$/.test(s)) { err.textContent = t("cfg.e.symbol"); return; }
            c.symbol = s;
          }
          if (key === "tf") c.tf = tf;
          if (key === "range") {
            const s = v("start"), en = v("end");
            if (!s || s < "2017-01-01") { err.textContent = t("cfg.e.start"); return; }
            if (en && s > en) { err.textContent = t("cfg.e.order"); return; }
            c.start = s; c.end = en || "";
          }
          if (key === "money") {
            const cash = +v("cash"), lev = +v("lev"), pos = +v("pos");
            if (!(cash > 0)) { err.textContent = t("cfg.e.cash"); return; }
            if (split) { pop.querySelector(".lev-split button").focus(); return; }   // 小数杠杆：先点上面的等价换算
            if (!Number.isInteger(lev) || lev < 1 || lev > 200) { err.textContent = t("cfg.e.lev"); return; }
            if (!(pos > 0 && pos <= 100)) { err.textContent = t("cfg.e.pos"); return; }
            c.cash = cash; c.lev = lev; c.pos = pos;
          }
          if (key === "cost") {
            const fee = +v("fee"), slip = +v("slip");
            if (!(fee >= 0) || !(slip >= 0)) { err.textContent = t("cfg.e.cost"); return; }
            c.fee = fee; c.slip = slip;
          }
          closePopover();
          setCfg(c);
        }
      });
    });
  }

  // ---------------- 报告 ----------------
  async function openReport(runId, { tab, range, record, span } = {}) {
    if (!record && st.reportOpen && st.runId === runId && report) {
      if (tab) report.openTab(tab);
      if (range) report.setRange(range);
      if (span) report.focusRange(span);
      return;
    }
    st.runId = runId;
    st.reportOpen = true;
    const token = ++openToken;
    report?.destroy();
    report = null;
    const el = document.createElement("section");
    el.className = "report";
    if (reportEl) reportEl.replaceWith(el); else studioEl.appendChild(el);
    reportEl = el;
    studioEl.classList.add("has-report");
    markCards();
    syncHash();
    const r = await renderReport(el, runId, {
      tab, range, record, focus: st.focus, onClose: closeReport, onFocusToggle: toggleFocus,
      onCollapse: () => setPanelCollapsed("report", true),
      onRerunCode: record ? null : (code, run, opts) => rerunWithCode(code, run, opts),
      onRobustnessReady: () => refreshCurrent(),
      onTradeSelect: () => inquiry?.syncCurrent(),
      onAudited: () => refreshCurrent(),
      onAsk: () => {
        const ref = currentRef();
        setMode("inquiry");
        inquiry.askAbout(ref);
        // 窄屏下报告是盖在中栏上的浮层：收起它，问询页才看得见（点依据会再打开）
        if (matchMedia("(max-width: 1180px)").matches) closeReport();
      },
    });
    if (token !== openToken || destroyed) { r.destroy(); return; }
    report = r;
    const railTitle = view.querySelector("[data-rail-title]");
    if (railTitle) railTitle.textContent = r.run?.title ? `${r.run.title}${r.run.version != null ? ` · v${r.run.version}` : ""}` : t("layout.report");
    if (span) r.focusRange(span);
    inquiry?.syncCurrent();
  }

  function closeReport() {
    openToken++;
    report?.destroy();
    report = null;
    reportEl?.remove();
    reportEl = null;
    st.reportOpen = false;
    st.focus = false;
    studioEl.classList.remove("has-report", "focus");
    markCards();
    syncHash();
    inquiry?.syncCurrent();
  }

  // ---------------- 中栏：回测 / 问询 ----------------
  function setMode(mode) {
    st.mode = mode;
    view.querySelectorAll("[data-mode]").forEach((b) => {
      const on = b.dataset.mode === mode;
      b.classList.toggle("on", on);
      b.setAttribute("aria-selected", String(on));
    });
    view.querySelector(".pane-backtest").hidden = mode !== "backtest";
    view.querySelector(".pane-inquiry").hidden = mode !== "inquiry";
    view.querySelector(".chat-bar-tools").hidden = mode !== "inquiry";
    if (mode === "inquiry") inquiry?.show(); else inquiry?.hide();
    save();
  }

  // 报告成交表里选中的那一笔（问询里说「这笔」时带上）
  function activeTrade() {
    const picked = report?.getActiveTrade?.();
    if (!picked) return null;
    const tr = picked.trade;
    return { index: picked.index, side: tr.side, entry_time: tr.entry_time, exit_time: tr.exit_time,
      pct: tr.net_pnl_pct ?? tr.pnl_pct, reason: tr.exit_reason };
  }

  // 右侧正在看的报告 → 问询材料引用（含图上选的区间）
  const RESULT_KINDS = ["historical_model", "conditional_replay", "cash_only", "evidence"];
  function currentRef() {
    if (!st.reportOpen || !st.runId) return null;
    const range = report?.getRange?.() || null;
    if (st.external && st.external.id === st.runId) {
      const rec = st.external.record;
      const kind = rec.research?.result_kind;
      const ref = { kind: "library", source_id: st.external.source, report_id: st.external.id };
      return { ...ref, key: refKey(ref), title: rec.title, source_title: rec.source_title || "", range, trade: activeTrade(),
        report_type: RESULT_KINDS.includes(kind) ? kind : !isNum(rec.total_return_pct) && !rec.equity_series?.length ? "evidence" : "report" };
    }
    const run = report?.run?.id === st.runId ? report.run : [...details.values()].flatMap((d) => d.runs || []).find((r) => r.id === st.runId);
    const ref = { kind: "run", run_id: st.runId };
    return { ...ref, key: refKey(ref), title: run ? `${run.title} · v${run.version}` : st.runId, report_type: "backtest", range, trade: activeTrade() };
  }

  function openFromInquiry(ref, { tab, range } = {}) {
    if (ref.kind === "library") {
      if (!sourceById(ref.source_id)) { toast(t("inq.sourceGone")); return; }
      if (st.external?.source === ref.source_id && st.external?.id === ref.report_id && st.reportOpen) {
        if (tab) report?.openTab(tab);
        if (range) report?.focusRange(range);
        return;
      }
      return openExternal(ref.source_id, ref.report_id, tab, { keepMode: true, span: range });
    }
    if (st.external) { externalRequest++; st.external = null; renderChat(); }
    return openReport(ref.run_id, { tab, span: range });
  }

  async function backtestFromInquiry(threadId, text) {
    if (threadId && (threads.some((x) => x.id === threadId) || drafts.has(threadId))) await selectThread(threadId);
    setMode("backtest");
    ta.value = t("inq.d.applyLead") + text;
    autosize();
    ta.focus();
    save();
  }

  function toggleFocus() {
    st.focus = !st.focus;
    studioEl.classList.toggle("focus", st.focus);
    const b = reportEl?.querySelector('[data-act="focus"]');
    if (b) { b.innerHTML = icon(st.focus ? "minimize" : "maximize"); b.title = t(st.focus ? "rp.unfocus" : "rp.focus"); }
  }

  function markCards() {
    if (st.external) { renderChat(); return; }
    chatEl.querySelectorAll(".ai-card[data-run]").forEach((c) => {
      const on = st.reportOpen && c.dataset.run === st.runId;
      c.classList.toggle("selected", on);
      const b = c.querySelector('[data-act="open"]');
      if (b) b.innerHTML = `${icon("candles")}${t(on ? "studio.reportOpen" : "studio.openReport")}`;
    });
  }

  async function refreshCurrent() {
    try {
      await refreshThreads();
      if (st.threadId) await loadDetail(st.threadId, true);
    } catch { /* 下次再刷 */ }
    if (destroyed) return;
    renderThreads();
    renderChat({ keepScroll: true });
    renderChips();
    syncHash();   // 草稿跑出第一个结果后变成正式会话，地址栏带上会话 ID
  }

  // ---------------- 发送 → 理解 ----------------
  async function send(text) {
    text = (text || "").trim();
    if (!text || st.external) { ta.focus(); return; }
    const cfg = { ...st.cfg };
    let th = current();
    if (!th) {
      if (ta.disabled) return;
      ta.disabled = true;
      try {
        const title = looksLikeCode(text) ? t("studio.newStrategy") : text.split("\n")[0].slice(0, 80);
        th = await createStrategy(title, selectedParent());
        if (!th) return;
        setCfg(cfg);
      } catch (err) {
        toast(err.message);
        return;
      } finally {
        ta.disabled = false;
      }
    }
    if (busy(th.id)) { toast(t("studio.busy")); return; }
    const list = itemsOf(th.id);
    const turn = uid("turn");
    list.push({ type: "user", text, turn });
    ta.value = "";
    autosize();

    if (looksLikeCode(text)) {
      list.push({ type: "interp", kind: "code", id: uid(), status: "pending", code: text, text: "@@pasted", turn });
      renderThreads(); renderChat(); scrollBottom();
      return;
    }

    const thinking = { type: "thinking", turn };
    list.push(thinking);
    renderThreads(); renderChat(); renderChips(); scrollBottom();
    const last = lastRun(th.id);
    try {
      const data = await api.interpret({
        message: text, language: getLang(),
        current_description: last?.prompt || "",
        run_config: cfgPayload(st.cfg),
        symbols_locked: !!last?.code_symbols,
        run_context: runContext(last),
      });
      list.splice(list.indexOf(thinking), 1);
      const changes = runChanges(diffChanges(data.config_changes || {}), th.id);
      if (data.intent === "question") list.push({ type: "interp", kind: "answer", id: uid(), text: data.answer, turn });
      else if (data.intent === "rerun_params") {
        if (!Object.keys(changes).length) list.push({ type: "interp", kind: "answer", id: uid(), textKey: last ? "studio.sameCfg" : "studio.noCfgChange", turn });
        else list.push({ type: "interp", kind: "rerun", id: uid(), status: "pending", changes, levSplit: data.leverage_split || null, text, turn });
      } else list.push({ type: "interp", kind: "rules", id: uid(), status: "pending", data, changes, levSplit: data.leverage_split || null, text, turn });
    } catch (e) {
      const i = list.indexOf(thinking);
      if (i >= 0) list.splice(i, 1);
      list.push({ type: "interp", kind: "error", id: uid(), text: e.message, retry: text, turn });
    }
    if (destroyed) { save(); return; }
    renderThreads(); renderChat(); scrollBottom();
  }

  function diffChanges(raw) {
    const out = {};
    for (const [k, v] of Object.entries(raw)) {
      const key = CHANGE_KEYS[k];
      if (!key || String(st.cfg[key]) === String(v)) continue;
      out[key] = { from: st.cfg[key] || (key === "end" ? "@today" : "—"), to: v };
    }
    return out;
  }

  // 配置标签上改过、还没跑过的项：和这个会话上一版回测的配置逐项比（没有上一版就没有「待跑」）
  function pendingCfg(threadId) {
    const last = lastRun(threadId);
    if (!last) return {};
    const base = cfgFromRun(last, st.cfg), out = {};
    for (const k of Object.values(CHANGE_KEYS)) {
      if (String(base[k] ?? "") === String(st.cfg[k] ?? "")) continue;
      out[k] = { from: base[k] === "" && k === "end" ? "@today" : base[k] ?? "—", to: st.cfg[k] };
    }
    return out;
  }

  // 这一轮真正要跑的改动 = 标签上已改未跑的 + 这句话里要改的（后者优先）。
  // 以前只拿「这句话」和标签比：先在标签里改成 2x · 75%、再说「用这个参数重跑」或「2 倍杠杆 75% 仓位」，
  // 都会被当成「没改」——明明和上一版不同。
  function runChanges(asked, threadId) {
    const out = { ...pendingCfg(threadId) };
    const last = lastRun(threadId);
    const base = last ? cfgFromRun(last, st.cfg) : null;
    for (const [k, v] of Object.entries(asked)) {
      // 改回上一版的值：要把标签上的待跑改动撤掉（仍要应用），显示成「标签值 → 上一版值」
      if (base && String(base[k] ?? "") === String(v.to ?? "") && out[k]) { out[k] = { from: st.cfg[k], to: v.to }; continue; }
      out[k] = out[k] ? { from: out[k].from, to: v.to } : v;
    }
    return out;
  }

  function applyChanges(changes) {
    const next = { ...st.cfg };
    for (const [k, v] of Object.entries(changes)) next[k] = v.to;
    setCfg(next);
  }

  // ---------------- 确认 → 后台任务 ----------------
  async function confirm(itemId) {
    const th = current();
    if (!th) return;
    const list = itemsOf(th.id);
    const it = list.find((x) => x.id === itemId);
    if (!it || it.status !== "pending") return;
    if (busy(th.id)) { toast(t("studio.busy")); return; }
    it.status = "confirmed";
    applyChanges(it.changes || {});
    const last = lastRun(th.id);
    let payload;
    if (it.kind === "rules") {
      const isNew = it.data.intent === "new_strategy" || !last;
      payload = {
        kind: "full", thread_id: th.id, thread_title: isNew ? (it.data.title || it.text.slice(0, 16)) : th.title,
        turn_text: it.text, description: it.data.description, rules: it.data.rules, cfg: cfgPayload(st.cfg), language: getLang(),
      };
      if (isNew && th.draft) th.title = payload.thread_title;
    } else if (it.kind === "code") {
      const m = it.code.match(/"""\s*\n?\s*([^\n]+)/);
      const title = (m ? m[1] : t("studio.pastedTitle")).replace(/[—-]+.*$/, "").trim().slice(0, 16) || t("studio.pastedTitle");
      payload = { kind: "rerun", thread_id: th.id, thread_title: th.draft ? title : th.title, turn_text: "@@pasted", description: "", code: it.code, cfg: cfgPayload(st.cfg), language: getLang() };
      if (th.draft) th.title = title;
    } else if (it.kind === "rerun") {
      let detail;
      try { detail = await api.run(last.id); } catch (e) { toast(t("studio.loadPrevFailed", { msg: e.message })); it.status = "pending"; renderChat({ keepScroll: true }); return; }
      const review = detail.review ? { match_score: detail.review.match_score, match_summary: detail.review.match_summary, summary_key: detail.review.summary_key } : null;
      payload = { kind: "rerun", thread_id: th.id, thread_title: th.title, turn_text: it.text, description: detail.prompt, code: detail.code, rules: detail.rules, review, cfg: cfgPayload(st.cfg), language: getLang() };
    }
    await startJob(th, payload, it.turn);
  }

  /** corrected：按新止损时序（契约 v2.3）重跑旧口径记录——同一窗口（截到留档时实际的最后一根），并记下派生自哪条。 */
  async function rerunWithCode(code, run, { corrected = false } = {}) {
    let th = current();
    if (!th) {
      try { th = await createStrategy(run.title || t("studio.newStrategy"), selectedParent()); }
      catch (err) { toast(err.message); return; }
    }
    if (!th) return;
    if (busy(th.id)) { toast(t("studio.busy")); return; }
    const cfg = cfgFromRun(run, st.cfg);
    setCfg(cfg);
    const marker = corrected ? "@@corrected" : "@@edited";
    const turn = uid("turn");
    itemsOf(th.id).push({ type: "user", text: marker, turn });
    const payload = { kind: "rerun", thread_id: th.id, thread_title: th.title, turn_text: marker, description: run.prompt || "", code, rules: run.rules, cfg: cfgPayload(st.cfg), language: getLang() };
    if (corrected) {
      payload.lineage = { parent: { key: `run:${run.id}`, ref: { kind: "run", run_id: run.id }, title: `${run.title} · v${run.version}` },
        reason: "trigger_timing_v2.3", changes: {} };
    }
    await startJob(th, payload, turn);
  }

  async function startJob(th, payload, turn) {
    const list = itemsOf(th.id);
    const it = { type: "job", id: uid(), job: null, retryPayload: payload, turn: turn || uid("turn") };
    list.push(it);
    renderThreads(); renderChat(); scrollBottom();
    try {
      it.job = await api.submitJob(payload);
    } catch (e) {
      it.job = { status: "error", error: e.message, steps: [] };
      renderChat({ keepScroll: true });
      return;
    }
    save();
    pollJob(th.id, it);
  }

  /** 轮询任务：回测落档后这一轮的本地消息交给记录本身；resumed=true 表示是刷新后恢复的，不自动打开报告 */
  function pollJob(threadId, it, { resumed = false } = {}) {
    if (!it.job?.id || polling.has(it.job.id)) return;
    polling.add(it.job.id);
    let landed = false;
    let timer = null;
    const tick = async () => {
      pollers.delete(timer);
      if (destroyed) return;
      try {
        it.job = await api.job(it.job.id);
      } catch (e) {
        // 404：服务重启过，任务已不存在
        it.job = { ...it.job, status: e.status === 404 ? "lost" : "error", error: e.message };
      }
      const j = it.job;
      if (j.run_id && !landed) {
        landed = true;
        const list = itemsOf(threadId);
        for (let i = list.length - 1; i >= 0; i--) if (list[i].turn === it.turn) list.splice(i, 1);
        await refreshCurrent();
        if (!resumed && st.threadId === threadId) { scrollBottom(); openReport(j.run_id); }
      } else if (st.threadId === threadId) {
        renderChat({ keepScroll: true });
      }
      if (RUNNING.includes(j.status)) {
        timer = setTimeout(tick, j.run_id ? 3000 : 900);
        pollers.add(timer);
      } else {
        polling.delete(j.id);
        if (j.run_id) refreshCurrent(); else save();
        renderThreads();
      }
    };
    timer = setTimeout(tick, resumed ? 50 : 600);
    pollers.add(timer);
  }

  // 刷新 / 切页回来：恢复本地保存的进度卡，并把服务端还在跑、本地没有的任务也挂上
  async function resumeJobs() {
    for (const [tid, list] of items) {
      for (const it of list) if (it.type === "job" && it.job?.id && RUNNING.includes(it.job.status)) pollJob(tid, it, { resumed: true });
    }
    let active = [];
    try { active = (await api.activeJobs()).jobs; } catch { return; }
    const known = new Set([...items.values()].flat().filter((it) => it.type === "job").map((it) => it.job?.id));
    for (const j of active) {
      if (known.has(j.id) || !j.thread_id) continue;
      if (!threads.some((x) => x.id === j.thread_id) && !drafts.has(j.thread_id)) {
        drafts.set(j.thread_id, { id: j.thread_id, title: j.thread_title || "", runs: [], draft: true });
      }
      const turn = uid("turn");
      const list = itemsOf(j.thread_id);
      if (!j.run_id) list.push({ type: "user", text: j.turn_text || "", turn });
      const it = { type: "job", id: uid(), job: j, turn };
      if (!j.run_id) list.push(it);
      pollJob(j.thread_id, it, { resumed: true });
    }
    renderThreads();
    renderChat({ keepScroll: true });
  }

  // ---------------- 事件 ----------------
  function autosize() { ta.style.height = "auto"; ta.style.height = `${Math.min(200, ta.scrollHeight)}px`; }
  ta.addEventListener("input", () => { autosize(); save(); });
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(ta.value); }
  });

  async function selectThread(id) {
    if (id === st.threadId && !st.external) return;
    externalRequest++;
    if (st.external) {
      st.external = null;
      closeReport();
    }
    st.threadId = id;
    st.source = current()?.parent ? parentKey(current().parent) : "history";
    setMobileLibrary(false);
    if (st.mode !== "backtest") setMode("backtest");
    st.showAll = false;
    renderThreads();
    chatEl.innerHTML = `<div class="empty">${icon("loader", "spin")}</div>`;
    try { await loadDetail(id); } catch (e) { toast(e.message); }
    if (destroyed || st.threadId !== id) return;
    const last = lastRun(id);
    st.cfg = cfgByThread.get(id) || (last ? cfgFromRun(last, st.cfg) : st.cfg);
    renderChat(); renderChips(); scrollBottom();
    const target = runsOf(id).filter((r) => r.has_detail).slice(-1)[0];
    if (st.reportOpen) { if (target) openReport(target.id); else closeReport(); } else syncHash();
  }

  function removeItem(th, id) {
    const list = itemsOf(th.id);
    const i = list.findIndex((x) => x.id === id);
    if (i < 0) return null;
    const [it] = list.splice(i, 1);
    // 关掉一张卡时，同一轮只剩下的用户话也一起收掉
    if (it.turn && !list.some((x) => x.turn === it.turn && x.type !== "user")) {
      for (let k = list.length - 1; k >= 0; k--) if (list[k].turn === it.turn) list.splice(k, 1);
    }
    return it;
  }

  view.addEventListener("click", (e) => {
    if (destroyed) return;
    const b = e.target.closest("button");
    if (!b || !view.contains(b) || b.closest(".report, .pane-inquiry, .chat-bar-tools")) return;
    if (b.dataset.mode) { setMode(b.dataset.mode); if (b.dataset.mode === "inquiry") inquiry.focus(); return; }
    if (b.dataset.thread) return selectThread(b.dataset.thread);
    if (b.dataset.group) return toggleGroup(b.dataset.group);
    if (b.dataset.groupMenu) { const source = sourceById(b.dataset.groupMenu); if (source) sourceMenu(b, source); return; }
    if (b.dataset.libraryReport) return openExternal(b.dataset.librarySource, b.dataset.libraryReport);
    if (b.dataset.tpl) { ta.value = b.dataset.tpl; autosize(); ta.focus(); save(); return; }
    if (b.dataset.cfg) { editCfg(b, b.dataset.cfg); return; }
    if (b.dataset.suggest) {
      const th = current(), last = lastRun(th.id);
      const list = itemsOf(th.id);
      const localRerun = (changes) => {
        const turn = uid("turn");
        list.push({ type: "user", text: b.dataset.text, turn }, { type: "interp", kind: "rerun", id: uid(), status: "pending", changes, text: b.dataset.text, turn });
        renderChat(); scrollBottom();
      };
      switch (b.dataset.suggest) {
        case "range": return openReport(last.id, { range: "bear22" });
        case "robust": return openReport(last.id, { tab: "robust" });
        case "eth":
          if (last.code_symbols) return send(b.dataset.text);
          return localRerun(runChanges({ symbol: { from: st.cfg.symbol, to: "ETHUSDT" } }, th.id));
        case "lev1": return localRerun(runChanges({ lev: { from: st.cfg.lev, to: 1 } }, th.id));
        case "rerun-cfg": return localRerun(pendingCfg(th.id));
        default: return send(b.dataset.text);
      }
    }
    const th = current();
    switch (b.dataset.act) {
      case "new": return newStrategyPicker();
      case "library-toggle": return setMobileLibrary(!studioEl.classList.contains("library-visible"));
      case "library-collapse": return setCollapsed(true);
      case "library-expand": return setCollapsed(false);
      case "chat-collapse": return setPanelCollapsed("chat", true);
      case "chat-expand": return setPanelCollapsed("chat", false);
      case "report-expand": return setPanelCollapsed("report", false);
      case "library-close": return setMobileLibrary(false);
      case "library-add": return addSourceMenu(b);
      case "library-relink": {
        const source = sourceById(b.dataset.sourceId);
        return source && sourcePicker(source.kind, source);
      }
      case "library-open": setPanelCollapsed("report", false); return openExternal(st.external?.source, st.external?.id);
      case "send": return send(ta.value);
      case "open": setPanelCollapsed("report", false); return openReport(b.dataset.run);   // 图表栏折叠着时点「打开报告」先展开
      case "code": return openReport(b.dataset.run, { tab: "code" });
      case "robust": return openReport(b.dataset.run, { tab: "robust" });
      case "confirm": return confirm(b.dataset.item);
      case "dismiss": removeItem(th, b.dataset.item); renderChat({ keepScroll: true }); renderThreads(); return;
      case "revise": ta.value = t("studio.reviseLead"); autosize(); ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); return;
      case "retry": {
        const it = removeItem(th, b.dataset.item);
        if (it) return send(it.retry);
        return;
      }
      case "retry-job": {
        const it = itemsOf(th.id).find((x) => x.id === b.dataset.item);
        if (!it) return;
        itemsOf(th.id).splice(itemsOf(th.id).indexOf(it), 1);
        return startJob(th, it.retryPayload, it.turn);
      }
      case "cancel-job": {
        const it = itemsOf(th.id).find((x) => x.id === b.dataset.item);
        if (it?.job?.id) api.cancelJob(it.job.id).then(() => toast(t("job.cancelling"))).catch((err) => toast(err.message));
        return;
      }
      case "show-all": st.showAll = true; renderChat({ keepScroll: true }); return;
      case "expand": {
        const bubble = b.previousElementSibling;
        bubble?.classList.toggle("clamped");
        b.textContent = t(bubble?.classList.contains("clamped") ? "studio.expand" : "studio.collapse");
        return;
      }
    }
  });

  // ---------------- 启动 ----------------
  (async () => {
    try {
      [config] = await Promise.all([api.config(), refreshThreads(), refreshSources().catch((err) => toast(err.message))]);
    } catch (e) {
      chatEl.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
      listEl.innerHTML = "";
      return;
    }
    if (destroyed) return;
    if (config?.defaults) {
      const d = config.defaults;
      baseCfg = { ...DEFAULT_CFG, symbol: d.symbol, tf: d.timeframe, start: d.start, cash: d.initial_cash, lev: d.leverage, pos: d.position_size_percent, fee: d.fee_rate_percent, slip: d.slippage_percent };
      st.cfg = { ...baseCfg };
    }
    if (st.threadId && !threads.some((x) => x.id === st.threadId) && !drafts.has(st.threadId)) st.threadId = null;
    if (!st.threadId && !opts.fresh) st.threadId = saved.threadId && (drafts.has(saved.threadId) || threads.some((x) => x.id === saved.threadId)) ? saved.threadId : threads[0]?.id || null;
    if (st.threadId) {
      if (opts.thread || !sourceById(st.source)) st.source = current()?.parent ? parentKey(current().parent) : "history";
      try { await loadDetail(st.threadId); } catch (e) { toast(e.message); }
      const last = lastRun(st.threadId);
      st.cfg = cfgByThread.get(st.threadId) || (last ? cfgFromRun(last, st.cfg) : st.cfg);
    }
    if (destroyed) return;
    inquiry = createInquiry(view.querySelector(".pane-inquiry"), view.querySelector(".chat-bar-tools"), {
      current: currentRef,
      openRef: openFromInquiry,
      openRun: (runId) => openFromInquiry({ kind: "run", run_id: runId }),
      toBacktest: backtestFromInquiry,
      onRunLanded: () => refreshCurrent(),
      onChange: save,
    }, opts.ask ? {} : saved.inquiry || {});
    setMode(st.mode);
    renderThreads(); renderChat(); renderChips(); scrollBottom(); autosize();
    const target = opts.run || (opts.thread || drafts.has(st.threadId) ? null : runsOf(st.threadId).filter((r) => r.has_detail).slice(-1)[0]?.id);
    indexAll();
    if (opts.ask) {
      const ids = opts.ask.split(",").filter(Boolean).slice(0, 4);
      await inquiry.startWith(ids.map((id) => ({ kind: "run", run_id: id })));
      const first = ids[0] || "";
      if (first.startsWith("ext:")) {
        const [, source, report] = first.split(":");
        if (sourceById(source)) await openExternal(source, report, undefined, { keepMode: true });
      } else if (first) openReport(first);
      syncHash();
    } else if (opts.report && sourceById(opts.source)) {
      revealGroup(opts.source);
      await openExternal(opts.source, opts.report, opts.tab, { reveal: true, keepMode: st.mode === "inquiry" && Boolean(saved.inquiry?.id) });
    } else if (target) openReport(target, { tab: opts.tab, range: opts.range }); else syncHash();
    resumeJobs();
  })();

  return {
    name: "studio",
    destroy() { destroyed = true; closePicker?.(); save(); pollers.forEach(clearTimeout); closePopover(); report?.destroy(); report = null; inquiry?.destroy(); },
  };
}
