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
export async function loadRunModel(id, { withBars = true } = {}) {
  const run = await api.run(id);
  const symbols = run.route_symbols?.length ? run.route_symbols : [run.symbol];
  const bars = new Map();
  let klineError = null, klineNoReply = false;
  const hasCurve = (run.equity_series?.length || run.equity?.length) > 0;
  // 只要权益时：新记录自带带时间的权益和基准，不必拉 K 线（九年 4h K 线要好几秒）
  const needBars = withBars || !run.equity_series?.length || run.bh_return_pct == null;
  if (needBars && hasCurve && run.timeframe && run.start) {
    try {
      const res = await Promise.all(symbols.map((s) => api.kline(s, run.timeframe, run.start, run.end, run.market_data)));
      res.forEach((k, i) => bars.set(symbols[i], k.bars));
    } catch (e) {
      klineError = e.message;
      // 没有状态码 = 请求没拿到回应。记录本身刚从同一个服务读到，这时说「连不上本地服务」是误导
      klineNoReply = !e.status;
    }
  }

  let equity = run.equity_series?.length ? run.equity_series : [];
  if (!equity.length && run.equity?.length && bars.size) {
    // 旧记录：用（第一个标的的）K 线时间还原
    const times = bars.get(symbols[0]).map((b) => b[0]);
    equity = equityFromDownsample(run.equity, times, run.params?.kline_count);
  }

  let bh = run.bh_return_pct;
  if ((bh == null) && bars.size) {
    const rets = [];
    for (const s of symbols) {
      const b = bars.get(s);
      if (b?.length && b[0][1]) rets.push(b[b.length - 1][4] / b[0][1] - 1);
    }
    if (rets.length) bh = (rets.reduce((a, x) => a + x, 0) / rets.length) * 100;
  }
  return { run, symbols, bars, equity, bh, klineError, klineNoReply };
}

/** 对比页用：只要权益（带时间），不要 K 线时也尽量不打 K 线接口 */
export async function loadEquity(id) {
  const m = await loadRunModel(id, { withBars: false });
  return { run: m.run, equity: m.equity, bh: m.bh };
}

export { floorIdx, parseTime };
