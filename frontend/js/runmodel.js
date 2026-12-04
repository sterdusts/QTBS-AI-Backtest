// 回测记录 → 报告需要的完整数据：权益（带时间）、K 线、买入持有基准。
// 新记录自带 equity_series；旧记录只有 600 个降采样点，按留档时的抽样规则从 K 线还原时间戳。
import { api } from "./api.js";
import { parseTime } from "./format.js";

function floorIdx(arr, x) {
  let lo = 0, hi = arr.length - 1, ans = -1;
  while (lo <= hi) { const mid = (lo + hi) >> 1; if (arr[mid] <= x) { ans = mid; lo = mid + 1; } else hi = mid - 1; }
  return ans;
}

function equityFromDownsample(values, times, klineCount) {
  if (!values?.length || !times.length) return [];
  const n = Math.max(1, klineCount || times.length), m = values.length;
  const step = n > m ? n / m : 1;
  const out = new Map();
  values.forEach((v, i) => {
    if (typeof v !== "number") return;
    const idx = i === m - 1 ? times.length - 1 : Math.min(Math.floor(i * step), times.length - 1);
    out.set(times[idx], v);
  });
  return [...out.entries()].sort((a, b) => a[0] - b[0]);
}

/**
 * @returns {Promise<{run, symbols:string[], bars:Map<string,number[][]>, equity:number[][], bh:number|null, klineError:string|null}>}
 */
export async function loadRunModel(id, { withBars = true, record } = {}) {
  const run = record || await api.run(id);
  const symbols = (run.route_symbols?.length ? run.route_symbols : [run.symbol]).filter(Boolean);
  const bars = new Map();
  let klineError = null, klineNoReply = false, detachedPrices = false;
  const unsampled = new Set();
  const fingerprints = run.params?.price_fingerprints || {};
  const hasCurve = (run.equity_series?.length || run.equity?.length) > 0;
  // 只要权益时：新记录自带带时间的权益和基准，不必拉 K 线（九年 4h K 线要好几秒）
  const needBars = withBars || !run.equity_series?.length || run.bh_return_pct == null;
  const usesExternalPrices = run.portfolio || run.external || run.params?.data_binding_version;
  if (!usesExternalPrices && needBars && hasCurve && symbols.length && run.timeframe && run.start) {
    try {
      const res = await Promise.all(symbols.map((s) => api.kline(s, run.timeframe, run.start, run.end, run.market_data)));
      res.forEach((k, i) => {
        const symbol = symbols[i];
        if (fingerprints[symbol] && fingerprints[symbol] !== k.price_fingerprint) {
          detachedPrices = true;
          return;
        }
        bars.set(symbol, k.bars);
        if (k.sampled_every === 1) unsampled.add(symbol);
      });
    } catch (e) {
      klineError = e.message;
      // 没有状态码 = 请求没拿到回应。记录本身刚从同一个服务读到，这时说「连不上本地服务」是误导
      klineNoReply = !e.status;
    }
  }

  let equity = run.equity_series?.length ? run.equity_series : [];
  if (!equity.length && run.equity?.length && symbols.length === 1 && unsampled.has(symbols[0])) {
    const times = bars.get(symbols[0]).map((b) => b[0]);
    if (times.length === run.params?.kline_count && times[0] === parseTime(run.start)
            && times.at(-1) === parseTime(run.end)) {
      equity = equityFromDownsample(run.equity, times, run.params.kline_count);
    }
  }
  return { run, symbols, bars, equity, bh: run.bh_return_pct, klineError, klineNoReply,
    detachedPrices, approximatePrices: bars.size > 0 && !symbols.every(s => fingerprints[s] && unsampled.has(s)) };
}

/** 对比页用：只要权益（带时间），不要 K 线时也尽量不打 K 线接口 */
export async function loadEquity(id) {
  const match = /^ext:([a-z0-9]+):([A-Za-z0-9_-]{1,80})$/.exec(id);
  const record = match ? await api.libraryReport(match[1], match[2]) : undefined;
  const m = await loadRunModel(id, { withBars: false, record });
  return { run: m.run, equity: m.equity, bh: m.bh };
}

export { floorIdx, parseTime };
