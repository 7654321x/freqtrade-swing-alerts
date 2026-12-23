import { CandlestickSeries, HistogramSeries, LineSeries, LineStyle, createChart } from './chart.mjs';
import {
  chartView, drawQuantOverlay, quantSummary, areaText, chanSummary, activePullback, chanBadges, chaseText,
  alertOverlay, chanMarkers, chanOverlay, chartLabel, followUp, freshCloses, heading, modeAlerts,
  labelPrice, liveMove, macdColor, markersAt, markerTime, newChanFractals, pattern, pendingAlert,
  divergencePoints, duration, filterSignals, icon, isStructure, keyOf, momentumNote, pollDelay, review,
  shortSummary, studyPane, studyPoints, summarize, tone, views,
  factorText, regimeBreakdown, researchRow, bollingerStudy, freshBandRisks, pivotKey, warningOutcome,
} from './signals.js?view=chan-structure';
import { localLogin } from './session.js';

const byId = id => document.getElementById(id);
const symbol = byId('symbol');
const login = byId('login');
const connection = byId('connection');
const embedded = window.frameElement?.id === 'ft-swing-viewer';
const timeOptions = {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
};
const formatter = new Intl.DateTimeFormat('zh-CN', timeOptions);
const seenFormatter = new Intl.DateTimeFormat('zh-CN', { ...timeOptions, second: '2-digit' });
const stamp = t => formatter.format(t * 1000);
const volume = new Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 2 });
const price = n => n.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const up = '#009879';
const down = '#df4561';
const chart = createChart(byId('chart'), {
  autoSize: true,
  layout: { textColor: '#687b87', fontSize: 12, attributionLogo: true },
  grid: { vertLines: { color: '#f0f3f5' }, horzLines: { color: '#e9eef0' } },
  rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.16, bottom: 0.28 } },
  timeScale: {
    timeVisible: true, secondsVisible: false, borderColor: '#e4ecef', minBarSpacing: 0.7,
    lockVisibleTimeRangeOnResize: true,
    tickMarkFormatter: (t, type) => type >= 3 ? stamp(t).slice(-5) : stamp(t).slice(0, 5),
  },
  localization: { timeFormatter: stamp },
});
const bandSeries = [
  ['upper', '上轨', '#bf516b'], ['mid', '中轨', '#506eab'], ['lower', '下轨', '#078975'],
].map(([key, label, color]) => ({
  key, label, color, series: chart.addSeries(LineSeries, {
    color: color + 'bb', lineWidth: 1.25, lineStyle: key === 'mid' ? LineStyle.Dashed : LineStyle.Solid,
    priceLineVisible: false, lastValueVisible: false, crosshairMarkerRadius: 2,
  }),
}));
const candles = chart.addSeries(CandlestickSeries, {
  upColor: up, downColor: down, wickUpColor: up, wickDownColor: down, borderVisible: false,
  priceFormat: { type: 'custom', formatter: price, minMove: 0.01 },
});
const volumes = chart.addSeries(HistogramSeries, {
  priceScaleId: 'volume', priceFormat: { type: 'volume' }, priceLineVisible: false,
  lastValueVisible: false,
});
volumes.priceScale().applyOptions({ scaleMargins: { top: 0.86, bottom: 0 } });
let badgeBounds = [];
const draw = alertOverlay(chart, candles, price, stamp, () => badgeBounds, (ctx, size) => {
  hits = drawQuantOverlay(ctx, reviewing() ? data?.quant_overlay : null,
    t => chart.timeScale().timeToCoordinate(t), p => candles.priceToCoordinate(p), size, quantLayers, tradeId);
});
const levelRail = element('div', '', 'level-rail');
byId('chart').append(levelRail);
let lastLevels = '';
const badgeLayer = element('div', '', 'chan-badges');
byId('chart').append(badgeLayer);
let lastBadges = '';
const drawChan = chanOverlay(chart, candles, price, rows => {
  const signature = JSON.stringify(rows);
  if (signature === lastLevels) return;
  lastLevels = signature;
  levelRail.replaceChildren(...rows.map(row => {
    const tag = element('span', row.text);
    tag.classList.toggle('merged', row.text.includes(' / '));
    tag.style.top = row.center + 'px';
    tag.style.color = row.color;
    return tag;
  }));
}, (badges, bounds) => {
  badgeBounds = bounds;
  const signature = JSON.stringify(badges);
  if (signature === lastBadges) return;
  lastBadges = signature;
  const makeBadge = b => {
    const tag = element('span', b.text, (b.early ? 'early ' : '') + (b.sell ? 'sell' : 'buy'));
    tag.title = b.title;
    tag.style.left = b.left + 'px';
    tag.style.top = b.top + 'px';
    return tag;
  };
  badgeLayer.replaceChildren(...badges.nested.map(makeBadge));
  if (badges.early) badgeLayer.append(makeBadge(badges.early));
});
let inChan = new URLSearchParams(location.search).get('view') === 'chan';
const chanLayers = { advance:true, strokes: true, zones: true, confirm: true, all: false, levels: true, points: true, power: false };
let chanView = 'focus', tradeId = null, hits = [];
const reviewing = () => inChan && chanView === 'quant';
const quantLayers = {trades:true, vetoed:true, tradeLevels:true, background:false};
const tip = element('div', '', 'quant-tip');
tip.hidden = true;
byId('chart').append(tip);
const currentView = () => chartView(data, chanView, chanLayers.all);
const chanSeen = new Map();
let chanPane = 'off';
let chanSide = 'all';
const chartDescription = byId('chart').getAttribute('aria-label');
const guideOptions = {
  color: '#6639a5', lineWidth: 2, lineStyle: LineStyle.Dashed, pointMarkersVisible: true,
  pointMarkersRadius: 3, priceLineVisible: false, lastValueVisible: false,
  crosshairMarkerVisible: false, autoscaleInfoProvider: () => null,
};
const priceGuide = chart.addSeries(LineSeries, { ...guideOptions });
let kGuide;
let data;
let bars = [];
let timeframe = '4h';
let view = 1;
let stage = 'all';
let side = 'all';
let mode = byId('modes').querySelector('[aria-pressed="true"]').dataset.mode;
let mode4h = mode;
let method = 'boll';
let showBands = true, warnLive = true;
const signalMode = () => inChan ? 'price' : mode === 'important' ? method : mode;
const currentPane = () => inChan ? chanPane : studyPane(mode, pane);
const watching = () => signalMode() === 'boll' && warnLive;
// Only actual notices from this market in this open viewer. Never infer a
// historical intrabar time from a completed candle.
const observed = new Map();
let pane;
let activePane = 'off';
let studies = [];
let readings = new Map();
let macdReadings = new Map();
const indicators = [
  ['K', '#1569b0'], ['D', '#b65c08'], ['J', '#8547ba'], ['RSI', '#007c66'],
];
const macdIndicators = [['DIF', '#1569b0'], ['DEA', '#c2610d'], ['柱', null]];
const layouts = {
  kdj: { indexes: [0, 1, 2], levels: [20, 80] },
  rsi: { indexes: [3], levels: [30, 50, 70] },
  // Add columns first so both lines stay visible over the histogram.
  macd: { indexes: [2, 0, 1], levels: [0] },
};
let selected;
let currentRequest;
let access;
let refreshToken;
let audio;
let desktop = false;
let timer;
let hover;
let sharedLogin = null;
let live = false;
let locateShort = false;
const shortSnapshots = new Map();
const shortErrors = new Map();
const shortTiles = new Map();

function tellHost(type, details = {}) {
  if (embedded) window.parent.postMessage({ type: 'swing:' + type, ...details }, location.origin);
}

