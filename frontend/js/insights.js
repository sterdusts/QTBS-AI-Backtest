// 自动解读：把指标翻译成人话 + 风险提示（规则式，不依赖 LLM）
import { fmtPct, fmtMult } from "./format.js";
import { t } from "./i18n.js";

const isNum = (v) => typeof v === "number" && Number.isFinite(v);

/**
 * 样本内 / 样本外年化收益的判读。「外 / 内」比值只在样本内为正时有意义：
 * 两段都亏时比值也是正数（−26.6% / −18.7% = 1.42），会把「变差」读成「没有衰减」。
 * @param {{is:number, oos:number}} row 年化收益（%）
 * @returns {{kind:'ok'|'mid'|'weak'|'lost'|'neg'|'flip', pct?:number, is:number, oos:number}|null}
 *   ok/mid/weak：样本内赚钱，按比值分档；lost：样本内赚钱、样本外不赚；
 *   neg：两段都不赚钱；flip：样本内亏、样本外赚（方向相反，不能当稳定）
 */
export function oosVerdict(row) {
  if (!row || !isNum(row.is) || !isNum(row.oos)) return null;
  const { is, oos } = row;
  if (is <= 0) return { kind: oos > 0 ? "flip" : "neg", is, oos };
  if (oos <= 0) return { kind: "lost", is, oos };
  const r = oos / is;
  return { kind: r >= 0.8 ? "ok" : r < 0.5 ? "weak" : "mid", pct: Math.round(r * 100), is, oos };
}

/** 判读结论对应的提示文案键（mid / null 不提示） */
export const OOS_INSIGHT = { ok: ["good", "oosOk"], weak: ["warn", "oosWeak"], lost: ["warn", "oosLost"], neg: ["warn", "oosNeg"], flip: ["warn", "oosFlip"] };

/**
 * @param {object} m   metrics（回测指标）
 * @param {object} ctx { bh: 同区间买入持有收益%, leverage, robustness }
 * @returns {{key:string, level:'danger'|'warn'|'good'|'info', text:string, short:string}[]}
 */
export function buildInsights(m = {}, ctx = {}) {
  const out = [];
  const ret = m.total_return_pct, dd = m.max_drawdown_pct, n = m.trade_count;
  const lev = ctx.leverage ?? m.leverage;
  const push = (level, key, p = {}) => out.push({ key, level, short: t(`ins.${key}.short`, p), text: t(`ins.${key}`, p) });

  if (isNum(m.liquidation_count) && m.liquidation_count > 0) push("danger", "liq", { n: m.liquidation_count });

  if (isNum(dd) && dd <= -50) {
    push(dd <= -75 ? "danger" : "warn", "dd", { dd: fmtPct(dd, 1), dd0: fmtPct(dd, 0), left: Math.round(100 + dd) });
  }

  if (isNum(ret) && isNum(ctx.bh)) {
    const sm = 1 + ret / 100, bm = 1 + ctx.bh / 100;
    if (sm < bm) push("warn", "lose", { ret: fmtPct(ret, 0), bh: fmtPct(ctx.bh, 0) });
    else if (bm > 0) push("good", "beat", { k: fmtMult(sm / bm).slice(1) });
  }

  if (isNum(lev) && lev > 1 && isNum(dd) && dd <= -50) push("info", "lev", { lev });
  if (isNum(n) && n < 30) push("warn", "few", { n });
  if (isNum(m.max_consecutive_losses) && m.max_consecutive_losses >= 6) push("info", "streak", { n: m.max_consecutive_losses });

  const rb = ctx.robustness;
  if (rb) {
    if (rb.red_flags?.length) push("danger", "flags", { n: rb.red_flags.length });
    const v = oosVerdict(rb.is_oos?.find((r) => r.key === "annual_return_pct" || r.name === "年化收益"));
    const hit = v && OOS_INSIGHT[v.kind];
    if (hit) push(hit[0], hit[1], { pct: v.pct, is: fmtPct(v.is, 1), oos: fmtPct(v.oos, 1) });
  }

  const order = { danger: 0, warn: 1, good: 2, info: 3 };
  return out.sort((a, b) => order[a.level] - order[b.level]);
}

export const INSIGHT_ICON = { danger: "alert", warn: "alert", good: "check", info: "info" };

/** 报告里指标格已经写明的判读（回撤幅度、相对持有的倍数），报告的提示行不再重复 */
export const SHOWN_IN_KPIS = new Set(["dd", "beat", "lose"]);
