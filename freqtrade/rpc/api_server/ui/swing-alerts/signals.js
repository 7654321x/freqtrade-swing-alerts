import { bollingerAt, validBar } from './indicators.js?v=indicators-120';
// The source alert never changes. Only this separate follow-up can use later closed bars.
export function followUp(signal, bars, closedThrough) {
  const index = bars.findIndex(b => b.time === signal.time);
  const origin = bars[index];
  const top = signal.side === 'top';
  const level = top ? origin.low : origin.high;
  const later = bars.slice(index + 1, index + 4).filter(b => b.time < closedThrough);
  for (const b of later) {
    if (top ? b.close > signal.extreme : b.close < signal.extreme) {
      return { state: 'invalid', level, at: b.time + (signal.closed_at - signal.time) };
    }
    if (top ? b.close < level : b.close > level) {
      return { state: 'followed', level, at: b.time + (signal.closed_at - signal.time) };
    }
  }
  return { state: later.length === 3 ? 'expired' : 'waiting', level };
}

export function review(signal, bars, closedThrough) {
  const next = [];
  const step = signal.closed_at - signal.time;
  for (const bar of bars) {
    if (bar.time <= signal.time) continue;
    if (bar.time >= closedThrough || bar.volume === 0 ||
        (step > 0 && bar.time !== signal.time + (next.length + 1) * step)) break;
    next.push(bar);
    if (next.length === 6) break;
  }
  const intact = next.length < 3 ? null : next.slice(0, 3).every(b =>
    signal.side === 'top' ? b.high <= signal.extreme : b.low >= signal.extreme);
  const change = next.length < 6 ? null : (next[5].close / signal.price - 1) * 100;
  return { intact, change };
}

export const directionMatches = (signal, change) =>
  signal.side === 'top' ? change < 0 : change > 0;

// Run the same causal scan in the viewer and in scripts/check_swing_bands.mjs.
// The plotted band uses the current quote. Risk levels use only earlier closes
// and this candle's opening price, so they cannot drift with an intrabar spike.
const BAND_LENGTH = 20;
const EXTREME_LOOKBACK = 24;
const RANGE_LENGTH = 12;
const QUIET = 3;

function bandLevels(bars, i, previous) {
  let high = -Infinity, low = Infinity, sum = 0;
  for (let j = i - EXTREME_LOOKBACK; j < i; j++) {
    high = Math.max(high, bars[j].high);
    low = Math.min(low, bars[j].low);
    if (j >= i - RANGE_LENGTH) sum += bars[j].high - bars[j].low;
  }
  const unit = sum / RANGE_LENGTH;
  if (!(unit > 0 && previous.upper > previous.lower)) return null;
  return {
    unit, upper: previous.upper, lower: previous.lower, high, low,
    top: Math.max(high, previous.upper, bars[i].open + 0.5 * unit),
    bottom: Math.min(low, previous.lower, bars[i].open - 0.5 * unit),
  };
}

function bandTurn(setup, bar, band, seconds) {
  const top = setup.side === 'top', sign = top ? 1 : -1;
  const delay = (bar.time - setup.time) / seconds;
  const back = sign * (setup.extreme - bar.close);
  const line = top ? band.upper : band.lower;
  if (sign * (bar.close - line) >= 0 || back < 0.75 * setup.unit) return null;
  if (delay === 0) {
    if (back < 0.60 * setup.spread) return null;
  } else if (delay !== 1 || sign * ((top ? bar.high : bar.low) - setup.extreme) > 0 ||
      back < 0.5 * setup.spread || sign * (bar.close - setup.price) >= 0) return null;
  return {
    ...setup, stage: 'band', time: bar.time, closed_at: bar.time + seconds,
    price: bar.close, delay_bars: delay, band: line, recovery: back / setup.unit,
  };
}

export function bollingerStudy(bars, closedThrough, seconds) {
  const lines = new Map(), alerts = [], warnings = [], live = [];
  let levels = null, run = 0, waiting = null;
  let last = { top: -Infinity, bottom: -Infinity };
  for (let i = 0; i < bars.length; i++) {
    const b = bars[i];
    if (b.time > closedThrough) break;
    const valid = validBar(b);
    if (!valid || b.time - bars[i - 1]?.time !== seconds) {
      run = 0;
      waiting = null;
      last = { top: -Infinity, bottom: -Infinity };
    }
    if (!valid || ++run < BAND_LENGTH) continue;
    const band = bollingerAt(bars, i);
    lines.set(b.time, band);
    if (run <= EXTREME_LOOKBACK) continue;
    const frame = bandLevels(bars, i, lines.get(b.time - seconds));
    const open = b.time === closedThrough;
    if (open && run <= EXTREME_LOOKBACK + QUIET) continue;
    if (open && frame) levels = { ...frame, quiet: {} };
    const spread = b.high - b.low;
    const large = frame && spread >= 1.5 * frame.unit;
    const upper = large && b.high >= frame.top && b.high > frame.high;
    const lower = large && b.low <= frame.bottom && b.low < frame.low;
    const twoSided = upper && lower;
    if (!open && waiting && !twoSided) {
      const next = bandTurn(waiting, b, band, seconds);
      if (next) alerts.push(next);
    }
    waiting = null;
    if (!frame) continue;
    for (const side of ['top', 'bottom']) {
      const top = side === 'top', quiet = Math.max(0, QUIET + 1 - (i - last[side]));
      if (open) levels.quiet[side] = quiet;
      if (!(top ? upper : lower)) continue;
      last[side] = i;
      const extreme = top ? b.high : b.low;
      const wick = top ? extreme - Math.max(b.open, b.close) : Math.min(b.open, b.close) - extreme;
      const event = {
        stage: 'risk', side, time: b.time, pivot_time: b.time, price: b.close,
        level: frame[side], outer: top ? frame.upper : frame.lower, extreme, spread,
        unit: frame.unit, wick, twoSided,
      };
      // A live observation carries no fabricated trigger time or closing price.
      if (open) {
        if (!quiet) live.push({ ...event, pending: true });
        continue;
      }
      event.closed_at = b.time + seconds;
      if (!quiet && run > EXTREME_LOOKBACK + QUIET) warnings.push(event);
      // A trending market can touch a band many times. Only the notification is
      // muted. A later, genuine rejection can still qualify as a new turn.
      if (twoSided || wick < 0.5 * frame.unit) continue;
      const now = bandTurn(event, b, band, seconds);
      if (now) alerts.push(now);
      else waiting = event;
    }
    if (open && levels) levels.twoSided = !!twoSided;
  }
  return { lines, levels, alerts, warnings, live };
}

export const pivotKey = s => s.side + '/' + s.pivot_time;

export function freshBandRisks(previous, data, observed = new Map()) {
  if (!previous || previous.symbol !== data.symbol || previous.timeframe !== data.timeframe ||
      previous.closed_through > data.closed_through || data.as_of < previous.as_of ||
      data.as_of - previous.as_of > 45) return [];
  const seen = new Set((previous.boll?.live ?? []).map(keyOf));
  return (data.boll?.live ?? []).filter(s => s.time === data.closed_through &&
    !seen.has(keyOf(s)) && !observed.has(pivotKey(s)));
}

export function warningOutcome(s, data) {
  const turn = data.boll.alerts.find(a => pivotKey(a) === pivotKey(s));
  if (turn) return { turn, text: turn.delay_bars ? '次根确认' : '当根确认' };
  const waiting = !s.twoSided && s.wick >= 0.5 * s.unit && data.closed_through < s.closed_at + data.seconds;
  return { text: waiting ? '等待次根收盘' : '未确认顶底' };
}

// Use the same completed 24h sample for both columns, as in check_swing_alerts.py.
export function summarize(alerts, bars, closedThrough) {
  const result = { total: 0, intact: 0, directional: 0 };
  for (const signal of alerts) {
    const { intact, change } = review(signal, bars, closedThrough);
    if (change == null) continue;
    result.total++;
    if (intact) result.intact++;
    if (directionMatches(signal, change)) result.directional++;
  }
  return result;
}

