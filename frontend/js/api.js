// 后端接口封装。写操作带 X-QTBS 头（后端据此拒绝跨站请求）。
import { t, getLang } from "./i18n.js";

const cache = new Map();

async function req(method, url, body) {
  const opt = { method, headers: { "X-QTBS": "1", "X-QTBS-Lang": getLang() } };
  if (body !== undefined) {
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  let r;
  try {
    r = await fetch(url, opt);
  } catch {
    throw new Error(t("err.offline"));
  }
  let data = null;
  try { data = await r.json(); } catch { /* 非 JSON 响应 */ }
  if (!r.ok) {
    const detail = data && data.detail;
    // 405 = 服务端有这个地址、但不认这个请求方式：页面已经是新版、后台服务还是旧版（改了代码没重启）
    const text = r.status === 405 ? t("err.outdated") : typeof detail === "string" ? detail : t("err.http", { status: r.status });
    const err = new Error(text);
    err.status = r.status;
    throw err;
  }
  return data;
}

function once(key, fn) {
  if (!cache.has(key)) cache.set(key, fn().catch((e) => { cache.delete(key); throw e; }));
  return cache.get(key);
}

export const api = {
  config: () => once("config", () => req("GET", "/api/config")),
  // 设置页保存：返回新的完整配置，并替换缓存（工作台新会话随即用新的默认配置）
  saveConfig: async (body) => {
    const fresh = await req("PUT", "/api/config", body);
    cache.set("config", Promise.resolve(fresh));
    return fresh;
  },
  runs: () => req("GET", "/api/runs"),
  run: (id) => req("GET", `/api/runs/${encodeURIComponent(id)}`),
  threads: () => req("GET", "/api/threads"),
  thread: (id) => req("GET", `/api/threads/${encodeURIComponent(id)}`),
  librarySources: () => req("GET", "/api/library/sources"),
  libraryRuns: () => req("GET", "/api/library/reports"),
  libraryBrowse: (path, kind) => req("GET", "/api/library/browse?" + new URLSearchParams(path ? { path, kind } : { kind })),
  libraryAdd: (kind, path) => req("POST", "/api/library/sources", { kind, path }),
  libraryRelink: (id, path) => req("PUT", `/api/library/sources/${encodeURIComponent(id)}`, { path }),
  libraryRemove: (id) => req("DELETE", `/api/library/sources/${encodeURIComponent(id)}`),
  librarySource: (id) => req("GET", `/api/library/sources/${encodeURIComponent(id)}`),
  libraryReport: (source, id) => req("GET", `/api/library/sources/${encodeURIComponent(source)}/reports/${encodeURIComponent(id)}`),
  libraryCreateStrategy: (title, parent) => req("POST", "/api/library/strategies", { title, parent: parent || null }),
  interpret: (body) => req("POST", "/api/interpret", body),
  inquiries: (ref) => req("GET", "/api/inquiries" + (ref ? "?" + new URLSearchParams({ ref }) : "")),
  inquiry: (id) => req("GET", `/api/inquiries/${encodeURIComponent(id)}`),
  inquiryCreate: (refs, scope) => req("POST", "/api/inquiries", { refs, scope }),
  inquiryUpdate: (id, body) => req("PATCH", `/api/inquiries/${encodeURIComponent(id)}`, body),
  inquiryDelete: (id) => req("DELETE", `/api/inquiries/${encodeURIComponent(id)}`),
  inquiryAddRef: (id, ref) => req("POST", `/api/inquiries/${encodeURIComponent(id)}/refs`, { ref }),
  inquiryRemoveRef: (id, key) => req("DELETE", `/api/inquiries/${encodeURIComponent(id)}/refs/${encodeURIComponent(key)}`),
  inquiryAsk: (id, text, { focus, trade, deep } = {}) => req("POST", `/api/inquiries/${encodeURIComponent(id)}/messages`,
    { text, focus: focus || null, trade: trade || null, deep: Boolean(deep), language: getLang() }),
  inquiryRunDraft: (id, messageId) => req("POST", `/api/inquiries/${encodeURIComponent(id)}/messages/${encodeURIComponent(messageId)}/run`, { language: getLang() }),
  inquiryMaterials: (q) => req("GET", "/api/inquiries/materials?" + new URLSearchParams({ q: q || "" })),
  submitJob: (body) => req("POST", "/api/jobs", body),
  job: (id) => req("GET", `/api/jobs/${encodeURIComponent(id)}`),
  activeJobs: () => req("GET", "/api/jobs"),
  auditRun: (runId) => req("POST", `/api/runs/${encodeURIComponent(runId)}/audit`, {}),
  stopRobustness: (runId) => req("POST", `/api/runs/${encodeURIComponent(runId)}/robustness/stop`, {}),
  cancelJob: (id) => req("POST", `/api/jobs/${encodeURIComponent(id)}/cancel`, {}),
  dataStatus: () => req("GET", "/api/data/status"),
  dataCatalog: () => req("GET", "/api/data/catalog"),
  dataResolve: (body) => req("POST", "/api/data/resolve", body),
  dataAcquire: (body) => req("POST", "/api/data/acquire", body),
  dataAcquisition: (id) => req("GET", "/api/data/acquisitions/" + encodeURIComponent(id)),
  dataRegister: (body) => req("POST", "/api/data/datasets", body),
  dataImportResearch: (path) => req("POST", "/api/data/import-research", { path }),
  dataUpdate: () => req("POST", "/api/data/update", {}),
  dataIntegrity: () => req("POST", "/api/data/integrity", {}),
  // K 线按 (标的, 周期, 区间) 缓存：同一条记录反复打开不重复请求
  kline: (symbol, timeframe, start, end, market = "spot") => {
    const q = new URLSearchParams({ symbol, timeframe, market_type: market });
    if (start) q.set("start", start);
    if (end) q.set("end", end);
    return once(`kline:${q}`, () => req("GET", `/api/kline?${q}`));
  },
};

export function forgetRun(id) {
  // 记录被后台补写（稳健性算完）后，摘要列表需要重新拉；单条详情本来就不缓存
  cache.delete(`run:${id}`);
}
