// 数据页 + 设置页
import { api } from "./api.js";
import { icon } from "./icons.js";
import { toast } from "./ui.js";
import { esc } from "./format.js";
import { mountDataLibrary } from "./data-library.js";
import { t, LANGS, getLang, setLang } from "./i18n.js";
import * as theme from "./theme.js";

const mode = (m) => t(m === "initial" ? "data.mode.initial" : "data.mode.update");

export function queueText(q) {
  if (!q) return "";
  if (q.running) return t("data.q.running", { mode: mode(q.current_mode), done: q.done, total: q.total, cur: q.current ? ` · ${q.current}` : "" });
  if (q.recently_done) {
    return t("data.q.done", { done: q.done, total: q.total }) + (q.errors?.length ? ` · ${t("data.q.failedN", { n: q.errors.length })}` : "");
  }
  // 上一批有失败：一直提示到下一批开始，不能几秒后就显示成「已是最新」
  if (q.errors?.length) return t("data.q.lastFailed", { n: q.errors.length });
  return "";
}

export function renderData(view, { dataset } = {}) {
  view.innerHTML = `<div class="page"><div class="page-inner">
    <div class="page-head"><div><h1>${t("data.title")}</h1><p>${t("data.sub")}</p></div><div class="grow"></div>
      <button class="btn" data-act="integrity" title="${esc(t("data.integrityTip"))}">${icon("shield")}${t("data.integrity")}</button>
      <button class="btn btn-primary" data-act="update">${icon("refresh")}${t("data.updateAll")}</button></div>
    <div class="card queue-card" data-queue></div>
    <section class="data-library" data-library-panel></section>
  </div></div>`;

  const qEl = view.querySelector("[data-queue]");
  const library = mountDataLibrary(view.querySelector("[data-library-panel]"), dataset);
  let timer = null, destroyed = false, catalogSignature = "";

  function renderQueue(q) {
    const pct = q.total ? Math.round((q.done / q.total) * 100) : 0;
    if (!q.running && !q.recently_done && !q.errors?.length) {
      qEl.innerHTML = `<div class="queue-row">${icon("check")}<span>${t("dataLib.idle")}</span></div>`;
      return;
    }
    const list = (q.symbols || []).map(([s, m]) => {
      const st = q.errors?.includes(s) ? `<span class="badge danger">${t("data.failed")}</span>`
        : q.current === s ? `<span class="badge accent">${icon("loader", "spin")}${t("data.inProgress")}</span>` : "";
      return `<span class="chip static">${esc(s)} · ${mode(m)} ${st}</span>`;
    }).join("");
    // 失败原因按内容归并：同一个环境问题（证书、网络）通常会让整批都失败
    const reasons = new Map();
    for (const [s, msg] of Object.entries(q.error_messages || {})) {
      const k = msg || t("data.unknownReason");
      reasons.set(k, [...(reasons.get(k) || []), s]);
    }
    const why = [...reasons.entries()].map(([msg, syms]) =>
      `<div class="insight danger">${icon("alert")}<span>${esc(t("data.failedWhy", { syms: syms.join(", ") }))} <span class="mono" style="font-size:12px">${esc(msg)}</span></span></div>`).join("");
    qEl.innerHTML = `<div class="queue-row">${q.running ? icon("loader", "spin") : q.errors?.length ? icon("alert") : icon("check")}<b>${esc(queueText(q))}</b></div>
      ${q.running || q.recently_done ? `<div class="progress"><i style="width:${q.running ? pct : 100}%"></i></div>` : ""}
      <div class="queue-list">${list}</div>${why}`;
  }

  async function poll() {
    try {
      const res = await api.dataStatus();
      if (destroyed) return;
      renderQueue(res.queue);
      const signature = JSON.stringify(res.datasets);
      if (catalogSignature && catalogSignature !== signature) library.refresh().catch(() => {});
      catalogSignature = signature;
      timer = setTimeout(poll, res.queue.running ? 1500 : 8000);
    } catch (e) {
      if (destroyed) return;
      qEl.innerHTML = `<div class="queue-row">${icon("alert")}<span>${esc(e.message)}</span></div>`;
      timer = setTimeout(poll, 5000);
    }
  }

  view.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-act]");
    if (!b) return;
    try {
      const res = b.dataset.act === "integrity" ? await api.dataIntegrity() : await api.dataUpdate();
      renderQueue(res.queue);
      toast(res.queue.running ? t("data.started") : t("data.nothing"));
      clearTimeout(timer);
      timer = setTimeout(poll, 800);
    } catch (err) {
      toast(err.message);
    }
  });

  poll();
  return { name: "data", destroy() { destroyed = true; clearTimeout(timer); library.destroy(); } };
}