function syncLogin() {
  if (!embedded) return false;
  const next = localLogin(window, location.origin);
  if (next?.id === sharedLogin?.id && next?.access === sharedLogin?.access &&
      next?.refresh === sharedLogin?.refresh) return false;
  sharedLogin = next;
  access = next?.access;
  refreshToken = next?.refresh;
  login.hidden = true;
  return true;
}

if (embedded) {
  document.body.classList.add('embedded');
  byId('minimize').hidden = byId('stop').hidden = false;
  byId('minimize').onclick = () => tellHost('minimize');
  byId('stop').onclick = () => tellHost('stop');
  window.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !event.defaultPrevented) tellHost('minimize');
  });
  window.addEventListener('message', event => {
    if (event.source === window.parent && event.origin === location.origin &&
        event.data?.type === 'swing:expand' && !byId('refresh').disabled) refresh();
  });
  window.addEventListener('storage', () => {
    if (syncLogin()) refresh();
  });
}

function element(tag, text, className = '') {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

for (const tab of [...byId('intervals').querySelectorAll('button')].reverse()) {
  const tf = tab.dataset.tf;
  const button = element('button', '');
  const label = element('b', tab.textContent);
  const state = element('span', '加载中');
  label.append(state);
  const line = element('small', '');
  button.append(label, line);
  button.dataset.shortTf = tf;
  button.onclick = () => {
    if (!inChan) return chooseShort(tf);
    if (tf === timeframe) return byId('latest').click();
    byId('intervals').querySelector('[data-tf="' + tf + '"]').click();
  };
  byId('short-grid').append(button);
  shortTiles.set(tf, { button, state, line, title: tab.textContent });
}

function shortGrid(now) {
  let available = 0, current = 0;
  for (const [tf, { button, state, line }] of shortTiles) {
    const item = (inChan ? chanSummary : shortSummary)(shortSnapshots.get(tf), symbol.value, tf, now);
    const problem = shortErrors.get(tf);
    button.setAttribute('aria-pressed', String((inChan || mode === 'short') && tf === timeframe));
    button.dataset.current = String(item?.age === 0);
    button.dataset.error = String(!!problem);
    button.title = problem || '查看 ' + tf + (inChan ? ' 缠论结构' : ' 顶空信号') + ' · 北京时间 · 仅看盘';
    if (!item) {
      state.textContent = problem ? '未更新' : '加载中';
      line.textContent = problem ? '等待重试' : '核对收盘中';
      continue;
    }
    available++;
    if (item.age === 0) current++;
    if (inChan) {
      state.textContent = item.position;
      const p = item.latest;
      if (p) {
        const tag = element('span', p.kind + ' ' + price(p.extreme));
        tag.dataset.side = p.side;
        line.replaceChildren(tag, element('span', stamp(p.confirmed_at)));
        button.title = tf + ' · ' + p.kind + ' · ' + stamp(p.confirmed_at) + ' 收盘确认 ' +
          price(p.confirm_price) + ' · 参考失效 ' + price(p.invalidation_price);
      } else line.textContent = '暂无买卖点';
      continue;
    }
    state.textContent = item.age == null ? '暂无顶空' :
      item.age === 0 ? '本根触发' : item.age + ' 根前';
    if (item.latest) {
      line.replaceChildren(element('span', stamp(item.latest.closed_at)),
        element('span', price(item.latest.price)));
    } else line.textContent = '本段未触发';
  }
  byId('short-count').textContent = inChan ? '本根确认 ' + current + ' · 已核对 ' + available + '/5' : available === shortTiles.size ?
    '本根触发 ' + current + ' / ' + available + ' · 北京' : '已核对 ' + available + ' / ' + shortTiles.size;
}

// The main chart already has its full history. Fetch other intervals only on a
// new close, with the same session, abort signal and symbol as the chart.
function refreshShorts(now, signal) {
  for (const tf of shortTiles.keys()) {
    if (tf === timeframe || shortSummary(shortSnapshots.get(tf), symbol.value, tf, now)) continue;
    getData(signal, tf, true).then(result => {
      if (signal.aborted || result.symbol !== symbol.value) return;
      shortSnapshots.set(tf, result);
      shortErrors.delete(tf);
      shortGrid(Math.max(result.as_of, now));
    }).catch(e => {
      if (signal.aborted) return;
      shortSnapshots.delete(tf);
      shortErrors.set(tf, e.message);
      shortGrid(now);
    });
  }
  shortGrid(now);
}

let labVariant = 'base';
const isoDay = seconds => new Date(seconds * 1000).toISOString().slice(0, 10);
function renderLab() {
  const report = data?.research;
  const ok = report?.state === 'ok';
  byId('lab-market').textContent = symbol.value.slice(0, -4) + ' / USDT';
  byId('lab-body').hidden = !ok;
  byId('lab-rows').replaceChildren();
  byId('lab-regimes').replaceChildren();
  if (!ok) {
    byId('lab-head').textContent = !data ? '正在读取历史对照' :
      report?.state === 'uncovered' ? '该合约暂无历史回测' : '历史对照不可用，行情和标记不受影响';
    return;
  }
  const period = report.periods[timeframe];
  const active = period.returns[labVariant];
  const title = shortTiles.get(timeframe).title;
  const name = labVariant === 'base' ? '全部顶空' : '跳过上涨中';
  const verdict = active.n < 30 ? '样本不足 30 笔' : '胜率 ' + active.win_pct.toFixed(1) + '%';
  byId('lab-head').textContent = title + ' · ' + name + ' · ' + active.n +
    ' 笔 · ' + verdict + '　' + (byId('lab').open ? '收起对照' : '展开五周期对照');
  byId('lab-period').textContent = '历史测试 · ' + isoDay(report.from) + ' 至 ' +
    isoDay(report.cutoff - 1) + ' UTC · 仅看盘';
  for (const [tf, tile] of shortTiles) {
    const row = element('tr', '');
    if (tf === timeframe) row.className = 'lab-active';
    const head = element('th', '');
    head.scope = 'row';
    const link = element('button', tile.title);
    link.title = '查看该周期的顶空图表';
    link.onclick = () => chooseShort(tf);
    head.append(link);
    row.append(head);
    for (const value of researchRow(report.periods[tf], labVariant)) {
      const tone = value.startsWith('-') ? 'top' : value.startsWith('+') ? 'bottom' : '';
      row.append(element('td', value, tone));
    }
    byId('lab-rows').append(row);
  }
  byId('lab-regimes').append(
    element('b', title + ' 全部信号 · 6 根后下跌 / 信号数'),
    ...regimeBreakdown(period, labVariant).map(text => element('span', text)),
  );
}
byId('lab').ontoggle = renderLab;

function error(message = '') {
  byId('error').textContent = message;
  byId('error').hidden = !message;
}

function renderBands() {
  for (const { key, series } of bandSeries) {
    series.setData(!inChan && showBands && data ? Array.from(data.boll.lines,
      ([time, row]) => ({ time, value: row[key] })) : []);
  }
}

function renderRisk() {
  const node = byId('risk-levels');
  const levels = data?.boll?.levels;
  const bar = bars.at(-1);
  byId('risk-strip').hidden = signalMode() !== 'boll';
  byId('risk-strip').dataset.active = String(!!(watching() && live && data?.boll.live.length));
  if (!watching()) node.textContent = '仅保留收盘确认，历史回放仍可查看';
  else if (!data) node.textContent = '正在计算本根预警位';
  else if (!live) node.textContent = '行情未更新，盘中预警暂停';
  else if (!levels) node.textContent = '等待连续有效行情，暂不提醒';
  else {
    const fields = ['top', 'bottom'].map(key => {
      const top = key === 'top';
      const hit = data.boll.live.some(s => s.side === key);
      const distance = 100 * (levels[key] / bar.close - 1);
      const passed = top ? bar.high >= levels.top && bar.high > levels.high :
        bar.low <= levels.bottom && bar.low < levels.low;
      const notice = observed.get(pivotKey({ side: key, pivot_time: bar.time }));
      const state = hit ? (notice ? stamp(notice.at).slice(-5) + ' 已提醒' : '已触发') :
        levels.quiet[key] ? '同向暂停' : passed ? '已触价' :
        (distance >= 0 ? '+' : '') + distance.toFixed(2) + '%';
      const item = element('span', (top ? '上方 ' : '下方 '), hit ? 'risk-hit' : '');
      item.append(element('b', price(levels[key]), key), ' · ' + state);
      return item;
    });
    const status = levels.twoSided ? '双向触及，本根不确认' :
      data.boll.live.length ? '盘中触发，尚未确认' :
      '振幅 ' + price(bar.high - bar.low) + ' / ' + price(1.5 * levels.unit);
    node.replaceChildren(...fields, element('span', status));
  }
}

function readout() {
  const bar = bars.find(b => b.time === hover) ?? bars.at(-1);
  if (!bar) return;
  const band = data.boll.lines.get(bar.time);
  const valuesNode = byId('band-values');
  valuesNode.hidden = !showBands;
  if (band) {
    const values = bandSeries.map(({ key, label, color }) => {
      const text = element('b', label + ' ' + price(band[key]));
      text.style.color = color;
      return text;
    });
    valuesNode.replaceChildren(...values, element('span', bar.time === data.closed_through ? '实时' : '收盘'));
  } else valuesNode.textContent = '需连续 20 根行情';
  const pieces = [
    stamp(bar.time) + (bar.time === data.closed_through ? ' · 未收盘' : ' · 开盘'),
    '开 ' + price(bar.open), '高 ' + price(bar.high), '低 ' + price(bar.low),
    '收 ' + price(bar.close),
  ];
  if (!inChan) pieces.push('量 ' + volume.format(bar.volume));
  byId('readout').replaceChildren(...pieces.map(t => element('span', t)));
  if (activePane === 'off' && (inChan || !isStructure(mode))) {
    byId('values').replaceChildren();
    return;
  }
  const macd = activePane === 'macd';
  const time = Math.min(bar.time, data.closed_through - data.seconds);
  const values = (macd ? macdReadings : readings).get(time);
  if (!values) {
    byId('values').textContent = !macd ? '当前 K 线的连续数据不足' :
      Array.isArray(data.macd) ? 'MACD 需要 34 根连续的已收盘 K 线' : '当前行情服务未提供 MACD 数据';
    return;
  }
  const labels = (macd ? macdIndicators : indicators).flatMap(([name, color], i) => {
    if (inChan && !layouts[activePane].indexes.includes(i)) return [];
    const label = element('b', name + ' ' + values[i].toFixed(macd ? 4 : 1));
    label.style.color = color ?? macdColor(values[i]);
    return label;
  });
  if (macd) labels.unshift(element('span', '12 / 26 / 9'));
  byId('values').replaceChildren(...labels, element('span', stamp(time + data.seconds) + ' 收盘'));
}

function renderStudy() {
  const next = currentPane();
  const macd = next === 'macd';
  if (next !== activePane) {
    if (kGuide) chart.removeSeries(kGuide);
    kGuide = undefined;
    for (const { series } of studies) chart.removeSeries(series);
    studies = [];
    activePane = next;
    if (next !== 'off') {
      const { indexes, levels } = layouts[next];
      studies = indexes.map(i => {
        const histogram = macd && i === 2;
        const options = {
          priceLineVisible: false, lastValueVisible: false,
          priceFormat: { type: 'price', precision: macd ? 4 : 1, minMove: macd ? 0.0001 : 0.1 },
        };
        const series = histogram ? chart.addSeries(HistogramSeries, { ...options, base: 0 }, 1) :
          chart.addSeries(LineSeries, {
            ...options, color: (macd ? macdIndicators : indicators)[i][1],
            lineWidth: 1.5, crosshairMarkerRadius: 3,
          }, 1);
        return { i, series, histogram };
      });
      if (next === 'kdj') kGuide = chart.addSeries(LineSeries, { ...guideOptions }, 1);
      chart.panes()[0].setStretchFactor(macd ? 7 : 3);
      chart.panes()[1].setStretchFactor(macd ? 3 : 1);
      studies[0].series.priceScale().applyOptions({ scaleMargins: { top: 0.1, bottom: 0.1 } });
      for (const level of levels) {
        studies[0].series.createPriceLine({
          price: level, color: macd ? '#8596a2' : '#b4c4cf',
          lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: false,
        });
      }
    }
  }
  for (const { i, series, histogram } of studies) {
    series.setData(studyPoints(macd ? macdReadings : readings, i, histogram));
  }
  drawDivergence();
  readout();
}

function drawDivergence() {
  const show = !inChan && isStructure(mode) && readings.has(selected?.comparison?.time);
  const guide = divergencePoints(show ? selected : null);
  priceGuide.setData(guide.price);
  kGuide?.setData(guide.k);
}

function range(at) {
  if (!bars.length) return;
  const count = Math.min(bars.length, views[timeframe][view][0]);
  const index = bars.findIndex(b => b.time === at);
  const end = index < 0 ? bars.length + 3 : Math.min(bars.length + 3, Math.max(count, index + count / 2));
  chart.timeScale().setVisibleLogicalRange({ from: Math.max(-1, end - count - 4), to: end });
}

function visibleAlerts() {
  if (reviewing()) return [];
  if (inChan) return chanMarkers(currentView(), chanLayers.all, chanSide, chanLayers.points);
  return filterSignals(data, signalMode(), stage, side);
}

function selectedWarning() {
  if (!watching() || stage !== 'all' || selected?.stage !== 'band' || !selected.delay_bars) return;
  return data.boll.warnings.find(s => pivotKey(s) === pivotKey(selected));
}

function drawAlerts() {
  const alerts = visibleAlerts();
  const shown = inChan ? currentView() : null;
  const layers = reviewing() ? {zones:quantLayers.background, strokes:quantLayers.background} : chanLayers;
  byId('chart').classList.toggle('has-levels', Boolean(inChan && layers.levels &&
    (shown?.chan_price?.key_levels?.length || selected?.point)));
  const latest = inChan && live ? activePullback(data, selected, bars.at(-1)?.close) : null;
  const badges = chanBadges(shown, layers, price, stamp, live);
  drawChan(shown?.chan_price, layers, selected?.point, latest, badges,
    new Map(bars.map(b => [b.time,b])));
  showConfirmation(selected, latest);
  if (inChan) {
    byId('preview').hidden = true;
    draw(bars, alerts, keyOf(selected), chanLayers.confirm);
    return;
  }
  renderRisk();
  const prior = selectedWarning();
  if (prior) {
    const index = alerts.findIndex(s => keyOf(s) === keyOf(selected));
    if (index >= 0) {
      // Keep the arrows at their true times, with the two captions on opposite sides.
      alerts[index] = { ...selected, labelSide: 1 };
      alerts.push({ ...prior, labelSide: -1 });
    }
  }
  if (watching() && live && data && ['all', 'risk'].includes(stage)) {
    alerts.push(...data.boll.live.filter(s => side === 'all' || side === s.side));
  }
  const candidate = live ? pendingAlert(data, mode) : null;
  const show = candidate && (side === 'all' || candidate.side === side);
  byId('preview').hidden = !show;
  if (show) {
    alerts.push(candidate);
    byId('preview').className = candidate.side;
    byId('preview').textContent = chartLabel(candidate);
  }
  draw(bars, alerts, keyOf(selected));
}

function reportState(fresh = false, reset = false) {
  if (!embedded || !live) return;
  if (inChan) {
    tellHost('state', { text: data.symbol.slice(0, -4) + ' ' + timeframe + ' · 缠论看图', state: '', reset });
    return;
  }
  const pending = (watching() && data.boll.live.at(-1)) || pendingAlert(data, mode);
  const latest = modeAlerts(data, signalMode()).at(-1);
  const coin = data.symbol.slice(0, -4);
  const current = pending && (!fresh || pending.stage === 'risk');
  const label = current ? (pending.twoSided ? '双向触及 · 未收盘' : chartLabel(pending)) :
    latest ? stamp(latest.closed_at) + ' ' + heading(latest) : '监控中 · 暂无预警';
  tellHost('state', {
    text: coin + ' ' + timeframe + ' · ' + label, state: tone(current ? pending : latest), fresh, reset,
  });
}

function updateSummary(alerts) {
  if (!data) return;
  if (inChan) {
    const geom = data.chan_price;
    byId('stats').hidden = byId('quality').hidden = true;
    byId('closed').textContent = stamp(data.closed_through) + ' 收盘 · 缠论仅看图，本页提醒暂停';
    byId('chan-count').textContent = geom ?
      geom.fractals.length + ' 个分型 · ' + geom.strokes.length + ' 笔 · ' + geom.zones.length + ' 个笔中枢' :
      '请重启本地看板以加载缠论数据';
    byId('chan-note').textContent = !geom ? '' :
      (chanLayers.all ? '全部分型' : '精选 A 级买卖点') +
      ' · 当前 ' + alerts.length + ' 条 · 按确认时间排序';
    return;
  }
  const last = modeAlerts(data, signalMode()).at(-1);
  const hasOriginal = data.alerts.at(-1)?.closed_at === data.closed_through;
  const status = last?.closed_at === data.closed_through ? heading(last) :
    mode === 'deep' && hasOriginal ? '收回不足 1 倍 · 未提醒' : '无新预警';
  byId('closed').textContent = stamp(data.closed_through) + ' 收盘 · ' + status;
  const replay = signalMode() === 'boll' && stage === 'risk';
  const justTurns = signalMode() === 'boll' && stage === 'all';
  const sample = justTurns ? alerts.filter(s => s.stage === 'band') : alerts;
  const { total, intact, directional } = summarize(sample, bars, data.closed_through);
  const rate = n => total ? (100 * n / total).toFixed(1) + '%　' + n + '/' + total : '—';
  byId('sample').textContent = stamp(bars[0].time).slice(0, 5) + ' 起 · 满 6 根的' +
    (replay ? '预警' : justTurns ? '布林顶底' : '记录') + ' ' + total + ' 条' +
    (total > 0 && total < 30 ? ' · 样本少' : '');
  byId('shortLabel').textContent = mode === 'short' ? duration(3 * data.seconds) + '内未破前顶' : duration(3 * data.seconds) +
    (side === 'top' ? '内无新高' : side === 'bottom' ? '内无新低' : '内无新高/低');
  byId('longLabel').textContent = duration(6 * data.seconds) + (mode === 'short' ? '后下跌' : '后方向吻合');
  byId('quality').hidden = !isStructure(mode) && mode !== 'short';
  byId('quality').className = mode === 'short' ? 'short' : data.lower_missing ? 'watch' : '';
  byId('quality').textContent = mode === 'short' ?
    (data.research?.state === 'ok' ? '顶空 · 历史对照 · 仅看盘' : '顶空 · 仅看盘') :
    data.lower_timeframe + (data.lower_missing ?
    ' 有 ' + data.lower_missing + ' 组数据不完整，已跳过对应趋势确认' : ' 复核 · 仅看盘');
  byId('shortLabel').parentElement.title = replay ? '同方向、同一根极值的预警，当根或次根收盘确认' :
    '顶后 3 根内没有更高价，或底后 3 根内没有更低价';
  byId('intactRate').textContent = rate(intact);
  byId('directionRate').textContent = rate(directional);
  if (replay) {
    const keys = new Set(data.boll.alerts.map(pivotKey));
    const confirmed = alerts.filter(s => review(s, bars, data.closed_through).change != null &&
      keys.has(pivotKey(s))).length;
    byId('shortLabel').textContent = '当根或次根确认';
    byId('intactRate').textContent = rate(confirmed);
    byId('longLabel').textContent = '收盘起 ' + duration(6 * data.seconds) + '后方向';
  }
  byId('stats').hidden = false;
}

function explainStructure(s) {
  const top = s.side === 'top';
  const location = (top ? '高点 ' : '低点 ') + price(s.extreme);
  const dist = (100 * Math.abs(s.price / s.extreme - 1)).toFixed(2) + '%';
  const origin = stamp(s.pivot_time + data.seconds);
  let reason;
  if (s.stage === 'local') {
    const basis = s.grade === 'strong' ? 'K 值背离' :
      (top ? '高点' : '低点') + '时 K 值 ' + readings.get(s.pivot_time)[0].toFixed(1) +
      (top ? '，K、J 已转降' : '，K、J 已转升');
    reason = '分型确认，' + basis + '。右侧高低点均' + (top ? '下移' : '抬升') + '，已收回极值 K 线中点' +
      '。等待 ' + duration(s.delay_bars * data.seconds) + '，已' + (top ? '回落 ' : '反弹 ') + dist;
  } else {
    reason = stamp(s.break_time + data.seconds) + ' 收盘' + (top ? '跌破 ' : '站上 ') + price(s.level) +
      '，后续回试守住。收盘' + (top ? '低于' : '高于') + '本根内 ' + data.lower_timeframe +
      ' 收盘均价 ' + price(s.lower_mean);
  }
  byId('explanation').textContent = stamp(s.closed_at) + ' 收盘 ' + price(s.price) + ' · ' + reason + '。';
  byId('momentum').textContent = momentumNote(s);
  const ref = s.comparison;
  if (ref) {
    byId('divergence').textContent = (ref.divergence ? (top ? '顶背离' : '底背离') : '未见 K 值背离') +
      '　前次' + (top ? '高' : '低') + '点 ' + stamp(ref.time + data.seconds) + '　价格 ' +
      price(ref.price) + ' → ' + price(s.extreme) + '　K ' +
      ref.previous_k.toFixed(1) + ' → ' + ref.pivot_k.toFixed(1) +
      (ref.divergence && readings.has(ref.time) ? '　紫色虚线连接两个极值' : '');
  }
  const zone = s.zone ? '　重叠区 ' + s.zone.map(price).join(' – ') + '　突破位 ' + price(s.level) :
    '　暂无三段重叠区';
  byId('follow').textContent = origin + ' 收盘的 K 线 · ' + location + zone;
}

function showConfirmation(s, latest) {
  const strip = byId('chan-confirmation');
  strip.hidden = !inChan || s?.stage !== 'fractal' || (!chanLayers.confirm && !s.point && !chanLayers.power);
  if (strip.hidden) {
    strip.replaceChildren();
    return;
  }
  const top = s.side === 'top';
  const move = (100 * Math.abs(s.price / s.extreme - 1)).toFixed(2) + '%';
  strip.replaceChildren(
    element('strong', '✓ ' + chartLabel(s) + '确认 ' + stamp(s.closed_at) + ' 北京时间'),
    element('span', '收盘 ' + price(s.price)),
    element('span', '等待 ' + s.delay_bars + ' 根（' + duration(s.delay_bars * data.seconds) + '）'),
    element('span', chaseText(latest, price) || (top ? '从高点回落 ' : '从低点反弹 ') + move,
      latest?.chase_risk ? 'chase-risk' : ''),
  );
  const leg = data.chan_price.strokes.find(l => l.end === s.pivot_time);
  if (s.point || (leg && chanLayers.power)) {
    const ratio = (s.point ?? leg).area_ratio;
    strip.append(element('span', '力度比 ' + areaText(ratio)));
    if (s.point) strip.append(element('b', '参考失效 ' + price(s.point.invalidation_price)));
  }
  const seen = chanSeen.get(keyOf(s));
  if (seen) strip.append(element('span', '本页首次看到 ' + seenFormatter.format(seen)));
}

function inspect(alert, locate = false) {
  selected = alert;
  byId('evidence').hidden = alert?.stage !== 'short';
  drawDivergence();
  drawAlerts();
  const title = byId('selected');
  title.className = tone(alert);
  title.textContent = alert ? chartLabel(alert) + ' ' + price(labelPrice(alert)) :
    inChan ? '分型详情' : '预警详情';
  for (const id of ['follow', 'momentum', 'divergence']) byId(id).textContent = '';
  byId('review').hidden = true;
  if (!alert) {
    byId('explanation').textContent = inChan ? '当前筛选范围内暂无已确认分型。' : '当前筛选范围内暂无已收盘预警。';
    return;
  }
  for (const btn of byId('history').querySelectorAll('button')) {
    btn.setAttribute('aria-current', String(btn.dataset.key === keyOf(alert)));
  }
  const top = alert.side === 'top';
  if (alert.stage === 'fractal') {
    const leg = data.chan_price.strokes.find(s => s.end === alert.pivot_time);
    byId('explanation').textContent = stamp(alert.pivot_time) + ' 开盘的 K 线出现' +
      (top ? '高点 ' : '低点 ') + price(alert.extreme) + '，' + alert.delay_bars + ' 根后于 ' +
      stamp(alert.closed_at) + ' 收盘确认，收盘价 ' + price(alert.price) + '。';
    byId('follow').textContent = '合并包含关系后，中间一根的高低点均' +
      (top ? '高于' : '低于') + '左右两根。' +
      (leg ? (leg.locked_at == null ? '末笔仍可延伸。' : '该笔于 ' + stamp(leg.locked_at) + ' 固定。') : '');
    if (locate) locateMarker(alert);
    return;
  } else if (alert.stage === 'short') {
    const evidence = factorText(data.research, alert);
    byId('climate').textContent = evidence.label;
    byId('factor-time').textContent = stamp(alert.closed_at);
    byId('factor-note').textContent = evidence.note;
    byId('forecast').textContent = evidence.score;
    byId('explanation').textContent = stamp(alert.closed_at) + ' 收盘 ' + price(alert.price) +
      '，第 ' + alert.delay_bars + ' 根首次跌破预警低点 ' + price(alert.level) + '。';
    byId('follow').textContent = '前顶 ' + price(alert.extreme) + ' · ' +
      stamp(alert.setup_time + data.seconds) + ' 确认深度顶部 · 冲顶前三根高低点未同时连续抬升 · 仅供观察';
  } else if (alert.stage === 'band' || alert.stage === 'risk') {
    const notice = observed.get(pivotKey(alert));
    if (notice) byId('momentum').textContent = '本次监控 ' + stamp(notice.at) +
      ' 首次提醒，报价 ' + price(notice.price) + ' · 预警位 ' + price(alert.level);
    const point = (top ? '最高 ' : '最低 ') + price(alert.extreme);
    const outer = (top ? '上轨 ' : '下轨 ') + price(alert.outer);
    const info = stamp(alert.pivot_time) + ' 开盘的 K 线 · ' + point +
      ' · 前一根' + outer + ' · 振幅为此前均幅的 ' + (alert.spread / alert.unit).toFixed(2) + ' 倍';
    if (alert.stage === 'band') {
      byId('explanation').textContent = stamp(alert.closed_at) + ' 收盘 ' + price(alert.price) +
        ' · ' + pattern(alert) + ' · 从' + (top ? '高点回落 ' : '低点反弹 ') +
        alert.recovery.toFixed(2) + ' 倍均幅，回到' + (top ? '上轨 ' : '下轨 ') + price(alert.band) + ' 内侧。';
    } else {
      const { turn, text } = warningOutcome(alert, data);
      const outcome = turn ? stamp(turn.closed_at) + ' 收盘确认' + heading(turn) : text;
      byId('explanation').textContent = stamp(alert.time) + ' 至 ' + stamp(alert.closed_at) +
        ' 期间达到预警条件 · ' + outcome + '。' + (notice ? '' : '回放仅能定位到这根 K 线。');
    }
    byId('follow').textContent = info;
  } else if (alert.stage) explainStructure(alert);
  else explainOriginal(alert, top);
  const { intact, change } = review(alert, bars, data.closed_through);
  byId('review').hidden = intact == null;
  byId('extreme').textContent = duration(data.seconds * 3) + '内' + (alert.stage === 'short'
    ? (intact ? '未突破前顶' : '已突破前顶') : top
    ? (intact ? '未再创新高' : '已突破高点') : (intact ? '未再创新低' : '已跌破低点'));
  byId('after').textContent = change == null ? '尚未收满 6 根 K 线' :
    duration(data.seconds * 6) + '后' + (change > 0 ? '上涨 ' : change < 0 ? '下跌 ' : '持平 ') +
    Math.abs(change).toFixed(2) + '%';
  if (locate) locateMarker(alert);
}

function locateMarker(alert) {
  range(markerTime(alert));
  if (window.matchMedia('(max-width: 880px)').matches) {
    byId('chart').scrollIntoView({ block: 'center' });
  }
}

function explainOriginal(alert, top) {
  const before = top ? '前高' : '前低';
  const extreme = (top ? '上探 ' : '下探 ') + price(alert.extreme);
  const action = alert.pattern === 'sweep'
    ? extreme + ' 后收在' + before + ' ' + price(alert.reference) + (top ? ' 下方' : ' 上方')
    : '上一根' + extreme + '，本根反向收破上一根' + (top ? '低点' : '高点');
  const depth = Math.abs(alert.price - alert.extreme);
  const distance = (100 * depth / alert.extreme).toFixed(2) + '%';
  byId('explanation').textContent = stamp(alert.closed_at) + ' 收盘 ' + price(alert.price) + ' · ' + pattern(alert) + '　' + action +
    '。确认时已从' + (top ? '高点回落 ' : '低点反弹 ') + price(depth) + '（' + distance + '），此前 12 根平均振幅 ' +
    price(alert.unit) + (alert.deep ? '，符合深度收回。' : '，未达到深度收回条件。');
  const f = followUp(alert, bars, data.closed_through);
  const boundary = (top ? '跌破 ' : '站上 ') + price(f.level);
  const result = {
    waiting: '后续 3 根内，等待收盘' + boundary + '。',
    followed: (f.at ? stamp(f.at) : '') + ' 收盘' + boundary + '。',
    invalid: (f.at ? stamp(f.at) : '') + ' 收盘先' + (top ? '站上 ' : '跌破 ') + price(alert.extreme) + '。',
    expired: '此后 3 根均未收盘' + boundary + '。',
  };
  byId('follow').textContent = result[f.state];
}

function updateQuantSummary() {
  if (!reviewing()) return;
  const q = data?.quant_overlay;
  const window = chart.timeScale().getVisibleRange();
  byId('quant-summary').textContent = timeframe !== '5m' ? '量化复盘基于 5m 多周期策略' :
    q?.supported && window ? '模拟 · 可见平仓 ' + quantSummary(q,window.from,window.to+300) :
    q?.message ?? '正在加载模拟复盘';
}

function tradeHistory() {
  selected = null;
  const q = data?.quant_overlay;
  const trades = q?.trades ?? [];
  const active = trades.find(t => t.id === tradeId) ?? trades.at(-1);
  tradeId = active?.id;
  byId('closed').textContent = '单合约模拟 · 每笔 150 U / 初始 1,000 U · 含手续费和滑点，未计资金费';
  byId('chan-count').textContent = active ? (active.side === 'long' ? '开多' : '开空') +
    ' · ' + (active.pattern === 'turn' ? '反转' : '扫单') + '后突破 · ' + active.exit_reason : '暂无已平仓交易';
  byId('chan-note').textContent = active ? '止损 ' + price(active.stop_price) + ' · 保本 ' +
    price(active.breakeven_price) + ' · 2.2R 目标 ' + price(active.target_price) : '';
  byId('history').replaceChildren(...trades.slice().reverse().map(t => {
    const button = element('button','');
    button.setAttribute('aria-current', String(t.id === tradeId));
    button.append(element('strong', stamp(t.entry_time) + (t.side==='long'?' 多 ':' 空 ') + price(t.entry_price)),
      element('div', stamp(t.exit_time) + ' ' + t.exit_reason + ' ' + price(t.exit_price) + ' · ' + t.pnl_pct.toFixed(2) + '%'));
    button.onclick = () => { tradeId=t.id; range(t.entry_time); tradeHistory(); };
    return button;
  }));
  updateQuantSummary();
  drawAlerts();
}

function historyList(reset = false) {
  if (reviewing()) return tradeHistory();
  const list = byId('history');
  const alerts = visibleAlerts().reverse();
  updateSummary(alerts);
  const scroll = reset ? 0 : list.scrollTop;
  const buttons = alerts.map(s => {
    const button = element('button', '');
    button.dataset.key = keyOf(s);
    if (s.point) button.title = chaseText(s.point, price);
    const line = element('div', '', 'row');
    line.append(element('strong', icon(s) + ' ' + (s.point ? s.point.kind : heading(s) + (inChan ? '分型' : '')), tone(s)));
    if (inChan) line.append(element('time', stamp(s.pivot_time) + ' 开盘'));
    line.append(element('b', price(labelPrice(s))));
    const description = element('div', '', 'row');
    const risk = s.stage === 'risk';
    const notice = risk && observed.get(pivotKey(s));
    if (inChan) {
      description.classList.add('confirmation');
      description.append(element('time', '✓ ' + stamp(s.closed_at) + ' 确认'), element('b', price(s.price)));
    } else {
      description.append(element('span', risk ? warningOutcome(s, data).text : pattern(s)),
        element('time', notice ? stamp(notice.at) + ' 提醒' : risk ? stamp(s.time) + ' 这根' : stamp(s.closed_at)));
    }
    button.append(line, description);
    button.addEventListener('click', () => inspect(s, true));
    return button;
  });
  list.replaceChildren(...(buttons.length ? buttons : [element('p', inChan ? '暂无此类分型' : '暂无此类预警')]));
  list.scrollTop = scroll;
  inspect((!reset && alerts.find(s => keyOf(s) === keyOf(selected))) || alerts[0]);
}

function display(result) {
  const first = !data;
  bars = result.candles.map(([time, open, high, low, close, volume]) =>
    ({ time, open, high, low, close, volume }));
  result.boll = bollingerStudy(bars, result.closed_through, result.seconds);
  const closes = freshCloses(data, result, signalMode());
  const risks = watching() && live ? freshBandRisks(data, result, observed) : [];
  for (const [key, notice] of observed) if (notice.at < bars[0].time) observed.delete(key);
  for (const risk of risks) observed.set(pivotKey(risk), { at: result.as_of, price: risk.price });
  live = true;
  const changed = first || result.closed_through !== data.closed_through ||
    result.lower_missing !== data.lower_missing;
  const followChan = inChan && changed && keyOf(selected) === keyOf(visibleAlerts().at(-1));
  if (inChan && changed) {
    const seen = Date.now();
    for (const s of newChanFractals(data, result)) {
      if (!chanSeen.has(keyOf(s))) chanSeen.set(keyOf(s), seen);
    }
    for (const [key, at] of chanSeen) if (at < bars[0].time * 1000) chanSeen.delete(key);
  }
  // The local study can be regenerated or removed in the middle of a candle.
  const researchChanged = !changed && JSON.stringify(result.research) !== JSON.stringify(data.research);
  data = result;
  const bot = data.paper_bot;
  byId('source').textContent = bot ?
    '模拟盘 · ' + bot.strategy + (bot.state === 'running' ? ' · 运行中' : ' · ' + bot.state) :
    '币安永续 · ' + timeframe + ' · 仅看盘';
  const last = bars.at(-1);
  const move = liveMove(last);
  byId('last').textContent = price(last.close);
  byId('change').textContent = move.text;
  byId('last').className = byId('change').className = move.tone;
  byId('next').textContent = '下次收盘 ' + stamp(data.closed_through + data.seconds);
  const vol = b => ({ time: b.time, value: b.volume, color: b.close >= b.open ? up + '88' : down + '88' });
  if (changed) {
    renderLab();
    candles.setData(bars);
    volumes.setData(bars.map(vol));
    renderBands();
    readings = new Map(data.oscillators.map(([time, ...values]) => [time, values]));
    macdReadings = new Map((data.macd ?? []).map(([time, ...values]) => [time, values]));
    renderStudy();
    historyList(first || followChan || !!closes.length);
    if (first) range(locateShort ? selected?.time : undefined);
    locateShort = false;
  } else {
    candles.update(last);
    volumes.update(vol(last));
    const band = data.boll.lines.get(last.time);
    if (!inChan && showBands && band) {
      for (const { key, series } of bandSeries) series.update({ time: last.time, value: band[key] });
    }
    if (researchChanged) {
      renderLab();
      historyList();
    } else drawAlerts();
  }
  readout();
  const notices = [...closes, ...risks.slice(0, 1)];
  reportState(!!notices.length);
  if (notices.length) notify(notices);
}

function chime() {
  if (!audio) return;
  const oscillator = audio.createOscillator();
  const gain = audio.createGain();
  const t = audio.currentTime;
  oscillator.frequency.setValueAtTime(740, t);
  oscillator.frequency.setValueAtTime(988, t + 0.14);
  gain.gain.setValueAtTime(0.055, t);
  gain.gain.exponentialRampToValueAtTime(0.001, t + 0.48);
  oscillator.connect(gain).connect(audio.destination);
  oscillator.start(t);
  oscillator.stop(t + 0.5);
}

function notify(signals) {
  const message = data.symbol + ' · ' + timeframe + ' ' + signals.map(signal => signal.stage === 'risk' ?
    (signal.twoSided ? '双向触及' : heading(signal) + ' ' + price(signal.level)) +
      ' · ' + stamp(data.as_of) + ' 盘中观察，尚未确认' :
    heading(signal) + ' ' +
    price(labelPrice(signal)) + ' · ' + stamp(signal.closed_at) + ' 收盘' +
    (['trend', 'short'].includes(signal.stage) ? '' : ' ' + price(signal.price))).join('　/　');
  const signal = signals.at(-1);
  const toast = byId('toast');
  toast.querySelector('strong').textContent = message;
  toast.className = tone(signal);
  toast.hidden = false;
  document.title = message;
  chime();
  if (desktop && Notification.permission === 'granted') {
    try { new Notification(message, { tag: data.symbol + '-' + timeframe + '-' + keyOf(signal) }); }
    catch { error('此浏览器不支持桌面提醒，页面提示仍可用。'); }
  }
}

byId('toast').querySelector('button').onclick = () => {
  byId('toast').hidden = true;
  document.title = '多周期顶底预警 · Freqtrade';
};
byId('sound').onclick = async event => {
  const btn = event.currentTarget;
  try {
    if (audio) {
      await audio.close();
      audio = null;
    } else {
      audio = new AudioContext();
      await audio.resume();
      chime();
    }
    btn.textContent = audio ? '提示音开' : '提示音关';
    btn.setAttribute('aria-pressed', String(!!audio));
  } catch { audio = null; error('浏览器无法播放提示音，页面提示仍可用。'); }
};
const desktopButton = byId('desktop');
desktopButton.hidden = !('Notification' in window) || !window.isSecureContext;
desktopButton.onclick = async () => {
  desktop = !desktop && await Notification.requestPermission() === 'granted';
  desktopButton.textContent = desktop ? '桌面提醒开' : '桌面提醒关';
  desktopButton.setAttribute('aria-pressed', String(desktop));
  if (Notification.permission === 'denied') error('浏览器未允许桌面通知，页面提示仍可用。');
};

async function getData(signal, tf = timeframe, shortOnly = false) {
  if (!shortOnly) syncLogin();
  const query = new URLSearchParams({ symbol: symbol.value, timeframe: tf, breaches: 'false' });
  query.set('structure', 'true');
  if (reviewing() && !shortOnly) query.set('quant','true');
  query.set('stroke_mode', byId('stroke-mode').value);
  if (shortOnly) query.set('short_only', 'true');
  const request = () => fetch('/api/v1/swing-alerts?' + query, {
    headers: access ? { Authorization: 'Bearer ' + access } : {}, signal, cache: 'no-store', redirect: 'error',
  });
  let response = await request();
  if (!shortOnly && response.status === 401 && refreshToken) {
    const renewed = await fetch('/api/v1/token/refresh', {
      method: 'POST', headers: { Authorization: 'Bearer ' + refreshToken }, signal, redirect: 'error',
    });
    if (renewed.ok) {
      access = (await renewed.json()).access_token;
      response = await request();
    }
  }
  if (response.status === 401) {
    if (shortOnly) throw new Error('等待主图恢复登录');
    access = refreshToken = null;
    login.hidden = false;
    throw new Error('请登录本地 Freqtrade 后查看行情。');
  }
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || '行情暂时不可用。');
  if (!shortSummary(result, symbol.value, tf, result.as_of)) {
    throw new Error('顶空行情尚未同步，请稍后刷新。');
  }
  if (shortOnly) return result;
  if (!Object.hasOwn(result, 'preview') || !Array.isArray(result.structure) ||
      !Array.isArray(result.oscillators) ||
      result.alerts.some(s => typeof s.deep !== 'boolean' || !(s.unit > 0))) {
    throw new Error('行情服务版本较旧，请重启本地预警服务。');
  }
  return result;
}

