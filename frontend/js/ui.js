// 通用小组件：toast / 迷你曲线 / 浮层
import { esc } from "./format.js";

export function toast(msg, ms = 2600) {
  const box = document.getElementById("toasts");
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), ms);
}

// 迷你权益曲线：跨度大（>20 倍）时自动用对数坐标，否则早期波动全被压扁
export function sparkline(values, { w = 320, h = 44, cls = "spark" } = {}) {
  const vs = (values || []).filter((v) => typeof v === "number" && Number.isFinite(v));
  if (vs.length < 2) return "";
  const pos = vs.every((v) => v > 0);
  const min = Math.min(...vs), max = Math.max(...vs);
  const useLog = pos && max / min > 20;
  const f = (v) => (useLog ? Math.log(v) : v);
  const lo = f(min), hi = f(max), span = hi - lo || 1;
  const pts = vs.map((v, i) => `${((i / (vs.length - 1)) * w).toFixed(1)},${(h - 3 - ((f(v) - lo) / span) * (h - 6)).toFixed(1)}`).join(" ");
  const color = vs[vs.length - 1] >= vs[0] ? "var(--up)" : "var(--down)";
  return `<svg class="${cls}" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true">
    <polyline points="${pts}" style="fill:none;stroke:${color};stroke-width:1.6;vector-effect:non-scaling-stroke"/></svg>`;
}

let openPop = null;

export function closePopover() {
  if (openPop) { openPop.cleanup(); openPop = null; }
}

/** 在 anchor 下方打开浮层；content 为 HTML 字符串，onMount(el) 里绑定事件 */
// align: "start" 与锚点起始边对齐；"end" 与结束边对齐（菜单按钮在侧栏右端时不压到对话区）
export function popover(anchor, content, onMount, { cls = "", align = "start" } = {}) {
  closePopover();
  const el = document.createElement("div");
  el.className = cls ? `popover ${cls}` : "popover";
  el.innerHTML = content;
  document.body.appendChild(el);
  const rtl = document.documentElement.dir === "rtl";
  const atEnd = (align === "end") !== rtl;
  // 内容会变（表单里随输入出现的提示），尺寸一变就重新摆放：放在锚点上方时底边贴住锚点往上长，不会顶出窗口
  const place = () => {
    if (!anchor.isConnected) return;
    const r = anchor.getBoundingClientRect();
    const pw = el.offsetWidth, ph = el.offsetHeight;
    const left = Math.min(atEnd ? r.right - pw : r.left, window.innerWidth - pw - 12);
    let top = r.bottom + 6;
    if (top + ph > window.innerHeight - 12) top = Math.max(12, r.top - ph - 6);
    el.style.left = `${Math.max(12, left)}px`;
    el.style.top = `${top}px`;
  };
  place();
  const ro = typeof ResizeObserver === "function" ? new ResizeObserver(place) : null;
  ro?.observe(el);

  const onDown = (e) => { if (!el.contains(e.target) && !anchor.contains(e.target)) closePopover(); };
  const onKey = (e) => { if (e.key === "Escape") closePopover(); };
  setTimeout(() => document.addEventListener("pointerdown", onDown), 0);
  document.addEventListener("keydown", onKey);
  openPop = { el, cleanup: () => { ro?.disconnect(); el.remove(); document.removeEventListener("pointerdown", onDown); document.removeEventListener("keydown", onKey); } };
  onMount?.(el);
  el.querySelector("input,select,button")?.focus();
  return el;
}

export const delay = (ms) => new Promise((r) => setTimeout(r, ms));

export function emptyState(title, body = "") {
  return `<div class="empty"><div style="font-size:14px;color:var(--text-2);margin-bottom:4px">${esc(title)}</div>${esc(body)}</div>`;
}
