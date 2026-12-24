import { CandlestickSeries, HistogramSeries, LineSeries, LineStyle, createChart } from './chart.mjs';
import {
  chartView, drawQuantOverlay, quantSummary, areaText, chanSummary, activePullback, chanBadges, chaseText, chanPointLabel,
  alertOverlay, chanMarkers, chanOverlay, chartLabel, followUp, freshCloses, heading, modeAlerts,
  labelPrice, liveMove, macdColor, markersAt, markerTime, newChanFractals, pattern, pendingAlert,
  divergencePoints, duration, filterSignals, isStructure, keyOf, momentumNote, pollDelay, review,
  shortSummary, studyPane, studyPoints, summarize, tone, views, visibleWindow,
  factorText, regimeBreakdown, researchRow, bollingerStudy, freshBandRisks, pivotKey, warningOutcome,
  currentPanel, panelFromQuery, panelState, sidebarCollapsed, watchSymbol, savedWatchlist, quoteText,
} from './signals.js?v=watchlist-drawer';
import { localLogin } from './session.js';

const byId = id => document.getElementById(id);
const setText = (node, text) => { if (node.textContent !== text) node.textContent = text; };
const symbol = byId('symbol');
const login = byId('login');
const connection = byId('connection');
const embedded = window.frameElement?.id === 'ft-swing-viewer';
const sidebarToggle = byId('sidebar-toggle');
const sidebar = byId('sidebar');
const workspace = byId('workspace');
const sidebarKey = 'swing:sidebar-collapsed';
let sidebarHidden = false;
try { sidebarHidden = sidebarCollapsed(localStorage.getItem(sidebarKey)); } catch { sidebarHidden = false; }
function applySidebar() {
  workspace.classList.toggle('sidebar-collapsed', sidebarHidden);
  sidebar.inert = sidebarHidden;
  const fallback = byId('compact-tf-fallback');
  fallback.hidden = !sidebarHidden;
  (sidebarHidden ? fallback : byId('matrix-slot')).append(byId('short-grid'));
  sidebarToggle.setAttribute('aria-expanded', String(!sidebarHidden));
  sidebarToggle.setAttribute('aria-label', sidebarHidden ? '展开侧栏' : '收起侧栏');
  sidebarToggle.title = sidebarHidden ? '展开侧栏' : '收起侧栏';
  setText(sidebarToggle, sidebarHidden ? '›' : '‹');
}
applySidebar();
sidebarToggle.onclick = () => {
  sidebarHidden = !sidebarHidden;
  applySidebar();
  try { localStorage.setItem(sidebarKey, sidebarHidden ? '1' : '0'); } catch { /* storage unavailable */ }
};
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
const chartStage = byId('chart-stage');
const chartHost = byId('chart');
const chart = createChart(chartHost, {
  autoSize: false,
  width: Math.max(300, chartStage.clientWidth),
  height: Math.max(240, chartStage.clientHeight),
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
let chartWidth = 0, chartHeight = 0, resizeFrame = 0;
// Bind to the study series' actual pane, not the chart's internal table rows.
function positionStudyHud() {
  const hud = byId('study-hud');
  const pane = activePane === 'off' ? null : studies[0]?.series.getPane();
  const rect = pane?.getHTMLElement()?.getBoundingClientRect();
  const stage = chartStage.getBoundingClientRect();
  // A newly created or collapsed pane may not have a usable layout yet.
  hud.hidden = !rect || rect.height <= 0 || rect.top <= stage.top || rect.top + 6 >= stage.bottom;
  if (!hud.hidden) hud.style.top = Math.round(rect.top - stage.top + 6) + 'px';
}
function layoutChart() {
  resizeFrame = 0;
  const width = chartHost.clientWidth, height = chartHost.clientHeight;
  if (!width || !height) return;
  if (width !== chartWidth || height !== chartHeight) {
    chartWidth = width;
    chartHeight = height;
    chart.resize(width, height);
    requestAnimationFrame(positionStudyHud);
  }
  positionStudyHud();
}
const resizeObserver = new ResizeObserver(() => {
  if (!resizeFrame) resizeFrame = requestAnimationFrame(layoutChart);
});
resizeObserver.observe(chartStage);
resizeObserver.observe(chartHost);
resizeFrame = requestAnimationFrame(layoutChart);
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
chartHost.after(levelRail);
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
const initialPanel = panelFromQuery(location.search);
let inChan = initialPanel !== 'boll';
const detailOpen = { boll: true, chan: false };
const inspector = byId('inspector');
inspector.open = detailOpen[initialPanel] ?? false;
const chanLayers = { advance:true, strokes: true, zones: true, confirm: true, all: false, levels: true, points: true, power: false };
let chanView = initialPanel === 'quant' ? 'quant' : 'focus', tradeId = null, hits = [];
const reviewing = () => inChan && chanView === 'quant';
const quantLayers = {trades:true, vetoed:true, tradeLevels:true, background:false};
const tip = element('div', '', 'quant-tip');
tip.hidden = true;
byId('chart').append(tip);
const currentView = () => chartView(data, chanView, chanLayers.all);
const chanSeen = new Map();
let chanPane = 'off';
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
let barsByTime = new Map();
let timeframe = '4h';
let span = views[timeframe][1][0];
let rangeAnchor;
let stage = 'all';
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
    if (syncLogin()) { quoteRequest?.abort(); quoteRequest = null; refreshQuotes(); refresh(); }
  });
}

