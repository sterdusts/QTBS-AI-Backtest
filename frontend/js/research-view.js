import { esc, fmtDate, fmtNum, fmtPct, fmtTime } from "./format.js";
import { t } from "./i18n.js";

const KINDS = new Set(["conditional_replay", "historical_model", "cash_only", "evidence"]);
const REASONS = {
  "conditional return gate failed": "research.reason.return",
  "observed daily close risk failed in conditional account": "research.reason.closeRisk",
  "unknown held states and unfilled targets remain": "research.reason.coverage",
};
const boolean = v => v === true || v === "True" || v === "true" ? true :
  v === false || v === "False" || v === "false" ? false : null;
const numeric = v => typeof v === "number" && Number.isFinite(v);

export function researchView(run) {
  const research = run.research || {}, metrics = run.research_metrics || {};
  const kind = research.result_kind;
  if (!run.external || !KINDS.has(kind)) return null;
  const qualified = boolean(research.qualified);
  const returnGate = boolean(metrics.return_gate_pass), riskGate = boolean(metrics.risk_bound_gate_pass);
  const reasons = Array.isArray(research.rejection_reasons) ? research.rejection_reasons
    .filter(reason => typeof reason === "string" && reason.trim()).map(reason =>
      Object.hasOwn(REASONS, reason) ? t(REASONS[reason]) : reason) : [];
  const times = (run.research_coverage?.held_unknown_times || []).filter(Number.isFinite);
  const counts = [
    ["unknown_held_days", "research.unknownDays"],
    ["unknown_held_hours", "research.unknownHours"],
    ["unfilled_targets_missing_data", "research.unfilled"],
  ].filter(([key]) => numeric(metrics[key])).map(([key, label]) => t(label, { n: fmtNum(metrics[key], 0) }));
  if (times.length && !numeric(metrics.unknown_held_days) && !numeric(metrics.unknown_held_hours)) {
    counts.unshift(t("research.unknownPoints", { n: fmtNum(times.length, 0) }));
  }
  const failures = [
    returnGate === false ? t("research.returnFailed") : "",
    riskGate === false ? t("research.boundFailed") : "",
  ].filter(Boolean);
  const threshold = numeric(metrics.required_net_return)
    ? t("research.returnThreshold", { value: fmtPct(metrics.required_net_return * 100, 2) }) : "";
  const qualification = qualified === true ? t("research.qualified") :
    qualified === false ? t("research.rejected") : t("research.qualificationUnknown");
  const decision = failures.join(" · ") || reasons[0] || "";
  const accuracy = kind === "conditional_replay" ? t("research.conditionalScope") : "";
  const badge = '<span class="badge">' + t("research.kind." + kind) + '</span>' +
    '<span class="badge ' + (qualified === false ? "danger" : qualified === true ? "ok" : "muted") +
    '">' + qualification + '</span>';
  const summary = '<div class="rp-research" data-research>' + badge +
    counts.map(x => '<span class="rp-research-count">' + esc(x) + '</span>').join("") +
    (decision ? '<span class="rp-research-decision">' + esc(decision) + '</span>' : "") +
    '<button class="btn btn-sm" type="button" data-tab="files" title="' + esc(accuracy) + '">' +
    t("research.details") + '</button></div>';

  const dateLabel = numeric(metrics.unknown_held_hours) && !numeric(metrics.unknown_held_days) ? fmtTime : fmtDate;
  const details = '<section class="rp-research-details"><h4>' + t("research.details") + '</h4><p>' +
    badge + (accuracy ? ' <span>' + esc(accuracy) + '</span>' : '') + '</p>' +
    (counts.length ? '<p>' + esc(counts.join(" · ")) + '</p>' : "") +
    (threshold ? '<p>' + esc(threshold) + '</p>' : "") +
    (failures.length ? '<p>' + esc(failures.join(" · ")) + '</p>' : "") +
    (reasons.length ? '<p><b>' + t("research.overallReasons") + '</b></p><ul>' +
      reasons.map(x => '<li>' + esc(x) + '</li>').join("") + '</ul>' : "") +
    (times.length ? '<p><b>' + t("research.markedDates") + '</b> <span class="muted">UTC</span></p>' +
      '<div class="rp-research-dates">' + times.map(time =>
        '<button class="btn btn-sm" type="button" data-act="research-date" data-time="' + time + '">' +
        esc(dateLabel(time)) + '</button>').join("") + '</div>' :
      (metrics.unknown_held_days > 0 || metrics.unknown_held_hours > 0) ? '<p class="muted">' + t("research.noDates") + '</p>' : "") +
    '</section>';
  return { summary, details, times };
}