// Only the first confirmed fractal can label a given high/low. Look up K at the
// original extreme, not at the later confirmation or at the end of the chart.
function importantAlerts(data) {
  const pivotK = new Map((data.oscillators ?? []).map(([time, k]) => [time, k]));
  const seen = new Set();
  return (data.structure ?? []).filter(s => {
    if (!(s.closed_at <= data.closed_through && s.pivot_time < s.time)) return false;
    if (s.stage === 'trend') return true; // Separate break-and-retest, never another 顶/底.
    if (s.stage !== 'local') return false;
    const k = pivotK.get(s.pivot_time);
    const outer = Number.isFinite(k) && (s.side === 'top' ? k >= 70 : k <= 30);
    if (s.grade !== 'strong' && !(s.momentum?.turn && outer)) return false;
    const key = pivotKey(s);
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

export function modeAlerts(data, mode) {
  if (mode === 'price') return []; // Chart-only Chan geometry has no alert stream.
  if (mode === 'boll') {
    const trends = importantAlerts(data).filter(s => s.stage === 'trend');
    return [...trends, ...(data.boll?.alerts ?? [])].sort((a, b) => a.time - b.time);
  }
  if (mode === 'short') return (data.top_shorts ?? []).filter(s =>
    s.stage === 'short' && s.closed_at === s.time + data.seconds && s.closed_at <= data.closed_through);
  if (mode === 'important') return importantAlerts(data);
  if (mode === 'momentum') {
    return (data.structure ?? []).filter(s =>
      s.momentum?.turn || s.grade === 'strong' || s.stage === 'trend');
  }
  if (mode === 'chan') return data.structure ?? [];
  return mode === 'deep' ? data.alerts.filter(s => s.deep) : data.alerts;
}

export function pendingAlert(data, mode) {
  if (mode === 'price' || mode === 'short' || isStructure(mode)) return null;
  const signal = data?.preview;
  if (!signal || signal.time !== data.closed_through || (mode === 'deep' && !signal.deep)) return null;
  return { ...signal, pending: true };
}

// Check again just after the next exchange candle opens, even between normal polls.
export function pollDelay(data) {
  if (!data) return 15000;
  const seconds = data.closed_through + (data.seconds ?? 14400) - data.as_of;
  return Math.min(15000, Math.max(1000, (seconds + 1) * 1000));
}

// A first visit, switching symbols or waking after a long gap must not replay old alerts.
export function freshCloses(previous, data, mode = 'classic') {
  if (!previous || previous.symbol !== data.symbol || previous.timeframe !== data.timeframe ||
      previous.closed_through >= data.closed_through) return [];
  return modeAlerts(data, mode).filter(s => s.closed_at === data.closed_through);
}

export function freshAlert(previous, data, mode = 'classic') {
  return freshCloses(previous, data, mode).at(-1) ?? null;
}

export const isStructure = mode => mode === 'boll' || mode === 'important' || mode === 'chan' || mode === 'momentum';
// Keep the original defaults until the user chooses a study. That choice follows the market.
export const studyPane = (mode, choice) => choice ?? (isStructure(mode) || mode === 'short' ? 'kdj' : 'off');
export const macdColor = value => value > 0 ? '#00866c' : value < 0 ? '#ce3652' : '#687b87';

export function studyPoints(readings, index, histogram = false) {
  return Array.from(readings, ([time, values]) => {
    const value = values[index];
    return histogram ? { time, value, color: macdColor(value) + 'b0' } : { time, value };
  });
}

export const keyOf = s => s ? [s.time, s.side, s.stage ?? 'old', s.pivot_time ?? ''].join('/') : '';
export const markerTime = s => s.stage === 'fractal' ? s.pivot_time : s.time;
export const tone = s => s?.stage === 'risk' ? 'watch' : s?.stage === 'short' ? 'short' : s?.grade === 'turn' ? 'turn' :
  ['watch', 'trend'].includes(s?.stage) ? s.stage : s?.side ?? '';
export const icon = s => s.stage === 'risk' ? '◇' : s.grade === 'strong' ? '★' : s.grade === 'turn' ? '■' :
  s.stage === 'watch' ? '●' : s.stage === 'trend' ? '◆' :
  s.side === 'top' ? '▼' : '▲';
export const heading = s => {
  if (s.stage === 'short') return '顶空';
  const top = s.side === 'top';
  if (s.stage === 'risk') return top ? '顶预警' : '底预警';
  if (s.stage === 'trend') return top ? '下跌中' : '上涨中';
  return top ? '顶' : '底';
};

// A delayed fractal and a new opposite extreme can share a close but not a high/low.
export const labelPrice = s => s.stage === 'risk' ? s.level :
  ['short', 'trend'].includes(s.stage) || s.pending ? s.price : s.extreme;

// Closed candles in each interval have different boundaries. An old signal must
// never light up as new while another timeframe is refreshing.
export function shortSummary(snapshot, symbol, tf, now) {
  if (!snapshot || snapshot.symbol !== symbol || snapshot.timeframe !== tf ||
      !(snapshot.seconds > 0) || !Array.isArray(snapshot.top_shorts) ||
      snapshot.closed_through !== Math.floor(now / snapshot.seconds) * snapshot.seconds) return null;
  const latest = modeAlerts(snapshot, 'short').at(-1);
  return { latest, age: latest ? (snapshot.closed_through - latest.closed_at) / snapshot.seconds : null };
}

const regimes = { up: '上涨中', down: '下跌中', range: '震荡' };

// Keep the full denominator visible even when the table only includes retained entries.
export function regimeBreakdown(period, variant) {
  return ['up', 'range', 'down', 'unknown'].flatMap(key => {
    const group = period.regimes[key];
    if (!group?.n && key === 'unknown') return [];
    const excluded = variant === 'trend' && (key === 'up' || key === 'unknown');
    const counts = group?.n ? group.down + ' / ' + group.n : '无样本';
    return [(regimes[key] || '历史不足') + ' ' + counts + (excluded && group?.n ? '（跳过）' : '')];
  });
}

export function researchRow(period, variant) {
  const trades = period.returns[variant];
  const reference = variant === 'trend' ?
    ['range', 'down'].map(name => period.regimes[name]).filter(Boolean) :
    [{ n: period.eligible, down: period.down }];
  const count = reference.reduce((a, x) => a + x.n, 0);
  const down = reference.reduce((a, x) => a + x.down, 0);
  const money = v => trades.n ? (v > 0 ? '+' : '') + v.toFixed(2) : '—';
  return [
    count ? down + ' / ' + count : '—', String(trades.n),
    !trades.n ? '—' : trades.n < 30 ? '样本少' : trades.win_pct.toFixed(1) + '%',
    trades.n >= 30 && trades.payoff != null ? trades.payoff.toFixed(2) : '—',
    money(trades.net), trades.n ? trades.drawdown.toFixed(2) : '—', money(trades.net_double_slip),
  ];
}

export function factorText(research, signal) {
  const ctx = research?.context?.[signal.time];
  if (!ctx) return { label: '触发时环境未知', note: '有效历史不足 64 根或数据不完整', score: '' };
  const status = {
    insufficient: '训练样本不足', failed: '模型未通过验证', transfer: '该合约未训练模型',
    passed: '验证期内的历史记录',
  };
  const valid = research.state === 'ok' && research.status === 'passed' &&
    signal.closed_at >= research.cutoff && Number.isFinite(ctx.probability) &&
    ctx.probability >= 0 && ctx.probability <= 1;
  const kMove = !Number.isFinite(ctx.k_drop) ? '' : ' · K 值较前顶' +
    (ctx.k_drop === 0 ? '持平' : (ctx.k_drop > 0 ? '下降 ' : '上升 ') + Math.abs(ctx.k_drop).toFixed(1));
  return {
    label: '触发时 · ' + regimes[ctx.regime],
    note: '前顶 RSI ' + ctx.peak_rsi.toFixed(1) + kMove + ' · MACD 柱' + (ctx.macd_weakening ? '下降' : '未下降') +
      ' · 量比 ' + ctx.volume_ratio.toFixed(2) + ' · ATR ' + ctx.atr_pct.toFixed(2) + '%',
    score: valid ? '模型估计 6 根后下跌 ' + (ctx.probability * 100).toFixed(1) + '%' :
      (status[research.status] || '无可用模型') + '，不显示预测',
  };
}

// The live quote is scoped to this candle. It never relabels a previous signal.
export function liveMove({ open, close }) {
  const change = (close - open) / open * 100;
  if (change === 0) return { text: '本根 0.00%', tone: '' };
  const up = change > 0;
  const amount = Math.abs(change) < 0.005 ? '不足 0.01%' :
    (up ? '+' : '') + change.toFixed(2) + '%';
  return { text: (up ? '本根上涨中 ' : '本根下跌中 ') + amount, tone: up ? 'bottom' : 'top' };
}

export const pattern = s => {
  if (s.stage === 'fractal') return '分型确认 · 等 ' + s.delay_bars + ' 根';
  if (s.stage === 'risk') return s.twoSided ? '双向触及' : '盘中触及预警位';
  if (s.stage === 'band') return '布林带 · ' + (s.delay_bars ? '次根收回' : '当根收回');
  if (s.stage === 'short') return '第 ' + s.delay_bars + ' 根收盘跌破';
  if (s.grade === 'strong') return '分型 · K 值背离';
  const stage = s.stage === 'local' ? '分型确认' : s.side === 'top' ? '12 根新高' : '12 根新低';
  if (s.grade === 'turn') return stage + (s.side === 'top' ? ' · K、J 下降' : ' · K、J 上升');
  if (s.stage === 'watch') return stage + (s.ratio != null && s.ratio < 1 ? ' · 柱面积减小' : ' · 长影线');
  if (s.stage === 'local') return '分型确认 · 等 ' + s.delay_bars + ' 根';
  if (s.stage === 'trend') return '突破回试 · 小周期同向';
  return s.pattern === 'turn' ? '次根反转' : s.side === 'top' ? '扫高回落' : '扫低收回';
};

// Only use information available at the time of the alert.
export function filterSignals(data, mode, stage, side) {
  if (!data) return [];
  if (mode === 'short') return modeAlerts(data, mode);
  if (mode === 'boll' && stage === 'risk') {
    return (data.boll?.warnings ?? []).filter(s => side === 'all' || side === s.side);
  }
  const items = modeAlerts(data, mode).filter(s => side === 'all' || side === s.side);
  if (!isStructure(mode)) return items;
  return items.filter(s => {
    if (stage === 'turn') return s.stage !== 'trend' && s.momentum?.turn;
    if (stage === 'strong') return s.grade === 'strong';
    return stage === 'all' || s.stage === stage;
  });
}

// An enabled band overlay can share a chart with a comparison rule, but never its statistics.
export function indicatorSelection(data, rule, stage, enabled) {
  if (!enabled || !data) return { sample: [], markers: [] };
  const sample = filterSignals(data, rule, stage, 'all');
  const markers = rule !== 'boll' && stage === 'all' ? sample.concat(data.boll.alerts) : sample;
  return { sample, markers };
}

// Extra reference labels belong to the chart only. Do not expand delivery or the statistics.
export function chartSignals(data, mode, stage, side, overlay) {
  if (mode !== 'momentum' || !overlay || !data) return filterSignals(data, mode, stage, side);
  const notified = new Set(modeAlerts(data, mode).map(keyOf));
  return filterSignals(data, 'chan', stage, side).map(s =>
    notified.has(keyOf(s)) ? s : { ...s, referenceOnly: true });
}

const extremeLabels = { XS: '极值顶', XB: '极值底' };
export const chanPointLabel = p => extremeLabels[p.kind] ?? p.kind;

export function chartLabel(s) {
  if (s.point) return chanPointLabel(s.point);
  return heading(s) + (s.pending ? ' · 未收盘' : s.grade === 'strong' ? ' ★' : '');
}

// Lay the selected or latest stage out first, but still label earlier stages at their own times.
export function prominentKeys(alerts, active) {
  const chosen = new Map();
  for (const s of alerts) {
    const key = s.pivot_time ?? keyOf(s);
    if (!chosen.has(key) || chosen.get(key) !== active) chosen.set(key, keyOf(s));
  }
  return new Set(chosen.values());
}

export function momentumNote(s) {
  const m = s.momentum;
  if (!m) return '';
  const top = s.side === 'top';
  const state = m.turn ? (top ? 'K、J 同步下降' : 'K、J 同步上升') : 'KDJ 未满足拐头条件';
  const kd = m.cross ? (top ? '死叉' : '金叉') : m.narrowing ? 'K、D 靠拢' :
    m.widening ? (top ? '死叉后发散' : '金叉后发散') : '';
  const change = (name, i) => name + ' ' + m.before[i].toFixed(1) + ' → ' + m.now[i].toFixed(1);
  return [state, kd, change('K', 0), change('D', 1), change('J', 2),
    change('RSI', 3) + (m.rsi_agrees ? ' 同向' : ' 未同步')].filter(Boolean).join('　');
}

// Draw the historical comparison only on inspection. Neither endpoint is an entry signal.
export function divergencePoints(signal) {
  const ref = signal?.comparison;
  if (!ref?.divergence) return { price: [], k: [] };
  const pair = (first, last) => [
    { time: ref.time, value: first }, { time: signal.pivot_time, value: last },
  ];
  return { price: pair(ref.price, signal.extreme), k: pair(ref.previous_k, ref.pivot_k) };
}
export const duration = seconds => seconds % 3600 ? seconds / 60 + ' 分钟' : seconds / 3600 + ' 小时';
// Stable durations in seconds; null is all *loaded* candles, not guessed history.
const hours = h => [h * 3600, h + '小时'];
const days = d => [d * 86400, d + '天'];
const allBars = [null, '已加载全部'];
export const views = {
  '5m': [hours(4), hours(12), days(1), days(3), allBars],
  '15m': [hours(12), days(1), days(3), days(7), allBars],
  '1h': [days(1), days(3), days(7), days(14), allBars],
  '4h': [days(7), days(21), days(60), allBars],
  '1d': [days(30), days(90), days(180), allBars],
};
export function visibleWindow(bars, span, anchor) {
  if (!bars.length) return null;
  const first = bars[0].time, last = bars.at(-1).time;
  if (span == null || span >= last - first) return { from: first, to: last };
  const to = anchor == null ? last : Math.min(last, Math.max(first + span, anchor + span / 2));
  return { from: to - span, to };
}
// Archive paging moves bounded contiguous candle windows, never the account
// performance interval or a fictitious full-history viewport.
export function historyPageStart(direction, window, archive, limit, step) {
  if (!window||!archive||!Number.isInteger(limit)||limit<1||
      !Number.isInteger(step)||step<1)return null;
  const left=window.window_start,right=window.window_end;
  if (![left,right,archive.start,archive.end].every(Number.isSafeInteger)||
      left<archive.start||right>archive.end||left>=right)return null;
  if(direction===-1&&left>archive.start)return Math.max(archive.start,left-limit*step);
  if(direction===1&&right<archive.end)return right;
  return null;
}

// Legacy alert-only links now open the default strategy; an explicit Bollinger link
// turns the overlay on for that visit without erasing the saved preference.
export function bollFromQuery(search, stored) {
  const view = new URLSearchParams(search).get('view');
  return ['boll', 'bands', 'alerts'].includes(view) || stored !== '0';
}
// One persisted indicator preference; old combined BOLL settings migrate to both
// independent switches without changing the user's previous visible state.
export const indicatorKeys = ['ma','ema','boll','vwap','vol','markers'];
export const studyKeys = ['macd','kdj','rsi','atr','obv','adx','squeeze','bottom','off'];
export function indicatorPreferences(raw, legacy, search='') {
  const previous = legacy !== '0';
  const defaults = {ma:false,ema:false,boll:previous,vwap:false,vol:true,markers:previous,pane:'kdj',liveAlerts:true};
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === 'object') {
      for (const key of [...indicatorKeys,'liveAlerts']) if (typeof parsed[key] === 'boolean') defaults[key]=parsed[key];
      if (studyKeys.includes(parsed.pane)) defaults.pane=parsed.pane;
    }
  } catch { /* preference corruption restores visible defaults */ }
  if (['boll','bands','alerts'].includes(new URLSearchParams(search).get('view'))) {
    defaults.boll=defaults.markers=true;
  }
  return defaults;
}
export const sidebarCollapsed = value => value === '1';

// A new strategy needs only a catalog entry and standard primitives, never a UI branch.
export function chooseStrategy(catalog, search, stored) {
  const query = new URLSearchParams(search);
  const legacy = query.get('view');
  const explicit = query.get('strategy') ?? (legacy === 'quant' ? 'swing_5m' : ['chan','boll','bands','alerts'].includes(legacy) ? 'chan' : null);
  return catalog.find(s => s.id === explicit) ?? catalog.find(s => s.id === stored) ?? catalog[0] ?? null;
}
export const strategyTimeframe = (entry, tf) => entry?.supported_timeframes.includes(tf) ? tf : entry?.default_timeframe ?? tf;
export const layerVisible = (primitive, layers) => primitive.control==='segmentConfirm'
  ? layers.segments===true&&layers.confirm===true : !primitive.control || layers[primitive.control]===true;
export function strategySummary(drawer) {
  const s = drawer.summary ?? {};
  const percent = v => Number.isFinite(v) ? v.toFixed(2) + '%' : '—';
  return '交易 ' + (Number.isFinite(s.trades) ? s.trades : '—') +
    ' 笔 · 胜率 ' + percent(s.win_pct) + ' · 净收益 ' + percent(s.net_pct) +
    ' · 最大回撤 ' + percent(s.max_drawdown_pct);
}

// Only the selected weekly research position's actual, visible protective
// levels extend the price axis. Panning away or hiding its levels restores
// candle autoscaling; archived studies do not alter their existing behavior.
export function weeklyScaleRange(overlay, layers, selectedId, first, last) {
  return overlay?.id==='cs_regime_weekly'?selectedTradeScaleRange(overlay,layers,selectedId,first,last):null;
}
export function selectedTradeScaleRange(overlay,layers,selectedId,first,last) {
  if (!overlay || !layers.tradeLevels || !selectedId ||
      !Number.isFinite(first) || !Number.isFinite(last) || first > last) return null;
  let minValue = Infinity, maxValue = -Infinity;
  for (const line of overlay.lines) {
    if (line.control !== 'tradeLevels' || line.trade_id !== selectedId ||
        line.end_time < first || line.start_time > last ||
        !Number.isFinite(line.start_price) || !Number.isFinite(line.end_price)) continue;
    minValue = Math.min(minValue,line.start_price,line.end_price);
    maxValue = Math.max(maxValue,line.start_price,line.end_price);
  }
  return Number.isFinite(minValue) ? {priceRange:{minValue,maxValue}} : null;
}

// Candle precision is a display property, never an order/tick-size calculation.
function decimalPlaces(value) {
  const [mantissa, exponent='0'] = String(value).toLowerCase().split('e');
  return Math.max(0, (mantissa.split('.')[1]?.length ?? 0)-Number(exponent));
}
export function candlePriceDigits(bars) {
  let digits = null;
  for (const bar of bars) for (const key of ['open','high','low','close']) {
    if (Number.isFinite(bar[key])) digits = Math.max(digits ?? 0, decimalPlaces(bar[key]));
  }
  return digits == null ? null : Math.min(12,digits);
}
export function orderPrice(value, digits) {
  if (!Number.isFinite(value)) return '—';
  const places = Number.isInteger(digits) ? digits : Math.min(12,decimalPlaces(value));
  return value.toLocaleString('en-US',{useGrouping:false,minimumFractionDigits:places,maximumFractionDigits:places});
}
const validLimit = marker => marker.order_type === 'limit' && Number.isFinite(marker.limit_price) && marker.limit_price > 0;

// One action mapping for every registry strategy. Original position direction,
// reason, fill price and order fields remain unchanged in the ledger.
export function quantMarkerStyle(marker, digits, tradeSide) {
  if (marker.kind==='segment_signal') {
    const buy=marker.side==='long';
    return {text:marker.label,shape:buy?'arrowUp':'arrowDown',
      position:buy?'belowBar':'aboveBar',color:buy?'#087e83':'#86447d',pending:false};
  }
  if (marker.kind==='segment_confirmation') {
    return {text:'',shape:'diamond',position:marker.side==='long'?'belowBar':'aboveBar',
      color:'#7852a0',pending:false};
  }
  let action = marker.order_side;
  if (!['buy','sell'].includes(action)) {
    const side = marker.side ?? tradeSide;
    if (['long','short'].includes(side) && ['entry','exit','veto'].includes(marker.kind)) {
      action = (side==='long') !== (marker.kind==='exit') ? 'buy' : 'sell';
    }
  }
  if (marker.kind==='veto') return {text:'',shape:'cross',position:action==='sell'?'aboveBar':'belowBar',
    color:'#85919c',pending:false};
  if (!['buy','sell'].includes(action) || (!['entry','exit'].includes(marker.kind) && marker.order_status!=='pending')) return null;
  const buy=action==='buy', pending=marker.order_status==='pending', label=buy?'B':'S';
  return {text:validLimit(marker)?label+' '+orderPrice(marker.limit_price,digits):label,
    shape:buy?'arrowUp':'arrowDown',position:buy?'belowBar':'aboveBar',
    color:pending?(buy?'#70b7a5':'#eb929d'):(buy?'#00896b':'#d84258'),pending};
}
export function quantMarkerDetail(marker, digits, trade, formatTime) {
  if (['segment_signal','segment_confirmation'].includes(marker.kind)) {
    const notes={divergence_and_return:'背驰回中枢',holds_first_extreme:'回试守住第一类极值',
      weaker_retest:'回试创新极值但力度减弱',pullback_outside_centre:'回试未回中枢'};
    return [marker.kind==='segment_confirmation'?marker.label:'线段 '+marker.label,notes[marker.reason],
      Number.isFinite(marker.pivot_time)&&formatTime&&'极值 '+formatTime(marker.pivot_time),
      Number.isFinite(marker.confirmed_at)&&formatTime&&'收盘确认 '+formatTime(marker.confirmed_at),
      Number.isFinite(marker.confirm_price)&&'确认价 '+orderPrice(marker.confirm_price,digits),
      Number.isFinite(marker.invalidation_price)&&'失效参考 '+orderPrice(marker.invalidation_price,digits)]
      .filter(Boolean).join(' · ');
  }
  const parts = [];
  if (formatTime) parts.push(formatTime(marker.time));
  if (marker.label) parts.push(marker.label);
  if (marker.detail && marker.detail!==marker.label) parts.push(marker.detail);
  if (marker.order_status==='pending') parts.push('待成交');
  else if (marker.order_status==='filled') parts.push('已成交');
  if (validLimit(marker)) parts.push('限价 '+orderPrice(marker.limit_price,digits));
  else if(marker.order_type==='limit') parts.push('限价单（原挂单价未知）');
  else if(marker.order_type==='market') parts.push('市价');
  if (Number.isFinite(marker.price)) {
    const role=marker.kind==='veto'?'参考价':marker.order_status==='pending'?'挂单参考价':'成交价';
    parts.push(role+' '+orderPrice(marker.price,digits));
  }
  if (Number.isFinite(trade?.pnl_pct)) parts.push('本笔盈亏 '+trade.pnl_pct.toFixed(2)+'%');
  return parts.join(' · ');
}
export function indexQuantMarkers(overlay, seconds) {
  const index=new Map();
  if (!overlay || !Number.isFinite(seconds) || seconds<=0) return index;
  for (const marker of overlay.markers) {
    if (overlay.renderer==='chan-structure' && !['segment_signal','segment_confirmation'].includes(marker.kind)) continue;
    if (!Number.isFinite(marker.time)) continue;
    const stamp=Math.floor(marker.time/seconds)*seconds;
    if (!index.has(stamp)) index.set(stamp,[]);
    index.get(stamp).push(marker);
  }
  return index;
}
export function markerHitChoice(markers, selectedMarker) {
  if (!markers.length) return undefined;
  return markers[(markers.findIndex(m=>m.id===selectedMarker)+1)%markers.length];
}
// Keep a clicked dense cluster's original members reachable if selecting one
// changes protective-level geometry and some glyphs subsequently separate.
export function markerCycleMembers(observed, cycle, selectedMarker, byId, on) {
  if(!cycle || !cycle.ids.includes(selectedMarker) || !observed.some(m=>m.id===cycle.anchor))return observed;
  return cycle.ids.map(id=>byId.get(id)).filter(m=>m&&on(m));
}
export function hitRegistryAt(hits, point) {
  if (!point) return undefined;
  return hits.findLast(h=>h.box && point.x>=h.box.left && point.x<=h.box.right &&
    point.y>=h.box.top && point.y<=h.box.bottom) ??
    hits.findLast(h=>Math.hypot(h.x-point.x,h.y-point.y)<=9);
}

// Reserve physical label/icon boxes, not guesses at chart time slots. The grid
// avoids quadratic comparisons when every compressed candle carries vetoes.
function markerRoom(size) {
  const cells=new Map();
  function keys(box) {
    const out=[];
    for(let x=Math.floor((box.left-2)/24);x<=Math.floor((box.right+2)/24);x++)
      for(let y=Math.floor((box.top-2)/24);y<=Math.floor((box.bottom+2)/24);y++) out.push(x+','+y);
    return out;
  }
  return box=>{
    if (box.left<1 || box.right>size.width-1 || box.top<1 || box.bottom>size.height-1) return false;
    const ids=keys(box);
    if (ids.some(id=>cells.get(id)?.some(a=>a.left<box.right+2&&a.right+2>box.left&&a.top<box.bottom+2&&a.bottom+2>box.top))) return false;
    for (const id of ids) {
      if(!cells.has(id)) cells.set(id,[]);
      cells.get(id).push(box);
    }
    return true;
  };
}
function referenceLabel(ctx, label, x, y, size, reserve) {
  const width=Math.ceil(ctx.measureText(label).width);
  const initial=Math.max(3,Math.min(size.width-width-3,x));
  for(const shift of [0,-16,16,-32,32,-48,48,-64,64]) {
    for(const offset of [0,-(width+8),width+8]){
      const left=initial+offset,cy=y+shift;
      const box={left:left-2,right:left+width+2,top:cy-7,bottom:cy+7};
      if(reserve(box)) {
        ctx.textAlign='left';ctx.textBaseline='middle';ctx.fillText(label,left,cy);
        return;
      }
    }
  }
}
function markerGroups(markers, on, digits, trades, seconds) {
  const groups=new Map();
  for(const marker of markers) {
    if(!on(marker)) continue;
    const style=quantMarkerStyle(marker,digits,trades.get(marker.trade_id)?.side);
    if(!style || !Number.isFinite(marker.time)) continue;
    const time=Math.floor(marker.time/seconds)*seconds;
    const veto=style.shape==='cross';
    const key=veto?time+':veto:'+style.position:[time,style.shape,style.position,style.text,style.pending].join(':');
    if(!groups.has(key)) groups.set(key,{time,style,markers:[]});
    groups.get(key).markers.push(marker);
  }
  return [...groups.values()].sort((a,b)=>Number(!a.style.text)-Number(!b.style.text) ||
    Number(b.style.pending)-Number(a.style.pending) || a.time-b.time);
}
function markerBox(style, px, anchor, width, size, reserve) {
  const dir=style.position==='belowBar'?1:-1;
  const iconOnly=style.shape==='cross'||style.shape==='diamond';
  const gap=iconOnly?12:25;
  const textX=Math.max(width/2+3,Math.min(size.width-width/2-3,px));
  for(let lane=0;lane<Math.ceil(size.height/gap);lane++){
    const cy=anchor+dir*(7+lane*gap), ty=cy+dir*11;
    const box={
      left:Math.min(px-6,textX-width/2-2),right:Math.max(px+6,textX+width/2+2),
      top:iconOnly?cy-6:Math.min(cy-7,ty-7),bottom:iconOnly?cy+6:Math.max(cy+7,ty+7)
    };
    if(reserve(box)) return {x:px,y:cy,tx:textX,ty,box};
    if(dir===1 && box.bottom>=size.height || dir===-1 && box.top<=0) break;
  }
  return null;
}
function paintArrow(ctx, style, slot) {
  const {x,y,tx,ty}=slot, r=4;
  ctx.strokeStyle=ctx.fillStyle=style.color;
  ctx.lineWidth=slot.selected?1.5:1;
  ctx.setLineDash(style.pending?[2,2]:[]);
  ctx.beginPath();
  if(style.shape==='cross'){
    ctx.moveTo(x-r,y-r);ctx.lineTo(x+r,y+r);ctx.moveTo(x+r,y-r);ctx.lineTo(x-r,y+r);ctx.stroke();
  }else if(style.shape==='diamond'){
    ctx.moveTo(x,y-r);ctx.lineTo(x+r,y);ctx.lineTo(x,y+r);ctx.lineTo(x-r,y);ctx.closePath();ctx.fill();
  }else{
    const dir=style.shape==='arrowUp'?-1:1;
    ctx.moveTo(x,y+dir*5);ctx.lineTo(x-r,y-dir*1);ctx.lineTo(x-1.5,y-dir*1);
    ctx.lineTo(x-1.5,y-dir*5);ctx.lineTo(x+1.5,y-dir*5);ctx.lineTo(x+1.5,y-dir*1);
    ctx.lineTo(x+r,y-dir*1);ctx.closePath();
    if(style.pending)ctx.stroke();else ctx.fill();
  }
  ctx.setLineDash([]);
  if(style.text){ ctx.textAlign='center';ctx.textBaseline='middle';ctx.fillText(style.text,tx,ty); }
}

// Coordinates are candle times and prices. The app supplies actual OHLC;
// B/S visual placement never modifies the semantic marker data or orders.
export function drawRegistryOverlay(ctx, overlay, x, y, size, layers, selectedId, selectedMarker,
                                    {barsByTime=new Map(),seconds=1,digits=null,formatTime}={}) {
  if (!overlay) return [];
  const segControls=['segments','segmentZones','higherZones','segmentPoints','segmentConfirm'];
  const hits=[], reserve=markerRoom(size);
  const on=item=>layerVisible(item,layers) &&
    (overlay.renderer!=='chan-structure'||segControls.includes(item.control));
  const trades=new Map((overlay.drawer?.trades??[]).map(t=>[t.id,t]));
  const clipped=(a,b,c,d)=>[a,b,c,d].every(Number.isFinite)&&Math.max(a,b)>=0&&Math.min(a,b)<=size.width;
  ctx.save();
  ctx.font='500 11px sans-serif';
  for(const z of overlay.zones.filter(on)){
    const a=x(z.start_time),b=x(z.end_time),c=y(z.low),d=y(z.high);
    if(!clipped(a,b,c,d))continue;
    ctx.fillStyle=z.color??'rgba(57,112,191,0.10)';
    ctx.fillRect(Math.min(a,b),Math.min(c,d),Math.abs(b-a),Math.abs(d-c));
    if(z.label){ctx.fillStyle='#4a6072';referenceLabel(ctx,z.label,Math.max(3,a+4),Math.max(12,Math.min(c,d)+12),size,reserve);}
  }
  for(const line of overlay.lines.filter(on)){
    if(line.selected_only&&line.trade_id!==selectedId)continue;
    const a=x(line.start_time),b=x(line.end_time),c=y(line.start_price),d=y(line.end_price);
    if(!clipped(a,b,c,d))continue;
    ctx.strokeStyle=line.color??'#557b9d';
    ctx.lineWidth=line.control==='segments'?2:1;
    ctx.setLineDash(line.dash?[4,3]:[]);
    ctx.beginPath();ctx.moveTo(a,c);ctx.lineTo(b,d);ctx.stroke();ctx.setLineDash([]);
    if(line.label){
      ctx.fillStyle=ctx.strokeStyle;
      const label=line.control==='tradeLevels'&&line.start_price===line.end_price&&!/\d/.test(line.label)
        ? line.label+' '+orderPrice(line.start_price,digits) : line.label;
      referenceLabel(ctx,label,b+4,d-8,size,reserve);
    }
  }
  const active=overlay.markers.find(m=>m.id===selectedMarker&&m.order_status==='pending'&&on(m)&&validLimit(m));
  if(active){
    const style=quantMarkerStyle(active,digits,trades.get(active.trade_id)?.side);
    const a=x(active.time),h=y(active.limit_price);
    if(style&&clipped(a,size.width,h,h)){
      ctx.strokeStyle=ctx.fillStyle=style.color;ctx.setLineDash([4,3]);
      ctx.beginPath();ctx.moveTo(a,h);ctx.lineTo(size.width,h);ctx.stroke();ctx.setLineDash([]);
      referenceLabel(ctx,(style.shape==='arrowUp'?'B挂 ':'S挂 ')+orderPrice(active.limit_price,digits),size.width,h-8,size,reserve);
    }
  }
  for(const group of markerGroups(overlay.markers,on,digits,trades,seconds)){
    const {style,time,markers}=group;
    const bar=barsByTime.get(time);
    const px=x(time), anchor=y(bar?.[style.position==='belowBar'?'low':'high']??markers[0].price);
    if(!Number.isFinite(px)||!Number.isFinite(anchor)||px<0||px>size.width||anchor<0||anchor>size.height)continue;
    const width=style.text?Math.ceil(ctx.measureText(style.text).width):0;
    const slot=markerBox(style,px,anchor,width,size,reserve);
    if(slot){
      slot.selected=markers.some(m=>m.id===selectedMarker || (!!m.trade_id&&m.trade_id===selectedId));
      paintArrow(ctx,style,slot);
      hits.push({...slot,time,style,markers:[...markers]});
      continue;
    }
    // At extreme zoom, collapse only nearby same-action glyphs. All raw events
    // still remain in the candle readout, and grouped hits retain every reason.
    const sameStyle=h=>h.style.shape===style.shape&&h.style.position===style.position&&h.style.pending===style.pending;
    const near=hits.find(h=>h.time===time&&sameStyle(h)) ??
      hits.find(h=>sameStyle(h)&&Math.abs(h.x-px)<=12);
    if(near)near.markers.push(...markers);
  }
  for(const hit of hits){
    hit.marker=hit.markers[0];hit.tradeId=hit.marker.trade_id;
    hit.title=(hit.markers.length>1?hit.markers.length+' 个事件 · 点击轮换：':'')+
      hit.markers.map(m=>quantMarkerDetail(m,digits,trades.get(m.trade_id),formatTime)).join('；');
  }
  ctx.restore();
  return hits;
}

// Chart geometry is retrospective. Only the right-hand close confirms a fractal.
// Never feed stroke endpoints or overlap boxes into alerts or outcome statistics.
export function chartView(data, mode, details) {
  if (!data) return null;
  if (mode === 'quant') return {...data, chan_signals:[], chan_nested:[], chan_early_warning:null};
  if (details || !data.chan_focus) return data;
  return {...data, focusOnly:true,
    chan_signals:data.chan_focus.signals.filter(s => s.tier === 'A'),
    chan_nested:data.chan_focus.nested,
    chan_price:{...data.chan_price, key_levels:data.chan_price.key_levels.filter(l => ['zg','zd'].includes(l.kind))}};
}

export function chanMarkers(data, all, side, showPoints = false) {
  const geometry = data?.chan_price;
  if (!geometry) return [];
  const endpoints = new Set(geometry.strokes.flatMap(s => [s.start, s.end]));
  const points = new Map((showPoints ? data.chan_signals ?? [] : [])
    .filter(p => p.confirmed_at <= data.closed_through)
    .map(p => [p.pivot_time, p]));
  return geometry.fractals.flatMap(s => {
    const point = points.get(s.pivot_time);
    const isExtreme = point && Object.hasOwn(extremeLabels, point.kind);
    const match = point && (isExtreme ? point.pivot_confirmed_at : point.confirmed_at) === s.closed_at &&
      point.side === (s.side === 'top' ? 'short' : 'long');
    const visible =
    s.stage === 'fractal' && s.pivot_time < s.time &&
    s.time + data.seconds === s.closed_at && s.closed_at <= data.closed_through &&
    (!data.focusOnly || match) &&
    (match || all || !endpoints.size || endpoints.has(s.pivot_time) ||
      (showPoints && s.closed_at === data.latest_pullback?.confirmed_at)) &&
    (side === 'all' || s.side === side);
    if (!visible || !match || !isExtreme) return visible ? [match ? { ...s, point } : s] : [];
    // XS/XB is actionable only once the stroke locks, not at the earlier fractal close.
    const time = point.confirmed_at - data.seconds;
    return [{ ...s, point, time, closed_at: point.confirmed_at, price: point.confirm_price,
      delay_bars: (time - s.pivot_time) / data.seconds }];
  });
}

// The first snapshot is history. Only a close observed across two snapshots
// can be given a separate, local "first seen" time. Stroke membership can change.
export function newChanFractals(previous, data) {
  if (!previous?.chan_price || previous.symbol !== data.symbol ||
      previous.timeframe !== data.timeframe || previous.closed_through >= data.closed_through) return [];
  return chanMarkers(data, true, 'all').filter(s => s.closed_at > previous.closed_through);
}

export function markersAt(alerts, time, confirmations) {
  const pivots = alerts.filter(s => markerTime(s) === time);
  if (!confirmations) return pivots;
  // One candle can confirm a prior extreme and be an extreme itself.
  return alerts.filter(s => s.stage === 'fractal' && s.time === time).concat(pivots);
}

export const areaText = ratio => Number.isFinite(ratio) ? ratio.toFixed(2) + '×' : '无法比较';
export const zoneText = status => ({
  above: '中枢上', below: '中枢下', inside: '中枢内',
  broken_up: '中枢上', broken_down: '中枢下', active: '中枢内',
})[status] ?? '暂无中枢';

export function chanSummary(data, symbol, tf, now) {
  if (!shortSummary(data, symbol, tf, now) || !Array.isArray(data.chan_signals)) return null;
  const latest = data.chan_signals.filter(p => p.confirmed_at <= data.closed_through).at(-1);
  return { latest, position: zoneText(data.chan_position),
    age: latest ? (data.closed_through - latest.confirmed_at) / data.seconds : null };
}

const zoneLabels = { zg:'中枢上沿', zd:'中枢下沿', gg:'中枢最高价', dd:'中枢最低价' };
export const levelLabel = level => zoneLabels[level.kind] ?? level.label;


const levelRank = row => ({zg:1, zd:2, gg:3, dd:4, last_top:5, last_bottom:6, stop:7, pullback:8})[row.kind] ?? 99;
const byRank = (a,b) => levelRank(a) - levelRank(b);

export function layoutLevels(rows, height, gap = 24) {
  const capacity = Math.floor(height / gap);
  if (capacity <= 0) return [];
  const sorted = [...rows].sort(byRank).slice(0, capacity).sort((a,b) => a.y - b.y);
  let bottom = gap / 2;
  return sorted.map((row,i) => {
    const center = Math.min(Math.max(bottom,row.y),height-gap/2-gap*(sorted.length-i-1));
    bottom = center + gap;
    return {...row,center};
  });
}

export function chaseText(point, format) {
  if (!Number.isFinite(point?.drift_pct)) return '';
  const drift = '确认偏离 ' + (100 * point.drift_pct).toFixed(2) + '%' +
    (Number.isFinite(point.drift_atr) ? '（' + point.drift_atr.toFixed(2) + ' 倍平均波幅）' : '');
  return point.chase_risk ? drift + ' · 滞后偏大·建议回踩挂单 38.2%位 ' +
    format(point.pullback_382) + ' / 50%位 ' + format(point.pullback_500) : drift;
}

export function activePullback(data, selected, current) {
  const p = data?.latest_pullback;
  if (!p || !selected || !Number.isFinite(current) || p.confirmed_at > data.closed_through ||
      p.pivot_time !== selected.pivot_time || p.confirmed_at !== selected.closed_at ||
      p.extreme !== selected.extreme || p.confirm_price !== selected.price ||
      p.side !== (selected.side === 'top' ? 'short' : 'long')) return null;
  const long = p.side === 'long';
  const sign = long ? 1 : -1;
  const stop = selected.point?.invalidation_price ?? p.extreme;
  if (sign * (current - stop) <= 0 || sign * (current - p.extreme) <= 0) return null;
  const buffer = p.atr || p.confirm_price * .015;
  const targets = long ? ['last_top','zg','gg'] : ['last_bottom','zd','dd'];
  const beyond = data.chan_price.key_levels.some(l => targets.includes(l.kind) &&
    l.since <= p.confirmed_at && sign * (l.price - p.confirm_price) >= 0 &&
    sign * (current - l.price) >= buffer);
  return beyond || sign * (current - p.confirm_price) >= 3 * buffer ? null : p;
}

export function chanBadges(data, layers, format, stamp, live = true) {
  const result = {early:null, nested:[]};
  if (!data || !layers.advance) return result;
  const w = data.chan_early_warning;
  if (live && w && w.time === data.closed_through && data.as_of >= w.time &&
      data.as_of < w.time + data.seconds) {
    const top = w.side === 'top';
    result.early = {time:w.time, sell:top, early:true, text:top ? '盘中顶' : '盘中底',
      title:'未收盘，可能撤回 · ' + (w.reason === 'structure_break' ? '突破极值蜡烛范围' : '临近收盘形成分型')};
  }
  for (const p of [...(data.chan_nested ?? [])].reverse()) {
    if (p.confirmed_at > data.as_of || !Number.isFinite(p.pivot_time)) continue;
    const sell = p.kind === 'nested_top_short';
    const time = Math.floor(p.pivot_time / data.seconds) * data.seconds;
    result.nested.push({time, sell, text:sell ? '套·顶空' : '套·底多',
      title:'次级别已收盘确认 · ' + p.lower_timeframe + ' · ' + stamp(p.confirmed_at) + ' 确认价 ' +
        format(p.confirm_price) + ' · 父周期失效位 ' + format(p.invalidation_price)});
  }
  return result;
}

export function placeBadge(badge, px, py, size, occupied) {
  const pad = badge.early ? 23 : 27;
  if (px == null || py == null || px < 0 || px > size.width || py < 0 || py > size.height ||
      size.width < 2 * pad + 8 || size.height < 24) return null;
  const left = Math.max(pad + 4, Math.min(size.width - pad - 4, px));
  const dir = badge.sell ? -1 : 1;
  for (const offset of [20, 42, 64, -20]) {
    const top = py + dir * offset;
    if (top < 12 || top > size.height - 12 ||
        occupied.some(b => Math.abs(b.left-left) < pad+b.pad && Math.abs(b.top-top) < 22)) continue;
    occupied.push({left, top, pad});
    return {...badge, left, top};
  }
  return null;
}

export function chanOverlay(chart, series, format = String, renderLevels = () => {}, renderBadges = () => {}) {
  let badges, bars;
  let levels = [];
  const color = level => ({ zg:'#ad4358', zd:'#087869', stop:'#ac580c', pullback:'#8495b6' })[level.kind] ?? '#586d86';
  let graphic;
  let options;
  let redraw;
  const renderer = {
    draw(target) {
      if (!graphic) return;
      target.useMediaCoordinateSpace(({ context: ctx, mediaSize: size }) => {
        const axis = chart.timeScale();
        const x = time => axis.timeToCoordinate(time);
        const y = price => series.priceToCoordinate(price);
        ctx.save();
        if (options.zones) {
          ctx.fillStyle = 'rgba(46, 114, 177, 0.08)';
          ctx.strokeStyle = 'rgba(46, 114, 177, 0.45)';
          ctx.lineWidth = 1;
          for (const zone of graphic.zones) {
            const left = x(zone.start), right = x(zone.end), top = y(zone.high), bottom = y(zone.low);
            if ([left, right, top, bottom].includes(null) || right < 0 || left > size.width) continue;
            ctx.fillRect(left, top, right - left, bottom - top);
            ctx.strokeRect(left, top, right - left, bottom - top);
          }
        }
        const occupied = [];
        const place = badge => {
          const bar = bars.get(badge.time);
          if (!bar) return null;
          const px = x(badge.time), py = y(badge.sell ? bar.high : bar.low);
          const box = placeBadge(badge, px, py, size, occupied);
          if (box && !badge.early) {
            ctx.strokeStyle = badge.sell ? '#b23953' : '#08766d';
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(box.left, box.top);
            ctx.lineTo(px, py);
            ctx.stroke();
          }
          return box;
        };
        renderBadges({
          early: badges.early && place(badges.early),
          nested: badges.nested.map(place).filter(Boolean),
        }, occupied);
        const rows = [];
        const groups = new Map();
        // Filter by visible time before combining, so a future alias cannot leak.
        for (const level of [...levels].sort(byRank)) {
          const left = x(level.since), py = y(level.price);
          if (left == null || left > size.width || py == null || py < 0 || py > size.height) continue;
          const key = level.price.toFixed(8);
          if (!groups.has(key)) groups.set(key, {level, left, py, names:new Set()});
          const group = groups.get(key);
          group.left = Math.min(group.left, left);
          group.names.add(levelLabel(level));
        }
        for (const {level, left, py, names} of groups.values()) {
          rows.push({kind:level.kind, price:level.price, y:py, color:color(level),
            text:[...names].join(' / ') + ' ' + format(level.price)});
          ctx.strokeStyle = color(level);
          ctx.lineWidth = 1;
          ctx.setLineDash([4, 4]);
          ctx.beginPath();
          ctx.moveTo(Math.max(0, left), py);
          ctx.lineTo(size.width, py);
          ctx.stroke();
          ctx.setLineDash([]);
        }
        renderLevels(layoutLevels(rows, size.height));
        if (options.strokes || options.power) {
          ctx.strokeStyle = '#3267a7';
          ctx.lineWidth = 1.6;
          for (const leg of graphic.strokes) {
            const left = x(leg.start), right = x(leg.end);
            const from = y(leg.from_price), to = y(leg.to_price);
            if ([left, right, from, to].includes(null) || right < 0 || left > size.width) continue;
            if (options.strokes) {
              ctx.setLineDash(leg.locked_at == null ? [5, 4] : []);
              ctx.beginPath();
              ctx.moveTo(left, from);
              ctx.lineTo(right, to);
              ctx.stroke();
            }
            if (options.power && Number.isFinite(leg.area_ratio) && right - left >= 42) {
              const tx = (left + right) / 2, ty = (from + to) / 2 + (to < from ? -14 : 14);
              const label = areaText(leg.area_ratio);
              ctx.font = '600 11px "Segoe UI", sans-serif';
              ctx.textAlign = 'center';
              ctx.fillStyle = '#f1f6fd';
              ctx.fillRect(tx - 21, ty - 11, 42, 15);
              ctx.fillStyle = '#244d82';
              ctx.fillText(label, tx, ty);
            }
          }
        }
        ctx.restore();
      });
    },
  };
  const view = { zOrder: () => 'bottom', renderer: () => renderer };
  series.attachPrimitive({
    attached: ({ requestUpdate }) => { redraw = requestUpdate; },
    paneViews: () => [view],
  });
  return (geometry, layers, selectedPoint, latest, markers = {early:null,nested:[]}, byTime = new Map()) => {
    badges = markers;
    bars = byTime;
    if (!geometry) renderBadges({early:null,nested:[]}, []);
    levels = layers.levels ? [...(geometry?.key_levels ?? [])] : [];
    if (geometry && layers.levels && selectedPoint) {
      levels.push({ kind:'stop', label:'失效', price:selectedPoint.invalidation_price,
        since:selectedPoint.confirmed_at });
    }
    if (geometry && layers.levels && layers.points && latest?.chase_risk) {
      levels.push({kind:'pullback', label:'回踩挂单 50%', price:latest.pullback_500, since:latest.confirmed_at});
    }
    if (!levels.length) renderLevels([]);
    graphic = geometry;
    options = layers;
    redraw();
  };
}

// Lightweight Charts redraws the primitive with the price series during pans and resizes.
export function alertOverlay(chart, series, formatPrice, formatTime, badgeBounds = () => [], paintReview = () => {}, reviewScale = () => null) {
  let items = [];
  let confirmations = [];
  let points = [];
  let selected;
  let prominent;
  let redraw;
  const renderer = {
    draw(target) {
      target.useMediaCoordinateSpace(({ context: ctx, mediaSize: size }) => {
        paintReview(ctx, size);
        if (!items.length && !confirmations.length) return;
        const axis = chart.timeScale();
        const visible = axis.getVisibleLogicalRange();
        if (!visible) return;
        const space = size.width / Math.max(1, visible.to - visible.from);
        const labels = [];
        const badges = badgeBounds();
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.font = '500 11px "Microsoft YaHei UI", "Microsoft YaHei", sans-serif';
        for (const signal of items) {
          const x = axis.timeToCoordinate(markerTime(signal));
          if (x == null || x < 0 || x > size.width) continue;
          const top = signal.side === 'top';
          const dir = top ? -1 : 1;
          const ink = signal.point ? (top ? '#bc3c36' : '#007563') : signal.stage === 'short' ? '#7935b4' : signal.grade === 'turn' ? '#ad4c0c' :
            ['watch', 'risk'].includes(signal.stage) ? '#a26706' : signal.stage === 'trend' ? '#235ec4' :
            top ? '#c93151' : '#007c66';
          const key = top ? 'high' : 'low';
          const i = signal.index;
          const y = series.priceToCoordinate(points[i][key]);
          if (y == null) continue;
          const focus = selected === keyOf(signal);
          if (focus && signal.stage === 'short') {
            const left = axis.timeToCoordinate(signal.setup_time);
            const level = series.priceToCoordinate(signal.level);
            if (left != null && level != null) {
              ctx.strokeStyle = ink;
              ctx.setLineDash([4, 3]);
              ctx.beginPath();
              ctx.moveTo(left, level);
              ctx.lineTo(x + 1.5 * space, level);
              ctx.stroke();
              ctx.setLineDash([]);
            }
          }
          if (focus && signal.zone) {
            const [lo, hi] = signal.zone.map(v => series.priceToCoordinate(v));
            const start = axis.timeToCoordinate(signal.pivot_time);
            if (lo != null && hi != null && start != null) {
              ctx.fillStyle = 'rgba(57,112,191,0.08)';
              ctx.fillRect(start, hi, Math.max(3 * space, x - start + 2 * space), lo - hi);
              const line = series.priceToCoordinate(signal.level);
              if (line != null) {
                ctx.strokeStyle = '#527dc2';
                ctx.setLineDash([4, 4]);
                ctx.beginPath();
                ctx.moveTo(start, line);
                ctx.lineTo(x + 3 * space, line);
                ctx.stroke();
                ctx.setLineDash([]);
              }
            }
          }
          ctx.fillStyle = ink;
          ctx.lineWidth = 1;
          ctx.beginPath();
          if (signal.grade === 'turn') {
            ctx.rect(x - 3, y + dir * 7 - 3, 6, 6);
          } else if (signal.stage === 'watch') {
            ctx.arc(x, y + dir * 7, 3, 0, Math.PI * 2);
          } else if (signal.stage === 'trend' || signal.stage === 'risk') {
            ctx.moveTo(x, y + dir * 2);
            ctx.lineTo(x - 6, y + dir * 9);
            ctx.lineTo(x, y + dir * 16);
            ctx.lineTo(x + 6, y + dir * 9);
          } else {
            ctx.moveTo(x, y + dir * 3);
            ctx.lineTo(x - 5, y + dir * 12);
            ctx.lineTo(x + 5, y + dir * 12);
          }
          ctx.closePath();
          if (signal.pending || signal.referenceOnly || signal.stage === 'risk') {
            ctx.strokeStyle = ink;
            ctx.stroke();
          } else ctx.fill();
          const compact = chartLabel(signal);
          const full = compact +
            (focus && !signal.pending && space >= 1.5 ? '  ' + formatPrice(labelPrice(signal)) : '');
          placeLabel(signal, x, y, ink, focus, full === compact ? [compact] : [full, compact]);
        }
        function placeLabel(signal, x, y, ink, focus, options, confirmation = false) {
          const top = signal.side === 'top';
          const dir = top ? -1 : 1;
          const key = top ? 'high' : 'low';
          const i = signal.index;
          let box;
          // Put adjacent and same-pivot labels on separate rows, with a short horizontal
          // offset as a fallback near the top of the pane. Keep the actual marker fixed.
          for (const text of options) {
            const w = Math.ceil(ctx.measureText(text).width) + 10;
            if (w + 8 > size.width) continue;
            const shifts = confirmation ? [w / 2 + 22, -w / 2 - 22, 0] : [0, -w / 2, w / 2];
            if (signal.labelSide) shifts.unshift(signal.labelSide * (w / 2 + 7));
            for (const shift of shifts) {
              const left = Math.max(4, Math.min(x + shift - w / 2, size.width - w - 4));
              const right = left + w;
              const first = Math.max(0, i - Math.ceil((x - left) / space));
              const last = Math.min(points.length - 1, i + Math.ceil((right - x) / space));
              let edge = y;
              for (let j = first; j <= last; j++) {
                const p = series.priceToCoordinate(points[j][key]);
                if (p != null) edge = top ? Math.min(edge, p) : Math.max(edge, p);
              }
              for (let row = 0; row < 4; row++) {
                const cy = edge + dir * (23 + row * 21);
                const floor = signal.stage === 'fractal' ? size.height : size.height * 0.86;
                if (cy < 10 || cy + 9 > floor) break;
                if (badges.some(b => b.left - b.pad < right && b.left + b.pad > left &&
                    Math.abs(b.top - cy) < 21)) continue;
                if (labels.some(b => b.left < right + 3 && b.right > left - 3 &&
                    Math.abs(b.cy - cy) < 20)) continue;
                box = { left, right, cy, w, text, focus, ink, signal };
                break;
              }
              if (box) break;
            }
            if (box) break;
          }
          if (!box) return;
          labels.push(box);
          ctx.strokeStyle = ink;
          if (confirmation || signal.labelSide || Math.abs(box.cy - y) > 27) {
            if (confirmation) ctx.setLineDash([3, 3]);
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(x, y + dir * (confirmation ? 8 : 10));
            ctx.lineTo(Math.max(box.left + 5, Math.min(x, box.right - 5)), box.cy - dir * 9);
            ctx.stroke();
            if (confirmation) ctx.setLineDash([]);
          }
        }
        // Anchor to the confirming candle's open on the time axis, but label
        // its close. Its pivot may already be outside the visible window.
        for (const signal of confirmations) {
          const x = axis.timeToCoordinate(signal.time);
          const y = series.priceToCoordinate(signal.price);
          if (x == null || y == null || x < 0 || x > size.width || y < 0 || y > size.height) continue;
          const focus = selected === keyOf(signal);
          const ink = '#1d63b5';
          const r = focus ? 7 : space < 5 ? 3.5 : 5;
          ctx.beginPath();
          ctx.arc(x, y, r, 0, Math.PI * 2);
          ctx.fillStyle = ink;
          ctx.fill();
          ctx.strokeStyle = 'white';
          ctx.lineWidth = focus ? 2 : 1;
          ctx.stroke();
          ctx.beginPath();
          ctx.moveTo(x - r * 0.52, y);
          ctx.lineTo(x - r * 0.14, y + r * 0.36);
          ctx.lineTo(x + r * 0.54, y - r * 0.4);
          ctx.lineWidth = focus ? 2 : 1.3;
          ctx.stroke();
          if (focus && formatTime) {
            const text = chartLabel(signal) + '确认 ' + formatTime(signal.closed_at);
            placeLabel(signal, x, y, ink, focus, [text], true);
          }
        }
        // Draw text last so a neighbouring connector cannot run through it.
        ctx.lineWidth = 1;
        for (const { left, cy, w, text, focus, ink, signal } of labels) {
          ctx.beginPath();
          ctx.roundRect(left, cy - 9, w, 18, 7);
          ctx.fillStyle = focus || signal.point ? ink : 'white';
          ctx.fill();
          ctx.strokeStyle = ink;
          if (signal.pending || signal.referenceOnly) ctx.setLineDash([3, 2]);
          ctx.stroke();
          if (signal.pending || signal.referenceOnly) ctx.setLineDash([]);
          ctx.fillStyle = focus || signal.point ? 'white' : ink;
          ctx.fillText(text, left + w / 2, cy + 0.5);
        }
      });
    },
  };
  const view = { zOrder: () => 'top', renderer: () => renderer };
  series.attachPrimitive({
    attached: ({ requestUpdate }) => { redraw = requestUpdate; },
    paneViews: () => [view],
    autoscaleInfo: (from, to) => {
      const left = points[Math.max(0, Math.floor(from))];
      const right = points[Math.min(points.length-1, Math.ceil(to))];
      return left && right ? reviewScale(left.time,right.time) : null;
    },
  });
  return (bars, alerts, activeKey, showConfirmations = false) => {
    points = bars;
    selected = activeKey;
    prominent = prominentKeys(alerts, activeKey);
    const positions = new Map(bars.map((b, i) => [b.time, i]));
    confirmations = showConfirmations ? alerts
      .filter(s => s.stage === 'fractal' && positions.has(s.time))
      .map(s => ({ ...s, index: positions.get(s.time) }))
      .sort((a, b) => Number(keyOf(a) === activeKey) - Number(keyOf(b) === activeKey)) : [];
    items = alerts.map(s => ({ ...s, index: positions.get(markerTime(s)) }))
      .filter(s => s.index != null)
      .sort((a, b) => Number(keyOf(b) === activeKey) - Number(keyOf(a) === activeKey) ||
        Number(!!b.point) - Number(!!a.point) ||
        Number(!!a.referenceOnly) - Number(!!b.referenceOnly) ||
        Number(prominent.has(keyOf(b))) - Number(prominent.has(keyOf(a))) ||
        Number(a.stage === 'watch') - Number(b.stage === 'watch') || b.time - a.time);
    redraw();
  };
}

export function watchSymbol(input) {
  const code = typeof input === 'string' ? input.trim().toUpperCase() : '';
  return /^[A-Z0-9]{1,20}USDT$/.test(code) ? code : null;
}

export function savedWatchlist(raw, defaults) {
  if (raw != null) {
    try {
      const values = JSON.parse(raw);
      if (Array.isArray(values)) return [...new Set(values.map(watchSymbol).filter(Boolean))];
    } catch { /* invalid stored preference: restore the default list */ }
  }
  return [...defaults];
}

export function quoteText(value, { signed = false, percent = false } = {}) {
  if (!Number.isFinite(value)) return '—';
  const digits = percent || value === 0 || Math.abs(value) >= 1 ? 2 : Math.min(10, Math.ceil(-Math.log10(Math.abs(value))) + 2);
  return (signed && value > 0 ? '+' : '') + value.toLocaleString('zh-CN', {
    minimumFractionDigits: percent ? 2 : 0, maximumFractionDigits: digits,
  }) + (percent ? '%' : '');
}
