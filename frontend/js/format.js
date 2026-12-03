// 数字 / 时间格式化 —— 所有展示数字都走这里，保证口径一致
import { t, getLang } from "./i18n.js";

const MINUS = "−";

export function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

const isNum = (v) => typeof v === "number" && Number.isFinite(v);

function group(v, digits) {
  return Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function fmtNum(v, digits = 2) {
  if (!isNum(v)) return "—";
  return (v < 0 ? MINUS : "") + group(v, digits);
}

export function fmtPct(v, digits = 1, sign = true) {
  if (!isNum(v)) return "—";
  const s = v > 0 ? (sign ? "+" : "") : v < 0 ? MINUS : "";
  return s + group(v, digits) + "%";
}

// 超大收益用「倍数」表达：+105,586% 远不如 ×1,057 好读
export function fmtReturn(pct) {
  if (!isNum(pct)) return { main: "—", sub: "" };
  if (pct >= 900) {
    const mult = 1 + pct / 100;
    return { main: "×" + group(mult, mult >= 100 ? 0 : 1), sub: fmtPct(pct, 0) };
  }
  return { main: fmtPct(pct, pct >= 100 ? 0 : 1), sub: "" };
}

export function fmtMult(x) {
  if (!isNum(x)) return "—";
  return "×" + group(x, x >= 100 ? 0 : x >= 10 ? 1 : 2);
}

// 金额：中日韩按 万 / 亿，其他语言按 K / M / B
const UNITS = {
  zh: [[1e8, " 亿"], [1e4, " 万"]],
  ja: [[1e8, " 億"], [1e4, " 万"]],
  ko: [[1e8, "억"], [1e4, "만"]],
};
const WESTERN = [[1e9, "B"], [1e6, "M"], [1e4, "K"]];

export function fmtMoney(v, digits = 2) {
  if (!isNum(v)) return "—";
  const a = Math.abs(v), s = v < 0 ? MINUS : "";
  const units = UNITS[getLang()] || WESTERN;
  for (const [base, unit] of units) {
    if (a >= base) return s + group(a / base, 2) + unit;
  }
  return s + group(a, digits);
}

export function fmtSignedMoney(v) {
  if (!isNum(v)) return "—";
  return (v > 0 ? "+" : "") + fmtMoney(v);
}

export function pnlClass(v) {
  if (!isNum(v) || v === 0) return "";
  return v > 0 ? "up" : "down";
}

// 'YYYY-MM-DD HH:MM:SS'（UTC）→ Unix 秒
export function parseTime(s) {
  if (s == null) return null;
  if (typeof s === "number") return Number.isFinite(s) ? s : null;
  const value = String(s).trim().replace(/ UTC$/, "Z").replace(" ", "T");
  if (!/^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$/.test(value)) return null;
  const utc = value.length === 10 || /(?:Z|[+-]\d{2}:?\d{2})$/.test(value) ? value : value + "Z";
  const ms = Date.parse(utc);
  return Number.isFinite(ms) ? ms / 1000 : null;
}

const pad = (n) => String(n).padStart(2, "0");

export function fmtDate(sec) {
  if (!isNum(sec)) return "—";
  const d = new Date(sec * 1000);
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`;
}

export function fmtTime(sec) {
  if (!isNum(sec)) return "—";
  const d = new Date(sec * 1000);
  return `${fmtDate(sec)} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
}

export function fmtHours(h) {
  if (!isNum(h)) return "—";
  if (h >= 48) return t("unit.days", { n: group(h / 24, h >= 240 ? 0 : 1) });
  return t("unit.hours", { n: group(h, 0) });
}

// 'YYYY-MM-DD HH:MM:SS UTC' → 相对时间（列表用）
export function relTime(s) {
  const ts = parseTime(s);
  if (ts == null) return "";
  const diff = Date.now() / 1000 - ts;
  if (diff < 3600) return t("time.justNow");
  if (diff < 86400) return t("time.hoursAgo", { n: Math.floor(diff / 3600) });
  if (diff < 86400 * 30) return t("time.daysAgo", { n: Math.floor(diff / 86400) });
  return fmtDate(ts).slice(0, 7);
}

export const reason = (r) => (r ? t(`reason.${r}`) : "—");
export const side = (s) => t(`side.${s}`);
export const paramLabel = (k) => {
  const v = t(`param.${k}`);
  return v === `param.${k}` ? k : v;
};