async function refresh() {
  clearTimeout(timer);
  currentRequest?.abort();
  const request = currentRequest = new AbortController();
  byId('refresh').disabled = true;
  try {
    const result = await getData(request.signal);
    if (request.signal.aborted || result.symbol !== symbol.value) return;
    error();
    display(result);
    shortSnapshots.set(timeframe, result);
    shortErrors.delete(timeframe);
    refreshShorts(result.as_of, request.signal);
    connection.dataset.state = 'live';
    connection.textContent = stamp(result.as_of).slice(-5) + ' 更新 · 每 15 秒';
  } catch (e) {
    if (request.signal.aborted) return;
    live = false;
    shortSnapshots.delete(timeframe);
    shortErrors.set(timeframe, e.message);
    const now = Math.floor(Date.now() / 1000);
    if (login.hidden) refreshShorts(now, request.signal);
    else shortGrid(now);
    byId('change').textContent = '';
    byId('last').className = '';
    drawAlerts();
    if (data) byId('source').textContent = '上次行情 · 等待恢复';
    tellHost('state', { text: symbol.value.slice(0, -4) + ' · 提醒暂停', state: 'error', reset: true });
    connection.dataset.state = 'error';
    connection.textContent = data ? stamp(data.as_of) + ' 后未更新 · 提醒暂停' : '提醒暂停';
    error(e.message + (data ? ' 图表保留上次成功获取的数据。' : ''));
    if (!data) byId('readout').textContent = '尚无可用行情';
  } finally {
    if (request === currentRequest) {
      byId('refresh').disabled = false;
      if (login.hidden) timer = setTimeout(refresh, pollDelay(live ? data : null));
    }
  }
}

