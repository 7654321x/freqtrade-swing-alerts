const BEIJING_SECONDS = 8 * 3600;
const DAY = 86400;

export const sum = (values) => values.reduce((total, value) => total + value, 0);
export const average = (values) => values.length ? sum(values) / values.length : null;

function localDate(time) {
  return new Date((time + BEIJING_SECONDS) * 1000);
}

export function periodKey(time, period) {
  const date = localDate(time);
  if (period === 'week') date.setUTCDate(date.getUTCDate() - (date.getUTCDay() + 6) % 7);
  return date.toISOString().slice(0, period === 'month' ? 7 : 10);
}

export function entryKey(time, group) {
  if (group === 'month') return periodKey(time, 'month');
  const date = localDate(time);
  if (group === 'weekday') return `周${'一二三四五六日'[(date.getUTCDay() + 6) % 7]}`;
  return `${String(date.getUTCHours()).padStart(2, '0')}:00`;
}

export function durationKey(minutes) {
  if (minutes <= 15) return '≤15 分钟';
  if (minutes <= 30) return '15–30 分钟';
  if (minutes <= 60) return '30–60 分钟';
  return '>60 分钟';
}

export function shape(trades) {
  const winners = [];
  const losers = [];
  let net = 0;
  for (const trade of trades) {
    net += trade.net;
    if (trade.net > 0) winners.push(trade);
    else if (trade.net < 0) losers.push(trade);
  }
  return {
    count: trades.length, winners, losers, flat: trades.length - winners.length - losers.length,
    gain: sum(winners.map((trade) => trade.net)), loss: sum(losers.map((trade) => trade.net)), net,
    winRate: trades.length ? winners.length / trades.length : null,
  };
}

export function groupTrades(trades, key, order = []) {
  const groups = new Map(order.map((label) => [label, []]));
  for (const trade of trades) {
    const label = key(trade);
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label).push(trade);
  }
  const rows = [...groups].map(([label, group]) => ({ label, ...shape(group) }));
  return order.length ? rows : rows.sort((a, b) => a.label.localeCompare(b.label));
}

export function outcomeRuns(trades) {
  const runs = [];
  for (const trade of trades) {
    const sign = Math.sign(trade.net);
    let run = runs.at(-1);
    if (!run || run.sign !== sign) {
      run = { sign, count: 0, net: 0, start: trade.close_time, end: trade.close_time };
      runs.push(run);
    }
    run.count += 1;
    run.net += trade.net;
    run.end = trade.close_time;
  }
  return runs;
}

function quantile(sorted, fraction) {
  const index = (sorted.length - 1) * fraction;
  const start = Math.floor(index);
  return sorted[start] + (sorted[Math.ceil(index)] - sorted[start]) * (index - start);
}

export function reportOutliers(trades) {
  if (trades.length < 4) return null;
  const sorted = trades.map((trade) => trade.return_ratio).sort((a, b) => a - b);
  const q1 = quantile(sorted, .25);
  const q3 = quantile(sorted, .75);
  const fence = 1.5 * (q3 - q1);
  const hits = trades.filter((trade) => trade.return_ratio < q1 - fence || trade.return_ratio > q3 + fence);
  return { net: sum(hits.map((trade) => trade.net)), count: hits.length };
}

export function returnHistogram(trades) {
  const bins = [];
  const values = trades.map((trade) => trade.return_ratio);
  const extent = values.reduce((max, value) => Math.max(max, Math.abs(value)), 0);
  const width = extent / Math.min(10, Math.ceil(Math.sqrt(values.length)));
  for (const direction of [-1, 1]) {
    const side = values.filter((value) => Math.sign(value) === direction).map(Math.abs);
    if (!side.length) continue;
    const max = side.reduce((a, b) => Math.max(a, b), 0);
    const count = Math.ceil(max / width);
    const buckets = Array(count).fill(0);
    for (const value of side) buckets[Math.min(count - 1, Math.floor(value / width))]++;
    const sorted = buckets.map((n, index) => ({
      low: direction * (direction < 0 ? index + 1 : index) * width,
      high: direction * (direction < 0 ? index : index + 1) * width, count: n, direction,
    }));
    bins.push(...(direction < 0 ? sorted.reverse() : sorted));
  }
  return bins;
}

export function buildReport(result) {
  const { candles, summary, candle_seconds: step } = result;
  const trades = result.trades.map((trade) => ({ ...trade })).sort((a, b) => a.close_time - b.close_time);
  const first = candles[0][0];
  const last = candles.at(-1)[0] + step;
  const initial = summary.starting_balance;
  const basePrice = candles[0][1];
  const changes = new Map([[first, { net: 0, stake: 0 }], [last, { net: 0, stake: 0 }]]);
  function update(time, key, value) {
    if (!changes.has(time)) changes.set(time, { net: 0, stake: 0 });
    changes.get(time)[key] += value;
  }
  for (const trade of trades) {
    update(trade.close_time, 'net', trade.net);
    update(trade.open_time, 'stake', trade.stake);
    update(trade.close_time, 'stake', -trade.stake);
  }
  let net = 0;
  let peak = 0;
  let stake = 0;
  let occupancy = 0;
  let previous = first;
  const curve = [...changes].sort(([a], [b]) => a - b).map(([time, change]) => {
    occupancy += stake * (time - previous);
    previous = time;
    net += change.net;
    peak = Math.max(peak, net);
    stake += change.stake;
    return { time, net, dd: net - peak, ddRatio: (net - peak) / (initial + peak), stake };
  });
  const benchmark = [{ time: first, value: 0 }, ...candles.map(([time, , , , close]) => ({
    time: time + step, value: initial * (close / basePrice - 1),
  }))];
  const candleIndex = new Map(candles.map(([time], index) => [time, index]));
  for (const trade of trades) {
    let low = Math.min(trade.open_rate, trade.close_rate);
    let high = Math.max(trade.open_rate, trade.close_rate);
    for (let i = candleIndex.get(trade.open_time); candles[i]?.[0] < trade.close_time; i++) {
      high = Math.max(high, candles[i][2]);
      low = Math.min(low, candles[i][3]);
    }
    trade.favorable = (trade.is_short ? trade.open_rate - low : high - trade.open_rate) * trade.quantity;
    trade.adverse = (trade.is_short ? trade.open_rate - high : low - trade.open_rate) * trade.quantity;
  }
  return {
    summary, trades, curve, benchmark, initial, first, last, step, currency: result.currency,
    averageStake: occupancy / Math.max(last - first, 1),
    peakStake: trades.reduce((max, trade) => Math.max(max, trade.stake), 0),
    shape: shape(trades), streaks: outcomeRuns(trades),
  };
}

export function periodResults(report, period) {
  const groups = new Map();
  function get(time) {
    const label = periodKey(time, period);
    if (!groups.has(label)) groups.set(label, { label, time, benchmark: 0, trades: [] });
    const group = groups.get(label);
    group.time = Math.min(group.time, time);
    return group;
  }
  let previous = 0;
  for (const point of report.benchmark) {
    get(Math.max(report.first, point.time - 1)).benchmark += point.value - previous;
    previous = point.value;
  }
  for (const trade of report.trades) get(trade.close_time).trades.push(trade);
  return [...groups.values()].sort((a, b) => a.time - b.time).map((group) => ({
    ...group, ...shape(group.trades),
    favorable: average(group.trades.map((trade) => trade.favorable)),
    adverse: average(group.trades.map((trade) => trade.adverse)),
  }));
}
