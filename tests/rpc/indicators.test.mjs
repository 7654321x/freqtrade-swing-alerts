import test from 'node:test';
import assert from 'node:assert/strict';
import { computeIndicator, publishedIndicator, bollingerAt } from '../../freqtrade/rpc/api_server/ui/swing-alerts/indicators.js';

function bars(prices, seconds = 300, start = 0) {
  return prices.map((close, i) => ({
    time: start + i * seconds, open: close, high: close + 1, low: close - 1, close, volume: 1 + i % 7,
  }));
}

const points = n => Array.from({ length: n }, (_, i) => 100 + (i % 11) * 0.7 + i * .1);
const near = (actual, expected) => assert.ok(Math.abs(actual - expected) < 1e-8,
  `${actual} != ${expected}`);
const mean = v => v.reduce((a, b) => a + b, 0) / v.length;
const at = (map, rows, i) => map.get(rows[i].time);

test('the new published studies share confirmed timestamps and reject a forming candle', () => {
  const result = {
    closed_through: 600,
    technical_indicators: [
      {time: 300, adx: 26, squeeze_state: 'compressed', bollinger_percent_b: -0.2},
      {time: 600, adx: 82, squeeze_state: 'released', bollinger_percent_b: 0.4},
    ],
  };
  for (const study of ['adx', 'squeeze', 'bottom']) {
    assert.deepEqual([...publishedIndicator(study, result)], [[300, result.technical_indicators[0]]]);
    assert.equal(publishedIndicator(study, {closed_through: 600}).size, 0);
  }
});

test('indicator MA5/20/60/200 exactly waits for each period and uses trailing closes', () => {
  const rows = bars(points(300));
  const data = computeIndicator('ma', rows, 300);
  assert.equal(data.has(rows[3].time), false);
  for (const p of [5, 20, 60, 200]) {
    for (let i = 0; i < rows.length; i++) {
      const key = 'ma' + p;
      const value = at(data, rows, i)?.[key];
      if (i + 1 < p) assert.equal(value, undefined);
      else near(value, mean(rows.slice(i + 1 - p, i + 1).map(b => b.close)));
    }
  }
  assert.deepEqual(Object.keys(data.get(rows[199].time)), ['ma5','ma20','ma60','ma200']);
  assert.deepEqual([...computeIndicator('ma', [], 300)], []);
});

test('indicator EMA12/26/50/200 uses initial SMA and causal alpha recurrence', () => {
  const rows = bars(points(300));
  const data = computeIndicator('ema', rows, 300);
  for (const p of [12, 26, 50, 200]) {
    const alpha = 2 / (p + 1);
    const key = 'ema' + p;
    const seed = mean(rows.slice(0, p).map(b => b.close));
    assert.equal(at(data, rows, p - 2)?.[key], undefined);
    // Expanded weighted sum is independent of recursive implementation.
    for (let i = p - 1; i < rows.length; i++) {
      const tail = rows.slice(p, i + 1);
      const expected = seed * (1 - alpha) ** tail.length
        + tail.reduce((sum, b, k) => sum + b.close * alpha * (1 - alpha) ** (tail.length - k - 1), 0);
      near(at(data, rows, i)[key], expected);
    }
  }
});

test('indicator BOLL20/2 uses population deviation (including zero-width non-integer prices)', () => {
  const rows = bars(points(100));
  const map = computeIndicator('boll', rows, 300);
  assert.equal(map.has(rows[18].time), false);
  for (let i = 19; i < rows.length; i++) {
    const q = rows.slice(i - 19, i + 1).map(b => b.close);
    const mid = mean(q), width = 2 * Math.sqrt(mean(q.map(p => (p - mid) ** 2)));
    const line = at(map, rows, i);
    near(line.mid, mid); near(line.upper, mid + width); near(line.lower, mid - width);
    assert.deepEqual(line, bollingerAt(rows, i));
  }
  const flat = bars(Array(20).fill(153.13));
  assert.deepEqual(at(computeIndicator('boll', flat, 300), flat, 19), {
    mid:153.13, upper:153.13, lower:153.13,
  });
});

