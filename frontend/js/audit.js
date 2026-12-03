// 二次审核的展示：状态徽标、报告里的提示条、逐项核验明细浮层。
// 审核本身在服务端做（module/analysis/result_audit.py），这里只负责把结论说清楚。
import { icon } from "./icons.js";
import { popover } from "./ui.js";
import { esc, fmtNum } from "./format.js";
import { t } from "./i18n.js";

const STATUS_ICON = { passed: "check", warning: "alert", failed: "alert", skipped: "info" };
const STATUS_CLASS = { passed: "ok", warning: "warn", failed: "danger", skipped: "" };
// 数字参数的显示位数
const DIGITS = { final: 2, ref_final: 2, recomputed_return: 2, recomputed_mdd: 2, recorded: 2, rerun: 2, full: 6, truncated: 6 };

function formatParams(params) {
  const out = {};
  for (const [k, v] of Object.entries(params || {})) {
    if (typeof v === "number") out[k] = k in DIGITS ? fmtNum(v, DIGITS[k]) : String(v);
    else if (Array.isArray(v)) out[k] = v.map((x) => t(`audit.problem.${x}`)).join(t("cmp.sep"));
    else out[k] = v == null ? "—" : String(v);
  }
  return out;
}

export function auditMessage(check) {
  const key = `audit.msg.${check.key}.${check.status}`;
  const text = t(key, formatParams(check.params));
  if (text !== key) return text;
  if (check.params?.reason) return t("audit.msg.reason", { reason: check.params.reason });
  return t(`audit.status.${check.status}`);
}

/** 状态徽标。status 为空 = 还没核验。act 给了就渲染成可点的按钮（打开明细 / 发起核验）。 */
export function auditBadge(status, { act = "", compact = false } = {}) {
  const cls = status ? STATUS_CLASS[status] ?? "" : "muted";
  const label = t(`audit.status.${status || "none"}`);
  const ico = icon(status ? STATUS_ICON[status] || "shield" : "shield");
  const title = esc(t(status ? "audit.badgeTip" : "audit.noneTip"));
  const inner = `${ico}${compact ? "" : `<span>${esc(label)}</span>`}`;
  return act
    ? `<button type="button" class="badge audit-badge ${cls}" data-act="${act}" title="${title}" aria-label="${esc(label)}">${inner}</button>`
    : `<span class="badge audit-badge ${cls}" title="${esc(label)} · ${title}">${inner}</span>`;
}

/** 报告头部下方的提示条：只在未通过时出现（结果不可信，要醒目；旧口径记录给「按新口径重跑」）。
 *  只是提醒的结论放进指标下面的提示行（auditNote），不单独占一整条。 */
export function auditBanner(audit, { canRerun = false } = {}) {
  if (audit?.status !== "failed") return "";
  const worst = (audit.checks || []).find((c) => c.status === "failed");
  const legacy = (audit.checks || []).some((c) => c.key === "legacy_trigger_timing" && c.status === "failed");
  return `<div class="rp-audit danger" role="alert">${icon("alert")}
    <div class="rp-audit-t"><b>${esc(t("audit.bannerFailed"))}</b>${worst ? `<span>${esc(auditMessage(worst))}</span>` : ""}</div>
    <div class="rp-audit-a">${legacy && canRerun ? `<button type="button" class="btn btn-sm btn-primary" data-act="audit-rerun">${icon("play")}${esc(t("audit.rerunNew"))}</button>` : ""}
      <button type="button" class="btn btn-sm" data-act="audit">${esc(t("audit.details"))}</button></div></div>`;
}

/** 有提醒时：提示行里的一项（图标 + 第一条提醒 + 「查看核验」），整句放在悬停提示里。 */
export function auditNote(audit) {
  if (audit?.status !== "warning") return "";
  const worst = (audit.checks || []).find((c) => c.status === "warning");
  const msg = worst ? auditMessage(worst) : t("audit.bannerWarning");
  return `<span class="rp-note-item warn audit-note" title="${esc(t("audit.bannerWarning") + " · " + msg)}">${icon("alert")}<span class="t">${esc(msg)}</span><button type="button" class="link-btn" data-act="audit">${esc(t("audit.details"))}</button></span>`;
}

/** 逐项核验明细。onRecheck 给了就显示「重新核验」。 */
export function openAuditDetails(anchor, audit, { onRecheck } = {}) {
  const checks = audit?.checks || [];
  const rows = checks.map((c) => `<li class="audit-check s-${esc(c.status)}">${icon(STATUS_ICON[c.status] || "info")}
      <div><b>${esc(t(`audit.check.${c.key}`))}</b><span>${esc(auditMessage(c))}</span></div></li>`).join("");
  popover(anchor, `<div class="audit-pop">
      <div class="audit-pop-head"><h4>${esc(t("audit.title"))}</h4>${auditBadge(audit?.status)}</div>
      <p class="audit-pop-sub">${esc(t("audit.sub"))}</p>
      ${rows ? `<ul class="audit-checks">${rows}</ul>` : `<div class="empty">${esc(t("audit.noneTip"))}</div>`}
      <div class="audit-pop-foot"><span class="muted">${esc(audit?.checked_at ? t("audit.checkedAt", { ts: String(audit.checked_at).slice(0, 16) }) : "")}</span>
        ${onRecheck ? `<button type="button" class="btn btn-sm" data-audit="recheck">${icon("refresh")}${esc(t("audit.recheck"))}</button>` : ""}</div>
    </div>`, (pop) => {
    pop.querySelector('[data-audit="recheck"]')?.addEventListener("click", () => onRecheck());
  }, { cls: "audit-pop-wrap", align: "end" });
}