function element(tag, text, className = '') {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

for (const button of byId('short-grid').querySelectorAll('button[data-tf]')) {
  const tf = button.dataset.tf;
  const name = button.querySelector('.tf-name');
  const detail = button.querySelector('.tf-state');
  const context = button.querySelector('.tf-context');
  button.onclick = () => {
    if (tf === timeframe) {
      byId('latest').click();
      return;
    }
    selectTimeframe(tf, !inChan && mode === 'short');
  };
  shortTiles.set(tf, { button, detail, context, label: name.textContent, sig: '' });
}

function shortGrid(now) {
  for (const [tf, tile] of shortTiles) {
    const { button, detail, context } = tile;
    const item = (inChan ? chanSummary : shortSummary)(shortSnapshots.get(tf), symbol.value, tf, now);
    const problem = shortErrors.get(tf);
    const pressed = tf === timeframe;
    let title, detailText, side = '', contextText = '';
    if (!item) {
      detailText = problem ? '未更新' : '待更新';
      title = problem || tile.label + ' · 正在核对收盘';
    } else if (inChan) {
      const p = item.latest;
      side = p?.side ?? '';
      detailText = p ? chanPointLabel(p) + ' ' + quoteText(p.extreme) : '无买卖点';
      contextText = item.position;
      title = p ? tile.label + ' · ' + chanPointLabel(p) + ' ' + price(p.extreme) + ' · ' + item.position + ' · ' + stamp(p.confirmed_at) +
        ' 收盘确认 ' + price(p.confirm_price) + ' · 参考失效 ' + price(p.invalidation_price) :
        tile.label + ' · ' + item.position + ' · 暂无买卖点';
    } else if (item.age == null) {
      detailText = '未触发';
      title = tile.label + ' · 本段未触发';
    } else {
      const age = item.age === 0 ? '本根触发' : item.age + ' 根前';
      detailText = '顶空 ' + quoteText(item.latest.price);
      contextText = age;
      title = tile.label + ' · ' + age + ' · ' + stamp(item.latest.closed_at) + ' 收盘 ' + price(item.latest.price);
    }
    const current = item?.age === 0;
    const sig = JSON.stringify([title, detailText, contextText, side, pressed, !!problem, current]);
    if (tile.sig === sig) continue;
    tile.sig = sig;
    button.title = title;
    button.setAttribute('aria-label', title);
    button.setAttribute('aria-pressed', String(pressed));
    button.dataset.current = String(current);
    button.dataset.error = String(!!problem);
    setText(detail, detailText);
    setText(context, contextText);
    if (side) detail.dataset.side = side;
    else delete detail.dataset.side;
  }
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
  const title = shortTiles.get(timeframe).label;
  const name = labVariant === 'base' ? '全部顶空' : '跳过上涨中';
  const verdict = active.n < 30 ? '样本不足 30 笔' : '胜率 ' + active.win_pct.toFixed(1) + '%';
  byId('lab-head').textContent = title + ' · ' + name + ' · ' + active.n +
    ' 笔 · ' + verdict + '　' + (byId('lab').open ? '收起对照' : '展开五周期对照');
  byId('lab-period').textContent = '历史测试 · ' + isoDay(report.from) + ' 至 ' +
    isoDay(report.cutoff - 1) + ' UTC';
  for (const [tf, tile] of shortTiles) {
    const row = element('tr', '');
    if (tf === timeframe) row.className = 'lab-active';
    const head = element('th', '');
    head.scope = 'row';
    const link = element('button', tile.label);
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

let riskSig = '';
function renderRisk() {
  const node = byId('risk-levels');
  const bollMode = signalMode() === 'boll';
  node.hidden = byId('risk-switch').hidden = !bollMode;
  if (!bollMode) return;
  const levels = data?.boll?.levels;
  const bar = bars.at(-1);
  const active = !!(watching() && live && data?.boll.live.length);
  let message, fields = null;
  if (!watching()) message = '仅保留收盘确认，历史回放仍可查看';
  else if (!data) message = '正在计算本根预警位';
  else if (!live) message = '行情未更新，盘中预警暂停';
  else if (!levels) message = '等待连续有效行情，暂不提醒';
  else {
    fields = ['top', 'bottom'].map(key => {
      const top = key === 'top';
      const hit = data.boll.live.some(s => s.side === key);
      const distance = 100 * (levels[key] / bar.close - 1);
      const passed = top ? bar.high >= levels.top && bar.high > levels.high :
        bar.low <= levels.bottom && bar.low < levels.low;
      const notice = observed.get(pivotKey({ side: key, pivot_time: bar.time }));
      const state = hit ? (notice ? stamp(notice.at).slice(-5) + ' 已提醒' : '已触发') :
        levels.quiet[key] ? '同向暂停' : passed ? '已触价' :
        (distance >= 0 ? '+' : '') + distance.toFixed(2) + '%';
      return { side: key, value: price(levels[key]), hit, state };
    });
    message = levels.twoSided ? '双向触及，本根不确认' :
      data.boll.live.length ? '盘中触发，尚未确认' :
      '振幅 ' + price(bar.high - bar.low) + ' / ' + price(1.5 * levels.unit);
  }
  const sig = JSON.stringify([active, message, fields]);
  if (sig === riskSig) return;
  riskSig = sig;
  node.dataset.active = String(active);
  if (!fields) {
    node.textContent = message;
    return;
  }
  const items = fields.map(field => {
    const item = element('span', (field.side === 'top' ? '上方 ' : '下方 '), field.hit ? 'risk-hit' : '');
    item.append(element('b', field.value, field.side), ' · ' + field.state);
    return item;
  });
  node.replaceChildren(...items, element('span', message));
}

let readoutSig = '';
function readout() {
  const bar = (hover != null ? barsByTime.get(hover) : null) ?? bars.at(-1);
  if (!bar) return;
  const band = data.boll.lines.get(bar.time);
  const pieces = [
    stamp(bar.time) + (bar.time === data.closed_through ? ' · 未收盘' : ' · 开盘'),
    '开 ' + price(bar.open), '高 ' + price(bar.high), '低 ' + price(bar.low),
    '收 ' + price(bar.close),
  ];
  if (!inChan) pieces.push('量 ' + volume.format(bar.volume));
  const bands = band ? bandSeries.map(({ key, label, color }) => ({
    key, color, text: label + ' ' + price(band[key]),
  })) : null;
  const bandTag = band ? (bar.time === data.closed_through ? '实时' : '收盘') : '需连续 20 根行情';
  const study = activePane !== 'off';
  let labels = [], note = '';
  if (study) {
    const macd = activePane === 'macd';
    const time = Math.min(bar.time, data.closed_through - data.seconds);
    const values = (macd ? macdReadings : readings).get(time);
    if (!values) {
      note = !macd ? '当前 K 线的连续数据不足' :
        Array.isArray(data.macd) ? 'MACD 需要 34 根连续的已收盘 K 线' : '当前行情服务未提供 MACD 数据';
    } else {
      labels = (macd ? macdIndicators : indicators).flatMap(([name, color], i) => {
        if (inChan && !layouts[activePane].indexes.includes(i)) return [];
        return [{ text: name + ' ' + values[i].toFixed(macd ? 4 : 1),
          color: color ?? macdColor(values[i]) }];
      });
      if (macd) labels.unshift({ text: '12 / 26 / 9', color: null });
      labels.push({ text: stamp(time + data.seconds) + ' 收盘', color: null });
    }
  }
  const sig = JSON.stringify([bar.time, bar.open, bar.high, bar.low, bar.close, bar.volume,
    bar.time === data.closed_through, inChan, showBands, bands, bandTag, labels, note, study]);
  if (sig === readoutSig) return;
  readoutSig = sig;
  byId('readout').replaceChildren(...pieces.map(t => element('span', t)));
  const valuesNode = byId('band-values');
  valuesNode.hidden = !showBands;
  if (bands) {
    valuesNode.replaceChildren(...bands.map(({ key, color, text }) => {
      const node = element('b', text, key);
      node.style.color = color;
      return node;
    }), element('span', bandTag));
  } else valuesNode.textContent = bandTag;
  const studyNode = byId('values');
  if (!study) {
    studyNode.replaceChildren();
    return;
  }
  if (note) {
    studyNode.textContent = note;
    return;
  }
  studyNode.replaceChildren(...labels.map(({ text, color }) => {
    const node = element('b', text);
    if (color) node.style.color = color;
    return node;
  }));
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
  positionStudyHud();
  requestAnimationFrame(positionStudyHud);
}

function drawDivergence() {
  const show = !inChan && isStructure(mode) && readings.has(selected?.comparison?.time);
  const guide = divergencePoints(show ? selected : null);
  priceGuide.setData(guide.price);
  kGuide?.setData(guide.k);
}

function range(at) {
  rangeAnchor = at;
  const window = visibleWindow(bars, span, at);
  if (!window) return;
  if (window.from === window.to) chart.timeScale().fitContent();
  else chart.timeScale().setVisibleRange(window);
}

function renderRanges() {
  const group = byId('ranges');
  if (group.dataset.timeframe !== timeframe) {
    const options = views[timeframe];
    if (!options.some(([duration]) => duration === span)) span = options[1][0];
    group.replaceChildren(...options.map(([duration, label]) => {
      const button = element('button', label);
      button.type = 'button';
      button.dataset.range = String(duration ?? 'all');
      button.onclick = () => { span = duration; renderRanges(); range(rangeAnchor); };
      return button;
    }));
    group.dataset.timeframe = timeframe;
  }
  const loaded = data?.timeframe === timeframe && bars.length ? bars.at(-1).time - bars[0].time : null;
  for (const button of group.children) {
    button.setAttribute('aria-pressed', String(button.dataset.range === String(span ?? 'all')));
    const partial = loaded != null && button.dataset.range !== 'all' && Number(button.dataset.range) > loaded;
    const label = button.textContent + (partial
      ? ' · 历史不足，仅显示已加载的约 ' + (loaded / 3600).toFixed(1) + ' 小时（' + bars.length + ' 根K线）' : '');
    button.title = label;
    button.setAttribute('aria-label', label);
  }
}

function visibleAlerts() {
  if (reviewing()) return [];
  if (inChan) return chanMarkers(currentView(), chanLayers.all, 'all', chanLayers.points);
  return filterSignals(data, signalMode(), stage, 'all');
}

function selectedWarning() {
  if (!watching() || stage !== 'all' || selected?.stage !== 'band' || !selected.delay_bars) return;
  return data.boll.warnings.find(s => pivotKey(s) === pivotKey(selected));
}

function drawAlerts() {
  const alerts = visibleAlerts();
  const shown = inChan ? currentView() : null;
  const layers = reviewing() ? {zones:quantLayers.background, strokes:quantLayers.background} : chanLayers;
  const latest = inChan && live ? activePullback(data, selected, bars.at(-1)?.close) : null;
  const badges = chanBadges(shown, layers, price, stamp, live);
  drawChan(shown?.chan_price, layers, selected?.point, latest, badges,
    barsByTime);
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
    alerts.push(...data.boll.live);
  }
  const candidate = live ? pendingAlert(data, mode) : null;
  const show = !!candidate;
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
    setText(byId('closed'), stamp(data.closed_through) + ' 收盘 · 提醒暂停');
    setText(byId('chan-count'), geom ?
      geom.fractals.length + ' 个分型 · ' + geom.strokes.length + ' 笔 · ' + geom.zones.length + ' 个笔中枢' :
      '请重启本地看板以加载缠论数据');
    setText(byId('chan-note'), !geom ? '' : chanLayers.all ? '全部分型' : '精选 A 级买卖点');
    return;
  }
  const last = modeAlerts(data, signalMode()).at(-1);
  const hasOriginal = data.alerts.at(-1)?.closed_at === data.closed_through;
  const status = last?.closed_at === data.closed_through ? heading(last) :
    mode === 'deep' && hasOriginal ? '收回不足 1 倍 · 未提醒' : '无新预警';
  setText(byId('closed'), stamp(data.closed_through) + ' 收盘 · ' + status);
  const replay = signalMode() === 'boll' && stage === 'risk';
  const justTurns = signalMode() === 'boll' && stage === 'all';
  const sample = justTurns ? alerts.filter(s => s.stage === 'band') : alerts;
  const { total, intact, directional } = summarize(sample, bars, data.closed_through);
  const rate = n => total ? (100 * n / total).toFixed(1) + '%　' + n + '/' + total : '—';
  setText(byId('sample'), stamp(bars[0].time).slice(0, 5) + ' 起 · 满 6 根的' +
    (replay ? '预警' : justTurns ? '布林顶底' : '记录') + ' ' + total + ' 条' +
    (total > 0 && total < 30 ? ' · 样本少' : ''));
  setText(byId('shortLabel'), mode === 'short' ? duration(3 * data.seconds) + '内未破前顶' : duration(3 * data.seconds) +
    '内无新高/低');
  setText(byId('longLabel'), duration(6 * data.seconds) + (mode === 'short' ? '后下跌' : '后方向吻合'));
  byId('quality').hidden = !isStructure(mode) && mode !== 'short';
  byId('quality').className = mode === 'short' ? 'short' : data.lower_missing ? 'watch' : '';
  setText(byId('quality'), mode === 'short' ?
    (data.research?.state === 'ok' ? '顶空 · 历史对照' : '顶空') :
    data.lower_timeframe + (data.lower_missing ?
    ' 有 ' + data.lower_missing + ' 组数据不完整，已跳过对应趋势确认' : ' 复核'));
  byId('shortLabel').parentElement.title = replay ? '同方向、同一根极值的预警，当根或次根收盘确认' :
    '顶后 3 根内没有更高价，或底后 3 根内没有更低价';
  setText(byId('intactRate'), rate(intact));
  setText(byId('directionRate'), rate(directional));
  if (replay) {
    const keys = new Set(data.boll.alerts.map(pivotKey));
    const confirmed = alerts.filter(s => review(s, bars, data.closed_through).change != null &&
      keys.has(pivotKey(s))).length;
    setText(byId('shortLabel'), '当根或次根确认');
    setText(byId('intactRate'), rate(confirmed));
    setText(byId('longLabel'), '收盘起 ' + duration(6 * data.seconds) + '后方向');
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
  setText(byId('explanation'), stamp(s.closed_at) + ' 收盘 ' + price(s.price) + ' · ' + reason + '。');
  setText(byId('momentum'), momentumNote(s));
  const ref = s.comparison;
  if (ref) {
    setText(byId('divergence'), (ref.divergence ? (top ? '顶背离' : '底背离') : '未见 K 值背离') +
      '　前次' + (top ? '高' : '低') + '点 ' + stamp(ref.time + data.seconds) + '　价格 ' +
      price(ref.price) + ' → ' + price(s.extreme) + '　K ' +
      ref.previous_k.toFixed(1) + ' → ' + ref.pivot_k.toFixed(1) +
      (ref.divergence && readings.has(ref.time) ? '　紫色虚线连接两个极值' : ''));
  }
  const zone = s.zone ? '　重叠区 ' + s.zone.map(price).join(' – ') + '　突破位 ' + price(s.level) :
    '　暂无三段重叠区';
  setText(byId('follow'), origin + ' 收盘的 K 线 · ' + location + zone);
}

let confirmSig = '';
function showConfirmation(s, latest) {
  const strip = byId('chan-confirmation');
  const visible = inChan && s?.stage === 'fractal' && (chanLayers.confirm || s.point || chanLayers.power);
  if (!visible) {
    if (confirmSig) {
      confirmSig = '';
      strip.hidden = true;
      strip.replaceChildren();
    }
    return;
  }
  const top = s.side === 'top';
  const move = (100 * Math.abs(s.price / s.extreme - 1)).toFixed(2) + '%';
  const parts = [
    { tag: 'strong', text: '✓ ' + chartLabel(s) + '确认 ' + stamp(s.closed_at) },
    { tag: 'span', text: '收盘 ' + price(s.price) },
    { tag: 'span', text: '等待 ' + s.delay_bars + ' 根（' + duration(s.delay_bars * data.seconds) + '）' },
    { tag: 'span', text: chaseText(latest, price) || (top ? '从高点回落 ' : '从低点反弹 ') + move,
      className: latest?.chase_risk ? 'chase-risk' : '' },
  ];
  const leg = data.chan_price.strokes.find(l => l.end === s.pivot_time);
  if (s.point || (leg && chanLayers.power)) {
    const ratio = (s.point ?? leg).area_ratio;
    if (s.point?.extreme_reason) parts.push({ tag: 'span', text: 'B级 · 笔锁定确认' });
    else parts.push({ tag: 'span', text: '力度比 ' + areaText(ratio) });
    if (s.point) parts.push({ tag: 'b', text: '参考失效 ' + price(s.point.invalidation_price) });
  }
  const seen = chanSeen.get(keyOf(s));
  if (seen) parts.push({ tag: 'span', text: '本页首次看到 ' + seenFormatter.format(seen) });
  const sig = JSON.stringify(parts);
  if (sig === confirmSig) return;
  confirmSig = sig;
  strip.hidden = false;
  strip.replaceChildren(...parts.map(({ tag, text, className }) => element(tag, text, className ?? '')));
}

function inspect(alert, locate = false) {
  selected = alert;
  byId('evidence').hidden = alert?.stage !== 'short';
  drawDivergence();
  drawAlerts();
  const title = byId('selected');
  title.className = tone(alert);
  setText(title, alert ? chartLabel(alert) + ' ' + price(labelPrice(alert)) :
    inChan ? '分型详情' : '预警详情');
  for (const id of ['follow', 'momentum', 'divergence']) setText(byId(id), '');
  byId('review').hidden = true;
  if (!alert) {
    setText(byId('explanation'), inChan ? '当前筛选范围内暂无已确认分型。' : '当前筛选范围内暂无已收盘预警。');
    return;
  }
  const top = alert.side === 'top';
  if (alert.stage === 'fractal') {
    const leg = data.chan_price.strokes.find(s => s.end === alert.pivot_time);
    setText(byId('explanation'), stamp(alert.pivot_time) + ' 开盘的 K 线出现' +
      (top ? '高点 ' : '低点 ') + price(alert.extreme) + '，' + alert.delay_bars + ' 根后于 ' +
      stamp(alert.closed_at) + ' 收盘确认，收盘价 ' + price(alert.price) + '。');
    if (alert.point?.extreme_reason) {
      const basis = { atr_reversal: '反向回撤', body_engulfing: '确认 K 线实体吞没',
        hist_divergence: 'MACD 柱背驰', dif_divergence: 'DIF 背驰' };
      setText(byId('follow'), 'B级独立信号 · ' + basis[alert.point.extreme_reason] +
        '；分型于 ' + stamp(alert.point.pivot_confirmed_at) + ' 确认，笔锁定后才标记' + chanPointLabel(alert.point) + '。');
    } else setText(byId('follow'), '合并包含关系后，中间一根的高低点均' +
      (top ? '高于' : '低于') + '左右两根。' +
      (leg ? (leg.locked_at == null ? '末笔仍可延伸。' : '该笔于 ' + stamp(leg.locked_at) + ' 固定。') : ''));
    if (locate) locateMarker(alert);
    return;
  } else if (alert.stage === 'short') {
    const evidence = factorText(data.research, alert);
    setText(byId('climate'), evidence.label);
    setText(byId('factor-time'), stamp(alert.closed_at));
    setText(byId('factor-note'), evidence.note);
    setText(byId('forecast'), evidence.score);
    setText(byId('explanation'), stamp(alert.closed_at) + ' 收盘 ' + price(alert.price) +
      '，第 ' + alert.delay_bars + ' 根首次跌破预警低点 ' + price(alert.level) + '。');
    setText(byId('follow'), '前顶 ' + price(alert.extreme) + ' · ' +
      stamp(alert.setup_time + data.seconds) + ' 确认深度顶部 · 冲顶前三根高低点未同时连续抬升');
  } else if (alert.stage === 'band' || alert.stage === 'risk') {
    const notice = observed.get(pivotKey(alert));
    if (notice) setText(byId('momentum'), '本次监控 ' + stamp(notice.at) +
      ' 首次提醒，报价 ' + price(notice.price) + ' · 预警位 ' + price(alert.level));
    const point = (top ? '最高 ' : '最低 ') + price(alert.extreme);
    const outer = (top ? '上轨 ' : '下轨 ') + price(alert.outer);
    const info = stamp(alert.pivot_time) + ' 开盘的 K 线 · ' + point +
      ' · 前一根' + outer + ' · 振幅为此前均幅的 ' + (alert.spread / alert.unit).toFixed(2) + ' 倍';
    if (alert.stage === 'band') {
      setText(byId('explanation'), stamp(alert.closed_at) + ' 收盘 ' + price(alert.price) +
        ' · ' + pattern(alert) + ' · 从' + (top ? '高点回落 ' : '低点反弹 ') +
        alert.recovery.toFixed(2) + ' 倍均幅，回到' + (top ? '上轨 ' : '下轨 ') + price(alert.band) + ' 内侧。');
    } else {
      const { turn, text } = warningOutcome(alert, data);
      const outcome = turn ? stamp(turn.closed_at) + ' 收盘确认' + heading(turn) : text;
      setText(byId('explanation'), stamp(alert.time) + ' 至 ' + stamp(alert.closed_at) +
        ' 期间达到预警条件 · ' + outcome + '。' + (notice ? '' : '回放仅能定位到这根 K 线。'));
    }
    setText(byId('follow'), info);
  } else if (alert.stage) explainStructure(alert);
  else explainOriginal(alert, top);
  const { intact, change } = review(alert, bars, data.closed_through);
  byId('review').hidden = intact == null;
  setText(byId('extreme'), duration(data.seconds * 3) + '内' + (alert.stage === 'short'
    ? (intact ? '未突破前顶' : '已突破前顶') : top
    ? (intact ? '未再创新高' : '已突破高点') : (intact ? '未再创新低' : '已跌破低点')));
  setText(byId('after'), change == null ? '尚未收满 6 根 K 线' :
    duration(data.seconds * 6) + '后' + (change > 0 ? '上涨 ' : change < 0 ? '下跌 ' : '持平 ') +
    Math.abs(change).toFixed(2) + '%');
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
  setText(byId('explanation'), stamp(alert.closed_at) + ' 收盘 ' + price(alert.price) + ' · ' + pattern(alert) + '　' + action +
    '。确认时已从' + (top ? '高点回落 ' : '低点反弹 ') + price(depth) + '（' + distance + '），此前 12 根平均振幅 ' +
    price(alert.unit) + (alert.deep ? '，符合深度收回。' : '，未达到深度收回条件。'));
  const f = followUp(alert, bars, data.closed_through);
  const boundary = (top ? '跌破 ' : '站上 ') + price(f.level);
  const result = {
    waiting: '后续 3 根内，等待收盘' + boundary + '。',
    followed: (f.at ? stamp(f.at) : '') + ' 收盘' + boundary + '。',
    invalid: (f.at ? stamp(f.at) : '') + ' 收盘先' + (top ? '站上 ' : '跌破 ') + price(alert.extreme) + '。',
    expired: '此后 3 根均未收盘' + boundary + '。',
  };
  setText(byId('follow'), result[f.state]);
}

function updateQuantSummary() {
  if (!reviewing()) return;
  const q = data?.quant_overlay;
  const window = chart.timeScale().getVisibleRange();
  setText(byId('quant-summary'), timeframe !== '5m' ? '量化复盘基于 5m 多周期策略' :
    q?.supported && window ? '模拟 · 可见平仓 ' + quantSummary(q, window.from, window.to + 300) :
    q?.message ?? '正在加载模拟复盘');
}

let tradeSig = '';
function tradeHistory() {
  selected = null;
  const q = data?.quant_overlay;
  const trades = q?.trades ?? [];
  const active = trades.find(t => t.id === tradeId) ?? trades.at(-1);
  tradeId = active?.id;
  if (data) setText(byId('closed'), stamp(data.closed_through) + ' 收盘 · 模拟复盘');
  setText(byId('trade-title'), active ? (active.side === 'long' ? '开多' : '开空') +
    ' · ' + (active.pattern === 'turn' ? '反转' : '扫单') + '后突破 · ' + active.exit_reason : '暂无已平仓交易');
  setText(byId('trade-prices'), active ? '止损 ' + price(active.stop_price) + ' · 保本 ' +
    price(active.breakeven_price) + ' · 2.2R 目标 ' + price(active.target_price) : '');
  const rows = trades.slice().reverse().map(t => ({
    id: t.id, entry: t.entry_time,
    head: stamp(t.entry_time) + (t.side === 'long' ? ' 多 ' : ' 空 ') + price(t.entry_price),
    detail: stamp(t.exit_time) + ' ' + t.exit_reason + ' ' + price(t.exit_price) + ' · ' + t.pnl_pct.toFixed(2) + '%',
  }));
  const sig = JSON.stringify([tradeId, rows]);
  if (sig !== tradeSig) {
    tradeSig = sig;
    byId('trade-history').replaceChildren(...rows.map(row => {
      const button = element('button', '');
      button.setAttribute('aria-current', String(row.id === tradeId));
      button.append(element('strong', row.head), element('div', row.detail));
      button.onclick = () => { tradeId = row.id; range(row.entry); tradeHistory(); };
      return button;
    }));
  }
  updateQuantSummary();
  drawAlerts();
}

function updateSelection(reset = false) {
  if (reviewing()) return tradeHistory();
  const alerts = visibleAlerts();
  updateSummary(alerts);
  const selectedKey = keyOf(selected);
  inspect((!reset && alerts.find(s => keyOf(s) === selectedKey)) || alerts.at(-1));
}

function display(result) {
  const first = !data;
  bars = result.candles.map(([time, open, high, low, close, volume]) =>
    ({ time, open, high, low, close, volume }));
  barsByTime = new Map(bars.map(b => [b.time, b]));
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
  setText(byId('source'), bot ?
    '模拟盘 · ' + bot.strategy + (bot.state === 'running' ? ' · 运行中' : ' · ' + bot.state) :
    '币安永续 · ' + timeframe);
  const last = bars.at(-1);
  const move = liveMove(last);
  setText(byId('last'), price(last.close));
  setText(byId('change'), move.text);
  byId('last').className = byId('change').className = move.tone;
  setText(byId('next'), '下次收盘 ' + stamp(data.closed_through + data.seconds));
  const vol = b => ({ time: b.time, value: b.volume, color: b.close >= b.open ? up + '88' : down + '88' });
  if (changed) {
    renderRanges();
    renderLab();
    candles.setData(bars);
    volumes.setData(bars.map(vol));
    renderBands();
    readings = new Map(data.oscillators.map(([time, ...values]) => [time, values]));
    macdReadings = new Map((data.macd ?? []).map(([time, ...values]) => [time, values]));
    renderStudy();
    updateSelection(first || followChan || !!closes.length);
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
      updateSelection();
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
    connection.textContent = stamp(result.as_of).slice(-5) + ' 更新';
    connection.title = '每 15 秒检查当前合约';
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
    quoteRequest?.abort(); quoteRequest = null;
    refreshQuotes();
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
switches('lab-switch', item => { labVariant = item.variant; renderLab(); });
switches('panes', item => {
  if (inChan) chanPane = item.pane;
  else pane = item.pane;
  renderStudy();
});
const moreToggle = byId('more-toggle');
const morePanel = byId('more-panel');
function setMore(open) {
  morePanel.hidden = !open;
  moreToggle.setAttribute('aria-expanded', String(open));
}
moreToggle.onclick = event => {
  event.stopPropagation();
  setMore(morePanel.hidden);
};
document.addEventListener('click', event => {
  if (!morePanel.hidden && !event.target.closest('.more-wrap')) setMore(false);
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && byId('chart-details').open) {
    event.preventDefault();
    byId('chart-details').open = false;
    byId('chart-details').querySelector('summary').focus();
  }
  if (event.key === 'Escape' && !morePanel.hidden) {
    event.preventDefault();
    setMore(false);
    moreToggle.focus();
  }
});
for (const tab of byId('chart-types').querySelectorAll('button')) {
  tab.onclick = () => {
    const target = tab.dataset.chart === 'chan' ? (tab.dataset.view === 'quant' ? 'quant' : 'chan') : 'boll';
    selectPanel(target);
  };
}
function selectPanel(panel) {
  if (currentPanel(inChan, chanView) === panel) return;
  const wasReview = reviewing();
  if (!wasReview) detailOpen[currentPanel(inChan, chanView)] = inspector.open;
  inspector.open = detailOpen[panel] ?? false;
  const state = panelState(panel);
  inChan = state.inChan;
  chanView = state.chanView;
  const url = new URL(location.href);
  if (state.view) url.searchParams.set('view', state.view);
  else url.searchParams.delete('view');
  window.history.replaceState(null, '', url);
  setMore(false);
  byId('chart-details').open = false;
  shortGrid(data?.as_of ?? Math.floor(Date.now() / 1000));
  syncMode();
  renderBands();
  renderStudy();
  byId('toast').querySelector('button').click();
  if (wasReview || reviewing()) changeMarket();
  else updateSelection(true);
  reportState(false, true);
}
byId('stroke-mode').onchange = () => {
  shortSnapshots.clear();
  shortErrors.clear();
  changeMarket();
};
function selectTimeframe(tf, locate = false) {
  if (timeframe === tf) return;
  timeframe = tf;
  if (mode !== 'short') mode = timeframe === '4h' ? mode4h : 'important';
  syncMode();
  changeMarket(locate);
}
byId('quant-five').onclick = () => selectTimeframe('5m');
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
    if (layer === 'all' || layer === 'points') updateSelection();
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
  updateSelection(true);
  reportState(false, true);
});
byId('stages').onchange = event => {
  stage = event.currentTarget.value;
  updateSelection(true);
  if (stage !== 'all' && selected) range(selected.time);
};
function syncMode() {
  const panel = currentPanel(inChan, chanView);
  document.body.classList.toggle('chan-view', inChan);
  document.body.classList.toggle('quant-view', reviewing());
  for (const b of byId('chart-types').querySelectorAll('button')) {
    const target = b.dataset.chart === 'chan' ? (b.dataset.view === 'quant' ? 'quant' : 'chan') : 'boll';
    const active = target === panel;
    b.setAttribute('aria-selected', String(active));
  }
  for (const id of ['chan-tools', 'chan-key', 'chan-summary']) byId(id).hidden = !inChan;
  byId('alert-tools').hidden = inChan;
  byId('short-grid').setAttribute('aria-label', inChan ? '各周期最近买卖点，点击切换周期' : '各周期顶空信号，点击切换周期');
  byId('chart').setAttribute('aria-label', inChan ?
    '缠论 K 线图。顶底标在极值处，打开确认信号后蓝勾标在确认 K 线的收盘价。' : chartDescription);
  byId('quant-tools').hidden = !reviewing();
  byId('quant-drawer').hidden = !reviewing();
  byId('trade-info').hidden = !reviewing() || timeframe !== '5m';
  byId('quant-five').hidden = timeframe === '5m';
  if (reviewing()) {
    byId('chart').setAttribute('aria-label', '5 分钟模拟交易轨迹和风控拦截');
  }
  volumes.applyOptions({ visible: !inChan });
  candles.priceScale().applyOptions({ scaleMargins: { top: 0.16, bottom: inChan ? 0.2 : 0.28 } });
  const bollMode = signalMode() === 'boll';
  byId('stages').hidden = !isStructure(mode) || inChan;
  byId('method').hidden = mode !== 'important';
  byId('risk-switch').hidden = byId('risk-levels').hidden = !bollMode;
  for (const [tf, tile] of shortTiles) {
    const pressed = String(tf === timeframe);
    if (tile.button.getAttribute('aria-pressed') !== pressed) {
      tile.button.setAttribute('aria-pressed', pressed);
      tile.sig = '';
    }
  }
  for (const b of byId('panes').querySelectorAll('button')) {
    b.setAttribute('aria-pressed', String(b.dataset.pane === currentPane()));
  }
  for (const b of byId('modes').querySelectorAll('button')) {
    b.hidden = timeframe !== '4h' && ['classic', 'deep'].includes(b.dataset.mode);
    b.setAttribute('aria-pressed', String(b.dataset.mode === mode));
  }
  renderRanges();
  if (!isStructure(mode)) stage = 'all';
  const stages = byId('stages');
  for (const option of stages.options) {
    option.hidden = !['all', 'trend'].includes(option.value) &&
      (['risk', 'band'].includes(option.value) !== bollMode);
  }
  if (stages.selectedOptions[0]?.hidden) stage = 'all';
  stages.value = stage;
}
function selectMode(next) {
  if (mode === next) return;
  mode = next;
  stage = 'all';
  if (timeframe === '4h') mode4h = mode;
  syncMode();
  renderStudy();
  byId('toast').querySelector('button').click();
  updateSelection(true);
  reportState(false, true);
}
switches('modes', item => { selectMode(item.mode); byId('modes').closest('details').open = false; });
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
    updateSelection(true);
    range(selected?.time);
  }
}
byId('latest').onclick = () => {
  tradeId = null;
  range();
  updateSelection(true);
};
byId('refresh').onclick = refresh;
symbol.onchange = () => {
  paintQuoteValues();
  if (quoteCodes().join(',') !== requestedCodes) refreshQuotes();
  shortSnapshots.clear();
  shortErrors.clear();
  changeMarket();
};
// Quote polling is independent of current-chart notifications. Every visible tick
// makes at most one request; a stale batch can never overwrite a newer selection.
const watchKey = 'swing:watchlist';
const defaultSymbols = Array.from(symbol.options, option => option.value);
let watchSymbols;
try { watchSymbols = savedWatchlist(localStorage.getItem(watchKey), defaultSymbols); }
catch { watchSymbols = [...defaultSymbols]; }
const quoteRows = new Map(), quotes = new Map();
let quoteRequest = null, quoteTimer, clockTimer;
const hostDialog = embedded ? window.frameElement.closest('dialog') : null;
const quotesVisible = () => !document.hidden && (!hostDialog || hostDialog.open);
const dialogVisibility = hostDialog && new MutationObserver(watchVisibility);
dialogVisibility?.observe(hostDialog, { attributes: true, attributeFilter: ['open'] });
const quoteClock = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
});
function updateClock() { setText(byId('clock'), quoteClock.format(Date.now()) + ' UTC+8'); }