test('indicator session VWAP resets at UTC midnight; daily view rolls 20 volume-weighted bars', () => {
  // Use skewed OHLC and unequal volumes to distinguish typical price weighting from close/SMA.
  const rows = bars([100, 130, 140], 3600, 0);
  rows[0].high = 108; rows[1].low = 110;
  const map = computeIndicator('vwap', rows, 3600);
  near(at(map, rows, 0).vwap, 307 / 3);
  near(at(map, rows, 1).vwap, (307/3 + 2 * 371/3) / 3);
  const spans = bars(points(73), 3600, 0);
  const sessions = computeIndicator('vwap', spans, 3600);
  for (let i = 0; i < spans.length; i++) {
    const s = spans.slice(i - i % 24, i + 1);
    near(at(sessions, spans, i).vwap, s.reduce((sum, b) => sum + b.close * b.volume, 0)
      / s.reduce((sum, b) => sum + b.volume, 0));
  }
  const daily = bars(points(31), 86400);
  const rolling = computeIndicator('vwap', daily, 86400);
  assert.equal(rolling.has(daily[18].time), false);
  for (let i = 19; i < daily.length; i++) {
    const s = daily.slice(i - 19, i + 1);
    near(at(rolling, daily, i).vwap, s.reduce((sum, b) => sum + b.close * b.volume, 0)
      / s.reduce((sum, b) => sum + b.volume, 0));
  }
});

test('indicator VWAP does not label a partial UTC session as a complete one', () => {
  const rows = bars(points(48), 3600, 12 * 3600);
  rows[17].volume = 0;
  const map = computeIndicator('vwap', rows, 3600);
  assert.equal(at(map, rows, 0), undefined);
  assert.equal(at(map, rows, 11), undefined);
  near(at(map, rows, 12).vwap, rows[12].close);
  assert.ok(at(map, rows, 16));
  assert.equal(at(map, rows, 17).vwap, at(map, rows, 16).vwap);
  const day = rows.slice(12, 36);
  near(at(map, rows, 35).vwap, day.reduce((sum, b) => sum + b.close * b.volume, 0)
    / day.reduce((sum, b) => sum + b.volume, 0));
  near(at(map, rows, 36).vwap, rows[36].close);
  const missing = rows.filter((b, i) => i !== 13);
  const map2 = computeIndicator('vwap', missing, 3600);
  assert.ok(map2.has(rows[12].time));
  assert.equal(map2.has(rows[14].time), false);
  assert.ok(map2.has(rows[36].time));
});

test('indicator ATR14 includes preceding close and smooths by Wilder, not trailing SMA', () => {
  const rows = bars([...Array(14).fill(100), 118, 118, 118, 91]);
  rows[15].low = 110;
  const map = computeIndicator('atr', rows, 300);
  assert.equal(at(map, rows, 12), undefined);
  near(at(map, rows, 13).atr, 2);
  // At 14th index range = max(119,100) - min(117,100) = 19.
  near(at(map, rows, 14).atr, (13 * 2 + 19) / 14);
  near(at(map, rows, 15).atr, ((13 * 2 + 19) / 14 * 13 + 9) / 14);
  let expected = 2;
  for (let i = 14; i < rows.length; i++) {
    const b = rows[i], c = rows[i-1].close;
    expected = (expected * 13 + Math.max(b.high - b.low, Math.abs(b.high-c), Math.abs(b.low-c))) / 14;
    near(at(map, rows, i).atr, expected);
  }
});

test('indicator OBV follows rise, fall and equal close, and moving-average boundary', () => {
  const rows = bars([100, 102, 102, 101, ...points(25)]);
  const data = computeIndicator('obv', rows, 300);
  assert.deepEqual(rows.slice(0,4).map(b => data.get(b.time).obv), [0, 2, 2, -2]);
  const direct = rows.map((_, i) => rows.slice(1, i + 1).reduce((sum, b, j) =>
    sum + (b.close > rows[j].close ? b.volume : b.close < rows[j].close ? -b.volume : 0), 0));
  for (let i = 0; i < rows.length; i++) {
    assert.equal(at(data, rows, i).obv, direct[i]);
    if (i < 19) assert.equal(at(data, rows, i).obvMa20, undefined);
    else near(at(data, rows, i).obvMa20, mean(direct.slice(i - 19, i + 1)));
  }
});

