// Pure chart-indicator calculations. The caller chooses which indicators to compute.
// All running windows restart at unusable candles; past values never use future candles.
const DAY = 86400;
export const BOLL_LENGTH = 20;
const MA_PERIODS = [5, 20, 60, 200];
const EMA_PERIODS = [12, 26, 50, 200];

function knownCandle(b) {
  return b != null && b.volume >= 0 && [b.open, b.high, b.low, b.close, b.volume].every(Number.isFinite)
    && b.low > 0 && b.high >= Math.max(b.open, b.close) && b.low <= Math.min(b.open, b.close);
}

// Preserve the stricter continuity requirement of the existing Bollinger warning.
// Other technical indicators accept a known candle with zero traded volume.
export function validBar(b) {
  return knownCandle(b) && b.volume > 0;
}

// Keep the existing Bollinger alert's arithmetic (20-point population deviation).
// Two small, fixed-size loops keep the whole scan O(N), including constant fractional quotes.
export function bollingerAt(bars, end) {
  const first = end - BOLL_LENGTH + 1;
  let mid = 0, squared = 0;
  const base = bars[first].close;
  for (let j = first; j <= end; j++) mid += bars[j].close - base;
  mid = base + mid / BOLL_LENGTH;
  for (let j = first; j <= end; j++) squared += (bars[j].close - mid) ** 2;
  const width = 2 * Math.sqrt(squared / BOLL_LENGTH);
  return { upper: mid + width, mid, lower: mid - width };
}

function averageLines(bars, exponential) {
  const periods = exponential ? EMA_PERIODS : MA_PERIODS;
  const prefix = exponential ? 'ema' : 'ma';
  const values = periods.map(() => 0);
  return (i, count) => {
    const close = bars[i].close;
    const row = {};
    for (let p = 0; p < periods.length; p++) {
      const n = periods[p];
      if (count === 1) values[p] = 0;
      if (exponential && count > n) {
        values[p] += (close - values[p]) * 2 / (n + 1);
      } else {
        values[p] += close;
        if (count === n && exponential) values[p] /= n;
        else if (count > n) values[p] -= bars[i - n].close;
      }
      if (count >= n) row[prefix + n] = exponential ? values[p] : values[p] / n;
    }
    return row;
  };
}

const typical = b => (b.high + b.low + b.close) / 3;

function vwapLine(bars, seconds) {
  let day, complete = false, weighted = 0, volume = 0, positive = 0;
  return (i, count) => {
    const b = bars[i];
    if (seconds === DAY) {
      if (count === 1) weighted = volume = positive = 0;
      weighted += typical(b) * b.volume;
      volume += b.volume;
      if (b.volume > 0) positive++;
      if (count > 20) {
        const old = bars[i - 20];
        weighted -= typical(old) * old.volume;
        volume -= old.volume;
        if (old.volume > 0) positive--;
      }
      // A wholly zero-volume window is undefined, even after floating-point
      // subtraction leaves an arithmetic residue from earlier positive volumes.
      if (!positive) weighted = volume = 0;
      return count >= 20 && volume > 0 ? { vwap: weighted / volume } : {};
    }
    const currentDay = Math.floor(b.time / DAY);
    if (count === 1 || day !== currentDay) {
      day = currentDay;
      // An incomplete session does not establish the whole day's volume-weighted price.
      complete = b.time % DAY === 0;
      weighted = volume = 0;
    }
    if (!complete) return {};
    weighted += typical(b) * b.volume;
    volume += b.volume;
    return volume > 0 ? { vwap: weighted / volume } : {};
  };
}

function atrLine(bars) {
  let atr = 0;
  return (i, count) => {
    const b = bars[i];
    const previous = count === 1 ? null : bars[i - 1].close;
    const range = previous === null
      ? b.high - b.low : Math.max(b.high, previous) - Math.min(b.low, previous);
    if (count === 1) atr = 0;
    if (count <= 14) {
      atr += range;
      if (count === 14) atr /= 14;
    } else {
      // Wilder's smoothing, with the first 14 true ranges as the initial SMA.
      atr += (range - atr) / 14;
    }
    return count >= 14 ? { atr } : {};
  };
}

function obvLines(bars) {
  let obv = 0, sum = 0;
  const history = new Array(20);
  return (i, count) => {
    const b = bars[i];
    if (count === 1) obv = sum = 0;
    else obv += Math.sign(b.close - bars[i - 1].close) * b.volume;
    const slot = (count - 1) % 20;
    if (count > 20) sum -= history[slot];
    history[slot] = obv;
    sum += obv;
    return count >= 20 ? { obv, obvMa20: sum / 20 } : { obv };
  };
}

/**
 * Input: time-ordered OHLCV bars with opening timestamps in Unix seconds.
 * Output: Map keyed by timestamp; each row only has fully seeded, usable indicator values.
 * Each call handles exactly one requested family. Lookups are constant-time.
 */
export function computeIndicator(type, bars, seconds) {
  let next;
  switch (type) {
    case 'ma': next = averageLines(bars, false); break;
    case 'ema': next = averageLines(bars, true); break;
    case 'boll': next = (i, count) => count >= BOLL_LENGTH ? bollingerAt(bars, i) : {}; break;
    case 'vwap': next = vwapLine(bars, seconds); break;
    case 'atr': next = atrLine(bars); break;
    case 'obv': next = obvLines(bars); break;
    default: throw new RangeError('Unknown chart indicator: ' + type);
  }
  const readings = new Map();
  const usable = type === 'boll' ? validBar : knownCandle;
  let count = 0;
  for (let i = 0; i < bars.length; i++) {
    const b = bars[i];
    if (!usable(b)) {
      count = 0;
      continue;
    }
    if (b.time - bars[i - 1]?.time !== seconds) count = 0;
    const row = next(i, ++count);
    if (Object.keys(row).length) readings.set(b.time, row);
  }
  return readings;
}

// The server's existing closed-bar momentum uses the 16 hidden pre-roll candles.
// Re-seeding these recursive indicators with only displayed candles would disagree with
// confirmed Chan evidence. Adapt the authoritative values already in the response.
// The optional live MACD point is display-only and never enters result.macd.
export function publishedIndicator(type, result) {
  let source, keys, offset = 1;
  switch (type) {
    case 'adx':
    case 'squeeze':
    case 'bottom':
      return new Map((result.technical_indicators ?? [])
        .filter(row => Number.isFinite(row.time) && row.time < result.closed_through)
        .map(row => [row.time, row]));
    case 'macd': source = result.macd; keys = ['dif', 'dea', 'hist']; break;
    case 'kdj': source = result.oscillators; keys = ['k', 'd', 'j']; break;
    case 'rsi': source = result.oscillators; keys = ['rsi']; offset = 4; break;
    default: throw new RangeError('Unknown published chart indicator: ' + type);
  }
  const readings = new Map();
  for (const values of source ?? []) {
    const row = {};
    for (let i = 0; i < keys.length; i++) {
      const value = values[offset + i];
      if (Number.isFinite(value)) row[keys[i]] = value;
    }
    if (Object.keys(row).length) readings.set(values[0], row);
  }
  if (type === 'macd') {
    const point = result.macd_preview;
    // Reject stale/invalid previews; never overwrite a confirmed point or reuse a prior bar.
    if (Array.isArray(point) && point.length === 4 && point.every(Number.isFinite) &&
        point[0] === result.closed_through && point[0] === result.candles?.at(-1)?.[0] &&
        !readings.has(point[0])) {
      readings.set(point[0], { dif: point[1], dea: point[2], hist: point[3] });
    }
  }
  return readings;
}