function paintQuoteValues() {
  for (const [code, row] of quoteRows) {
    const item = quotes.get(code);
    row.dataset.active = String(code === symbol.value);
    row.querySelector('button').setAttribute('aria-pressed', row.dataset.active);
    setText(row.cells[1], quoteText(item?.last));
    setText(row.cells[2], quoteText(item?.change, { signed: true }));
    setText(row.cells[3], quoteText(item?.change_pct, { signed: true, percent: true }));
    row.dataset.direction = item?.change > 0 ? 'up' : item?.change < 0 ? 'down' : '';
  }
  const current = quotes.get(symbol.value);
  setText(byId('summary-symbol'), symbol.value);
  setText(byId('summary-price'), quoteText(current?.last));
  setText(byId('summary-change'), quoteText(current?.change, { signed: true }) + ' (' +
    quoteText(current?.change_pct, { signed: true, percent: true }) + ')');
  byId('summary-change').dataset.direction = current?.change > 0 ? 'up' : current?.change < 0 ? 'down' : '';
  const total = current?.quote_volume;
  setText(byId('summary-volume'), Number.isFinite(total) ? volume.format(total) : '—');
  byId('summary-volume').title = Number.isFinite(total) ? quoteText(total) + ' USDT' : '24h 成交额不可用';
}
function selectSymbol(code) {
  if (symbol.value === code) return;
  if (!Array.from(symbol.options).some(o => o.value === code)) symbol.add(new Option(code, code));
  symbol.value = code;
  symbol.dispatchEvent(new Event('change'));
}
function rebuildWatchRows() {
  quoteRows.clear();
  const nodes = watchSymbols.map(code => {
    const row = document.createElement('tr');
    row.dataset.symbol = code;
    const label = document.createElement('th');
    label.scope = 'row';
    const choose = element('button', code.slice(0, -4));
    choose.type = 'button';
    choose.title = code;
    choose.setAttribute('aria-label', '查看 ' + code);
    label.append(choose);
    row.append(label);
    row.insertCell(); row.insertCell(); row.insertCell();
    const remove = element('button', '×', 'watch-remove');
    remove.type = 'button';
    remove.setAttribute('aria-label', '移除 ' + code);
    remove.title = '移除 ' + code;
    row.insertCell().append(remove);
    quoteRows.set(code, row);
    return row;
  });
  byId('watchlist-rows').replaceChildren(...nodes);
  byId('watchlist-empty').hidden = watchSymbols.length !== 0;
  paintQuoteValues();
}
function persistWatchlist() {
  try { localStorage.setItem(watchKey, JSON.stringify(watchSymbols)); }
  catch { /* Browsers without storage still support a session-local list. */ }
}
function quoteCodes() { return [...new Set([...watchSymbols, symbol.value])]; }
let requestedCodes = '';
async function refreshQuotes() {
  if (!quotesVisible()) return;
  const codes = quoteCodes().join(',');
  if (quoteRequest && requestedCodes === codes) return;
  quoteRequest?.abort();
  requestedCodes = codes;
  const request = quoteRequest = new AbortController();
  try {
    syncLogin();
    const response = await fetch('/api/v1/swing-alerts/watchlist?' + new URLSearchParams({ symbols: codes }), {
      headers: access ? { Authorization: 'Bearer ' + access } : {},
      signal: request.signal, cache: 'no-store', redirect: 'error',
    });
    if (!response.ok) throw new Error('HTTP ' + response.status);
    const payload = await response.json();
    if (request.signal.aborted || request !== quoteRequest) return;
    if (!Array.isArray(payload.items) || !Number.isFinite(payload.updated_at)) throw new Error('行情响应不完整');
    quotes.clear();
    for (const item of payload.items) if (item?.symbol) quotes.set(item.symbol, item);
    const missing = watchSymbols.filter(code => !Number.isFinite(quotes.get(code)?.last)).length;
    setText(byId('watchlist-status'), '24h 行情 · ' + quoteClock.format(payload.updated_at * 1000) +
      ' 更新' + (missing ? ' · ' + missing + ' 个无报价' : ''));
  } catch (err) {
    if (request.signal.aborted || request !== quoteRequest) return;
    quotes.clear();
    setText(byId('watchlist-status'), '24h 行情未更新 · ' + err.message);
  } finally {
    if (request === quoteRequest) { quoteRequest = null; paintQuoteValues(); }
  }
}
function watchVisibility() {
  clearInterval(quoteTimer); clearInterval(clockTimer);
  if (!quotesVisible()) { quoteRequest?.abort(); quoteRequest = null; return; }
  updateClock();
  clockTimer = setInterval(updateClock, 1000);
  refreshQuotes();
  quoteTimer = setInterval(refreshQuotes, 15000);
}
byId('watchlist-rows').addEventListener('click', event => {
  const row = event.target.closest('tr[data-symbol]');
  if (!row) return;
  const code = row.dataset.symbol;
  if (!event.target.closest('.watch-remove')) { selectSymbol(code); return; }
  const index = watchSymbols.indexOf(code);
  if (index < 0) return;
  watchSymbols.splice(index, 1);
  persistWatchlist();
  rebuildWatchRows();
  // Removing the last favourite leaves the visible chart intact, not a blank or invalid symbol.
  if (code === symbol.value && watchSymbols.length) selectSymbol(watchSymbols[index] ?? watchSymbols.at(-1));
  refreshQuotes();
  (quoteRows.get(watchSymbols[index] ?? watchSymbols.at(-1))?.querySelector('button') ?? byId('watchlist-add-btn')).focus();
});
const addForm = byId('watchlist-add-form'), addInput = byId('watchlist-input'), addBtn = byId('watchlist-add-btn');
function setAddOpen(open) {
  addForm.hidden = !open;
  addBtn.setAttribute('aria-expanded', String(open));
  if (open) addInput.focus(); else addBtn.focus();
}
addBtn.onclick = () => setAddOpen(addForm.hidden);
addInput.oninput = () => addInput.setCustomValidity('');
addForm.onkeydown = event => { if (event.key === 'Escape') setAddOpen(false); };
addForm.onsubmit = event => {
  event.preventDefault();
  const code = watchSymbol(addInput.value);
  if (!code || watchSymbols.includes(code)) {
    addInput.setCustomValidity(!code ? '请输入以 USDT 结尾的合约代码，例如 DOGEUSDT。' : '该合约已在自选列表。');
    addInput.reportValidity();
    return;
  }
  watchSymbols.push(code);
  if (!Array.from(symbol.options).some(o => o.value === code)) symbol.add(new Option(code, code));
  persistWatchlist();
  rebuildWatchRows();
  refreshQuotes();
  addForm.reset(); setAddOpen(false);
};
for (const code of watchSymbols) if (!defaultSymbols.includes(code)) symbol.add(new Option(code, code));
if (watchSymbols.length && !watchSymbols.includes(symbol.value)) symbol.value = watchSymbols[0];
rebuildWatchRows();
watchVisibility();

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
  readoutSig = riskSig = tradeSig = '';
  for (const tile of shortTiles.values()) tile.sig = '';
  updateQuantSummary();
  setText(byId('trade-title'), '');
  setText(byId('trade-prices'), '');
  drawChan(null, chanLayers);
  setText(byId('chan-count'), '');
  setText(byId('chan-note'), '');
  byId('band-values').replaceChildren();
  renderBands();
  renderRisk();
  byId('evidence').hidden = true;
  renderLab();
  bars = [];
  barsByTime.clear();
  readings.clear();
  macdReadings.clear();
  byId('values').replaceChildren();
  renderStudy();
  draw([], [], null);
  candles.setData([]);
  volumes.setData([]);
  byId('toast').querySelector('button').click();
  for (const id of ['last', 'change', 'closed', 'next', 'readout', 'trade-history', 'follow', 'explanation',
    'source', 'momentum', 'divergence']) {
    byId(id).replaceChildren();
  }
  setText(byId('selected'), inChan ? '分型详情' : '预警详情');
  byId('selected').className = '';
  byId('review').hidden = true;
  byId('stats').hidden = true;
  connection.textContent = '正在加载 ' + symbol.value + ' · ' + timeframe;
  connection.dataset.state = '';
  refresh();
}
chart.timeScale().subscribeVisibleTimeRangeChange(updateQuantSummary);
function hitAt(point) {
  if (!point || !reviewing()) return;
  return hits.findLast(h => Math.hypot(h.x-point.x,h.y-point.y) <= 9);
}
chart.subscribeCrosshairMove(({time, point}) => {
  hover = time;
  readout();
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
    if (hit?.id) { tradeId = hit.id; tradeHistory(); byId('quant-drawer').open = true; }
    return;
  }
  const matches = markersAt(visibleAlerts(), event.time, inChan && chanLayers.confirm);
  const prior = selectedWarning();
  if (!matches.length && prior && prior.time === event.time) {
    stage = 'risk';
    syncMode();
    updateSelection(true);
    matches.push(prior);
  }
  if (!matches.length) return;
  const index = matches.findIndex(s => keyOf(s) === keyOf(selected));
  const item = matches[(index + 1) % matches.length];
  if (item) {
    inspect(item);
    inspector.open = byId('chart-details').open = true;
  }
});
window.addEventListener('pagehide', event => {
  if (event.persisted) return; // A page in the back-forward cache can resume unchanged.
  clearInterval(clockTimer); clearInterval(quoteTimer); quoteRequest?.abort();
  dialogVisibility?.disconnect();
  resizeObserver.disconnect();
  cancelAnimationFrame(resizeFrame);
});
document.addEventListener('visibilitychange', () => {
  watchVisibility();
  if (!document.hidden && login.hidden && !byId('refresh').disabled) refresh();
});
syncMode();
refresh();