test('indicator calculations restart on missing or malformed candles without rewriting history', () => {
  // Entire row maps after the disruption equal a genuinely fresh input run.
  for (const [type, seconds] of [['ma',300],['ema',300],['boll',300],['atr',300],['obv',300],['vwap',86400]]) {
    const rows = bars(points(500), seconds);
    const before = computeIndicator(type,rows,seconds);
    for (const variant of [
      rows.filter((_,i) => i !== 240),
      rows.map((b,i) => i === 240 ? null : b),
      rows.map((b,i) => i === 240 ? {...b,volume:null} : b),
      rows.map((b,i) => i === 240 ? {...b,volume:-1} : b),
      rows.map((b,i) => i === 240 ? {...b,high:b.close-1} : b),
      ...(type === 'boll' ? [rows.map((b,i) => i === 240 ? {...b,volume:0} : b)] : []),
    ]) {
      const result = computeIndicator(type,variant,seconds);
      assert.equal(result.has(rows[240].time), false);
      assert.deepEqual([...result].filter(([t]) => t < rows[240].time),
        [...before].filter(([t])=>t<rows[240].time));
      assert.deepEqual([...result].filter(([t]) => t > rows[240].time),
        [...computeIndicator(type,rows.slice(241),seconds)]);
    }
  }
});

test('known zero volume preserves MA, EMA, ATR and OBV continuity but not legacy Bollinger', () => {
  const full = bars(points(300));
  const emptyTrade = full.map((b, i) => i >= 100 && i < 120 ? {...b, volume:0} : b);
  for (const type of ['ma','ema','atr']) {
    assert.deepEqual(computeIndicator(type,emptyTrade,300), computeIndicator(type,full,300));
  }
  const obv = computeIndicator('obv',emptyTrade,300);
  for (let i=100;i<120;i++) {
    assert.equal(at(obv,emptyTrade,i).obv, at(obv,emptyTrade,99).obv);
    assert.ok(Number.isFinite(at(obv,emptyTrade,i).obvMa20));
  }
  const b = emptyTrade[120], previous = emptyTrade[119];
  near(at(obv,emptyTrade,120).obv, at(obv,emptyTrade,119).obv + Math.sign(b.close-previous.close)*b.volume);
  const bands = computeIndicator('boll',emptyTrade,300);
  assert.equal(at(bands,emptyTrade,99).mid, at(computeIndicator('boll',full,300),full,99).mid);
  assert.equal(at(bands,emptyTrade,100), undefined);
  assert.equal(at(bands,emptyTrade,138), undefined);
  assert.ok(at(bands,emptyTrade,139));
});

test('zero-volume VWAP adds zero weight and is undefined only when all elapsed weights are zero', () => {
  const row = bars([100,104,110,120,130,140],3600);
  [0,0,2,0,3,0].forEach((v,i) => row[i].volume=v);
  const map = computeIndicator('vwap',row,3600);
  assert.equal(at(map,row,0),undefined);
  assert.equal(at(map,row,1),undefined);
  near(at(map,row,2).vwap,110);
  near(at(map,row,3).vwap,110);
  near(at(map,row,4).vwap,(2*110+3*130)/5);
  near(at(map,row,5).vwap,(2*110+3*130)/5);
  const daily = bars(points(48),86400);
  daily.forEach(b => b.volume=0);
  // Deliberately use decimal volume, which can leave a nonzero residual after
  // the last positive-weight candle leaves a rolling sum.
  daily[0].volume=.1; daily[1].volume=.2; daily[40].volume=.7;
  const rolling=computeIndicator('vwap',daily,86400);
  for (let i=0;i<daily.length;i++) {
    if (i<19) {
      assert.equal(at(rolling,daily,i),undefined);
      continue;
    }
    const window=daily.slice(i-19,i+1);
    const volume=window.reduce((sum,b) => sum+b.volume,0);
    if (!volume) assert.equal(at(rolling,daily,i),undefined);
    else near(at(rolling,daily,i).vwap,window.reduce((sum,b) => sum+b.volume*b.close,0)/volume);
  }
});

