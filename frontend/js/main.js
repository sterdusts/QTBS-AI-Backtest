// 入口：哈希路由 + 顶栏（导航、数据状态、语言、主题）
import * as theme from "./theme.js";
import { icon } from "./icons.js";
import { api } from "./api.js";
import { t, LANGS, getLang, setLang, applyLang } from "./i18n.js";
import { renderStudio } from "./studio.js";
import { renderRuns, renderCompare } from "./runs.js";
import { renderData, renderSettings, queueText } from "./pages.js";
import { fmtDate } from "./format.js";

let view = document.getElementById("view");
const nav = document.getElementById("nav");
const toggleBtn = document.getElementById("theme-toggle");
const dataChip = document.getElementById("data-chip");
const langSelect = document.getElementById("lang-select");
let current = null;
let lastStatus = null;

function parse() {
  const raw = location.hash.replace(/^#\/?/, "") || "studio";
  const [path, query = ""] = raw.split("?");
  return { parts: path.split("/").filter(Boolean), q: new URLSearchParams(query) };
}

function route() {
  const { parts, q } = parse();
  const page = parts[0] || "studio";
  nav.querySelectorAll("a").forEach((a) => a.classList.toggle("active", a.dataset.route === page));
  current?.destroy?.();
  // 每个页面都在 view 上挂点击监听；换成全新的容器，旧页面的监听随旧元素一起丢弃。
  // 否则切页 / 换语言后旧实例的监听还在，一次点击会被处理多次（例如重复提交任务）。
  const fresh = document.createElement("main");
  fresh.className = view.className;
  fresh.id = view.id;
  view.replaceWith(fresh);
  view = fresh;
  if (page === "runs" && parts[1] === "compare") current = renderCompare(view, (q.get("ids") || "").split(",").filter(Boolean));
  else if (page === "runs") current = renderRuns(view);
  else if (page === "data") current = renderData(view, { dataset: q.get("dataset") });
  else if (page === "settings") current = renderSettings(view);
  else current = renderStudio(view, { thread: parts[1] || null, run: q.get("run"), tab: q.get("tab"), range: q.get("range"), source: q.get("source"), report: q.get("report"), ask: q.get("ask") });
}

function syncToggle() {
  const dark = theme.resolved() === "dark";
  toggleBtn.innerHTML = icon(dark ? "sun" : "moon");
  toggleBtn.title = t(dark ? "theme.toLight" : "theme.toDark");
  toggleBtn.setAttribute("aria-label", toggleBtn.title);
}

function syncShell() {
  document.querySelectorAll("[data-i18n]").forEach((el) => { el.textContent = t(el.dataset.i18n); });
  langSelect.innerHTML = LANGS.map(([code, name]) => `<option value="${code}" ${code === getLang() ? "selected" : ""}>${name}</option>`).join("");
  langSelect.setAttribute("aria-label", t("settings.language"));
  syncToggle();
  renderChip();
}

// 顶栏数据状态：更新中显示进度，上一批失败时给出提示，空闲时显示币种数和最新数据日期
function renderChip() {
  if (!lastStatus) return;
  if (lastStatus.offline) { dataChip.innerHTML = `${icon("alert")}${t("err.offlineShort")}`; return; }
  const { queue, datasets } = lastStatus;
  const spot = datasets.filter((d) => d.market === "spot");
  const busy = queueText(queue);
  if (busy) {
    const ic = queue.running ? icon("loader", "spin") : queue.errors?.length ? icon("alert") : icon("check");
    dataChip.innerHTML = `${ic}${busy}`;
    dataChip.classList.toggle("warn", !queue.running && !!queue.errors?.length);
  } else {
    const last = Math.max(0, ...spot.map((d) => d.last || 0));
    dataChip.innerHTML = spot.length
      ? `${icon("database")}${t("data.chip", { n: spot.length, date: fmtDate(last).slice(5) })}`
      : `${icon("database")}${t("data.noLocal")}`;
    dataChip.classList.remove("warn");
  }
}

async function pollData() {
  let next = 15000;
  try {
    lastStatus = await api.dataStatus();
    next = lastStatus.queue.running ? 2000 : lastStatus.queue.recently_done ? 6000 : 15000;
  } catch {
    lastStatus = { offline: true };
    next = 5000;
  }
  renderChip();
  setTimeout(pollData, next);
}

toggleBtn.addEventListener("click", () => theme.toggle());
langSelect.addEventListener("change", () => setLang(langSelect.value));
window.addEventListener("qtbs:theme", syncToggle);
window.addEventListener("qtbs:lang", () => { syncShell(); route(); });
window.addEventListener("hashchange", route);
theme.apply();
applyLang();
syncShell();
route();
pollData();
