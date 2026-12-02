// 界面多语言：zh / en / ko / ja / ru / ar（阿拉伯语从右到左）。
// 文案按语言放在 locales/*.js，缺的键依次回退到英文、中文，再回退到键名本身。
import zh from "./locales/zh.js";
import en from "./locales/en.js";
import ko from "./locales/ko.js";
import ja from "./locales/ja.js";
import ru from "./locales/ru.js";
import ar from "./locales/ar.js";

export const LANGS = [
  ["zh", "中文"], ["en", "English"], ["ko", "한국어"], ["ja", "日本語"], ["ru", "Русский"], ["ar", "العربية"],
];
const DICT = { zh, en, ko, ja, ru, ar };
const KEY = "qtbs.lang";

function detect() {
  try {
    const saved = localStorage.getItem(KEY);
    if (saved && DICT[saved]) return saved;
  } catch { /* 隐私模式 */ }
  const nav = (navigator.language || "zh").slice(0, 2).toLowerCase();
  return DICT[nav] ? nav : "zh";
}

let lang = detect();

export const getLang = () => lang;
export const isRTL = () => lang === "ar";

export function t(key, params) {
  let s = DICT[lang]?.[key];
  if (s == null) s = en[key] ?? zh[key] ?? key;
  if (params) s = s.replace(/\{(\w+)\}/g, (_, k) => (params[k] ?? ""));
  return s;
}

export function applyLang() {
  const root = document.documentElement;
  root.lang = lang === "zh" ? "zh-CN" : lang;
  root.dir = isRTL() ? "rtl" : "ltr";
  document.title = t("app.title");
}

export function setLang(next) {
  if (!DICT[next] || next === lang) return;
  lang = next;
  try { localStorage.setItem(KEY, next); } catch { /* 只在本次生效 */ }
  applyLang();
  window.dispatchEvent(new CustomEvent("qtbs:lang"));
}