export function renderSettings(view) {
  view.innerHTML = `<div class="page"><div class="page-inner" style="max-width:820px">
    <div class="page-head"><div><h1>${t("settings.title")}</h1><p>${t("settings.sub")}</p></div></div>
    <div class="card settings">
      <div class="set-row"><div><h3>${t("settings.language")}</h3><p>${t("settings.languageSub")}</p></div>
        <select class="input" data-lang style="width:auto">${LANGS.map(([c, n]) => `<option value="${c}" ${c === getLang() ? "selected" : ""}>${n}</option>`).join("")}</select></div>
      <div class="set-row"><div><h3>${t("settings.appearance")}</h3><p>${t("settings.appearanceSub")}</p></div>
        <div class="seg" data-seg="theme">
          <button data-theme-pref="system">${icon("monitor")} ${t("settings.system")}</button>
          <button data-theme-pref="light">${icon("sun")} ${t("settings.light")}</button>
          <button data-theme-pref="dark">${icon("moon")} ${t("settings.dark")}</button>
        </div></div>
      <div class="set-row"><div><h3>${t("settings.updown")}</h3><p>${t("settings.updownSub")}</p></div>
        <div class="seg" data-seg="updown">
          <button data-ud="intl">${t("settings.greenUp")}<span class="swatch"><i style="background:var(--green)"></i><i style="background:var(--red)"></i></span></button>
          <button data-ud="cn">${t("settings.redUp")}<span class="swatch"><i style="background:var(--red)"></i><i style="background:var(--green)"></i></span></button>
        </div></div>
      <div class="set-row"><div><h3>${t("settings.ai")}</h3><p data-key-note>${t("common.loading")}</p></div>
        <div class="set-side"><span class="chip static" data-models></span><button type="button" class="btn btn-sm" data-edit="ai" aria-expanded="false">${icon("edit")}${t("settings.edit")}</button></div></div>
      <form class="set-form" data-form="ai" hidden>
        <p class="set-note">${t("settings.modelNote")}</p>
        <div class="set-grid">
          ${["generate", "review", "interpret", "inquiry"].map((k) => `<label class="field">${t(`settings.m.${k}`)}<input class="input" name="${k}" list="qtbs-models" required maxlength="64" autocomplete="off" spellcheck="false" dir="ltr"></label>`).join("")}
          <label class="field span2">${t("settings.apiKey")}<input class="input" type="password" name="api_key" autocomplete="new-password" spellcheck="false" dir="ltr" placeholder="${esc(t("settings.apiKeyPh"))}"><small>${t("settings.apiKeyNote")}</small></label>
        </div>
        <datalist id="qtbs-models"></datalist>
        <div class="set-actions"><button type="button" class="btn btn-sm" data-cancel>${t("settings.cancel")}</button><button class="btn btn-sm btn-primary">${t("settings.save")}</button></div>
      </form>
      <div class="set-row"><div><h3>${t("settings.defaults")}</h3><p>${t("settings.defaultsSub")}</p></div>
        <div class="set-side"><span class="chip static" data-defaults></span><button type="button" class="btn btn-sm" data-edit="defaults" aria-expanded="false">${icon("edit")}${t("settings.edit")}</button></div></div>
      <form class="set-form" data-form="defaults" hidden>
        <p class="set-note">${t("settings.defaultsNote")}</p>
        <div class="set-grid">
          <label class="field">${t("cfg.symbol")}<input class="input" name="symbol" list="qtbs-symbols" required maxlength="24" autocomplete="off" spellcheck="false" dir="ltr"></label>
          <label class="field">${t("cfg.tf")}<select class="input" name="timeframe"></select></label>
          <label class="field">${t("cfg.start")}<input class="input" type="date" name="start" required min="2009-01-01" dir="ltr"></label>
          <label class="field">${t("cfg.cash")} (USDT)<input class="input" type="number" name="initial_cash" required min="1" step="any" dir="ltr"></label>
          <label class="field">${t("cfg.lev")} (x)<input class="input" type="number" name="leverage" required min="1" max="200" step="1" dir="ltr"></label>
          <label class="field">${t("cfg.pos")} (%)<input class="input" type="number" name="position_size_percent" required min="1" max="100" step="any" dir="ltr"></label>
          <label class="field">${t("cfg.fee")} (%)<input class="input" type="number" name="fee_rate_percent" required min="0" max="5" step="any" dir="ltr"></label>
          <label class="field">${t("cfg.slip")} (%)<input class="input" type="number" name="slippage_percent" required min="0" max="5" step="any" dir="ltr"></label>
        </div>
        <datalist id="qtbs-symbols"></datalist>
        <div class="set-actions"><button type="button" class="btn btn-sm" data-cancel>${t("settings.cancel")}</button><button class="btn btn-sm btn-primary">${t("settings.save")}</button></div>
      </form>
    </div>
  </div></div>`;

  function sync() {
    const pref = theme.getPref(), ud = theme.getUpdown();
    view.querySelectorAll("[data-theme-pref]").forEach((b) => b.classList.toggle("on", b.dataset.themePref === pref));
    view.querySelectorAll("[data-ud]").forEach((b) => b.classList.toggle("on", b.dataset.ud === ud));
  }
  view.addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.themePref) theme.setPref(b.dataset.themePref);
    if (b.dataset.ud) theme.setUpdown(b.dataset.ud);
  });
  view.querySelector("[data-lang]").addEventListener("change", (e) => setLang(e.target.value));
  // ---- AI 服务 / 默认运行配置：点「修改」在行下展开表单，保存后写进本机设置（API Key 只写 .env，不回显） ----
  let cfg = null;
  function showConfig(c) {
    cfg = c;
    view.querySelector("[data-key-note]").innerHTML = c.api_key_configured ? t("settings.keyOk") : t("settings.keyMissingUi");
    const m = c.models;
    const chip = view.querySelector("[data-models]");
    chip.textContent = t("settings.models", { gen: m.generate, rev: m.review });
    chip.title = ["generate", "review", "interpret", "inquiry"].map((k) => `${t(`settings.m.${k}`)}: ${m[k]}`).join("\n");
    const d = c.defaults;
    const dChip = view.querySelector("[data-defaults]");
    dChip.textContent = dChip.title = `${d.symbol} · ${d.timeframe} · ${Number(d.initial_cash).toLocaleString("en-US")} USDT · ${d.leverage}x · ${t("cfg.pos")} ${d.position_size_percent}% · ${t("cfg.fee")} ${d.fee_rate_percent}% · ${t("cfg.slip")} ${d.slippage_percent}%`;
    view.querySelector("#qtbs-models").innerHTML = (c.model_suggestions || []).map((x) => `<option value="${esc(x)}"></option>`).join("");
    view.querySelector("#qtbs-symbols").innerHTML = (c.symbols || []).map((x) => `<option value="${esc(x)}"></option>`).join("");
    view.querySelector('[data-form="defaults"] [name="timeframe"]').innerHTML = (c.timeframes || []).map((x) => `<option value="${esc(x)}">${esc(x)}</option>`).join("");
  }
  function fillForm(which) {
    const form = view.querySelector(`[data-form="${which}"]`);
    const values = which === "ai" ? { ...cfg.models, api_key: "" } : cfg.defaults;
    for (const [k, v] of Object.entries(values)) if (form.elements[k]) form.elements[k].value = v ?? "";
  }
  function toggleForm(which, open) {
    const form = view.querySelector(`[data-form="${which}"]`);
    const btn = view.querySelector(`[data-edit="${which}"]`);
    if (!form || !cfg) return;
    if (open) fillForm(which);
    form.hidden = !open;
    btn.setAttribute("aria-expanded", String(open));
    if (open) form.querySelector("input, select")?.focus();
  }
  view.addEventListener("click", (e) => {
    const edit = e.target.closest("[data-edit]");
    if (edit) { const which = edit.dataset.edit; toggleForm(which, view.querySelector(`[data-form="${which}"]`).hidden); return; }
    const cancel = e.target.closest("[data-cancel]");
    if (cancel) toggleForm(cancel.closest("[data-form]").dataset.form, false);
  });
  view.querySelectorAll("[data-form]").forEach((form) => form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const which = form.dataset.form, f = form.elements;
    const body = which === "ai"
      ? { models: Object.fromEntries(["generate", "review", "interpret", "inquiry"].map((k) => [k, f[k].value.trim()])),
          ...(f.api_key.value.trim() ? { api_key: f.api_key.value.trim() } : {}) }
      : { defaults: { symbol: f.symbol.value.trim().toUpperCase(), timeframe: f.timeframe.value, start: f.start.value,
          initial_cash: Number(f.initial_cash.value), leverage: Number(f.leverage.value), position_size_percent: Number(f.position_size_percent.value),
          fee_rate_percent: Number(f.fee_rate_percent.value), slippage_percent: Number(f.slippage_percent.value) } };
    const submit = form.querySelector(".btn-primary");
    submit.disabled = true;
    try {
      showConfig(await api.saveConfig(body));
      f.api_key && (f.api_key.value = "");
      toggleForm(which, false);
      toast(t("settings.saved"));
    } catch (err) {
      toast(err.message);
    } finally {
      submit.disabled = false;
    }
  }));
  api.config().then(showConfig).catch((e) => { view.querySelector("[data-key-note]").textContent = e.message; });
  const onTheme = () => sync();
  window.addEventListener("qtbs:theme", onTheme);
  sync();
  return { name: "settings", destroy() { window.removeEventListener("qtbs:theme", onTheme); } };
}
