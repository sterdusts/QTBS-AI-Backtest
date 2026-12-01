// 自动解读：把指标翻译成人话 + 风险提示（规则式，不依赖 LLM）
import { fmtPct, fmtMult } from "./format.js";
import { t } from "./i18n.js";

const isNum = (v) => typeof v === "number" && Number.isFinite(v);

/**
 * @param {object} m   metrics（回测指标）
 * @param {object} ctx { bh: 同区间买入持有收益%, leverage, robustness }
 * @returns {{level:'danger'|'warn'|'good'|'info', text:string, short:string}[]}
 */
export function buildInsights(m = {}, ctx = {}) {
  const out = [];
  const ret = m.total_return_pct, dd = m.max_drawdown_pct, n = m.trade_count;
  const lev = ctx.leverage ?? m.leverage;
  const push = (level, key, p = {}) => out.push({ level, short: t(`ins.${key}.short`, p), text: t(`ins.${key}`, p) });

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
    const ann = rb.is_oos?.find((r) => r.key === "annual_return_pct" || r.name === "年化收益");
    if (ann && isNum(ann.ratio)) {
      const pct = Math.round(ann.ratio * 100);
      if (ann.ratio < 0.5) push("warn", "oosWeak", { pct, oos: fmtPct(ann.oos, 0), is: fmtPct(ann.is, 0) });
      else if (ann.ratio >= 0.8) push("good", "oosOk", { pct });
    }
  }

  const order = { danger: 0, warn: 1, good: 2, info: 3 };
  return out.sort((a, b) => order[a.level] - order[b.level]);
}

export const INSIGHT_ICON = { danger: "alert", warn: "alert", good: "check", info: "info" };
