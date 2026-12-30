import { CandlestickSeries, HistogramSeries, LineSeries, LineStyle, PriceScaleMode, createChart } from './chart.mjs';
import {
  chartView, drawRegistryOverlay, weeklyScaleRange, strategySummary, candlePriceDigits, orderPrice,
  indexQuantMarkers, quantMarkerDetail, markerHitChoice, markerCycleMembers, hitRegistryAt, chooseStrategy, strategyTimeframe, layerVisible, areaText, chanSummary, activePullback, chanBadges, chaseText, chanPointLabel,
  alertOverlay, chanMarkers, chanOverlay, chartLabel, followUp, freshCloses, heading, modeAlerts,
  labelPrice, macdColor, markersAt, markerTime, newChanFractals, pattern,
  divergencePoints, duration, indicatorSelection, keyOf, momentumNote, pollDelay, review,
  shortSummary, summarize, tone, views, visibleWindow,
  factorText, regimeBreakdown, researchRow, bollingerStudy, freshBandRisks, pivotKey, warningOutcome,
  indicatorPreferences, indicatorKeys, studyKeys, sidebarCollapsed, watchSymbol, savedWatchlist, quoteText,
} from './signals.js?v=chan-hierarchy';
import { computeIndicator, publishedIndicator } from './indicators.js?v=market-indicators';
import { localLogin } from './session.js';

const byId = id => document.getElementById(id);
const setText = (node, text) => { if (node.textContent !== text) node.textContent = text; };
const extendedChan = new URLSearchParams(location.search).get('extended') === 'true';
const defaultSymbols = ['ETHUSDT', 'BTCUSDT', 'SOLUSDT', 'BNBUSDT', 'SKHYNIXUSDT', 'MUUSDT', 'SNDKUSDT', 'NVDAUSDT', 'ANTUSDT', 'XAUUSDT', 'XAGUSDT'];
let activeSymbol = defaultSymbols[0];
byId('history-open').onclick=()=>{
  const query=new URLSearchParams({symbol:activeSymbol});
  window.open('/swing-alerts/history?'+query,'_blank','noopener');
};
const symbolBadge = byId('active-symbol-badge');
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
  symbolBadge.setAttribute('aria-expanded', String(!sidebarHidden));
  symbolBadge.title = sidebarHidden ? '展开自选表，切换合约' : '当前合约 · 在右侧自选表切换';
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
symbolBadge.onclick = () => {
  if (sidebarHidden) sidebarToggle.click();
  (sidebar.querySelector('tr[data-active="true"] th button') ?? byId('watchlist-add-btn')).focus();
};
const timeOptions = {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
};
const formatter = new Intl.DateTimeFormat('zh-CN', timeOptions);
const seenFormatter = new Intl.DateTimeFormat('zh-CN', { ...timeOptions, second: '2-digit' });
const stamp = t => formatter.format(t * 1000);
const volume = new Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 2 });
let orderDigits = null;
const priceDigits = n => {
  if (Number.isInteger(orderDigits)) return Math.min(8, Math.max(2, orderDigits));
  if (Number.isFinite(n) && n !== 0 && Math.abs(n) < 1) {
    return Math.min(8, Math.max(2, Math.ceil(-Math.log10(Math.abs(n))) + 2));
  }
  return 2;
};
const price = n => {
  if (!Number.isFinite(n)) return '—';
  const digits = priceDigits(n);
  return n.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
};
const logScaleKey = 'swing:log-scale';
let logScale = false;
let appliedPriceDigits = 2;
let latestJump = null;
try { logScale = localStorage.getItem(logScaleKey) === '1'; } catch { /* session only */ }
function detectPriceJump(items, threshold = 3) {
  let jump = null;
  for (let i = 1; i < items.length; i++) {
    const prev = items[i - 1].close, curr = items[i].close;
    if (prev > 0 && curr > 0 && Math.max(curr / prev, prev / curr) >= threshold) jump = items[i];
  }
  return jump;
}
function updateJumpNotice() {
  const node = byId('jump-notice');
  if (!node) return;
  node.hidden = !latestJump;
  if (!latestJump) return;
  const day = stamp(latestJump.time).slice(0, 5);
  setText(node, logScale ? '含跳变 ' + day : '含跳变 ' + day + ' · 对数');
  node.title = '检测到相邻 K 线价格跳变 ≥3 倍（可能为未复权拆股/合股），点击切换对数坐标';
}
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
  rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.1, bottom: 0.2 } },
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
const mainDefs = {
  ma:[['ma5','MA5','#d97706'],['ma20','MA20','#2563eb'],['ma60','MA60','#9333ea'],['ma200','MA200','#334155']],
  ema:[['ema12','EMA12','#827219'],['ema26','EMA26','#0084a0'],['ema50','EMA50','#ab567c'],['ema200','EMA200','#677d52']],
  boll:[['upper','上轨','#bf516b'],['mid','中轨','#506eab'],['lower','下轨','#078975']],
  vwap:[['vwap','VWAP','#9b691a']],
};
const mainSeries = new Map();
const indicatorCache = new Map();
const candles = chart.addSeries(CandlestickSeries, {
  upColor: up, downColor: down, wickUpColor: up, wickDownColor: down, borderVisible: false,
  priceFormat: { type: 'custom', formatter: price, minMove: 0.01 },
});
let volumes;
function applyScaleMode() {
  candles.priceScale().applyOptions({
    mode: logScale ? PriceScaleMode.Logarithmic : PriceScaleMode.Normal,
  });
  const btn = byId('scale-log');
  if (btn) btn.setAttribute('aria-pressed', String(logScale));
  updateJumpNotice();
}
function resetAutoScale() {
  candles.priceScale().applyOptions({ autoScale: true });
  studies[0]?.series.priceScale().applyOptions({ autoScale: true });
}
applyScaleMode();
const volumePoint = b => ({time:b.time,value:b.volume,color:b.close>=b.open?up+'88':down+'88'});
let badgeBounds = [];
const draw = alertOverlay(chart, candles, price, stamp, () => badgeBounds, (ctx, size) => {
  hits = drawRegistryOverlay(ctx, data?.strategy,
    t => chart.timeScale().timeToCoordinate(Math.floor(t/(data?.seconds ?? 1))*(data?.seconds ?? 1)),
    p => candles.priceToCoordinate(p), size, chanLayers, tradeId, selectedRegistryMarker,
    {barsByTime,seconds:data?.seconds??1,digits:orderDigits,formatTime:stamp});
}, (first,last) => weeklyScaleRange(data?.strategy,chanLayers,tradeId,first,last));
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
const strategySelect = byId('strategy-select');
let strategyCatalog = [], strategy = null, storedStrategy, storedBoll, storedIndicators;
try {
  storedBoll = localStorage.getItem('swing:boll-overlay');
  storedIndicators = localStorage.getItem('swing:indicators');
  storedStrategy = localStorage.getItem('swing:strategy');
} catch { /* session only */ }
const preferences = indicatorPreferences(storedIndicators, storedBoll, location.search);
const strategyMeta = () => strategyCatalog.find(s => s.id === strategy);
const inspector = byId('inspector');
let chanLayers = {};
const layerPreferences = new Map();
let tradeId = null, selectedRegistryMarker = null, hits = [];
const structureView = () => strategyMeta()?.renderer === 'chan-structure';
const reviewing = () => !structureView();
const tip = element('div', '', 'quant-tip');
tip.hidden = true;
byId('chart').append(tip);
const currentView = () => chartView(data, reviewing() ? 'quant' : 'focus', chanLayers.all);
const chanSeen = new Map();
let pane = preferences.pane;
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
let quantEventsByTime = new Map(), quantTradesById = new Map(), quantMarkersById = new Map();
let markerCycle = null;
let timeframe = '4h';
let span = views[timeframe][1][0];
let rangeAnchor;
let stage = 'all';
const watching = () => preferences.markers && preferences.liveAlerts;
// Only actual notices from this market in this open viewer. Never infer a
// historical intrabar time from a completed candle.
const observed = new Map();
let activePane = 'off';
let studies = [];
let readings = new Map();
// Published studies retain the exact closed-candle values included with the existing
// response. New studies are pure functions of the loaded bars; no second request.
const publishedStudies = new Set(['macd','kdj','rsi','adx','squeeze','bottom']);
const layouts = {
  kdj:{series:[['k','K','#1569b0'],['d','D','#b65c08'],['j','J','#8547ba']],levels:[20,80]},
  rsi:{series:[['rsi','RSI','#007c66']],levels:[30,50,70]},
  macd:{series:[['hist','柱',null],['dif','DIF','#1569b0'],['dea','DEA','#c2610d']],levels:[0]},
  atr:{series:[['atr','ATR14','#b16b21']],levels:[]},
  obv:{series:[['obv','OBV','#1569b0'],['obvMa20','OBV-MA20','#b65c08']],levels:[]},
  adx:{series:[['adx','ADX14','#754ba1'],['plus_di','+DI','#007c66'],['minus_di','−DI','#be405b']],levels:[20,25]},
  squeeze:{series:[['squeeze_momentum','动量',null]],levels:[0]},
  bottom:{series:[['bollinger_percent_b','布林 %B','#1569b0']],levels:[0,1]},
};
const squeezeLabels = {compressed:'收缩中',released:'刚解除收缩',open:'未收缩'};
const bandLabels = {below:'收盘低于下轨',reclaimed:'收盘收回下轨',above_or_at:'收盘在下轨及以上'};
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
    selectTimeframe(tf);
  };
  shortTiles.set(tf, { button, detail, context, label: name.textContent, sig: '' });
}

