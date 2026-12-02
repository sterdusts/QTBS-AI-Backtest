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
    const err = new Error(typeof detail === "string" ? detail : t("err.http", { status: r.status }));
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
  runs: () => req("GET", "/api/runs"),
  run: (id) => req("GET", `/api/runs/${encodeURIComponent(id)}`),
  threads: () => req("GET", "/api/threads"),
  thread: (id) => req("GET", `/api/threads/${encodeURIComponent(id)}`),
  interpret: (body) => req("POST", "/api/interpret", body),
  submitJob: (body) => req("POST", "/api/jobs", body),
  job: (id) => req("GET", `/api/jobs/${encodeURIComponent(id)}`),
  activeJobs: () => req("GET", "/api/jobs"),
  stopRobustness: (runId) => req("POST", `/api/runs/${encodeURIComponent(runId)}/robustness/stop`, {}),
  cancelJob: (id) => req("POST", `/api/jobs/${encodeURIComponent(id)}/cancel`, {}),
  dataStatus: () => req("GET", "/api/data/status"),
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
