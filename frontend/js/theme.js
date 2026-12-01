// 主题：浅色 / 深色 / 跟随系统；涨跌配色：国际（绿涨红跌）/ 国内（红涨绿跌）
const KEY = "qtbs.theme";
const UD_KEY = "qtbs.updown";
const media = window.matchMedia ? matchMedia("(prefers-color-scheme: dark)") : null;

function read(key, fallback) {
  try { return localStorage.getItem(key) || fallback; } catch { return fallback; }
}
function write(key, value) {
  try { localStorage.setItem(key, value); } catch { /* 隐私模式等：只在本次会话生效 */ }
}

export const getPref = () => read(KEY, "system");
export const getUpdown = () => read(UD_KEY, "intl");

export function resolved() {
  const p = getPref();
  if (p === "light" || p === "dark") return p;
  return media && media.matches ? "dark" : "light";
}

export function apply() {
  const root = document.documentElement;
  root.dataset.theme = resolved();
  root.dataset.updown = getUpdown();
  window.dispatchEvent(new CustomEvent("qtbs:theme"));
}

export function setPref(p) { write(KEY, p); apply(); }
export function setUpdown(v) { write(UD_KEY, v); apply(); }
export function toggle() { setPref(resolved() === "dark" ? "light" : "dark"); }

media?.addEventListener?.("change", () => { if (getPref() === "system") apply(); });

// 画布类组件（图表）拿不到 CSS 变量，统一从这里取计算后的颜色
export function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

export function alpha(color, a) {
  const c = color.trim();
  if (c.startsWith("#")) {
    let h = c.slice(1);
    if (h.length === 3) h = h.split("").map((x) => x + x).join("");
    const n = parseInt(h.slice(0, 6), 16);
    return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
  }
  const m = c.match(/rgba?\(([^)]+)\)/);
  if (m) {
    const [r, g, b] = m[1].split(",").map((x) => parseFloat(x));
    return `rgba(${r}, ${g}, ${b}, ${a})`;
  }
  return c;
}
