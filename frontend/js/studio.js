// 工作台：左侧策略会话 / 中间对话流（理解确认 → 后台任务 → 结果卡 → 追问建议）/ 右侧报告终端
//
// 刷新 / 切页 / 换语言都会重建这个视图：对话里的本地消息（待确认的规则卡、进度卡……）存在
// sessionStorage，重建时恢复；正在跑的任务以服务端 /api/jobs 为准重新挂上进度卡。
import { api } from "./api.js";
import { renderReport } from "./report.js";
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
const newThreadId = () => "t" + (crypto.randomUUID ? crypto.randomUUID().replace(/-/g, "").slice(0, 15) : uid());
const isNum = (v) => typeof v === "number" && Number.isFinite(v);
const looksLikeCode = (s) => /def\s+generate_signals\s*\(/.test(s);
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

export function renderStudio(view, opts = {}) {
  view.innerHTML = `
    <div class="studio">
      <aside class="threads">
        <div class="threads-head"><h2>${t("studio.threads")}</h2><button class="btn btn-sm" data-act="new">${icon("plus")}${t("studio.new")}</button></div>
        <div class="threads-list"><div class="empty">${icon("loader", "spin")}</div></div>
      </aside>
      <section class="chat">
        <div class="chat-scroll"><div class="chat-inner"></div></div>
        <div class="composer-wrap">
          <div class="composer">
            <div class="composer-chips"></div>
            <textarea rows="2" aria-label="${esc(t("studio.inputLabel"))}"></textarea>
            <div class="composer-foot">
              <span class="hint">${t("studio.hint")}</span>
              <button class="btn btn-primary send-btn" data-act="send" title="${esc(t("studio.send"))}">${icon("send")}</button>
            </div>
          </div>
        </div>
      </section>
    </div>`;

  const studioEl = view.querySelector(".studio");
  const listEl = view.querySelector(".threads-list");
  const chatScroll = view.querySelector(".chat-scroll");
  const chatEl = view.querySelector(".chat-inner");
  const chipsEl = view.querySelector(".composer-chips");
  const ta = view.querySelector("textarea");

  const DEFAULT_CFG = { symbol: "BTCUSDT", tf: "4h", start: "2017-01-01", end: "", cash: 1000, lev: 1, pos: 100, fee: 0.05, slip: 0 };
  const saved = loadStore();
  const st = { threadId: opts.thread || null, runId: null, reportOpen: false, focus: false, showAll: false, cfg: { ...DEFAULT_CFG } };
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
      const out = { drafts: [...drafts.values()], items: {}, cfg: Object.fromEntries(cfgByThread), input: ta.value, threadId: st.threadId };
      for (const [tid, list] of items) {
        const keep = list.filter((it) => it.type !== "thinking");
        if (keep.length) out.items[tid] = keep;
      }
      sessionStorage.setItem(STORE_KEY, JSON.stringify(out));
    } catch { /* 存不下就算了：只影响刷新后的恢复 */ }
  }

  function syncHash() {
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

  // ---------------- 侧栏 ----------------
  function renderThreads() {
    const list = [...drafts.values(), ...threads];
    if (!list.length) { listEl.innerHTML = `<div class="empty">${t("studio.noThreads")}</div>`; return; }
    listEl.innerHTML = list.map((th) => {
      const runs = th.runs || [], last = runs[runs.length - 1];
      const running = items.get(th.id)?.some((it) => it.type === "job" && RUNNING.includes(it.job?.status));
      return `<button class="thread${th.id === st.threadId ? " active" : ""}" data-thread="${th.id}">
        <span class="thread-title">${esc(th.title || t("studio.newStrategy"))}</span>
        <span class="thread-meta"><span>${running ? `${icon("loader", "spin")} ${t("studio.running")}` : runs.length ? `${t("studio.versions", { n: runs.length })} · ${esc(relTime(last?.timestamp) || "")}` : t("studio.draft")}</span>
        <span class="num ${last ? (last.total_return_pct >= 0 ? "up" : "down") : ""}">${last ? fmtReturn(last.total_return_pct).main : ""}</span></span></button>`;
    }).join("");
  }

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
          <h3>${t("studio.done")} <span class="badge">v${r.version}</span>${isNum(r.review_score) ? `<span class="badge ok" title="${esc(t("review.scoreTip"))}">${t("review.match", { n: Math.floor(r.review_score) })}</span>` : ""}${pending}</h3>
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
    return Object.entries(changes).map(([k, v]) => `<dt>${esc(t(`cfg.${k}`))}</dt><dd><span class="badge accent">${t("studio.changed")}</span> <bdi dir="ltr">${esc(v.from === "@today" ? t("cfg.today") : v.from ?? "—")} → <b>${esc(v.to)}</b></bdi></dd>`).join("");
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
        <dl class="rules">${rows}</dl>${cfgRows}
        <details class="raw"><summary>${t("studio.fullDesc")}</summary><pre class="prompt-pre" dir="auto">${esc(it.data.description)}</pre></details>
        ${pending ? `<div class="card-actions"><button class="btn btn-sm btn-primary" data-act="confirm" data-item="${it.id}">${icon("check")}${t("studio.confirmRun")}</button><button class="btn btn-sm" data-act="revise" data-item="${it.id}">${icon("edit")}${t("studio.revise")}</button></div>` : done}
      </div></div>`;
    }
    if (it.kind === "rerun") {
      return `<div class="ai">${aiLabel()}<div class="ai-card">
        <h3>${t("studio.rerunTitle")}</h3><div class="dim" style="font-size:12.5px">${t("studio.rerunSub")}</div>
        <dl class="rules">${changeList(it.changes)}</dl>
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
    if (last.has_detail && String(last.start) < "2022-06-01" && String(last.end) > "2022-06-01") s.push(["range", "sug.bear22"]);
    if (last.has_robustness) s.push(["robust", "sug.oos"]);
    s.push(["say", "sug.stop"]);
    if (last.symbol === "BTCUSDT") s.push(["eth", "sug.eth"]);
    if ((last.leverage ?? 1) > 1) s.push(["lev1", "sug.lev1"]);
    return `<div class="suggests">${s.map(([k, key]) => `<button class="chip" data-suggest="${k}" data-text="${esc(t(key))}">${esc(t(key))}</button>`).join("")}</div>`;
  }

  function renderChat({ keepScroll = false } = {}) {
    const top = chatScroll.scrollTop;
    const th = current();
    const local = th ? itemsOf(th.id) : [];
    const runs = th ? runsOf(th.id) : [];
    let html = "";
    if (!th || (!runs.length && !local.length)) {
      const keyWarn = config && !config.api_key_configured
        ? `<div class="insight warn" style="margin-top:6px">${icon("alert")}<span>${t("studio.keyWarn")}</span></div>` : "";
      html = `<div class="welcome"><h1>${t("studio.welcome")}</h1><p>${t("studio.welcomeSub")}</p>${keyWarn}</div>
        <div class="templates">${TEMPLATE_KEYS.map((k) => `<button class="tpl" data-tpl="${esc(t(`tpl.${k}.d`))}"><b>${esc(t(`tpl.${k}.t`))}</b><span>${esc(t(`tpl.${k}.d`))}</span></button>`).join("")}</div>`;
    } else {
      html += `<div class="chat-title">${esc(th.title || t("studio.newStrategy"))} <span class="badge">${runs.length ? t("studio.versions", { n: runs.length }) : t("studio.draft")}</span></div>`;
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
  }

  function renderChips() {
    const th = current(), last = th ? lastRun(th.id) : null;
    const locked = last?.code_symbols;
    const c = st.cfg;
    chipsEl.innerHTML = `
      <button class="chip" data-cfg="symbol" title="${esc(t(locked ? "cfg.lockedTip" : "cfg.symbol"))}">${locked ? icon("lock") : ""}${esc(c.symbol)}</button>
      <button class="chip" data-cfg="tf">${esc(c.tf)}</button>
      <button class="chip" data-cfg="range" dir="ltr">${esc(c.start)} → ${c.end ? esc(c.end) : esc(t("cfg.today"))}</button>
      <button class="chip" data-cfg="money">${Number(c.cash).toLocaleString("en-US")} USDT · ${c.pos}% · ${c.lev}x</button>
      <button class="chip" data-cfg="cost">${t("cfg.fee")} ${c.fee}% · ${t("cfg.slip")} ${c.slip}%</button>`;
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
        <label class="field">${t("cfg.lev")}<input class="input" type="number" min="1" max="200" step="1" name="lev" value="${c.lev}"></label></div>
        <label class="field">${t("cfg.pos")} (%)<input class="input" type="number" min="1" max="100" name="pos" value="${c.pos}"></label>`,
      cost: `<h4>${t("cfg.cost")}</h4><div class="field-row"><label class="field">${t("cfg.fee")} (%)<input class="input" type="number" min="0" step="0.01" name="fee" value="${c.fee}"></label>
        <label class="field">${t("cfg.slip")} (%)<input class="input" type="number" min="0" step="0.01" name="slip" value="${c.slip}"></label></div>`,
    };
    popover(anchor, `${forms[key]}<div class="pop-error" style="font-size:12px;color:var(--red)"></div><div class="pop-actions"><button class="btn btn-sm" data-pop="cancel">${t("common.cancel")}</button><button class="btn btn-sm btn-primary" data-pop="ok">${t("common.apply")}</button></div>`, (pop) => {
      let tf = c.tf;
      const err = pop.querySelector(".pop-error");
      pop.addEventListener("click", (e) => {
        const b = e.target.closest("button");
        if (!b) return;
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
  async function openReport(runId, { tab, range } = {}) {
    if (st.reportOpen && st.runId === runId && report) {
      if (tab) report.openTab(tab);
      if (range) report.setRange(range);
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
      tab, range, focus: st.focus, onClose: closeReport, onFocusToggle: toggleFocus,
      onRerunCode: (code, run) => rerunWithCode(code, run),
      onRobustnessReady: () => refreshCurrent(),
    });
    if (token !== openToken || destroyed) { r.destroy(); return; }
    report = r;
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
  }

  function toggleFocus() {
    st.focus = !st.focus;
    studioEl.classList.toggle("focus", st.focus);
    const b = reportEl?.querySelector('[data-act="focus"]');
    if (b) { b.innerHTML = icon(st.focus ? "minimize" : "maximize"); b.title = t(st.focus ? "rp.unfocus" : "rp.focus"); }
  }

  function markCards() {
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
  function ensureThread() {
    if (st.threadId && current()) return current();
    const id = newThreadId();
    drafts.set(id, { id, title: "", runs: [], draft: true });
    st.threadId = id;
    cfgByThread.set(id, st.cfg);
    return drafts.get(id);
  }

  async function send(text) {
    text = (text || "").trim();
    if (!text) { ta.focus(); return; }
    const th = ensureThread();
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
      const changes = diffChanges(data.config_changes || {});
      if (data.intent === "question") list.push({ type: "interp", kind: "answer", id: uid(), text: data.answer, turn });
      else if (data.intent === "rerun_params") {
        if (!Object.keys(changes).length) list.push({ type: "interp", kind: "answer", id: uid(), textKey: "studio.noCfgChange", turn });
        else list.push({ type: "interp", kind: "rerun", id: uid(), status: "pending", changes, text, turn });
      } else list.push({ type: "interp", kind: "rules", id: uid(), status: "pending", data, changes, text, turn });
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

  async function rerunWithCode(code, run) {
    const th = current() || ensureThread();
    if (busy(th.id)) { toast(t("studio.busy")); return; }
    setCfg(cfgFromRun(run, st.cfg));
    const turn = uid("turn");
    itemsOf(th.id).push({ type: "user", text: "@@edited", turn });
    await startJob(th, { kind: "rerun", thread_id: th.id, thread_title: th.title, turn_text: "@@edited", description: run.prompt || "", code, rules: run.rules, cfg: cfgPayload(st.cfg), language: getLang() }, turn);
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
    if (id === st.threadId) return;
    st.threadId = id;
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
    if (!b || !view.contains(b) || b.closest(".report")) return;
    if (b.dataset.thread) return selectThread(b.dataset.thread);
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
          return localRerun({ symbol: { from: st.cfg.symbol, to: "ETHUSDT" } });
        case "lev1": return localRerun({ lev: { from: st.cfg.lev, to: 1 } });
        default: return send(b.dataset.text);
      }
    }
    const th = current();
    switch (b.dataset.act) {
      case "new":
        st.threadId = null; st.cfg = { ...baseCfg }; closeReport(); renderThreads(); renderChat(); renderChips(); ta.focus(); syncHash(); return;
      case "send": return send(ta.value);
      case "open": return openReport(b.dataset.run);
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
      [config] = await Promise.all([api.config(), refreshThreads()]);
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
      try { await loadDetail(st.threadId); } catch (e) { toast(e.message); }
      const last = lastRun(st.threadId);
      st.cfg = cfgByThread.get(st.threadId) || (last ? cfgFromRun(last, st.cfg) : st.cfg);
    }
    if (destroyed) return;
    renderThreads(); renderChat(); renderChips(); scrollBottom(); autosize();
    const target = opts.run || (opts.thread || drafts.has(st.threadId) ? null : runsOf(st.threadId).filter((r) => r.has_detail).slice(-1)[0]?.id);
    if (target) openReport(target, { tab: opts.tab, range: opts.range }); else syncHash();
    resumeJobs();
  })();

  return {
    name: "studio",
    destroy() { destroyed = true; save(); pollers.forEach(clearTimeout); closePopover(); report?.destroy(); report = null; },
  };
}
