// Drive the actual chart functions from local OHLCV, with no simulated orders.
import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import {
  bollingerStudy, directionMatches, modeAlerts, pivotKey, review,
} from '../freqtrade/rpc/api_server/ui/swing-alerts/signals.js';

const { rows, seconds, chart, detail } = JSON.parse(readFileSync(0, 'utf8'));
const bars = rows.map(([time, open, high, low, close, volume]) => ({ time, open, high, low, close, volume }));
const through = bars.at(-1).time + seconds;
const positions = new Map(bars.map((b, i) => [b.time, i]));
const study = bollingerStudy(bars, through, seconds);
const old = modeAlerts({ ...chart, closed_through: through }, 'important').filter(s => s.stage === 'local');
const turns = new Map(study.alerts.map(s => [pivotKey(s), s]));
const original = new Map(old.map(s => [pivotKey(s), s]));
const verified = new Set();
const output = [];

// Replay the high/low reached so far every five minutes, including warnings that
// never became turns. The first qualifying close bounds the time, not a fill.
function firstSeen(i, signal) {
  const bar = bars[i];
  const start = (bar.time - detail.start) / 300;
  const partial = { ...bar, high: bar.open, low: bar.open, volume: 0 };
  const window = [...bars.slice(Math.max(0, i - 30), i), partial];
  let first = null, extreme = null;
  for (let j = 0; j < seconds / 300; j++) {
    const [high, low, close, volume] = detail.rows[start + j];
    partial.high = Math.max(partial.high, high);
    partial.low = Math.min(partial.low, low);
    partial.close = close;
    partial.volume += volume;
    const at = bar.time + (j + 1) * 300;
    if ((signal.side === 'top' ? high : low) === signal.extreme) extreme ??= at;
    if (first == null) {
      const hits = bollingerStudy(window, bar.time, seconds).live;
      if (hits.some(s => pivotKey(s) === pivotKey(signal))) first = at;
    }
  }
  assert.ok(first != null && extreme != null);
  // Only after detection, measure from this 5m close to the same time the next day.
  const idx = (first - detail.start) / 300 - 1;
  const first_price = detail.rows[idx][2];
  const later = detail.rows[idx + 86400 / 300]?.[2];
  return {
    first, first_price, extreme_at: extreme, price_24h: later ?? null,
    first_direction_24h: later == null ? null : directionMatches(signal, later - first_price),
  };
}

for (const [kind, events] of [['fractal', old], ['band', study.alerts], ['risk', study.warnings]]) {
  for (const s of events) {
    const i = positions.get(s.time);
    const { intact, change } = review(s, bars.slice(i, i + 7), through);
    if (kind !== 'fractal' && !verified.has(i)) {
      const prefix = bollingerStudy(bars.slice(Math.max(i - 32, 0), i + 1), s.closed_at, seconds);
      for (const key of ['alerts', 'warnings']) {
        assert.deepEqual(prefix[key].filter(a => a.time === s.time),
          study[key].filter(a => a.time === s.time));
      }
      verified.add(i);
    }
    const turn = turns.get(pivotKey(s));
    output.push({
      kind, side: s.side, pivot: s.pivot_time, closed_at: s.closed_at, extreme: s.extreme,
      price: s.price, delay: s.delay_bars ?? null, level: s.level ?? null,
      intact, direction: change == null ? null : directionMatches(s, change),
      turn_at: turn?.closed_at ?? null, original_at: original.get(pivotKey(s))?.closed_at ?? null,
      ...(kind === 'risk' && detail ? firstSeen(i, s) : {}),
    });
  }
}
process.stdout.write(JSON.stringify({ output, verified: verified.size }));