login.onsubmit = async event => {
  event.preventDefault();
  const form = new FormData(login);
  try {
    const response = await fetch('/api/v1/token/login', {
      method: 'POST',
      redirect: 'error',
      headers: { Authorization: 'Basic ' + btoa(String.fromCharCode(...new TextEncoder().encode(
        form.get('username') + ':' + form.get('password')))) },
    });
    if (!response.ok) throw new Error('请检查本地 Freqtrade 用户名和密码。');
    const tokens = await response.json();
    access = tokens.access_token;
    refreshToken = tokens.refresh_token;
    login.reset();
    login.hidden = true;
    await refresh();
  } catch (e) { error(e.message); }
};

function switches(id, select) {
  const buttons = byId(id).querySelectorAll('button');
  for (const b of buttons) b.onclick = () => {
    for (const other of buttons) other.setAttribute('aria-pressed', String(other === b));
    select(b.dataset);
  };
}
switches('ranges', item => { view = Number(item.range); range(); });
switches('lab-switch', item => { labVariant = item.variant; renderLab(); });
switches('panes', item => {
  if (inChan) chanPane = item.pane;
  else pane = item.pane;
  renderStudy();
});
switches('chart-types', item => {
  if (inChan === (item.chart === 'chan')) return;
  const wasReview = reviewing();
  inChan = item.chart === 'chan';
  const url = new URL(location.href);
  if (inChan) url.searchParams.set('view', 'chan');
  else url.searchParams.delete('view');
  window.history.replaceState(null, '', url);
  shortGrid(data?.as_of ?? Math.floor(Date.now() / 1000));
  syncMode();
  renderBands();
  renderStudy();
  byId('toast').querySelector('button').click();
  if (wasReview || reviewing()) changeMarket();
  else historyList(true);
  reportState(false, true);
});
byId('stroke-mode').onchange = () => {
  shortSnapshots.clear();
  shortErrors.clear();
  changeMarket();
};
switches('chan-views', item => {
  if (chanView === item.view) return;
  chanView = item.view;
  syncMode();
  changeMarket();
});
byId('quant-five').onclick = () => byId('intervals').querySelector('[data-tf="5m"]').click();
for (const button of byId('quant-tools').querySelectorAll('button')) {
  button.onclick = () => {
    const key = button.dataset.quant;
    quantLayers[key] = !quantLayers[key];
    button.setAttribute('aria-pressed',String(quantLayers[key]));
    tip.hidden = true;
    drawAlerts();
  };
}
for (const button of byId('chan-tools').querySelectorAll('[data-layer]')) {
  button.onclick = () => {
    const layer = button.dataset.layer;
    chanLayers[layer] = !chanLayers[layer];
    button.setAttribute('aria-pressed', String(chanLayers[layer]));
    byId('advance-key').hidden = !chanLayers.advance;
    byId('leg-key').hidden = !chanLayers.strokes;
    byId('zone-key').hidden = !chanLayers.zones;
    byId('confirm-key').hidden = !chanLayers.confirm;
    if (layer === 'all' || layer === 'points') historyList();
    else {
      drawAlerts();
    }
  };
}
byId('bands').onclick = () => {
  showBands = !showBands;
  byId('bands').setAttribute('aria-pressed', String(showBands));
  renderBands();
  readout();
};
byId('risk-switch').onclick = () => {
  warnLive = !warnLive;
  byId('risk-switch').setAttribute('aria-pressed', String(warnLive));
  byId('risk-switch').textContent = warnLive ? '盘中预警开' : '盘中预警关';
  byId('toast').querySelector('button').click();
  drawAlerts();
  reportState(false, true);
};
switches('method', item => {
  if (method === item.method) return;
  method = item.method;
  stage = 'all';
  syncMode();
  byId('toast').querySelector('button').click();
  historyList(true);
  reportState(false, true);
});
switches('stages', item => {
  stage = item.stage;
  historyList(true);
  if (stage !== 'all' && selected) range(selected.time);
});
function syncMode() {
  document.body.classList.toggle('chan-view', inChan);
  for (const b of byId('chart-types').querySelectorAll('button')) {
    b.setAttribute('aria-pressed', String(inChan === (b.dataset.chart === 'chan')));
  }
  for (const id of ['chan-tools', 'chan-key', 'chan-summary']) byId(id).hidden = !inChan;
  byId('grid-title').textContent = inChan ? '五周期顶底结构' : '顶空汇总';
  byId('shorts').setAttribute('aria-label', inChan ? '五周期顶底结构速览' : '当前合约的顶空信号汇总');
  byId('short-grid').setAttribute('aria-label', inChan ? '各周期最近买卖点极值与确认时间，点击切图' : '各周期最近一次顶空');
  byId('record-title').textContent = inChan ? '缠论分型' : '预警记录';
  byId('history').setAttribute('aria-label', inChan ? '点击分型定位极值 K 线' : '点击预警定位 K 线');
  byId('chart').setAttribute('aria-label', inChan ?
    '缠论 K 线图。顶底标在极值处，打开确认信号后蓝勾标在确认 K 线的收盘价。' : chartDescription);
  document.body.classList.toggle('quant-view',reviewing());
  byId('quant-tools').hidden = byId('quant-strip').hidden = !reviewing();
  byId('quant-five').hidden = timeframe === '5m';
  if (reviewing()) {
    byId('record-title').textContent = '模拟成交';
    byId('history').setAttribute('aria-label','点击成交定位开仓');
    byId('chart').setAttribute('aria-label','5 分钟模拟交易轨迹和风控拦截');
  }
  volumes.applyOptions({ visible: !inChan });
  candles.priceScale().applyOptions({ scaleMargins: { top: 0.16, bottom: inChan ? 0.2 : 0.28 } });
  byId('stages').hidden = !isStructure(mode);
  byId('method').hidden = mode !== 'important';
  byId('risk-strip').hidden = signalMode() !== 'boll';
  byId('filters').hidden = !inChan && mode === 'short';
  byId('filters').setAttribute('aria-label', inChan ? '筛选缠论分型' : '筛选预警');
  for (const b of byId('filters').querySelectorAll('button')) {
    b.setAttribute('aria-pressed', String(b.dataset.side === (inChan ? chanSide : side)));
  }
  for (const b of byId('intervals').querySelectorAll('button')) {
    b.setAttribute('aria-pressed', String(b.dataset.tf === timeframe));
  }
  for (const [tf, { button }] of shortTiles) {
    button.setAttribute('aria-pressed', String(mode === 'short' && timeframe === tf));
  }
  for (const b of byId('panes').querySelectorAll('button')) {
    b.setAttribute('aria-pressed', String(b.dataset.pane === currentPane()));
  }
  for (const b of byId('modes').querySelectorAll('button')) {
    b.hidden = timeframe !== '4h' && ['classic', 'deep'].includes(b.dataset.mode);
    b.setAttribute('aria-pressed', String(b.dataset.mode === mode));
  }
  for (const b of byId('ranges').querySelectorAll('button')) {
    b.textContent = views[timeframe][Number(b.dataset.range)][1];
  }
  if (!isStructure(mode)) stage = 'all';
  for (const b of byId('stages').querySelectorAll('button')) {
    b.hidden = !['all', 'trend'].includes(b.dataset.stage) &&
      (['risk', 'band'].includes(b.dataset.stage) !== (signalMode() === 'boll'));
    b.setAttribute('aria-pressed', String(b.dataset.stage === stage));
  }
}
switches('intervals', item => {
  if (timeframe === item.tf) return;
  timeframe = item.tf;
  if (mode !== 'short') mode = timeframe === '4h' ? mode4h : 'important';
  syncMode();
  changeMarket();
});
function selectMode(next) {
  if (mode === next) return;
  mode = next;
  stage = 'all';
  if (timeframe === '4h') mode4h = mode;
  syncMode();
  renderStudy();
  byId('toast').querySelector('button').click();
  historyList(true);
  reportState(false, true);
}
switches('modes', item => selectMode(item.mode));
function chooseShort(tf) {
  if (tf !== timeframe) {
    timeframe = tf;
    mode = 'short';
    if (tf === '4h') mode4h = mode;
    syncMode();
    changeMarket(true);
    return;
  }
  selectMode('short');
  if (!data) {
    locateShort = true;
    if (!byId('refresh').disabled) refresh();
  } else {
    historyList(true);
    range(selected?.time);
  }
}
switches('filters', item => {
  if (inChan) chanSide = item.side;
  else side = item.side;
  historyList(true);
});
byId('latest').onclick = () => { range(); historyList(true); };
byId('refresh').onclick = refresh;
symbol.onchange = () => {
  shortSnapshots.clear();
  shortErrors.clear();
  changeMarket();
};
function changeMarket(locate = false) {
  locateShort = locate;
  observed.clear();
  chanSeen.clear();
  showConfirmation(null);
  shortGrid(data?.as_of ?? Math.floor(Date.now() / 1000));
  live = false;
  byId('preview').hidden = true;
  byId('quality').hidden = true;
  tellHost('state', { text: '切换行情中', state: '', reset: true });
  data = selected = hover = tradeId = null;
  hits = [];
  tip.hidden = true;
  updateQuantSummary();
  byId('chart').classList.remove('has-levels');
  drawChan(null, chanLayers);
  byId('chan-count').textContent = byId('chan-note').textContent = '';
  byId('band-values').replaceChildren();
  renderBands();
  renderRisk();
  byId('evidence').hidden = true;
  renderLab();
  bars = [];
  readings.clear();
  macdReadings.clear();
  byId('values').replaceChildren();
  renderStudy();
  draw([], [], null);
  candles.setData([]);
  volumes.setData([]);
  byId('toast').querySelector('button').click();
  for (const id of ['last', 'change', 'closed', 'next', 'readout', 'history', 'follow', 'explanation',
    'source', 'momentum', 'divergence']) {
    byId(id).replaceChildren();
  }
  byId('selected').textContent = inChan ? '分型详情' : '预警详情';
  byId('selected').className = '';
  byId('review').hidden = true;
  byId('stats').hidden = true;
  connection.textContent = '正在加载 ' + symbol.value + ' · ' + timeframe;
  connection.dataset.state = '';
  refresh();
}
chart.subscribeCrosshairMove(event => { hover = event.time; readout(); });
chart.timeScale().subscribeVisibleTimeRangeChange(updateQuantSummary);
function hitAt(point) {
  if (!point || !reviewing()) return;
  return hits.findLast(h => Math.hypot(h.x-point.x,h.y-point.y) <= 9);
}
chart.subscribeCrosshairMove(({point}) => {
  const hit = hitAt(point);
  tip.hidden = !hit;
  if (!hit) return;
  tip.textContent = hit.title;
  tip.style.left = Math.max(0,Math.min(point.x+10,byId('chart').clientWidth-tip.offsetWidth-6))+'px';
  tip.style.top = Math.max(0,point.y-tip.offsetHeight-10)+'px';
});
chart.subscribeClick(event => {
  if (reviewing()) {
    const hit = hitAt(event.point);
    if (hit?.id) { tradeId = hit.id; tradeHistory(); }
    return;
  }
  const matches = markersAt(visibleAlerts(), event.time, inChan && chanLayers.confirm);
  const prior = selectedWarning();
  if (!matches.length && prior && prior.time === event.time) {
    stage = 'risk';
    syncMode();
    historyList(true);
    matches.push(prior);
  }
  if (!matches.length) return;
  const index = matches.findIndex(s => keyOf(s) === keyOf(selected));
  const item = matches[(index + 1) % matches.length];
  if (item) {
    inspect(item);
    byId('history').querySelector('[aria-current="true"]')?.scrollIntoView({ block: 'nearest' });
  }
});
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && login.hidden && !byId('refresh').disabled) refresh();
});
syncMode();
refresh();