function shortGrid(now) {
  for (const [tf, tile] of shortTiles) {
    const { button, detail, context } = tile;
    const item = chanSummary(shortSnapshots.get(tf), activeSymbol, tf, now);
    const problem = shortErrors.get(tf);
    const pressed = tf === timeframe;
    let title, detailText, side = '', contextText = '';
    if (!item) {
      detailText = problem ? '未更新' : '待更新';
      title = problem || tile.label + ' · 正在核对收盘';
    } else {
      const p = item.latest;
      side = p?.side ?? '';
      detailText = p ? chanPointLabel(p) + ' ' + quoteText(p.extreme) : '无买卖点';
      contextText = item.position;
      title = p ? tile.label + ' · ' + chanPointLabel(p) + ' ' + price(p.extreme) + ' · ' + item.position + ' · ' + stamp(p.confirmed_at) +
        ' 收盘确认 ' + price(p.confirm_price) + ' · 参考失效 ' + price(p.invalidation_price) :
        tile.label + ' · ' + item.position + ' · 暂无买卖点';
    }
    if (!supportsTimeframe(tf)) title+=' · 当前策略不支持该周期';
    const current = !!item?.latest && item.latest.confirmed_at === shortSnapshots.get(tf)?.closed_through;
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
    if (tf === timeframe || shortSummary(shortSnapshots.get(tf), activeSymbol, tf, now)) continue;
    getData(signal, tf, true).then(result => {
      if (signal.aborted || result.symbol !== activeSymbol) return;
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
  byId('lab-market').textContent = activeSymbol.slice(0, -4) + ' / USDT';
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

// Only render paths populate the cache. The crosshair never calculates indicators.
function indicatorMap(type) {
  if (!indicatorCache.has(type)) {
    const map = !data || !bars.length ? new Map() :
      type==='boll' && data.boll ? data.boll.lines : publishedStudies.has(type) ?
        publishedIndicator(type,data) : computeIndicator(type,bars,data.seconds);
    indicatorCache.set(type,map);
  }
  return indicatorCache.get(type);
}
function indicatorRows(map,key,histogram=false) {
  return Array.from(map,([time,row])=>({time,value:row[key],
    ...(histogram&&Number.isFinite(row[key])?{color:macdColor(row[key])+'b0'}:{})}))
    .filter(p=>Number.isFinite(p.value));
}
function syncSeries(item,map,replace) {
  const time=bars.at(-1)?.time, value=map.get(time)?.[item.key];
  if (!replace && item.ready && Number.isFinite(value)) {
    item.series.update({time,value,...(item.histogram?{color:macdColor(value)+'b0'}:{})});
  } else if (replace || !item.ready || (item.lastTime===time && !Number.isFinite(value))) {
    item.series.setData(indicatorRows(map,item.key,item.histogram));item.ready=true;
  }
  item.lastTime=Number.isFinite(value)?time:null;
}
function renderMainIndicators(replace=true) {
  for (const [type,defs] of Object.entries(mainDefs)) {
    if (!preferences[type]) {
      for (const item of mainSeries.get(type) ?? []) chart.removeSeries(item.series);
      mainSeries.delete(type);indicatorCache.delete(type);continue;
    }
    if (!mainSeries.has(type)) {
      mainSeries.set(type,defs.map(([key,label,color])=>({key,label,color,series:chart.addSeries(LineSeries,{
        color,lineWidth:1.5,lineStyle:type==='boll'&&key==='mid'?LineStyle.Dashed:LineStyle.Solid,
        priceLineVisible:false,lastValueVisible:false,crosshairMarkerRadius:2,
        autoscaleInfoProvider:()=>null,
      })})));
    }
    const map=indicatorMap(type);
    for (const item of mainSeries.get(type)) syncSeries(item,map,replace);
  }
  if (preferences.vol) {
    if (!volumes) {
      volumes=chart.addSeries(HistogramSeries,{priceScaleId:'volume',priceFormat:{type:'volume'},
        priceLineVisible:false,lastValueVisible:false});
      volumes.priceScale().applyOptions({scaleMargins:{top:0.86,bottom:0}});
      volumes.setData(bars.map(volumePoint));
    } else if (replace) volumes.setData(bars.map(volumePoint));
    else if (bars.length) volumes.update(volumePoint(bars.at(-1)));
  } else if (volumes) { chart.removeSeries(volumes);volumes=undefined; }
}

let riskSig = '';
function renderRisk() {
  const node = byId('risk-levels');
  const bollMode = preferences.markers;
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
const chartValue = v => Math.abs(v)>=1 ? price(v) : quoteText(v);
const eventsAt = time => (quantEventsByTime.get(time)??[]).filter(m=>layerVisible(m,chanLayers));
const eventDetail = marker => quantMarkerDetail(marker,orderDigits,quantTradesById.get(marker.trade_id),stamp);
const eventMembers = (hit,time) => markerCycleMembers(hit?.markers??eventsAt(time),
  markerCycle,selectedRegistryMarker,quantMarkersById,m=>layerVisible(m,chanLayers));
const eventsDetail = markers => (markers.length>1 ? markers.length+' 个事件 · 点击轮换：' : '')+
  markers.map(eventDetail).join('；');
function readout() {
  const bar = (hover != null ? barsByTime.get(hover) : null) ?? bars.at(-1);
  if (!bar || !data) return;
  const open=bar.time===data.closed_through;
  const pieces = [
    stamp(bar.time)+(open?' · 未收盘':' · 开盘'),
    '开 '+price(bar.open),'高 '+price(bar.high),'低 '+price(bar.low),'收 '+price(bar.close),
  ];
  if (preferences.vol) pieces.push('量 '+volume.format(bar.volume));
  const events = hover != null ? eventsAt(bar.time) : [];
  if (events.length) pieces.push(events.length+(reviewing()?' 个量化事件':' 个线段事件')+' · 点击查看');
  const groups=[];
  for (const [type,defs] of Object.entries(mainDefs)) {
    if (!preferences[type]) continue;
    const value=indicatorCache.get(type)?.get(bar.time);
    const labels=defs.map(([key,label,color])=>({
      color,text:(type==='vwap'&&data.seconds===86400?'VWAP20':label)+' '+
        (Number.isFinite(value?.[key])?chartValue(value[key]):'—'),
    }));
    groups.push({type,labels,tag:open?'实时':'收盘'});
  }
  const study=activePane!=='off';
  let labels=[],note='';
  if (study) {
    const published=publishedStudies.has(activePane);
    const macdPreview=activePane==='macd'&&open;
    const time=published&&activePane!=='macd'?Math.min(bar.time,data.closed_through-data.seconds):bar.time;
    const values=indicatorCache.get(activePane)?.get(time);
    const format=v=>activePane==='macd'?v.toFixed(4):
      ['kdj','rsi','adx'].includes(activePane)?v.toFixed(1):
      activePane==='bottom'?v.toFixed(2):chartValue(v);
    labels=layouts[activePane].series.filter(([key])=>Number.isFinite(values?.[key])).map(([key,label,color])=>({
      text:label+' '+format(values[key]),color:color??macdColor(values[key]),
    }));
    if (!labels.length) note=macdPreview?'MACD 当前K线预览不可用 · 未收盘':'连续数据不足 · '+activePane.toUpperCase();
    else {
      if (activePane==='macd') labels.unshift({text:'12 / 26 / 9',color:null});
      const context=activePane==='squeeze'?squeezeLabels[values.squeeze_state]:
        activePane==='bottom'?bandLabels[values.lower_band_state]:null;
      if (context) labels.push({text:context,color:null});
      if (activePane==='bottom' && values.selloff_volume_spike) labels.push({text:'放量下跌',color:null});
      labels.push({text:macdPreview?seenFormatter.format(data.as_of*1000)+' · 未收盘 · 实时预览':
        published?stamp(time+data.seconds)+' 收盘':
        stamp(time)+(open?' 未收盘 · 实时':' 开盘'),color:null});
    }
  }
  const sig=JSON.stringify([pieces,groups,labels,note,study]);
  if (sig===readoutSig) return;
  readoutSig=sig;
  byId('readout').replaceChildren(...pieces.map(t=>element('span',t)));
  const valuesNode=byId('indicator-values');
  valuesNode.hidden=!groups.length;
  valuesNode.replaceChildren(...groups.map(({type,labels,tag})=>{
    const row=element('div','','indicator-readout');row.dataset.indicator=type;
    for (const {color,text} of labels) {const n=element('b',text);n.style.color=color;row.append(n);}
    row.append(element('span',tag));return row;
  }));
  const studyNode=byId('values');
  if (!study) {studyNode.replaceChildren();return;}
  if (note) {studyNode.textContent=note;return;}
  studyNode.replaceChildren(...labels.map(({text,color})=>{
    const node=element('b',text);if(color)node.style.color=color;return node;
  }));
}
function renderStudy(replace=true) {
  const next=pane, macd=next==='macd', previous=activePane;
  if (next!==activePane) {
    if (kGuide) chart.removeSeries(kGuide);
    kGuide=undefined;
    for (const {series} of studies) chart.removeSeries(series);
    studies=[];
    indicatorCache.delete(previous);
    activePane=next;
    if (next!=='off') {
      const {series:defs,levels}=layouts[next];
      studies=defs.map(([key,label,color])=>{
        const histogram=key==='hist'||key==='squeeze_momentum';
        const precision=next==='squeeze'?Math.max(4,orderDigits??0):
          macd||next==='atr'?4:['bottom','obv'].includes(next)?2:1;
        const options={priceLineVisible:false,lastValueVisible:false,
          priceFormat:next==='obv'?{type:'volume'}:{type:'price',precision,minMove:10**(-precision)}};
        const series=histogram?chart.addSeries(HistogramSeries,{...options,base:0},1):
          chart.addSeries(LineSeries,{...options,color,lineWidth:1.5,crosshairMarkerRadius:3},1);
        return {key,series,histogram};
      });
      if (next==='kdj') kGuide=chart.addSeries(LineSeries,{...guideOptions},1);
      chart.panes()[0].setStretchFactor(macd?7:3);
      chart.panes()[1].setStretchFactor(macd?3:1);
      studies[0].series.priceScale().applyOptions({scaleMargins:{top:0.16,bottom:0.14}});
      for (const level of levels) studies[0].series.createPriceLine({
        price:level,color:macd?'#8596a2':'#b4c4cf',lineWidth:1,lineStyle:LineStyle.Dashed,axisLabelVisible:false});
    }
    replace=true;
  }
  if (next!=='off') {
    const map=indicatorMap(next);
    for (const item of studies) syncSeries(item,map,replace);
  }
  drawDivergence();
  readout();
  positionStudyHud();
  requestAnimationFrame(positionStudyHud);
}

function drawDivergence() {
  const show = preferences.markers && readings.has(selected?.comparison?.time);
  const guide = divergencePoints(show ? selected : null);
  priceGuide.setData(guide.price);
  kGuide?.setData(guide.k);
}

function range(at) {
  rangeAnchor = at;
  const window = visibleWindow(bars, span, at);
  if (!window) return;
  candles.priceScale().applyOptions({ autoScale: true });
  studies[0]?.series.priceScale().applyOptions({ autoScale: true });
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

const currentIndicators = () => indicatorSelection(data, 'boll', stage, preferences.markers);
function visibleAlerts(markers = currentIndicators().markers) {
  const strategyMarkers = reviewing() ? [] : chanMarkers(currentView(), chanLayers.all, 'all', chanLayers.points);
  return strategyMarkers.concat(markers);
}
function liveIndicatorAlerts() {
  if (!preferences.markers || !live || !data) return [];
  const risks = watching() && ['all', 'risk'].includes(stage) ? data.boll.live : [];
  return risks;
}
function selectedWarning() {
  if (!watching() || stage !== 'all' || selected?.stage !== 'band' || !selected.delay_bars) return;
  return data.boll.warnings.find(s => pivotKey(s) === pivotKey(selected));
}

function drawAlerts() {
  const alerts = visibleAlerts();
  const shown = currentView();
  const layers = reviewing() ? {zones:chanLayers.background, strokes:chanLayers.background} : chanLayers;
  const latest = !reviewing() && live && selected?.stage === 'fractal' ? activePullback(data, selected, bars.at(-1)?.close) : null;
  const badges = chanBadges(shown, layers, price, stamp, live);
  drawChan(shown?.chan_price, layers, selected?.point, latest, badges,
    barsByTime);
  showConfirmation(selected, latest);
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
  const liveMarkers = liveIndicatorAlerts();
  alerts.push(...liveMarkers);
  const candidate = liveMarkers.find(marker => marker.pending && marker.stage !== 'risk');
  const show = !!candidate;
  byId('preview').hidden = !show;
  if (show) {
    byId('preview').className = candidate.side;
    byId('preview').textContent = chartLabel(candidate);
  }
  draw(bars, alerts, keyOf(selected), !reviewing() && chanLayers.confirm);
}

function reportState(fresh = false, reset = false) {
  if (!embedded || !live) return;
  if (!preferences.markers) {
    tellHost('state', { text: data.symbol.slice(0, -4) + ' ' + timeframe + ' · 预警已关', state: '', reset });
    return;
  }
  const pending = watching() && data.boll.live.at(-1);
  const latest = modeAlerts(data, 'boll').at(-1);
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
  const geom = data.chan_price;
  const hierarchy = data.chan_hierarchy;
  setText(byId('chan-count'), geom ?
      geom.fractals.length + ' 个分型 · ' + geom.strokes.length + ' 笔 · ' + geom.zones.length + ' 个笔中枢' :
      '请重启本地看板以加载缠论数据');
  let summary = !geom ? '' : chanLayers.all ? '全部分型' : '精选 A 级买卖点';
  if (hierarchy && ['segments','segmentZones','higherZones','segmentPoints'].some(key=>chanLayers[key])) {
    const confirmed = hierarchy.segments.filter(s=>s.confirmed_at!=null);
    const last = confirmed.at(-1);
    summary = [confirmed.length+' 条已确认线段',hierarchy.segment_zones.length+' 个线段中枢',
      hierarchy.higher_zones.length+' 个高一级中枢',hierarchy.audit.ok?'自检通过':'结构自检有异常',
      last&&'最近线段 '+stamp(last.confirmed_at)+' 收盘确认'].filter(Boolean).join(' · ');
  }
  setText(byId('chan-note'), summary);
  if (!preferences.markers) {
    byId('stats').hidden = byId('quality').hidden = true;
    setText(byId('closed'), stamp(data.closed_through) + ' 收盘 · 预警已关');
    return;
  }
  const last = modeAlerts(data, 'boll').at(-1);
  const status = last?.closed_at === data.closed_through ? heading(last) : '无新布林预警';
  setText(byId('closed'), stamp(data.closed_through) + ' 收盘 · ' + status);
  const replay = stage === 'risk';
  const justTurns = stage === 'all';
  const sample = justTurns ? alerts.filter(s => s.stage === 'band') : alerts;
  const { total, intact, directional } = summarize(sample, bars, data.closed_through);
  const rate = n => total ? (100 * n / total).toFixed(1) + '%　' + n + '/' + total : '—';
  setText(byId('sample'), stamp(bars[0].time).slice(0, 5) + ' 起 · 满 6 根的' +
    (replay ? '预警' : justTurns ? '布林顶底' : '记录') + ' ' + total + ' 条' +
    (total > 0 && total < 30 ? ' · 样本少' : ''));
  setText(byId('shortLabel'), duration(3 * data.seconds) + '内无新高/低');
  setText(byId('longLabel'), duration(6 * data.seconds) + '后方向吻合');
  byId('quality').hidden = !data.lower_timeframe;
  byId('quality').className = data.lower_missing ? 'watch' : '';
  setText(byId('quality'), (data.lower_timeframe ?? '') + (data.lower_missing ?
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
  const visible = !reviewing() && s?.stage === 'fractal' && (chanLayers.confirm || s.point || chanLayers.power);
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
  selectedRegistryMarker = null;
  selected = alert;
  byId('evidence').hidden = alert?.stage !== 'short';
  drawDivergence();
  drawAlerts();
  const title = byId('selected');
  title.className = tone(alert);
  setText(title, alert ? chartLabel(alert) + ' ' + price(labelPrice(alert)) :
    '标记详情');
  for (const id of ['follow', 'momentum', 'divergence']) setText(byId(id), '');
  byId('review').hidden = true;
  if (!alert) {
    setText(byId('explanation'), '当前视图暂无已确认标记。');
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
  const drawer = data?.strategy?.drawer;
  byId('strategy-drawer').hidden = !drawer;
  if (!drawer) return;
  setText(byId('drawer-title'), drawer.title ?? '策略测试器 · 模拟成交');
  setText(byId('quant-summary'), strategySummary(drawer));
  setText(byId('drawer-assumptions'), drawer.assumptions ?? '');
  byId('drawer-assumptions').hidden = !drawer.assumptions;
  const message = drawer.message ?? (!drawer.trades?.length ? '暂无已平仓交易' : '');
  setText(byId('drawer-message'), message);
  byId('drawer-message').hidden = !message;
}
let tradeSig = '';
function tradeHistory() {
  updateQuantSummary();
  const drawer = data?.strategy?.drawer;
  const trades = drawer?.trades ?? [];
  const candidate=quantMarkersById.get(selectedRegistryMarker);
  const event=candidate&&layerVisible(candidate,chanLayers)?candidate:null;
  const loose=event&&event.trade_id==null;
  const active = loose ? null : trades.find(t => t.id === tradeId) ?? trades.at(-1);
  tradeId = active?.id;
  byId('trade-info').hidden = !active&&!loose;
  const side = t => t.side === 'long' ? '多' : t.side === 'short' ? '空' : '—';
  const eventTitle=event?.kind==='veto'?'否决点详情':event?.order_status==='pending'?'待成交挂单':'标记详情';
  setText(byId('trade-title'), active ? '开' + side(active) + ' · ' + (active.exit_reason ?? '已平仓') : loose?eventTitle:'');
  const levels = active ? [['止损',active.stop_price],['保本',active.breakeven_price],['目标',active.target_price]] : [];
  const details=levels.filter(([,v])=>Number.isFinite(v)).map(([k,v])=>k+' '+orderPrice(v,orderDigits));
  if(loose || (active&&event?.trade_id===active.id)) details.push(eventDetail(event));
  setText(byId('trade-prices'), details.join(' · '));
  const rows = trades.slice().reverse().map(t => ({
    id: t.id, entry: t.entry_time,
    head: stamp(t.entry_time) + ' ' + side(t) + ' ' + price(t.entry_price),
    detail: stamp(t.exit_time) + ' ' + (t.exit_reason ?? '平仓') + ' ' + price(t.exit_price) + ' · ' +
      (Number.isFinite(t.pnl_pct) ? t.pnl_pct.toFixed(2) + '%' : '—'),
  }));
  const sig = JSON.stringify([tradeId, rows]);
  if (sig !== tradeSig) {
    tradeSig = sig;
    byId('trade-history').replaceChildren(...rows.map(row => {
      const button = element('button', '');
      button.setAttribute('aria-current', String(row.id === tradeId));
      button.append(element('strong', row.head), element('div', row.detail));
      button.onclick = () => { tradeId = row.id; selectedRegistryMarker=null; markerCycle=null; range(row.entry); tradeHistory(); };
      return button;
    }));
  }
  drawAlerts();
}
function inspectRegistryMarker(marker) {
  selected = null;
  selectedRegistryMarker = marker.id;
  byId('evidence').hidden = byId('review').hidden = true;
  setText(byId('selected'), (marker.label??'标记详情') + ' ' + orderPrice(marker.price,orderDigits));
  byId('selected').className = '';
  for (const id of ['follow','momentum','divergence']) setText(byId(id),'');
  setText(byId('explanation'), eventDetail(marker));
  drawDivergence();
  drawAlerts();
  if (!data?.strategy?.drawer) {
    inspector.open = byId('chart-details').open = true;
  }
}

function newestMarker(alerts) {
  return alerts.reduce((a, b) => !a || b.closed_at > a.closed_at ? b : a, null);
}
function updateSelection(reset = false) {
  const { sample, markers } = currentIndicators();
  const alerts = visibleAlerts(markers);
  updateSummary(sample);
  const selectedKey = keyOf(selected);
  const latest = newestMarker(alerts);
  const marker = !reset && data?.strategy?.markers?.find(m => m.id===selectedRegistryMarker && layerVisible(m, chanLayers));
  if (marker) inspectRegistryMarker(marker);
  else inspect((!reset && alerts.find(s => keyOf(s) === selectedKey)) || latest);
  tradeHistory();
}

function display(result) {
  const first = !data;
  const previousBars=bars;
  bars = result.candles.map(([time, open, high, low, close, volume]) =>
    ({ time, open, high, low, close, volume }));
  barsByTime = new Map(bars.map(b => [b.time, b]));
  orderDigits = Number.isInteger(result.price_decimals) && result.price_decimals>=0 && result.price_decimals<=12
    ? result.price_decimals : candlePriceDigits(bars);
  const tickDigits = priceDigits();
  if (tickDigits !== appliedPriceDigits) {
    appliedPriceDigits = tickDigits;
    candles.applyOptions({
      priceFormat: { type: 'custom', formatter: price, minMove: 10 ** (-tickDigits) },
    });
  }
  quantEventsByTime = indexQuantMarkers(result.strategy,result.seconds);
  quantMarkersById = new Map(result.strategy.markers.map(m=>[m.id,m]));
  quantTradesById = new Map((result.strategy.drawer?.trades??[]).map(t=>[t.id,t]));
  result.boll = preferences.markers ? bollingerStudy(bars, result.closed_through, result.seconds) : null;
  const closes = preferences.markers ? freshCloses(data, result, 'boll') : [];
  const risks = watching() && live ? freshBandRisks(data, result, observed) : [];
  for (const [key, notice] of observed) if (notice.at < bars[0].time) observed.delete(key);
  for (const risk of risks) observed.set(pivotKey(risk), { at: result.as_of, price: risk.price });
  live = true;
  const historyChanged=bars.length!==previousBars.length||bars.some((b,i)=>{
    if(i===bars.length-1)return false;const p=previousBars[i];
    return b.time!==p.time||b.open!==p.open||b.high!==p.high||b.low!==p.low||b.close!==p.close||b.volume!==p.volume;
  });
  const changed = first || historyChanged || result.closed_through !== data.closed_through ||
    result.lower_missing !== data.lower_missing;
  const followChan = !reviewing() && changed && keyOf(selected) === keyOf(newestMarker(visibleAlerts()));
  if (!reviewing() && changed) {
    const seen = Date.now();
    for (const s of newChanFractals(data, result)) {
      if (!chanSeen.has(keyOf(s))) chanSeen.set(keyOf(s), seen);
    }
    for (const [key, at] of chanSeen) if (at < bars[0].time * 1000) chanSeen.delete(key);
  }
  // The local study can be regenerated or removed in the middle of a candle.
  const researchChanged = !changed && JSON.stringify(result.research) !== JSON.stringify(data.research);
  const strategyChanged = !changed && JSON.stringify(result.strategy) !== JSON.stringify(data.strategy);
  data = result;
  indicatorCache.clear();
  // These original signal-evidence values are not the indicator rendering cache.
  if (changed) readings = new Map(data.oscillators.map(([time,...values])=>[time,values]));
  renderStrategyControls(data.strategy.controls);
  const bot = data.paper_bot;
  setText(byId('source'), bot ?
    '模拟盘 · ' + bot.strategy + ' · ' + timeframe + (bot.state === 'running' ? ' · 运行中' : ' · ' + bot.state) :
    '币安永续 · ' + timeframe);
  const last = bars.at(-1);
  setText(byId('next'), '下次收盘 ' + stamp(data.closed_through + data.seconds));
  if (changed) {
    latestJump = detectPriceJump(bars);
    updateJumpNotice();
    renderRanges();
    renderLab();
    candles.setData(bars);
    renderMainIndicators();
    renderStudy();
    updateSelection(first || followChan || !!closes.length);
    if (first) range(locateShort ? selected?.time : undefined);
    locateShort = false;
  } else {
    candles.update(last);
    renderMainIndicators(false);
    renderStudy(false);
    if (researchChanged) renderLab();
    if (researchChanged || strategyChanged) updateSelection();
    else drawAlerts();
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

function dismissToast() {
  byId('toast').hidden = true;
  document.title = '多周期顶底预警 · Freqtrade';
}
byId('toast').querySelector('button').onclick = dismissToast;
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

async function authenticatedGet(path, signal, shortOnly=false) {
  if (!shortOnly) syncLogin();
  const request = () => fetch(path, {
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
  return response;
}
async function getData(signal, tf = timeframe, shortOnly = false) {
  const query = new URLSearchParams({ symbol: activeSymbol, timeframe: tf, breaches: 'false' });
  query.set('structure', 'true');
  if (!shortOnly) query.set('strategy', strategy);
  if (!shortOnly && strategy==='chan' && extendedChan) query.set('extended','true');
  if (shortOnly) query.set('short_only', 'true');
  const response=await authenticatedGet('/api/v1/swing-alerts?' + query, signal, shortOnly);
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || '行情暂时不可用。');
  if (!shortSummary(result, activeSymbol, tf, result.as_of)) {
    throw new Error('顶空行情尚未同步，请稍后刷新。');
  }
  if (shortOnly) return result;
  if (result.strategy?.id !== strategy ||
      !['controls','markers','lines','zones'].every(k=>Array.isArray(result.strategy[k])) ||
      !Object.hasOwn(result, 'preview') || !Array.isArray(result.structure) ||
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
    if (!strategyCatalog.length) await loadStrategies(request.signal);
    if (request.signal.aborted) return;
    const result = await getData(request.signal);
    if (request.signal.aborted || result.symbol !== activeSymbol || result.strategy.id !== strategy) return;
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
    drawAlerts();
    if (data) byId('source').textContent = '上次行情 · 等待恢复';
    tellHost('state', { text: activeSymbol.slice(0, -4) + ' · 提醒暂停', state: 'error', reset: true });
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
switches('panes', item => selectStudy(item.pane));
const indicatorToggle=byId('indicator-toggle'), indicatorPanel=byId('indicator-panel');
function positionIndicatorPanel() {
  if (indicatorPanel.hidden) return;
  const rect=indicatorToggle.getBoundingClientRect(), width=indicatorPanel.offsetWidth;
  indicatorPanel.style.top=Math.round(rect.bottom+6)+'px';
  indicatorPanel.style.left=Math.round(Math.max(8,Math.min(rect.right-width,innerWidth-width-8)))+'px';
}
function setIndicatorPanel(open) {
  indicatorPanel.hidden=!open;
  indicatorToggle.setAttribute('aria-expanded',String(open));
  if (open) positionIndicatorPanel();
}
indicatorToggle.onclick=()=>setIndicatorPanel(indicatorPanel.hidden);
window.addEventListener('resize',positionIndicatorPanel);

function setMore(open) {
  const panel = byId('more-panel'), toggle = byId('more-toggle');
  if (!panel || !toggle) return;
  panel.hidden = !open;
  toggle.setAttribute('aria-expanded', String(open));
}
document.addEventListener('click', event => {
  if (!indicatorPanel.hidden && !event.target.closest('.indicator-wrap')) setIndicatorPanel(false);
  if (byId('more-panel') && !byId('more-panel').hidden && !event.target.closest('.more-wrap')) setMore(false);
});
document.addEventListener('keydown', event => {
  if (event.key==='Escape' && !indicatorPanel.hidden) {
    event.preventDefault();setIndicatorPanel(false);indicatorToggle.focus();return;
  }
  if (event.key === 'Escape' && byId('chart-details').open) {
    event.preventDefault();
    byId('chart-details').open = false;
    byId('chart-details').querySelector('summary').focus();
  }
  if (event.key === 'Escape' && byId('more-panel') && !byId('more-panel').hidden) {
    event.preventDefault();
    setMore(false);
    byId('more-toggle').focus();
    return;
  }
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
  const tag = event.target?.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || event.target?.isContentEditable) return;
  const key = event.key.toLowerCase();
  if (key === 'l') byId('scale-log')?.click();
  else if (key === 'a') byId('scale-auto')?.click();
  else if (key === 'r') byId('latest')?.click();
});
const strategyNotice = byId('strategy-notice');
let noticeTimer;
function lightNotice(text) {
  clearTimeout(noticeTimer);
  setText(strategyNotice,text);
  strategyNotice.hidden=!text;
  if (text) noticeTimer=setTimeout(()=>{strategyNotice.hidden=true;},4000);
}
function supportsTimeframe(tf) {
  return !strategyMeta() || strategyMeta().supported_timeframes.includes(tf);
}
function persistStrategy(value) {
  try { localStorage.setItem('swing:strategy', value); } catch { /* session only */ }
  const url = new URL(location.href);
  url.searchParams.set('strategy', value);
  url.searchParams.delete('view');
  // An explicit old Bollinger URL remains an overlay request for that visit.
  window.history.replaceState(null, '', url);
}
function adoptStrategy(entry, persist=false) {
  strategy=entry.id;
  strategySelect.value=entry.id;
  strategySelect.title=entry.name+' · '+entry.supported_timeframes.join(' / ');
  const next=strategyTimeframe(entry,timeframe);
  if (next!==timeframe) {
    timeframe=next;
    lightNotice(entry.name+' · 已切换至 '+next);
  } else lightNotice('');
  chanLayers=layerPreferences.get(strategy) ?? {};
  if (extendedChan && strategy==='chan' && !layerPreferences.has(strategy)) {
    Object.assign(chanLayers,{segments:true,segmentZones:true,higherZones:true,segmentPoints:true});
  }
  layerPreferences.set(strategy,chanLayers);
  renderStrategyControls(entry.controls ?? []);
  if (persist) persistStrategy(strategy);
  syncMode();
}
async function loadStrategies(signal) {
  const response=await authenticatedGet('/api/v1/swing-alerts/strategies',signal);
  if (!response.ok) throw new Error('策略目录加载失败 HTTP '+response.status);
  const payload=await response.json();
  if (signal.aborted) return;
  if (!Array.isArray(payload.strategies) || !payload.strategies.length ||
      payload.strategies.some(s=>!s.id || !s.name || !s.group || !Array.isArray(s.supported_timeframes) ||
        !s.supported_timeframes.length || !s.supported_timeframes.includes(s.default_timeframe) ||
        s.supported_timeframes.some(tf=>!Object.hasOwn(views,tf)))) throw new Error('策略目录格式不完整');
  strategyCatalog=payload.strategies;
  const groups=new Map();
  for (const entry of strategyCatalog) {
    if (!groups.has(entry.group)) {
      const group=element('optgroup','');
      group.label=entry.group;
      groups.set(entry.group,group);
    }
    const option=element('option',entry.name+' · '+entry.default_timeframe);
    option.value=entry.id;
    groups.get(entry.group).append(option);
  }
  strategySelect.replaceChildren(...groups.values());
  strategySelect.disabled=false;
  adoptStrategy(chooseStrategy(strategyCatalog,location.search,storedStrategy));
  try { localStorage.setItem('swing:strategy',strategy); } catch { /* session only */ }
}
strategySelect.onchange=()=>{
  const entry=strategyCatalog.find(s=>s.id===strategySelect.value);
  if (!entry || entry.id===strategy) return;
  setMore(false);
  byId('chart-details').open=inspector.open=false;
  adoptStrategy(entry,true);
  changeMarket();
};
function selectTimeframe(tf, locate = false) {
  if (!supportsTimeframe(tf)) {
    lightNotice(strategyMeta().name+' · 支持 '+strategyMeta().supported_timeframes.join(' / '));
    return;
  }
  if (timeframe === tf) return;
  timeframe = tf;
  syncMode();
  changeMarket(locate);
}
let controlsSig = '';
function renderStrategyControls(controls) {
  for (const control of controls) if (!Object.hasOwn(chanLayers,control.id)) chanLayers[control.id]=!!control.default;
  const sig=JSON.stringify([strategy,controls]);
  if (sig===controlsSig) return;
  controlsSig=sig;
  const group=byId('strategy-controls'), main=[], more=[];
  for (const control of controls) {
    const button=element('button',control.label);
    button.type='button';
    button.dataset.layer=control.id;
    if (control.description) button.title=control.description;
    button.setAttribute('aria-pressed',String(chanLayers[control.id]));
    button.onclick=()=>{
      chanLayers[control.id]=!chanLayers[control.id];
      button.setAttribute('aria-pressed',String(chanLayers[control.id]));
      syncLayerLegend();
      tip.hidden=true;
      if (data) { updateSelection(); readout(); }
    };
    (control.group==='more'?more:main).push(button);
  }
  if (more.length) {
    const wrap=element('div','','more-wrap'), toggle=element('button','更多 ▾'), panel=element('div','');
    toggle.id='more-toggle';toggle.type='button';toggle.setAttribute('aria-controls','more-panel');
    toggle.setAttribute('aria-expanded','false');panel.id='more-panel';panel.hidden=true;
    panel.setAttribute('role','group');panel.setAttribute('aria-label','更多图层');
    panel.append(...more);
    toggle.onclick=event=>{event.stopPropagation();setMore(panel.hidden);};
    wrap.append(toggle,panel);main.push(wrap);
  }
  group.replaceChildren(...main);
  syncLayerLegend();
}
function syncLayerLegend() {
  for (const [id,layer] of [['advance-key','advance'],['leg-key','strokes'],['zone-key','zones'],['confirm-key','confirm']])
    byId(id).hidden=!chanLayers[layer];
}
function saveIndicators() {
  try { localStorage.setItem('swing:indicators',JSON.stringify(preferences)); } catch { /* session only */ }
  const url=new URL(location.href);
  if (['boll','bands','alerts'].includes(url.searchParams.get('view'))) {
    url.searchParams.delete('view');
    if (strategy) url.searchParams.set('strategy',strategy);
    window.history.replaceState(null,'',url);
  }
}
function syncIndicators() {
  byId('toggle-ma').setAttribute('aria-pressed',String(preferences.ma));
  byId('toggle-boll').setAttribute('aria-pressed',String(preferences.boll));
  for (const input of indicatorPanel.querySelectorAll('[data-indicator]')) input.checked=preferences[input.dataset.indicator];
  for (const input of indicatorPanel.querySelectorAll('[name="study-indicator"]')) input.checked=input.value===pane;
  for (const button of byId('panes').querySelectorAll('button')) button.setAttribute('aria-pressed',String(button.dataset.pane===pane));
  byId('risk-switch').setAttribute('aria-pressed',String(preferences.liveAlerts));
  byId('risk-switch').textContent=preferences.liveAlerts?'盘中预警开':'盘中预警关';
}
function selectStudy(next) {
  if (!studyKeys.includes(next) || pane===next) return;
  pane=preferences.pane=next;
  saveIndicators();syncIndicators();renderStudy();
}
function setIndicator(key,on) {
  if (!indicatorKeys.includes(key) || preferences[key]===on) return;
  preferences[key]=on;
  saveIndicators();syncIndicators();
  if (key==='markers') {
    // Rebuild a baseline from the last received snapshot only; never notify
    // about observations that happened while markers and alerts were disabled.
    if (data) data.boll=on?bollingerStudy(bars,data.closed_through,data.seconds):null;
    indicatorCache.delete('boll');
    dismissToast();
    syncMode();renderMainIndicators(false);updateSelection();reportState(false,true);
  } else renderMainIndicators(false);
  readout();positionIndicatorPanel();
}
byId('toggle-ma').onclick=()=>setIndicator('ma',!preferences.ma);
byId('toggle-boll').onclick=()=>setIndicator('boll',!preferences.boll);
indicatorPanel.addEventListener('change',event=>{
  const input=event.target;
  if (input.dataset.indicator) setIndicator(input.dataset.indicator,input.checked);
  else if (input.name==='study-indicator'&&input.checked) selectStudy(input.value);
});
byId('risk-switch').onclick=()=>{
  preferences.liveAlerts=!preferences.liveAlerts;
  saveIndicators();syncIndicators();
  dismissToast();
  drawAlerts();reportState(false,true);
};
 byId('stages').onchange = event => {
  stage = event.currentTarget.value;
  updateSelection(true);
  if (stage !== 'all' && selected) range(selected.time);
};
function syncMode() {
  for (const id of ['chan-key','chan-summary']) byId(id).hidden=!structureView();
  syncLayerLegend();
  syncIndicators();
  byId('lab').hidden=byId('alert-options').hidden=!preferences.markers;
  if (!preferences.markers) byId('alert-options').open=false;
  byId('chart').setAttribute('aria-label',(strategyMeta()?.name ?? 'K线')+' · 点击标记查看详情');
  byId('risk-switch').hidden=byId('risk-levels').hidden=!preferences.markers;
  for (const [tf,tile] of shortTiles) {
    const pressed=String(tf===timeframe), disabled=String(!supportsTimeframe(tf));
    if (tile.button.getAttribute('aria-disabled')!==disabled) { tile.button.setAttribute('aria-disabled',disabled);tile.sig=''; }
    if (tile.button.getAttribute('aria-pressed')!==pressed) {
      tile.button.setAttribute('aria-pressed',pressed);tile.sig='';
    }
  }
  renderRanges();
  byId('stages').value=stage;
}
function chooseShort(tf) {
  selectTimeframe(tf,true);
}
byId('latest').onclick = () => {
  tradeId = null;
  range();
  updateSelection(true);
};
byId('scale-auto').onclick = () => resetAutoScale();
const toggleLogScale = () => {
  logScale = !logScale;
  try { localStorage.setItem(logScaleKey, logScale ? '1' : '0'); } catch { /* session only */ }
  applyScaleMode();
  resetAutoScale();
};
byId('scale-log').onclick = toggleLogScale;
byId('jump-notice').onclick = toggleLogScale;
byId('refresh').onclick = refresh;
// Quote polling is independent of current-chart notifications. Every visible tick
// makes at most one request; a stale batch can never overwrite a newer selection.
const watchKey = 'swing:watchlist';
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
    row.dataset.active = String(code === activeSymbol);
    row.querySelector('button').setAttribute('aria-pressed', row.dataset.active);
    setText(row.cells[1], quoteText(item?.last));
    setText(row.cells[2], quoteText(item?.change, { signed: true }));
    setText(row.cells[3], quoteText(item?.change_pct, { signed: true, percent: true }));
    row.dataset.direction = item?.change > 0 ? 'up' : item?.change < 0 ? 'down' : '';
  }
  const current = quotes.get(activeSymbol);
  setText(byId('symbol-code'), activeSymbol.slice(0, -4));
  setText(byId('last'), quoteText(current?.last));
  setText(byId('change'), quoteText(current?.change_pct, { signed: true, percent: true }));
  byId('change').dataset.direction = current?.change_pct > 0 ? 'up' : current?.change_pct < 0 ? 'down' : '';
  setText(byId('summary-symbol'), activeSymbol);
  setText(byId('summary-price'), quoteText(current?.last));
  setText(byId('summary-change'), quoteText(current?.change, { signed: true }) + ' (' +
    quoteText(current?.change_pct, { signed: true, percent: true }) + ')');
  byId('summary-change').dataset.direction = current?.change > 0 ? 'up' : current?.change < 0 ? 'down' : '';
  const total = current?.quote_volume;
  setText(byId('summary-volume'), Number.isFinite(total) ? volume.format(total) : '—');
  byId('summary-volume').title = Number.isFinite(total) ? quoteText(total) + ' USDT' : '24h 成交额不可用';
}
function selectSymbol(code) {
  if (activeSymbol === code) return;
  activeSymbol = code;
  paintQuoteValues();
  if (quoteCodes().join(',') !== requestedCodes) refreshQuotes();
  shortSnapshots.clear();
  shortErrors.clear();
  changeMarket();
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
function quoteCodes() { return [...new Set([...watchSymbols, activeSymbol])]; }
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
  if (code === activeSymbol && watchSymbols.length) selectSymbol(watchSymbols[index] ?? watchSymbols.at(-1));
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
  persistWatchlist();
  rebuildWatchRows();
  refreshQuotes();
  addForm.reset(); setAddOpen(false);
};
if (watchSymbols.length && !watchSymbols.includes(activeSymbol)) activeSymbol = watchSymbols[0];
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
  latestJump = null;
  updateJumpNotice();
  tellHost('state', { text: '切换行情中', state: '', reset: true });
  data = selected = hover = tradeId = selectedRegistryMarker = null;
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
  byId('indicator-values').replaceChildren();
  byId('indicator-values').hidden=true;
  renderRisk();
  byId('evidence').hidden = true;
  renderLab();
  bars = [];
  barsByTime.clear();
  orderDigits=null;
  quantEventsByTime.clear();
  quantTradesById.clear();
  quantMarkersById.clear();
  markerCycle=null;
  readings.clear();
  indicatorCache.clear();
  byId('values').replaceChildren();
  renderStudy();
  renderMainIndicators();
  draw([], [], null);
  candles.setData([]);
  dismissToast();
  for (const id of ['closed', 'next', 'readout', 'trade-history', 'follow', 'explanation',
    'source', 'momentum', 'divergence']) {
    byId(id).replaceChildren();
  }
  setText(byId('selected'), '标记详情');
  byId('selected').className = '';
  byId('review').hidden = true;
  byId('stats').hidden = true;
  connection.textContent = '正在加载 ' + activeSymbol + ' · ' + timeframe;
  connection.dataset.state = '';
  refresh();
}
chart.timeScale().subscribeVisibleTimeRangeChange(updateQuantSummary);
function hitAt(point) {
  return hitRegistryAt(hits,point);
}
chart.subscribeCrosshairMove(({time, point}) => {
  hover = time;
  readout();
  const hit = hitAt(point);
  const markers = eventMembers(hit,time);
  tip.hidden = !point || !markers.length;
  if (tip.hidden) return;
  tip.textContent = eventsDetail(markers);
  tip.style.left = Math.max(0,Math.min(point.x+10,byId('chart').clientWidth-tip.offsetWidth-6))+'px';
  tip.style.top = Math.max(0,point.y-tip.offsetHeight-10)+'px';
});
chart.subscribeClick(event => {
  const hit = hitAt(event.point);
  const markers = eventMembers(hit,event.time);
  const marker = markerHitChoice(markers,selectedRegistryMarker);
  if (marker) {
    markerCycle={anchor:markers[0].id,ids:markers.map(m=>m.id)};
    if (data?.strategy?.drawer) {
      tradeId=marker.trade_id;
      inspectRegistryMarker(marker);
      tradeHistory();
      byId('strategy-drawer').open=true;
    } else inspectRegistryMarker(marker);
    return;
  }
  const matches = markersAt(visibleAlerts().concat(liveIndicatorAlerts()), event.time, !reviewing() && chanLayers.confirm);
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
  clearInterval(clockTimer); clearInterval(quoteTimer); clearTimeout(noticeTimer); quoteRequest?.abort();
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