test('indicator maps preserve prior closed server momentum instead of inventing missing pre-roll', () => {
  const data = { macd:[[9600,.1234,0,-2.2],[9900,1,2,0]], oscillators:[[4800,45,46,43,49],[5100,40,41,38,0]] };
  assert.deepEqual([...publishedIndicator('macd',data)], [[9600,{dif:.1234,dea:0,hist:-2.2}],[9900,{dif:1,dea:2,hist:0}]]);
  assert.deepEqual([...publishedIndicator('kdj',data)], [[4800,{k:45,d:46,j:43}],[5100,{k:40,d:41,j:38}]]);
  assert.deepEqual([...publishedIndicator('rsi',data)], [[4800,{rsi:49}],[5100,{rsi:0}]]);
  assert.equal(publishedIndicator('macd', data).get(10200),undefined);
});

test('indicator linear pre-calculation and Map hover independent of bar-window length', () => {
  function measure(type, n) {
    let reads = 0;
    const raw = bars(points(n),300);
    const tracked = new Proxy(raw, {
      get(target,key) {
        if (/^\d+$/.test(String(key))) reads++;
        return Reflect.get(target,key);
      },
    });
    const map = computeIndicator(type,tracked,300);
    const initial = reads;
    for (let i = 0; i < 1000; i++) map.get(raw[n-1].time);
    assert.equal(reads,initial);
    return reads;
  }
  for (const type of ['ma','ema','boll','vwap','atr','obv']) {
    const one = measure(type,1000), two = measure(type,2000);
    assert.ok(one > 0 && two < one * 2.5, type + ': ' + one + ' -> ' + two);
  }
});

test('MACD preview is a single ephemeral current-candle point with immutable confirmed values', () => {
  const closed = [[1798117200,1.20913419,.16056358,1.04857061],[1798117500,1.20025814,.36850249,.83175565]];
  const current=1798117800;
  const data={macd:closed,closed_through:current,seconds:300,candles:[[current,1567.72,1570,1566,1567.82,10]],
    macd_preview:[current,1.18760301,.53232259,.65528042],oscillators:[[1798117500,1,2,3,4]]};
  const base=JSON.stringify(data.macd);
  assert.deepEqual(publishedIndicator('macd',data).get(current),{dif:1.18760301,dea:.53232259,hist:.65528042});
  assert.deepEqual(publishedIndicator('macd',data).get(current-300),{dif:1.20025814,dea:.36850249,hist:.83175565});
  assert.equal(publishedIndicator('kdj',data).has(current),false);
  assert.equal(publishedIndicator('rsi',data).has(current),false);
  const updated={...data,macd_preview:[current,1.24503891,.54380977,.70122914]};
  assert.deepEqual(publishedIndicator('macd',updated).get(current),{dif:1.24503891,dea:.54380977,hist:.70122914});
  assert.equal(JSON.stringify(data.macd),base);
  for (const bad of [null,undefined,[current-300,1,2,3],[current+300,1,2,3],[current,1,null,3],[current,1,2,Infinity]]) {
    assert.equal(publishedIndicator('macd',{...data,macd_preview:bad}).has(current),false);
  }
  assert.equal(publishedIndicator('macd',{...data,candles:[[current-300]]}).has(current),false);
  const next={...data,closed_through:current+300,candles:[[current+300]],
    macd:[...closed,[current,1.2,.54,.66]],macd_preview:[current+300,1.3,.7,.6]};
  assert.deepEqual(publishedIndicator('macd',next).get(current),{dif:1.2,dea:.54,hist:.66});
  assert.deepEqual(publishedIndicator('macd',next).get(current+300),{dif:1.3,dea:.7,hist:.6});
});
