import test from 'node:test';
import './indicators.test.mjs';
import { publishedIndicator } from '../../freqtrade/rpc/api_server/ui/swing-alerts/indicators.js';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import {
  chartView, drawRegistryOverlay, weeklyScaleRange, selectedTradeScaleRange, historyPageStart, strategySummary, candlePriceDigits, orderPrice,
  indexQuantMarkers, quantMarkerStyle, quantMarkerDetail, markerHitChoice, markerCycleMembers, hitRegistryAt, chooseStrategy, strategyTimeframe, layerVisible, areaText, activePullback, placeBadge, chanBadges, chaseText, chanSummary, zoneText, layoutLevels, levelLabel, alertOverlay, chanMarkers, chanOverlay, chartLabel, chartSignals, labelPrice, liveMove, markersAt, markerTime,
  newChanFractals, pattern,
  divergencePoints, duration, filterSignals, indicatorSelection, followUp, freshAlert, heading, keyOf, modeAlerts, momentumNote,
  macdColor, pendingAlert, pollDelay, prominentKeys, review, shortSummary, studyPane, studyPoints, summarize, tone, views, visibleWindow,
  factorText, regimeBreakdown, researchRow, bollingerStudy, freshBandRisks, freshCloses, pivotKey, warningOutcome,
  bollFromQuery, indicatorPreferences, indicatorKeys, studyKeys, sidebarCollapsed, watchSymbol, savedWatchlist, quoteText,
} from '../../freqtrade/rpc/api_server/ui/swing-alerts/signals.js';
import { localLogin, paperLogin } from '../../freqtrade/rpc/api_server/ui/swing-alerts/session.js';

const interval = 14400;

const warmBands = (seconds = interval) => Array.from({ length: 30 }, (_, i) => ({
  time: i * seconds, open: 100, high: 101, low: 99, close: i % 2 ? 100.5 : 99.5, volume: 1,
}));
const probe = { time: 30 * interval, open: 100, high: 100, low: 94, close: 95, volume: 5 };
const rebound = { time: 31 * interval, open: 95, high: 99.5, low: 94.5, close: 99, volume: 4 };

test('BOLL 20,2 uses population deviation and keeps warning prices fixed during the bar', () => {
  const history = warmBands();
  const before = bollingerStudy([...history, probe], probe.time, interval);
  const after = bollingerStudy([...history, {...probe,close:100}], probe.time, interval);
  assert.equal(before.lines.has(18 * interval), false);
  assert.deepEqual(before.lines.get(19 * interval), {upper:101,mid:100,lower:99});
  assert.notDeepEqual(before.lines.get(probe.time), after.lines.get(probe.time));
  assert.deepEqual(before.levels, after.levels);
  assert.equal(before.levels.bottom, 99);
  assert.equal(before.levels.top, 101);
  assert.equal(before.live.length, 1);
  assert.equal(after.live.length, 1);
  assert.equal(before.alerts.length + before.warnings.length + after.alerts.length, 0);
  assert.equal(before.live[0].closed_at, undefined);
  assert.equal(labelPrice(before.live[0]), 99);
  assert.equal(chartLabel(before.live[0]), '底预警 · 未收盘');
});

test('the five intervals separate intrabar alerts from same-close reversals without repainting', () => {
  for (const seconds of [300,900,3600,14400,86400]) {
    for (const side of ['top','bottom']) {
      const t = 30 * seconds;
      const bar = {...probe,time:t,close:100,high:side==='top'?106:100,low:side==='top'?100:94};
      const sample = [...warmBands(seconds),bar];
      const open = bollingerStudy(sample,t,seconds);
      const closed = bollingerStudy(sample,t+seconds,seconds);
      assert.equal(open.alerts.length, 0);
      assert.equal(open.live[0].side, side);
      assert.equal(closed.live.length, 0);
      assert.equal(closed.alerts.length, 1);
      const s = closed.alerts[0];
      assert.equal(s.side, side);
      assert.equal(s.time, t);
      assert.equal(s.closed_at, t+seconds);
      assert.equal(s.delay_bars, 0);
      assert.equal(heading(s), side==='top'?'顶':'底');
      assert.equal(s.extreme, side==='top'?106:94);
      const next = bollingerStudy([...sample,{...bar,time:t+seconds,high:115,low:87}],t+2*seconds,seconds);
      assert.deepEqual(next.alerts, closed.alerts);
      const data = {boll:closed,timeframe:seconds+'s',closed_through:t+seconds,seconds,structure:[]};
      assert.deepEqual(filterSignals(data,'boll','band','all'),[s]);
      assert.deepEqual(filterSignals(data,'boll','risk','all'),closed.warnings);
      assert.deepEqual(filterSignals(data,'boll','all','all'),[s]);
      assert.equal(freshAlert({...data,boll:open,closed_through:t},data,'boll'),s);
      assert.equal(freshAlert(data,data,'boll'),null);
    }
  }
});

test('a rebound can confirm only on the next actual close and never backdates the bottom', () => {
  const prefix = [...warmBands(), probe];
  const end = rebound.time + interval;
  const waiting = bollingerStudy([...prefix, rebound], rebound.time, interval);
  assert.deepEqual(waiting.alerts, []);
  const done = bollingerStudy([...prefix, rebound], end, interval);
  assert.equal(done.alerts.length, 1);
  const s = done.alerts[0];
  assert.deepEqual([s.pivot_time,s.time,s.closed_at,s.price,s.extreme,s.delay_bars],
    [probe.time,rebound.time,end,99,94,1]);
  assert.deepEqual(done.warnings,waiting.warnings);
  // A lower low cancels the original setup. It may qualify on its own wick.
  const replacement = bollingerStudy([...prefix,{...rebound,low:93}],end,interval);
  assert.deepEqual(replacement.alerts.map(v => [v.pivot_time,v.extreme,v.delay_bars]),
    [[rebound.time,93,0]]);
  const no = [{...rebound,low:93,close:93}, {...rebound,close:96}, {...rebound,volume:0}, {...rebound,time:end}];
  for (const bar of no) {
    assert.deepEqual(bollingerStudy([...prefix,bar],end+interval,interval).alerts,[]);
  }
  const late = [...prefix,{...rebound,close:96},{...rebound,time:end}];
  assert.deepEqual(bollingerStudy(late,end+interval,interval).alerts,[]);
});

test('no forced turns on band walks, small tags, flat markets, gaps or two-sided sweeps', () => {
  const history = warmBands();
  for (const b of [{...probe,close:94},{...probe,high:106},{...probe,low:98.9,close:100}]) {
    assert.deepEqual(bollingerStudy([...history,b],rebound.time,interval).alerts,[]);
  }
  const walk = [0,1,2].map(i => ({...probe,time:probe.time+i*interval,open:100-i*6,
    high:100-i*6,low:94-i*6,close:94-i*6}));
  const result = bollingerStudy([...history,...walk],probe.time+3*interval,interval);
  assert.equal(result.warnings.length, 1);
  assert.deepEqual(result.alerts, []);
  for (const sample of [history.map(b=>({...b,close:100})),history.slice(10),
    history.filter((_,i)=>i!==19),history.map((b,i)=>i===19?{...b,volume:0}:b)]) {
    const empty = bollingerStudy([...sample,probe],probe.time,interval);
    assert.equal(empty.levels,null);
    assert.deepEqual(empty.live,[]);
  }
});

test('a live warning is delivered once, never on load, switch or delayed reconnection', () => {
  const initial = {symbol:'ETHUSDT',timeframe:'4h',as_of:probe.time+1,closed_through:probe.time,
    boll:bollingerStudy([...warmBands(),{...probe,low:99,close:100}],probe.time,interval)};
  const now = {...initial,as_of:probe.time+16,boll:bollingerStudy([...warmBands(),probe],probe.time,interval)};
  assert.equal(freshBandRisks(initial,now).length,1);
  const observed = new Map([[pivotKey(now.boll.live[0]), { at: now.as_of, price: 95 }]]);
  assert.deepEqual(freshBandRisks(initial,now,observed),[]);
  for (const prior of [null,now,{...initial,timeframe:'1d'},{...initial,symbol:'BTCUSDT'},
    {...initial,as_of:probe.time-60},{...initial,as_of:now.as_of+1}]) {
    assert.deepEqual(freshBandRisks(prior,now),[]);
  }
});

test('the live strip waits for a full cooldown history and non-flat closes', () => {
  for (const count of [24, 25, 26, 27]) {
    const sample = [...warmBands().slice(-count), probe];
    const study = bollingerStudy(sample, probe.time, interval);
    assert.equal(!!study.levels, count === 27);
    assert.equal(study.live.length, count === 27 ? 1 : 0);
  }
  const flat = warmBands().map(b => ({ ...b, close: 100.1 }));
  const study = bollingerStudy([...flat, probe], probe.time, interval);
  assert.equal(study.levels, null);
  assert.deepEqual(study.live, []);
});

test('warning history separates same-bar turns, delayed turns, waiting and rejected warnings', () => {
  const snapshot = (bars, through) => ({
    seconds: interval, closed_through: through, boll: bollingerStudy([...warmBands(), ...bars], through, interval),
  });
  const pending = snapshot([probe], rebound.time);
  const risk = pending.boll.warnings[0];
  assert.equal(warningOutcome(risk, pending).text, '等待次根收盘');
  const now = snapshot([{ ...probe, close: 100 }], rebound.time);
  assert.equal(warningOutcome(now.boll.warnings[0], now).text, '当根确认');
  const later = snapshot([probe, rebound], rebound.time + interval);
  const outcome = warningOutcome(risk, later);
  assert.equal(outcome.text, '次根确认');
  assert.equal(outcome.turn.time, rebound.time);
  const failed = snapshot([probe, { ...rebound, low: 93 }], rebound.time + interval);
  assert.equal(warningOutcome(risk, failed).text, '未确认顶底');
  for (const b of [{ ...probe, close: 94 }, { ...probe, high: 106 }]) {
    const no = snapshot([b], rebound.time);
    assert.equal(warningOutcome(no.boll.warnings[0], no).text, '未确认顶底');
  }
});

test('a trend and band turn at the same close are both delivered, without a historical replay', () => {
  const closed_through = rebound.time + interval;
  const boll = bollingerStudy([...warmBands(), probe, rebound], closed_through, interval);
  const trend = { ...boll.alerts[0], stage: 'trend', side: 'top', pivot_time: probe.time - interval };
  const now = { closed_through, boll, structure: [trend], timeframe: '4h', symbol: 'ETHUSDT' };
  assert.deepEqual(freshCloses({ ...now, closed_through: rebound.time }, now, 'boll'), [trend, boll.alerts[0]]);
  assert.deepEqual(freshCloses(now, now, 'boll'), []);
  assert.deepEqual(freshCloses(null, now, 'boll'), []);
});

test('research separates direction counts, returns and the optional uptrend veto', () => {
  const sample = {eligible:60, down:36, regimes:{range:{n:18,down:8}, down:{n:5,down:3}},
    returns:{base:{n:55,win_pct:40,net:-3.1,drawdown:12,net_double_slip:-5,payoff:1.2},
      trend:{n:21,win_pct:55,net:0.1,drawdown:8.4,net_double_slip:-1,payoff:2.4}}};
  assert.deepEqual(researchRow(sample,'base'),['36 / 60','55','40.0%','1.20','-3.10','12.00','-5.00']);
  assert.deepEqual(researchRow(sample,'trend'),['11 / 23','21','样本少','—','+0.10','8.40','-1.00']);
});

test('market breakdown identifies a missing lookback separately from a rising market', () => {
  const period = {regimes: {up:{n:3,down:0},range:{n:28,down:18},down:{n:4,down:1},unknown:{n:1,down:0}}};
  const base = ['上涨中 0 / 3', '震荡 18 / 28', '下跌中 1 / 4', '历史不足 0 / 1'];
  assert.deepEqual(regimeBreakdown(period, 'base'), base);
  assert.deepEqual(regimeBreakdown(period, 'trend'), [base[0] + '（跳过）', base[1], base[2], base[3] + '（跳过）']);
  assert.deepEqual(regimeBreakdown({regimes:{}}, 'trend'), ['上涨中 无样本', '震荡 无样本', '下跌中 无样本']);
});

test('signals never show a training forecast or a failed model as a probability', () => {
  const ctx = {regime:'up',peak_rsi:72,volume_ratio:1.2,atr_pct:2.4,probability:.71};
  const report = {context:{100:ctx},state:'ok',status:'passed',cutoff:400};
  const signal = {time:100,closed_at:400};
  assert.match(factorText(report,signal).score,/71.0%/);
  assert.match(factorText(report,signal).label,/上涨中/);
  for (const [drop, expected] of [[2.5, '下降 2.5'], [-1, '上升 1.0'], [0, '持平']]) {
    ctx.k_drop = drop;
    assert.ok(factorText(report,signal).note.includes('K 值较前顶' + expected));
  }
  assert.doesNotMatch(factorText(report,{...signal,closed_at:399}).score,/%/);
  for (const status of ['insufficient','failed','transfer']) {
    assert.doesNotMatch(factorText({...report,status},signal).score,/%/);
  }
  assert.equal(factorText(null,signal).score,'');
});
const top = { time: 0, closed_at: interval, side: 'top', extreme: 112 };
const bottom = { ...top, side: 'bottom', extreme: 88 };
const bars = (...closes) => closes.map((close, i) => ({ time: i * interval, high: 110, low: 90, close }));

test('top shorts are confirmed once at the break on each interval, never at the peak or preview', () => {
  for (const [timeframe, seconds] of [['5m',300],['15m',900],['1h',3600],['4h',14400],['1d',86400]]) {
    const s = {...top, stage:'short', time:2*seconds, closed_at:3*seconds,
      price:97, level:99, pivot_time:0, setup_time:seconds, delay_bars:1};
    const now = {timeframe, seconds, symbol:'ETHUSDT', closed_through:3*seconds,
      top_shorts:[s], preview:{...top,time:3*seconds,deep:true}};
    const before = {...now,closed_through:2*seconds};
    assert.deepEqual(modeAlerts(before,'short'),[]);
    assert.deepEqual(filterSignals(now,'short','local','bottom'),[s]);
    assert.equal(pendingAlert(now,'short'),null);
    assert.equal(freshAlert(null,now,'short'),null);
    assert.equal(freshAlert(before,now,'short'),s);
    assert.equal(freshAlert(now,now,'short'),null);
    assert.equal(chartLabel(s),'顶空');
    assert.equal(tone(s),'short');
    assert.equal(labelPrice(s),97);
    assert.match(pattern(s), /第 1 根收盘跌破/);
    assert.equal(shortSummary(now,now.symbol,timeframe,3*seconds+1).age,0);
    assert.equal(shortSummary(now,now.symbol,timeframe,4*seconds),null);
    assert.equal(shortSummary(now,'BTCUSDT',timeframe,3*seconds),null);
    assert.equal(shortSummary(now,now.symbol,'other',3*seconds),null);
    const next = {...now,closed_through:4*seconds};
    assert.deepEqual(shortSummary(next,now.symbol,timeframe,4*seconds),{latest:s,age:1});
    assert.equal(freshAlert(now,next,'short'),null);
    assert.equal(shortSummary({...now,top_shorts:[]},now.symbol,timeframe,3*seconds).age,null);
  }
});

test('the summary and daily interval are reachable without changing the default study', () => {
  const html = readFileSync(new URL('../../freqtrade/rpc/api_server/ui/swing-alerts/index.html',
    import.meta.url), 'utf8');
  assert.match(html, /id="short-grid"/);
  assert.match(html, /id="strategy-select"/);
  assert.deepEqual([...html.matchAll(/data-tf="([^"]+)"/g)].map(m=>m[1]), ['1d','4h','1h','15m','5m']);
  assert.equal(studyPane('short','macd'),'macd');
});

test('MACD remains selected across modes and the original defaults are unchanged', () => {
  for (const mode of ['deep', 'classic', 'chan', 'momentum', 'important']) {
    assert.equal(studyPane(mode), ['deep', 'classic'].includes(mode) ? 'off' : 'kdj');
    for (const pane of ['macd', 'rsi', 'kdj', 'off']) assert.equal(studyPane(mode, pane), pane);
  }
});

test('strategy selection is data-driven and preserves independent indicator controls', () => {
  const html = swingSource('index.html'), src=swingSource('app.js');
  assert.match(html, /<select id="strategy-select"[^>]*disabled><\/select>/);
  assert.match(html, /id="strategy-controls"[^>]*><\/div>/);
  assert.doesNotMatch(html, /<select[^>]*id="symbol"|id="(?:shorts|chart-types|modes|history|filters|stroke-mode|alert-rules)"|老笔|4H 原版/);
  assert.match(html, /id="active-symbol-badge"[^>]*aria-controls="sidebar"/);
  assert.match(html, /id="indicator-controls"[\s\S]*?id="toggle-boll"[^>]*aria-pressed="true"[\s\S]*?id="panes"/);
  assert.deepEqual([...html.matchAll(/data-tf="([^"]+)"/g)].map(m=>m[1]),['1d','4h','1h','15m','5m']);
  assert.ok(html.indexOf('id="strategy-drawer"') > html.indexOf('id="chart-footer"'));
  assert.ok(src.includes("authenticatedGet('/api/v1/swing-alerts/strategies'"));
  assert.match(src,/query.set\('strategy', strategy\)/);
  assert.doesNotMatch(src,/query.set\('stroke_mode'|query.set\('quant'/);
  const catalog = [
    {id:'chan',default_timeframe:'4h',supported_timeframes:['5m','4h','1d']},
    {id:'swing_5m',default_timeframe:'5m',supported_timeframes:['5m']},
    {id:'future_x',default_timeframe:'1h',supported_timeframes:['1h','15m']},
  ];
  assert.equal(chooseStrategy(catalog,'?view=quant',null).id,'swing_5m');
  assert.equal(chooseStrategy(catalog,'?view=bands','future_x').id,'chan');
  assert.equal(chooseStrategy(catalog,'?strategy=future_x','chan').id,'future_x');
  assert.equal(chooseStrategy(catalog,'','future_x').id,'future_x');
  assert.equal(chooseStrategy(catalog,'?strategy=unknown','unknown').id,'chan');
  assert.equal(strategyTimeframe(catalog[2],'5m'),'1h');
  assert.equal(strategyTimeframe(catalog[2],'15m'),'15m');
  assert.equal(bollFromQuery('?view=bands','0'),true);
  assert.equal(bollFromQuery('?strategy=future_x','0'),false);
});

test('strategy controls are drawn dynamically, including a newly registered control and compact more group', () => {
  const src=swingSource('app.js');
  const excerpt=src.slice(src.indexOf("let controlsSig = ''"),src.indexOf("function saveIndicators()"));
  const el=(tag,text='')=>({tag,text,dataset:{},attrs:{},children:[],setAttribute(k,v){this.attrs[k]=v;},
    append(...a){this.children.push(...a);},replaceChildren(...a){this.children=a;},hidden:false});
  const nodes=new Map(), env={element:el,chanLayers:{},strategy:'new_adapter',data:null,tip:{},setMore(){}};
  env.byId=id=>nodes.has(id)?nodes.get(id):nodes.set(id,el('div')).get(id);
  const render=runInNewContext(excerpt+';renderStrategyControls',env);
  const controls=[{id:'future',label:'测试图层',default:true},{id:'extra',label:'额外',default:false,group:'more'}];
  render(controls);
  const list=env.byId('strategy-controls').children;
  assert.equal(list[0].dataset.layer,'future');
  assert.equal(list[0].attrs['aria-pressed'],'true');
  assert.equal(list[1].children[1].children[0].dataset.layer,'extra');
  list[0].onclick();assert.equal(env.chanLayers.future,false);
  render(controls);assert.equal(env.byId('strategy-controls').children[0],list[0]);
});

test('the Bollinger overlay never contributes extra records to a comparison rule or selected stage', () => {
  const turn = { stage:'local', time:10 }, trend = { stage:'trend', time:15 };
  const top = { stage:'short', time:10, closed_at:20 }, band = { stage:'band', time:20 };
  const data = { seconds:10, closed_through:40, structure:[turn,trend], top_shorts:[top],
    alerts:[], boll:{ alerts:[band], warnings:[] } };
  for (const [rule, records] of [['chan',[turn,trend]], ['short',[top]]]) {
    assert.deepEqual(indicatorSelection(data,rule,'all',true), {sample:records, markers:[...records,band]});
    assert.deepEqual(indicatorSelection(data,rule,'all',false), {sample:[], markers:[]});
  }
  assert.deepEqual(indicatorSelection(data,'chan','trend',true), {sample:[trend], markers:[trend]});
  assert.deepEqual(indicatorSelection(data,'boll','band',true), {sample:[band], markers:[band]});
});

test('review controls stay outside the collapsible sidebar and signal details can fold', () => {
  const html = readFileSync(new URL('../../freqtrade/rpc/api_server/ui/swing-alerts/index.html',
    import.meta.url), 'utf8');
  const chart = html.slice(html.indexOf('id="chart-stage"'), html.indexOf('<aside'));
  const sidebar = html.slice(html.indexOf('<aside'), html.indexOf('</aside>'));
  assert.match(chart, /id="quant-summary" role="status"/);
  assert.match(chart, /id="drawer-message"/);
  assert.doesNotMatch(sidebar, /id="quant-(five|summary)"/);
  assert.match(html, /<details id="inspector">\s*<summary>.*id="selected"/);
  assert.match(chart, /<details id="strategy-drawer"[^>]*hidden>[\s\S]*?id="trade-prices"[\s\S]*?id="trade-history"/);
  assert.doesNotMatch(sidebar, /id="(?:history|filters|record-title|trade-prices|trade-history|inspector)"/);
  assert.match(sidebar, /id="watchlist-rows"[\s\S]*?id="summary-symbol"[\s\S]*?id="short-grid"/);
});

test('sidebar toggle exposes its expanded state and persists a collapsed flag', () => {
  const html = readFileSync(new URL('../../freqtrade/rpc/api_server/ui/swing-alerts/index.html',
    import.meta.url), 'utf8');
  assert.match(html, /id="sidebar-toggle"[^>]*aria-expanded="true"[^>]*aria-controls="sidebar"/);
  assert.match(html, /class="workspace"[^>]*id="workspace"/);
  assert.equal(sidebarCollapsed('1'), true);
  assert.equal(sidebarCollapsed('0'), false);
  assert.equal(sidebarCollapsed(null), false);
  assert.equal(sidebarCollapsed(undefined), false);
});

test('price-only markers ignore momentum, open bars and legacy grades, and never fire alerts', () => {
  const make = (i, side) => ({ stage:'fractal', side, pivot_time:i*60, time:(i+1)*60,
    closed_at:(i+2)*60, extreme:100+i, price:99+i });
  const [a, b, c, live] = [make(1,'bottom'), make(3,'top'), make(5,'top'), make(6,'bottom')];
  const geometry = { fractals:[a,b,c,live], strokes:[{start:60,end:300}], zones:[] };
  const data = {symbol:'ETHUSDT', timeframe:'1m', seconds:60, closed_through:420, chan_price:geometry,
    alerts:[c], structure:[{...b, grade:'strong'}], top_shorts:[a], preview:{time:420}, boll:{alerts:[c]}};
  assert.deepEqual(chanMarkers(data,false,'all'), [a,c]);
  assert.deepEqual(chanMarkers(data,true,'top'), [b,c]);
  assert.deepEqual(chanMarkers({...data, macd:[[1,3]], oscillators:[[60,99]], structure:[]},true,'all'), [a,b,c]);
  assert.deepEqual(chanMarkers({...data, chan_price:{...geometry,strokes:[]}},false,'bottom'), [a]);
  assert.deepEqual(chanMarkers({...data, chan_price:null},true,'all'), []);
  assert.equal(markerTime(c), 300);
  assert.equal(markerTime({...c,stage:'local'}), 360);
  assert.deepEqual(modeAlerts(data,'price'), []);
  assert.deepEqual(freshCloses({...data,closed_through:360},data,'price'), []);
  assert.equal(pendingAlert(data,'price'), null);
});

test('Chan first seen applies to new closed fractals only, independent of later stroke selection', () => {
  for (const seconds of [300, 900, 3600, 14400, 86400]) {
    const make = n => ({stage:'fractal', side:'top', pivot_time:(n-2)*seconds,
      time:(n-1)*seconds, closed_at:n*seconds});
    const [old, hidden, latest, open] = [2, 4, 7, 8].map(make);
    const data = {symbol:'ETHUSDT', timeframe:String(seconds), seconds, closed_through:7*seconds,
      chan_price:{fractals:[old,hidden,latest,open], strokes:[{start:0,end:5*seconds}]}};
    const before = {...data, closed_through:2*seconds, chan_price:{fractals:[old], strokes:[]}};
    assert.deepEqual(newChanFractals(null, data), []);
    assert.deepEqual(newChanFractals({...before, chan_price:null}, data), []);
    assert.deepEqual(newChanFractals({...before, symbol:'BTCUSDT'}, data), []);
    assert.deepEqual(newChanFractals({...before, timeframe:'other'}, data), []);
    assert.deepEqual(newChanFractals(before, data), [hidden, latest]);
    assert.deepEqual(newChanFractals(data, data), []);
    assert.deepEqual(newChanFractals(data, before), []);
  }
});

test('a click on a shared Chan candle finds the confirmation first and preserves the next pivot', () => {
  const first = {stage:'fractal', side:'top', pivot_time:0, time:3, closed_at:4};
  const next = {stage:'fractal', side:'bottom', pivot_time:3, time:4, closed_at:5};
  const signals = [next, first];
  assert.deepEqual(markersAt(signals, 3, true), [first, next]);
  assert.deepEqual(markersAt(signals, 3, false), [next]);
  assert.deepEqual(markersAt(signals, 0, true), [first]);
  assert.deepEqual(markersAt(signals, 4, true), [next]);
  assert.deepEqual(markersAt(signals, 5, true), []);
  const other = {...first, stage:'local'};
  assert.deepEqual(markersAt([other], 3, true), [other]);
});

test('Chan checks use the actual right-hand candle and price, with the close time in the caption', () => {
  let primitive;
  const axis = {getVisibleLogicalRange: () => ({from:1,to:11}), timeToCoordinate: t => (t-1)*40};
  const series = {priceToCoordinate: p => 200-p, attachPrimitive(p) {
    primitive = p;
    p.attached({requestUpdate(){}});
  }};
  const bounds = [], boxes = [];
  const draw = alertOverlay({timeScale: () => axis}, series, String, t => 'close-' + t, () => bounds);
  const bars = Array.from({length:10}, (_, time) => ({time, high:120, low:80}));
  const first = {stage:'fractal', side:'top', extreme:120, pivot_time:0,
    time:3, closed_at:4, price:103, delay_bars:3};
  const second = {stage:'fractal', side:'bottom', extreme:80, pivot_time:6,
    time:7, closed_at:8, price:88, delay_bars:1};
  const paint = (signals, active, show) => {
    const checks = [], labels = [];
    const context = {
      beginPath(){}, moveTo(){}, lineTo(){}, stroke(){}, fill(){}, closePath(){}, setLineDash(){},
      arc: (x,y) => checks.push([x,y]), roundRect(x,y){ boxes.push([x,y+9]); }, measureText: text => ({width:text.length*8}),
      fillText: text => labels.push(text),
    };
    draw(bars, signals, keyOf(active), show);
    primitive.paneViews()[0].renderer().draw({
      useMediaCoordinateSpace: fn => fn({context,mediaSize:{width:400,height:260}}),
    });
    return {checks, labels};
  };
  // Pivot 0 is off screen. Its confirmation at 3 stays visible and is not drawn on 4.
  const both = paint([first, second], first, true);
  assert.deepEqual(both.checks, [[240,112],[80,97]]);
  assert.deepEqual(both.labels, ['底','顶确认 close-4']);
  assert.deepEqual(paint([first, second], second, false), {checks:[],labels:['底  80']});
  assert.deepEqual(paint([second], second, true).labels, ['底  80','底确认 close-8']);
  assert.deepEqual(paint([{...second,stage:'local'}], null, true).checks, []);
  assert.deepEqual(paint([], null, true), {checks:[],labels:[]});
  bounds.push({left:31,top:60,pad:27});
  assert.deepEqual(paint([{...first,pivot_time:1,point:{kind:'3S'}}],null,false).labels,['3S']);
  assert.deepEqual(boxes.at(-1),[4,36]);
});

test('Chan drawing separates locked strokes, an extending tail and optional overlap shading', () => {
  let primitive;
  const chart = {timeScale: () => ({timeToCoordinate: t => t * 2})};
  const series = {priceToCoordinate: p => 200-p, attachPrimitive(p) {
    primitive = p;
    p.attached({requestUpdate(){}});
  }};
  const draw = chanOverlay(chart,series);
  const geom = { strokes:[
    {start:1,end:4,from_price:90,to_price:100,locked_at:10},
    {start:4,end:8,from_price:100,to_price:80,locked_at:null},
  ],zones:[{start:1,end:8,low:95,high:98}] };
  const paths = [];
  const ctx = {save(){},restore(){},beginPath(){},stroke(){},strokeRect(){},
    setLineDash: a => paths.push(a), fillRect: (...a) => paths.push(a),
    moveTo: (...a) => paths.push(a), lineTo: (...a) => paths.push(a)};
  const paint = () => primitive.paneViews()[0].renderer().draw({
    useMediaCoordinateSpace: fn => fn({context:ctx,mediaSize:{width:100,height:200}}),
  });
  draw(geom,{strokes:true,zones:true});
  paint();
  assert.deepEqual(paths, [[2,102,14,3],[],[2,110],[8,100],[5,4],[8,100],[16,120]]);
  paths.length = 0;
  draw(geom,{strokes:false,zones:true});
  paint();
  assert.deepEqual(paths, [[2,102,14,3]]);
  draw(null,{strokes:true,zones:true});
  paint();
  assert.equal(paths.length,1);
});

test('only confirmed pivots with divergence or a KDJ turn from the outer zone qualify', () => {
  for (const [side, boundary, middle] of [['top', 70, 69.99], ['bottom', 30, 30.01]]) {
    const s = { side, stage:'local', grade:'turn', pivot_time:0, time:2 * interval,
      closed_at:3 * interval, momentum:{turn:true, rsi_agrees:false} };
    const data = {closed_through:s.closed_at, structure:[s],
      oscillators:[[0,boundary],[interval,middle],[s.time,middle]]};
    assert.deepEqual(modeAlerts(data,'important'), [s]);
    for (const k of [middle, null, NaN]) {
      const other = {...data,oscillators:[[0,k],[s.time,boundary]]};
      assert.deepEqual(modeAlerts(other,'important'), []);
    }
    assert.deepEqual(modeAlerts({...data,oscillators:[]},'important'), []);
    assert.deepEqual(modeAlerts({...data,structure:[{...s,momentum:{turn:false}}]},'important'), []);
    const strong = {...s,grade:'strong',momentum:{turn:false, rsi_agrees:false}};
    assert.deepEqual(modeAlerts({...data,structure:[strong],oscillators:[[0,middle]]},'important'), [strong]);
    assert.deepEqual(modeAlerts({...data,structure:[{...strong,stage:'watch'}]},'important'), []);
    assert.deepEqual(modeAlerts({...data,closed_through:s.time},'important'), []);
    assert.deepEqual(modeAlerts({...data,structure:[{...strong,pivot_time:s.time}]},'important'), []);
  }
});

test('one alert per extreme, with a separate trend, stays fixed as later data arrives', () => {
  const early = {...bottom,stage:'watch',grade:'turn',pivot_time:0,momentum:{turn:true}};
  const point = {...early,stage:'local',time:interval,closed_at:2*interval,grade:'strong'};
  const duplicate = {...point,time:2*interval,closed_at:3*interval};
  const trend = {...point,stage:'trend',grade:'trend',time:3*interval,closed_at:4*interval};
  const next = {...point,pivot_time:4*interval,time:5*interval,closed_at:6*interval,extreme:80};
  const data = {structure:[early,point,duplicate,trend,next],closed_through:6*interval,
    oscillators:[[0,22],[4*interval,25]],breaches:{0:{price:80,time:4*interval}}};
  const before = structuredClone(data);
  const shown = [point,trend,next];
  assert.deepEqual(modeAlerts(data,'important'), shown);
  assert.deepEqual(chartSignals(data,'important','all','all',true), shown);
  assert.deepEqual(filterSignals(data,'important','local','bottom'), [point,next]);
  assert.deepEqual(filterSignals(data,'important','turn','bottom'), [point,next]);
  assert.deepEqual(filterSignals(data,'important','trend','all'), [trend]);
  assert.deepEqual(filterSignals(data,'important','all','top'), []);
  assert.equal(heading(trend),'上涨中');
  for (let i=1; i<=6; i++) {
    const end = i*interval;
    const prefix = {...data, closed_through:end, breaches:{},
      structure:data.structure.filter(s=>s.closed_at<=end), oscillators:data.oscillators.filter(([t])=>t<end)};
    assert.deepEqual(modeAlerts(prefix,'important'),shown.filter(s=>s.closed_at<=end));
  }
  assert.deepEqual(data,before);
});

test('important mode delivers at the actual close only, across all four intervals', () => {
  for (const [timeframe, seconds] of [['4h',14400],['1h',3600],['15m',900],['5m',300]]) {
    const start = {symbol:'SKHYNIXUSDT',timeframe,seconds,closed_through:0,structure:[]};
    const watch = {...top,pivot_time:0,stage:'watch',grade:'turn',momentum:{turn:true},closed_at:seconds};
    const first = {...start,closed_through:seconds,structure:[watch],oscillators:[[0,72]]};
    const local = {...watch,stage:'local',time:seconds,closed_at:2*seconds};
    const last = {...first,closed_through:2*seconds,structure:[watch,local],preview:{time:2*seconds}};
    assert.equal(freshAlert(start,first,'important'),null);
    assert.equal(pendingAlert(last,'important'),null);
    assert.equal(freshAlert(first,last,'important'),local);
    assert.equal(freshAlert(first,{...last,oscillators:[[0,51]]},'important'),null);
    assert.equal(freshAlert(last,last,'important'),null);
    assert.equal(freshAlert(null,last,'important'),null);
    assert.equal(freshAlert({...first,symbol:'ETHUSDT'},last,'important'),null);
    assert.equal(freshAlert({...first,timeframe:'other'},last,'important'),null);
  }
});

test('MACD lines and signed bars share timestamps, including zero and gaps', () => {
  const rows = new Map([[0,[1,0.75,0.25]], [300,[1,1,0]], [1500,[-0.6,-0.2,-0.4]]]);
  assert.deepEqual(studyPoints(rows, 0).map(p => p.value), [1,1,-0.6]);
  assert.deepEqual(studyPoints(rows, 1).map(p => p.value), [0.75,1,-0.2]);
  const histogram = studyPoints(rows, 2, true);
  assert.deepEqual(histogram.map(p => [p.time,p.value]), [[0,0.25],[300,0],[1500,-0.4]]);
  assert.equal(new Set(histogram.map(p => p.color)).size, 3);
  for (const p of histogram) assert.ok(p.color.startsWith(macdColor(p.value)));
  assert.deepEqual(studyPoints(new Map(), 2, true), []);
});

test('highs and lows keep their labels and colors even with retrospective data', () => {
  for (const [side, point, direction] of [['top', '顶', '下跌中'], ['bottom', '底', '上涨中']]) {
    assert.equal(chartLabel({side, stage:'watch', grade:'turn'}), point);
    assert.equal(chartLabel({side, stage:'local', grade:'strong'}), point + ' ★');
    assert.equal(chartLabel({side, stage:'local', breach:{}}), point);
    assert.equal(tone({side, stage:'local', breach:{}}), side);
    assert.equal(chartLabel({side, stage:'trend', breach:{}}), direction);
    assert.equal(heading({side, stage:'trend'}), direction);
    assert.match(pattern({side, stage:'watch'}), /12 根新[高低]/);
    assert.match(pattern({side, stage:'local', delay_bars:1}), /分型确认/);
  }
  assert.equal(chartLabel(top), '顶');
  assert.equal(chartLabel({...bottom, pending:true}), '底 · 未收盘');
});

test('live direction compares the current quote with its own open, never a wick or a past pivot', () => {
  const quote = {open:100, low:50, high:150, close:102};
  assert.deepEqual(liveMove(quote), {text:'本根上涨中 +2.00%', tone:'bottom'});
  assert.deepEqual(liveMove({...quote, close:99}), {text:'本根下跌中 -1.00%', tone:'top'});
  assert.deepEqual(liveMove({...quote, close:100}), {text:'本根 0.00%', tone:''});
  assert.equal(liveMove({...quote, close:99.999}).text, '本根下跌中 不足 0.01%');
  assert.equal(liveMove({...quote, close:100.001}).text, '本根上涨中 不足 0.01%');
  assert.equal(liveMove({...quote, open:103}).text, '本根下跌中 -0.97%');
});

test('simultaneous high confirmation and new low have distinct prices and retain the close', () => {
  const high = {...top, stage:'local', price:1538.77, extreme:1583.46};
  const low = {...bottom, stage:'watch', price:1538.77, extreme:1513.26};
  assert.deepEqual([labelPrice(high), labelPrice(low)], [1583.46, 1513.26]);
  assert.equal(labelPrice({...high, stage:'trend'}), 1538.77);
  assert.equal(labelPrice({...low, pending:true}), 1538.77);
  assert.equal(labelPrice({...top, price:100}), 112);
  assert.equal(high.price, low.price);
});

test('reference overlay expands the chart alone and respects direction and stage', () => {
  const watch = {...top, stage:'watch', pivot_time:0, momentum:{turn:false}};
  const local = {...bottom, stage:'local', grade:'turn', pivot_time:interval, momentum:{turn:true}};
  const data = {structure:[watch, local], breaches:{0:{time:interval, price:113}}};
  const both = chartSignals(data, 'momentum', 'all', 'all', true);
  assert.equal(both.length, 2);
  assert.equal(both[0].referenceOnly, true);
  assert.equal(both[0].breach, undefined);
  assert.equal(both[1].referenceOnly, undefined);
  assert.equal(chartSignals(data, 'momentum', 'all', 'all', false).length, 1);
  assert.equal(chartSignals(data, 'momentum', 'watch', 'bottom', true).length, 0);
  assert.equal(chartSignals(data, 'momentum', 'watch', 'top', true).length, 1);
  assert.equal(chartSignals(data, 'chan', 'all', 'all', false).length, 2);
  assert.deepEqual(modeAlerts(data, 'momentum'), [local]);
  assert.equal(watch.referenceOnly, undefined);
});

test('small labels stack without hiding an earlier high beside its confirmed fractal', () => {
  let overlay;
  const axis = {getVisibleLogicalRange: () => ({from:0, to:24}), timeToCoordinate: t => 96 + t * 16};
  const series = {
    priceToCoordinate: p => 200 - p,
    attachPrimitive: value => { overlay = value; value.attached({requestUpdate(){}}); },
  };
  const draw = alertOverlay({timeScale: () => axis}, series, String);
  const early = {...top, time:0, pivot_time:0, stage:'watch', breach:{time:2}};
  const later = {...early, time:1, stage:'local', grade:'turn', price:108};
  draw([{time:0, high:112}, {time:1, high:110}], [early, later], keyOf(later));
  const labels = [];
  const context = {
    beginPath(){}, moveTo(){}, lineTo(){}, stroke(){}, arc(){}, fill(){}, rect(){}, closePath(){},
    roundRect(){}, measureText: text => ({width:text.length * 10}),
    fillText: (text,x,y) => labels.push({text,x,y}),
  };
  overlay.paneViews()[0].renderer().draw({
    useMediaCoordinateSpace: run => run({context,mediaSize:{width:384,height:260}}),
  });
  assert.match(context.font, /11px/);
  assert.equal(labels.length, 2);
  assert.equal(labels[0].text, '顶  112');
  assert.equal(labels[1].text, '顶');
  assert.ok(Math.abs(labels[0].y - labels[1].y) >= 20);
});

test('momentum mode filters alerts at the close without changing the raw stage or replaying', () => {
  const watch = { ...top, stage: 'watch', grade: 'watch', momentum: { turn: false } };
  const previous = { symbol: 'ETHUSDT', timeframe: '4h', closed_through: 0 };
  const data = { ...previous, closed_through: interval, structure: [watch], preview: {time: interval} };
  assert.equal(pendingAlert(data, 'momentum'), null);
  assert.equal(freshAlert(previous, data, 'momentum'), null);
  assert.equal(freshAlert(previous, data, 'chan'), watch);
  for (const signal of [
    { ...watch, grade: 'turn', momentum: { turn: true, rsi_agrees: false } },
    { ...watch, stage: 'local', grade: 'strong' },
    { ...watch, stage: 'trend', grade: 'trend' },
  ]) {
    const now = { ...data, structure: [signal] };
    assert.equal(freshAlert(previous, now, 'momentum'), signal);
    assert.equal(freshAlert(now, now, 'momentum'), null);
    assert.equal(freshAlert(null, now, 'momentum'), null);
  }
});

test('same pivot keeps both timestamps and overlapping filters without retrospective changes', () => {
  const m = {turn: true, rsi_agrees: true, cross: true, before: [40, 42, 36, 48], now: [46, 44, 50, 52]};
  const watch = { ...bottom, stage: 'watch', grade: 'turn', pivot_time: 0, momentum: m };
  const strong = { ...watch, stage: 'local', grade: 'strong', time: interval, closed_at: interval * 2 };
  const data = { structure: [watch, strong], breaches: {0: {time: 2 * interval, price: 87}} };
  const both = filterSignals(data, 'momentum', 'all', 'bottom');
  assert.equal(both.length, 2);
  assert.equal(filterSignals(data, 'momentum', 'turn', 'bottom').length, 2);
  assert.equal(filterSignals(data, 'momentum', 'strong', 'bottom').length, 1);
  assert.equal(filterSignals(data, 'chan', 'local', 'bottom').length, 1);
  assert.deepEqual(filterSignals(data, 'chan', 'all', 'all'), [watch, strong]);
  assert.equal(filterSignals(data, 'chan', 'all', 'top').length, 0);
  assert.equal(tone(both[0]), 'turn');
  assert.equal(tone(watch), 'turn');
  assert.equal(heading(strong), '底');
  assert.equal(heading({...strong, side:'top'}), '顶');
  assert.equal(heading(watch), '底');
  assert.equal(heading({...watch, side:'top'}), '顶');
  assert.match(momentumNote(watch), /金叉.*RSI 48.0 → 52.0 同向/);
  assert.deepEqual([...prominentKeys(both)], [keyOf(strong)]);
  assert.deepEqual([...prominentKeys(both, keyOf(watch))], [keyOf(watch)]);
  assert.equal(watch.breach, undefined);
  assert.equal(strong.breach, undefined);
});

test('structure mode isolates timeframes, pending signals, history and boundary polls', () => {
  for (const [timeframe, seconds] of [['5m', 300], ['15m', 900], ['1h', 3600], ['4h', 14400]]) {
    const s = { ...bottom, stage: 'local', closed_at: seconds, price: 100 };
    const now = { symbol: 'ETHUSDT', timeframe, seconds, closed_through: seconds, as_of: 2 * seconds - 2,
      preview: {time: seconds, deep: true}, alerts: [top], structure: [s] };
    const before = { ...now, closed_through: 0 };
    assert.equal(pendingAlert(now, 'chan'), null);
    assert.equal(freshAlert(before, now, 'chan'), s);
    assert.equal(freshAlert({...before, timeframe: 'other'}, now, 'chan'), null);
    assert.equal(freshAlert(now, now, 'chan'), null);
    assert.deepEqual(modeAlerts(now, 'chan'), [s]);
    assert.equal(pollDelay(now), 3000);
    const candles = [100,101,102,103,104,105,106].map((close,i)=>({time: i * seconds, close, low:94, high:111}));
    assert.equal(review(s,candles,6 * seconds).change, null);
    assert.equal(summarize([s],candles,7 * seconds).directional,1);
  }
  assert.equal(duration(300*6), '30 分钟');
  assert.equal(duration(900*6), '90 分钟');
  assert.equal(duration(14400*3), '12 小时');
});

test('coincident stages keep different selection keys and unambiguous directions', () => {
  const a = {...bottom, stage: 'watch'};
  const b = {...bottom, stage: 'local'};
  const c = {...top, stage: 'trend'};
  assert.equal(new Set([a,b,c].map(keyOf)).size,3);
  assert.deepEqual([a,b,c].map(heading), ['底','底','下跌中']);
});

test('divergence guides use actual extremes, never the later confirmation price or time', () => {
  const signal = { ...top, time: interval * 6, pivot_time: interval * 4, price: 108,
    comparison: {time: interval, price: 110, previous_k: 80, pivot_k: 70, divergence: true} };
  assert.deepEqual(divergencePoints(signal), {
    price: [{time: interval, value: 110}, {time: 4 * interval, value: 112}],
    k: [{time: interval, value: 80}, {time: 4 * interval, value: 70}],
  });
  signal.comparison.divergence = false;
  assert.deepEqual(divergencePoints(signal), { price: [], k: [] });
  assert.deepEqual(divergencePoints(undefined), { price: [], k: [] });
});

test('follow-up statistics never skip across missing or empty candles', () => {
  const history = bars(100, 100, 100, 100, 100, 100, 99, 98);
  const signal = { ...top, price: 100 };
  assert.deepEqual(review(signal, history.filter((_, i) => i !== 2), 8 * interval),
    { intact: null, change: null });
  history[4].volume = 0;
  assert.deepEqual(review(signal, history, 8 * interval), { intact: true, change: null });
});

test('paper config picker rejects other origins, destinations, live files and missing parents', () => {
  const origin = 'http://127.0.0.1:8087';
  const baseName = 'config-futures-dryrun.json';
  const api = { enabled: true, listen_ip_address: '127.0.0.1', listen_port: 8087 };
  const base = { dry_run: true, api_server: { ...api, listen_port: 8082, username: 'u', password: 'p' } };
  const paper = { dry_run: true, strategy: 'Swing4hPaper', add_config_files: [baseName], api_server: api };
  const configs = new Map([[baseName, base], ['config-swing4h-dryrun.json', paper]]);
  assert.deepEqual(paperLogin(configs, origin, origin), { name: 'Swing 4H Paper', username: 'u', password: 'p' });
  assert.equal(paperLogin(configs, origin, 'http://127.0.0.1:8082'), null);
  assert.equal(paperLogin(configs, 'https://example.org', 'https://example.org'), null);
  for (const [obj, key, value] of [[api, 'listen_port', 8081], [api, 'listen_ip_address', '0.0.0.0'],
    [paper, 'dry_run', false], [base, 'dry_run', false], [paper, 'strategy', 'Other'],
    [paper, 'add_config_files', ['other.json']], [base.api_server, 'password', '']]) {
    const original = obj[key];
    obj[key] = value;
    assert.equal(paperLogin(configs, origin, origin), null);
    obj[key] = original;
  }
  configs.delete(baseName);
  assert.equal(paperLogin(configs, origin, origin), null);
});

test('a changing open bar is display only, then alerts once on the actual close', () => {
  const preview = { time: interval, side: 'bottom', deep: false, price: 101 };
  const data = { symbol: 'ETHUSDT', closed_through: interval, alerts: [top], preview };
  assert.equal(pendingAlert(data, 'deep'), null);
  assert.deepEqual(pendingAlert(data, 'classic'), { ...preview, pending: true });
  assert.equal(pendingAlert({ ...data, closed_through: 2 * interval }, 'classic'), null);
  assert.equal(pendingAlert({ ...data, preview: null }, 'classic'), null);
  const updated = { ...data, preview: { ...preview, deep: true } };
  assert.equal(pendingAlert(updated, 'deep').pending, true);
  assert.equal(freshAlert(data, updated, 'deep'), null);
  assert.deepEqual(modeAlerts(updated, 'classic'), [top]);
  assert.deepEqual(modeAlerts(updated, 'deep'), []);
  const signal = { ...updated.preview, closed_at: 2 * interval };
  const closed = { ...data, alerts: [top, signal], preview: null, closed_through: 2 * interval };
  assert.equal(freshAlert(updated, closed, 'deep'), signal);
  assert.equal(freshAlert(closed, closed, 'deep'), null);
});

test('refresh every 15 seconds and just after the next boundary', () => {
  assert.equal(pollDelay(null), 15000);
  assert.equal(pollDelay({ closed_through: 0, as_of: 42 }), 15000);
  assert.equal(pollDelay({ closed_through: 0, as_of: interval - 2 }), 3000);
  assert.equal(pollDelay({ closed_through: 0, as_of: interval }), 1000);
});

test('only the selected FreqUI session on this server can be reused', () => {
  const origin = 'http://127.0.0.1:8080';
  const host = { localStorage: { getItem: key => settings[key] } };
  const settings = { ftSelectedBot: 'active' };
  const setup = apiUrl => {
    settings.ftAuthLoginInfo = JSON.stringify({
      active: { apiUrl, accessToken: 'a', refreshToken: 'r' },
      other: { apiUrl: origin, accessToken: 'other' },
    });
    return localLogin(host, origin);
  };
  for (const url of [origin, origin + '/api/v1/', '', null]) {
    assert.deepEqual(setup(url), { id: 'active', access: 'a', refresh: 'r' });
  }
  for (const url of ['https://external.test', '//external.test', origin + '/bot', origin + '?x',
    'http://127.0.0.1:8082', 'http://name@127.0.0.1:8080', undefined]) {
    assert.equal(setup(url), null);
  }
  settings.ftSelectedBot = 'missing';
  assert.equal(setup(origin), null);
  settings.ftAuthLoginInfo = '{';
  assert.equal(localLogin(host, origin), null);
  assert.equal(localLogin({ get localStorage() { throw Error('blocked'); } }, origin), null);
});

test('a new close alerts exactly once and initial loading never replays history', () => {
  const current = { symbol: 'ETHUSDT', closed_through: interval, alerts: [top] };
  const before = { ...current, closed_through: 0, alerts: [] };
  assert.equal(freshAlert(null, current), null);
  assert.equal(freshAlert(before, current), top);
  assert.equal(freshAlert(current, current), null);
  assert.equal(freshAlert({ ...before, symbol: 'BTCUSDT' }, current), null);
  assert.equal(freshAlert(before, { ...current, closed_through: interval * 2 }), null);
  assert.equal(freshAlert(before, { ...current, alerts: [] }), null);
});

test('deep mode filters both history and delivery without replaying a switch', () => {
  const early = { ...top, deep: true };
  const latest = { ...bottom, time: interval, closed_at: 2 * interval, deep: false };
  const before = { symbol: 'ETHUSDT', closed_through: interval, alerts: [early] };
  const now = { ...before, closed_through: 2 * interval, alerts: [early, latest] };
  assert.deepEqual(modeAlerts(now, 'deep'), [early]);
  assert.deepEqual(modeAlerts(now, 'classic'), [early, latest]);
  assert.equal(freshAlert(before, now, 'deep'), null);
  assert.equal(freshAlert(before, now, 'classic'), latest);
  assert.equal(freshAlert(now, now, 'classic'), null);
  const deep = { ...latest, deep: true };
  assert.equal(freshAlert(before, { ...now, alerts: [early, deep] }, 'deep'), deep);
});

test('summary uses completed horizons, counts ties as misses and evaluates both directions', () => {
  const history = bars(100, 100, 100, 100, 100, 100, 99, 101, 100, 200);
  history[1].high = 113;
  const signals = [top, bottom, top, bottom].map((s, i) =>
    ({ ...s, time: i * interval, price: 100 }));
  assert.deepEqual(summarize(signals, history, 9 * interval),
    { total: 3, intact: 2, directional: 2 });
  assert.deepEqual(summarize(signals, history, 6 * interval),
    { total: 0, intact: 0, directional: 0 });
});

test('follow-up ignores open candles, stops after three closes and reports first breach', () => {
  assert.equal(followUp(top, bars(100, 89), interval).state, 'waiting');
  assert.equal(followUp(top, bars(100, 89, 113), interval * 3).state, 'followed');
  assert.equal(followUp(top, bars(100, 113, 89), interval * 3).state, 'invalid');
  assert.equal(followUp(bottom, bars(100, 110, 88, 111), interval * 4).state, 'followed');
  assert.equal(followUp(bottom, bars(100, 87, 111), interval * 3).state, 'invalid');
  assert.equal(followUp(top, bars(100, 90, 112, 91, 89), interval * 5).state, 'expired');
});

test('retrospective checks count wick breaks but only publish completed horizons', () => {
  const history = bars(100, 100, 100, 100, 100, 100, 125);
  history[2].high = 113;
  const signal = { ...top, price: 100 };
  assert.deepEqual(review(signal, history, 2 * interval), { intact: null, change: null });
  assert.deepEqual(review(signal, history, 4 * interval), { intact: false, change: null });
  assert.deepEqual(review(signal, history, 7 * interval), { intact: false, change: 25 });
  assert.equal(review(bottom, history, 7 * interval).intact, true);
});

test('confirmed points survive tail replacement without leaking future or opposite signals', () => {
  const f = {stage:'fractal', side:'top', pivot_time:10, time:20, closed_at:30};
  const point = {pivot_time:10, confirmed_at:30, side:'short', kind:'2S'};
  const data = {seconds:10, closed_through:30, chan_price:{fractals:[f], strokes:[{start:0,end:20}]}};
  const markers = (p, enabled=true) => chanMarkers({...data,chan_signals:[p]},false,'all',enabled);
  assert.deepEqual(markers(point), [{...f,point}]);
  assert.deepEqual(markers(point,false), []);
  assert.deepEqual(markers({...point,confirmed_at:40}), []);
  assert.deepEqual(markers({...point,side:'long'}), []);
});

test('Chan summary rejects stale or mismatched markets and reports comparable strength', () => {
  for (const seconds of [300,900,3600,14400,86400]) {
    const latest = {confirmed_at:seconds};
    const data = {symbol:'ETHUSDT', timeframe:String(seconds), seconds, closed_through:2*seconds,
      top_shorts:[], chan_signals:[latest,{confirmed_at:3*seconds}], chan_position:'broken_down'};
    const summary = (now, symbol=data.symbol) => chanSummary(data,symbol,data.timeframe,now);
    assert.deepEqual(summary(2*seconds), {latest,position:'中枢下',age:1});
    assert.equal(summary(3*seconds), null);
    assert.equal(summary(2*seconds,'BTCUSDT'), null);
  }
  assert.equal(areaText(0),'0.00×');
  assert.equal(areaText(null),'无法比较');
});

test('axis levels and selected invalidation appear only from confirmation onward', () => {
  let primitive, to=10, rows;
  const update = chanOverlay({timeScale:()=>({timeToCoordinate:t=>100+t-to})}, {
    attachPrimitive(p) { primitive=p; p.attached({requestUpdate(){}}); }, priceToCoordinate:x=>x,
  }, String, result=>{rows=result;});
  const geometry = {key_levels:[{kind:'zd', label:'ZD', price:8, since:15}]};
  assert.equal(primitive.priceAxisViews, undefined);
  const context = {save(){},restore(){},setLineDash(){},beginPath(){},moveTo(){},lineTo(){},stroke(){}};
  const labels = () => {
    primitive.paneViews()[0].renderer().draw({
      useMediaCoordinateSpace:fn=>fn({context,mediaSize:{width:100,height:200}}),
    });
    return rows.map(row=>row.text);
  };
  update(geometry,{levels:true},{confirmed_at:20,invalidation_price:9});
  assert.deepEqual(labels(),[]);
  to=15;
  assert.deepEqual(labels(),['中枢下沿 8']);
  to=20;
  assert.deepEqual(labels(),['中枢下沿 8','失效 9']);
  let lines = 0;
  context.stroke = () => lines++;
  update({key_levels:[
    {kind:'last_top',label:'前高',price:10,since:10},
    {kind:'zg',price:10+1e-10,since:25},
    {kind:'last_top',label:'前高',price:10,since:10},
  ]},{levels:true});
  assert.deepEqual(labels(),['前高 10']);
  to=25;
  assert.deepEqual(labels(),['中枢上沿 / 前高 10.0000000001']);
  assert.equal(lines,2);
  assert.equal(rows[0].color,'#ad4358');
  const point = {drift_pct:.02,chase_risk:true,pullback_382:98.764,pullback_500:99,confirmed_at:20};
  assert.match(chaseText({...point,drift_atr:1.25},String),/1.25 倍平均波幅/);
  assert.match(chaseText(point,String),/2.00%.*38.2%位 98.764.*50%位 99/);
  update(geometry,{levels:true,points:true},undefined,point);
  assert.deepEqual(labels(),['中枢下沿 8','回踩挂单 50% 99']);
  update(geometry,{levels:true,points:true},undefined,{...point,chase_risk:false});
  assert.deepEqual(labels(),['中枢下沿 8']);
  assert.deepEqual(layoutLevels(['pullback','zd','zg'].map((kind,y)=>({kind,y})),48).map(r=>r.kind),['zd','zg']);
  update(geometry,{levels:false});
  assert.deepEqual(labels(),[]);
});

test('price rail separates clustered labels and stays inside the main pane', () => {
  assert.deepEqual(layoutLevels([99,1,98,2].map(y=>({y})),100).map(r=>r.center),[12,36,64,88]);
  assert.deepEqual(layoutLevels([{y:1},{y:2}],40),[{y:1,center:12}]);
  const rows = ['last_bottom','dd','zd','gg','last_top','zg'].map((kind,y)=>({kind,y}));
  assert.deepEqual(layoutLevels(rows,80).map(r=>r.kind),['zd','gg','zg']);
  assert.deepEqual(layoutLevels(rows,80,40).map(r=>r.center),[20,60]);
  assert.deepEqual(layoutLevels(rows,23),[]);
  assert.deepEqual(['above','below','inside','none'].map(zoneText),['中枢上','中枢下','中枢内','暂无中枢']);
});

test('Chan chart keeps confirmation controls without a duplicate zone summary', () => {
  const html = readFileSync(new URL('../../freqtrade/rpc/api_server/ui/swing-alerts/index.html', import.meta.url), 'utf8');
  assert.doesNotMatch(html, /id="chan-(location|state|levels)"/);
  assert.match(html, /id="chan-confirmation"/);
  assert.match(html, /id="strategy-controls"/);
  assert.ok(swingSource("app.js").includes("advance-key"));
  assert.doesNotMatch(html, /data-layer="(early|nested)"/);
});

test('Chinese zone labels leave trading signals and other price levels unchanged', () => {
  assert.deepEqual(['zg','zd','gg','dd'].map(kind=>levelLabel({kind,label:kind.toUpperCase()})),
    ['中枢上沿','中枢下沿','中枢最高价','中枢最低价']);
  assert.equal(levelLabel({kind:'high',label:'前高'}),'前高');
  for (const kind of ['1S','2S','3S','1B','2B','3B']) assert.equal(chartLabel({point:{kind}}),kind);
});

test('intrabar preview expires independently of child fractals and parent history', () => {
  const data = {seconds:3600, closed_through:3600, as_of:5400,
    chan_early_warning:{side:'top',time:3600,reason:'structure_break'},
    chan_nested:[{kind:'nested_bottom_long',lower_timeframe:'15m',confirmed_at:5400,
      pivot_time:2700,confirm_price:101,invalidation_price:98},{confirmed_at:6300,pivot_time:4500}]};
  const original = structuredClone(data);
  const read = (advance,live=true,as_of=5400)=>chanBadges({...data,as_of},{advance},String,String,live);
  const {early, nested:[child]} = read(true);
  assert.equal(early.text,'盘中顶');
  assert.match(early.title,/未收盘，可能撤回/);
  assert.equal(child.text,'套·底多');
  assert.equal(child.time,0);
  assert.match(child.title,/次级别已收盘确认.*15m.*101.*98/);
  assert.deepEqual(read(true,false),{early:null,nested:[child]});
  assert.equal(read(true,true,7200).early,null);
  assert.deepEqual(read(false),{early:null,nested:[]});
  assert.deepEqual(data,original);
});

test('pullback requires the selected confirmation and a current price within range', () => {
  const p = {side:'long',pivot_time:10,confirmed_at:30,extreme:100,confirm_price:105,atr:2};
  const data = {latest_pullback:p,closed_through:30,chan_price:{key_levels:[{kind:'zg',price:107,since:20}]}};
  const s = {side:'bottom',pivot_time:10,closed_at:30,extreme:100,price:105};
  assert.equal(activePullback(data,s,106),p);
  for (const patch of [{side:'top'},{pivot_time:9},{closed_at:29},{price:104},{extreme:99}])
    assert.equal(activePullback(data,{...s,...patch},106),null);
  for (const price of [99,100,109,150]) assert.equal(activePullback(data,s,price),null);
  assert.equal(activePullback(data,{...s,point:{invalidation_price:102}},101),null);
  data.latest_pullback = {...p,side:'short',extreme:110};
  const top = {...s,side:'top',extreme:110};
  assert.equal(activePullback(data,top,104),data.latest_pullback);
  for (const price of [110,99]) assert.equal(activePullback(data,top,price),null);
});

test('badge margins, collision spacing and confirmed leader to parent wick', () => {
  const size = {width:200,height:160}, used = [], badge = {sell:true,time:1};
  const left = placeBadge(badge,1,90,size,used);
  assert.equal(left.top,70);
  assert.ok(left.left >= 31);
  assert.equal(placeBadge(badge,2,90,size,used).top,48);
  assert.ok(placeBadge(badge,199,90,size,used).left <= 169);
  let primitive, rendered;
  const lines = [];
  const update = chanOverlay({timeScale:()=>({timeToCoordinate:t=>t})}, {
    attachPrimitive(p) { primitive=p; p.attached({requestUpdate(){}}); }, priceToCoordinate:x=>x,
  }, String,()=>{}, result=>{rendered=result;});
  update({}, {}, null, null, {early:{time:150,early:true,sell:false},nested:[badge]},
    new Map([[1,{high:90}],[150,{low:100}]]));
  const context = {save(){},restore(){},beginPath(){},moveTo(){},lineTo(...args){lines.push(args);},stroke(){}};
  primitive.paneViews()[0].renderer().draw({useMediaCoordinateSpace:fn=>fn({context,mediaSize:size})});
  assert.deepEqual(lines,[[1,90]]);
  assert.equal(context.lineWidth,1);
  assert.equal(rendered.early.top,120);
  assert.equal(rendered.nested[0].top,70);
});

test('focus keeps only A points and wave winners, details restores raw streams, review hides both', () => {
  const f = {stage:'fractal',side:'top',pivot_time:0,time:300,closed_at:600};
  const points = [0,600].map((t,i)=>({pivot_time:t,confirmed_at:t+600,side:'short',kind:i?'1S':'2S'}));
  const data = {seconds:300,closed_through:1200,as_of:1200,chan_price:{strokes:[],
    fractals:[f,{...f,pivot_time:600,time:900,closed_at:1200}],key_levels:[{kind:'zg'},{kind:'gg'}]},
    chan_signals:points,chan_nested:points,chan_early_warning:{time:1200,side:'top'},
    chan_focus:{signals:points.map((p,i)=>({...p,tier:i?'B':'A'})),nested:[points[1]]}};
  const focused=chartView(data,'focus',false);
  assert.deepEqual(chanMarkers(focused,false,'all',true).map(m=>m.point.kind),['2S']);
  assert.deepEqual(focused.chan_price.key_levels,[{kind:'zg'}]);
  assert.deepEqual(focused.chan_nested,[points[1]]);
  assert.equal(chartView(data,'focus',true),data);
  const review=chartView(data,'quant',true);
  assert.deepEqual(review.chan_nested,[]);
  assert.equal(review.chan_early_warning,null);
  assert.equal(review.chan_signals.length,0);
  assert.equal(data.chan_nested.length,2);
});

function quantCanvas(){
  const labels=[], paths=[], boxes=[];
  const ctx={save(){},restore(){},setLineDash(dash){this.dash=dash;},beginPath(){this.path=[];},
    moveTo(...a){this.path.push(a);},lineTo(...a){this.path.push(a);},
    fillRect(...a){boxes.push(a);},closePath(){},
    fill(){paths.push({path:this.path,color:this.fillStyle,dash:this.dash,filled:true});},
    stroke(){paths.push({path:this.path,color:this.strokeStyle,dash:this.dash,filled:false});},
    fillText(text,x,y){labels.push({text,x,y,color:this.fillStyle,align:this.textAlign});},
    measureText(text){return {width:text.length*6};}};
  return {ctx,labels,paths,boxes};
}

test('one action mapping covers entry, exit, limit status, precision and veto details',()=>{
  const cases=[
    [{kind:'entry',side:'long'},'B','arrowUp','belowBar'],
    [{kind:'exit',side:'short'},'B','arrowUp','belowBar'],
    [{kind:'entry',side:'short'},'S','arrowDown','aboveBar'],
    [{kind:'exit',side:'long'},'S','arrowDown','aboveBar'],
    [{kind:'exit',side:'long',order_side:'buy'},'B','arrowUp','belowBar'],
    [{kind:'entry',side:'long',order_type:'limit',limit_price:1520.3,order_status:'filled'},'B 1520.3','arrowUp','belowBar'],
    [{kind:'exit',side:'long',order_type:'limit',limit_price:1548,order_status:'pending'},'S 1548.0','arrowDown','aboveBar'],
    [{kind:'entry',side:'short',order_type:'market',limit_price:123},'S','arrowDown','aboveBar'],
    [{kind:'entry',side:'long',order_type:'limit',price:1520.3},'B','arrowUp','belowBar'],
    [{kind:'entry',side:'short',order_type:'limit',limit_price:NaN},'S','arrowDown','aboveBar'],
  ];
  for(const [marker,text,shape,position] of cases){
    const actual=quantMarkerStyle(marker,1);
    assert.deepEqual([actual.text,actual.shape,actual.position],[text,shape,position]);
  }
  const pending=quantMarkerStyle(cases[6][0],1);
  assert.equal(pending.pending,true);
  assert.notEqual(pending.color,quantMarkerStyle({kind:'exit',side:'long'},1).color);
  const veto={kind:'veto',side:'short',label:'已有持仓或挂单',detail:'止损冷却中',price:.00123,order_type:'limit',limit_price:.00124};
  assert.deepEqual(quantMarkerStyle(veto,5),{text:'',shape:'cross',position:'aboveBar',color:'#85919c',pending:false});
  assert.match(quantMarkerDetail(veto,5),/已有持仓或挂单.*止损冷却中.*0.00124.*0.00123/);
  assert.match(quantMarkerDetail({kind:'entry',side:'long',order_type:'limit',price:1520.3},1),/原挂单价未知.*成交价 1520.3/);
  assert.equal(quantMarkerStyle({kind:'signal',side:'long'},1),null);
  const digits=candlePriceDigits([{open:.0012,high:.0012345,low:.0011,close:.00123}]);
  assert.equal(digits,7);
  assert.equal(orderPrice(.0012345,digits),'0.0012345');
  assert.equal(orderPrice(1548,1),'1548.0');
  assert.equal(orderPrice(1e-7,null),'0.0000001');
});

test('segment layers stay separate and signals are placed at the confirmation candle',()=>{
  const point={id:'segment:3B',kind:'segment_signal',time:600,price:103,side:'long',label:'三买',
    control:'segmentPoints',pivot_time:300,confirmed_at:900,confirm_price:103,invalidation_price:95,
    reason:'pullback_outside_centre'};
  const confirmation={id:'segment-confirm:1',kind:'segment_confirmation',time:630,price:104,
    side:'short',label:'线段确认',control:'segmentConfirm',pivot_time:300,confirmed_at:930,confirm_price:104};
  const overlay={renderer:'chan-structure',
    markers:[{...point,id:'old',kind:'signal',control:'points'},point,confirmation],
    lines:[{start_time:300,end_time:600,start_price:100,end_price:105,control:'segments'},
      {start_time:300,end_time:600,start_price:95,end_price:99,control:'strokes'}],
    zones:[{start_time:300,end_time:600,low:101,high:104,control:'segmentZones'},
      {start_time:300,end_time:600,low:94,high:99,control:'zones'}]};
  const {ctx,paths,boxes}=quantCanvas();
  const draw=layers=>drawRegistryOverlay(ctx,overlay,t=>t/5,p=>200-p,
    {width:250,height:200},layers,null,null,{seconds:300,digits:1,formatTime:String});
  assert.deepEqual(draw({points:true,strokes:true,zones:true}),[]);
  assert.equal(paths.length,0);
  assert.equal(boxes.length,0);
  const hits=draw({segmentPoints:true,segments:true,segmentZones:true});
  assert.equal(hits[0].time,600);
  assert.equal(hits[0].marker.id,point.id);
  assert.match(hits[0].title,/三买.*极值 300.*收盘确认 900.*失效参考 95.0/);
  assert.deepEqual(indexQuantMarkers(overlay,300).get(600),[point,confirmation]);
  assert.equal(boxes.length,1);
  const checks=draw({segments:true,confirm:true});
  assert.equal(checks[0].style.shape,'diamond');
  assert.match(checks[0].title,/线段确认.*极值 300.*收盘确认 930/);
  assert.deepEqual(draw({confirm:true}),[]);
});

test('an unknown strategy draws unified B/S, textless veto, declared zones and selected levels',()=>{
  const q={id:'future_x',
    markers:[{id:'entry',trade_id:'a',time:300,price:100,side:'long',kind:'entry',label:'开多',control:'signals'},
      {id:'exit',trade_id:'a',time:600,price:105,side:'long',kind:'exit',label:'止盈',control:'signals'},
      {id:'veto',time:900,price:112,side:'short',kind:'veto',label:'风控',control:'blocked'}],
    lines:[{id:'stop',trade_id:'a',start_time:300,end_time:600,start_price:97,end_price:97,control:'levels',selected_only:true},
      {id:'other',trade_id:'b',start_time:300,end_time:600,start_price:95,end_price:95,control:'levels',selected_only:true}],
    zones:[{id:'area',start_time:300,end_time:600,low:95,high:110,control:'boxes'}],
    drawer:{summary:{trades:1,win_pct:100,net_pct:.6,max_drawdown_pct:2.8},trades:[{id:'a',side:'long',pnl_pct:.6}]}};
  const {ctx,labels,paths,boxes}=quantCanvas();
  const barsByTime=new Map([[300,{low:95,high:105}],[600,{low:98,high:110}],[900,{low:102,high:115}]]);
  const draw=(opts,selected='a')=>drawRegistryOverlay(ctx,q,t=>t/5,p=>200-p,{width:250,height:200},opts,selected,null,{barsByTime,seconds:300,digits:1});
  const hits=draw({signals:true,blocked:true,levels:true,boxes:true});
  assert.deepEqual(labels.map(v=>v.text),['B','S']);
  assert.deepEqual(hits.map(h=>[h.marker.id,h.x]),[['entry',60],['exit',120],['veto',180]]);
  assert.ok(hits[0].y>200-95);assert.ok(hits[1].y<200-110);
  assert.equal(paths.filter(p=>p.color==='#85919c'&&!p.filled).length,1);
  assert.equal(paths.filter(p=>p.color==='#00896b'&&p.filled).length,1);
  assert.equal(paths.filter(p=>p.color==='#d84258'&&p.filled).length,1);
  assert.match(hits[1].title,/止盈.*0.60%/);
  assert.match(hits[2].title,/风控/);
  assert.deepEqual(boxes,[[60,90,60,15]]);
  assert.deepEqual(draw({}),[]);
  assert.equal(layerVisible({control:'signals'},{signals:false}),false);
  assert.match(strategySummary(q.drawer),/交易 1 笔 · 胜率 100.00% · 净收益 0.60% · 最大回撤 2.80%/);
  assert.match(strategySummary({summary:{trades:null,win_pct:null,net_pct:null,max_drawdown_pct:null}}),/交易 — 笔 · 胜率 —/);
});

test('compressed and same-candle events never overlap text boxes; every reason remains accessible',()=>{
  const events=[];
  for(let i=0;i<24;i++){
    const time=300+300*(i%5);
    events.push({id:'event'+i,time,kind:'entry',side:'long',price:100,order_type:'limit',
      limit_price:100+Math.floor(i/2)*.1,order_status:'filled',label:'真实原因 '+i,control:'trades'});
  }
  events.push({id:'veto1',time:300,kind:'veto',side:'long',price:100,label:'止损冷却中',control:'vetoed'},
              {id:'veto2',time:300,kind:'veto',side:'long',price:100,label:'已有持仓或挂单',control:'vetoed'});
  const overlay={id:'future_dense',markers:events,lines:[],zones:[],drawer:{trades:[]}};
  const bars=new Map(Array.from({length:5},(_,i)=>[300+i*300,{low:99,high:101}]));
  const index=indexQuantMarkers(overlay,300);
  assert.equal([...index.values()].flat().length,events.length);
  for(const scale of [.005,.04]){
    const {ctx,labels}=quantCanvas();
    const hits=drawRegistryOverlay(ctx,overlay,t=>40+t*scale,p=>200-p,{width:260,height:220},
      {trades:true,vetoed:true},null,null,{barsByTime:bars,seconds:300,digits:1});
    assert.ok(hits.length>0);
    assert.ok(labels.every(l=>/^B \d+\.\d$/.test(l.text)));
    for(let i=0;i<hits.length;i++)for(let j=i+1;j<hits.length;j++){
      const a=hits[i].box,b=hits[j].box;
      assert.ok(a.right<=b.left||b.right<=a.left||a.bottom<=b.top||b.bottom<=a.top);
    }
    const combined=hits.find(h=>h.markers.length>1);
    assert.ok(combined);
    assert.equal(markerHitChoice(combined.markers,null),combined.markers[0]);
    assert.equal(markerHitChoice(combined.markers,combined.markers[0].id),combined.markers[1]);
    assert.match(combined.title,/点击轮换/);
    assert.equal(hitRegistryAt(hits,{x:(combined.box.left+combined.box.right)/2,y:(combined.box.top+combined.box.bottom)/2}),combined);
    const visible=hits.flatMap(h=>h.markers);
    assert.equal(new Set(visible.map(m=>m.id)).size,visible.length);
    assert.ok(visible.every(m=>events.includes(m)));
  }
});

test('actual pending limit uses light outlined action and selected guide; old unknown limit never invents a guide',()=>{
  const m={id:'p',time:300,kind:'entry',side:'long',price:99.5,order_type:'limit',limit_price:100,
    order_status:'pending',label:'限价开多',control:'trades'};
  const q={id:'future_pending',markers:[m],lines:[],zones:[]};
  const {ctx,labels,paths}=quantCanvas();
  let hit=drawRegistryOverlay(ctx,q,t=>t/5,p=>200-p,{width:250,height:200},{trades:true},null,'p',
    {barsByTime:new Map([[300,{low:98,high:102}]]),seconds:300,digits:1})[0];
  assert.ok(hit);assert.equal(hit.style.pending,true);
  assert.ok(labels.some(l=>l.text==='B 100.0'));
  assert.ok(labels.some(l=>l.text==='B挂 100.0'));
  assert.ok(paths.some(p=>!p.filled&&p.color==='#70b7a5'&&p.dash.length));
  assert.match(hit.title,/待成交.*限价 100.0/);
  const old=quantCanvas();
  hit=drawRegistryOverlay(old.ctx,{...q,markers:[{...m,order_status:'filled',limit_price:undefined}]},
    t=>t/5,p=>200-p,{width:250,height:200},{trades:true},null,'p',{seconds:300,digits:1})[0];
  assert.equal(hit.style.pending,false);
  assert.deepEqual(old.labels.map(v=>v.text),['B']);
});

test('selected level labels occupy different drawn boxes rather than printing on top of each other',()=>{
  const {ctx,labels}=quantCanvas();
  const overlay={id:'level_x',markers:[],zones:[],lines:[
    {id:'l1',trade_id:'a',selected_only:true,control:'tradeLevels',start_time:300,end_time:600,start_price:100,end_price:100,label:'止损 100'},
    {id:'l2',trade_id:'a',selected_only:true,control:'tradeLevels',start_time:300,end_time:600,start_price:100,end_price:100,label:'保本 100'}
  ]};
  drawRegistryOverlay(ctx,overlay,t=>t/5,p=>200-p,{width:250,height:200},{tradeLevels:true},'a',null);
  assert.equal(labels.length,2);
  assert.ok(Math.abs(labels[0].y-labels[1].y)>=14 ||
    labels[0].x+labels[0].text.length*6<=labels[1].x ||
    labels[1].x+labels[1].text.length*6<=labels[0].x);
});


const swingSource = name => readFileSync(new URL(
  `../../freqtrade/rpc/api_server/ui/swing-alerts/${name}`, import.meta.url), 'utf8');

test('study HUD follows the actual indicator pane and stays hidden before layout or when off', () => {
  const source = swingSource('app.js');
  const hud = { hidden: true, style: {} };
  const state = {
    byId: () => hud,
    activePane: 'kdj',
    chartStage: { getBoundingClientRect: () => ({top: 110, bottom: 910}) },
    studies: [],
  };
  const position = runInNewContext(source.slice(source.indexOf('function positionStudyHud()'),
    source.indexOf('function layoutChart()')) + '\npositionStudyHud;', state);
  position();
  assert.equal(hud.hidden, true);
  let rect = { top: 710, height: 170 };
  state.studies = [{series: {getPane: () => ({getHTMLElement: () => ({getBoundingClientRect: () => rect})})}}];
  position();
  assert.equal(hud.hidden, false);
  assert.equal(hud.style.top, '606px');
  rect = {top: 590, height: 210};
  state.activePane = 'macd';
  position();
  assert.equal(hud.style.top, '486px');
  for (const invalid of [{top: 110, height: 800}, {top: 710, height: 0}, {top: 910, height: 20}]) {
    rect = invalid;
    position();
    assert.equal(hud.hidden, true);
  }
  rect = {top: 710, height: 170};
  state.activePane = 'off';
  position();
  assert.equal(hud.hidden, true);
});

test('crosshair reads by timestamp including zero, falls back to latest, and clears on market change', () => {
  const source = swingSource('app.js');
  const lookup = source.match(/function readout\(\) \{\n  const bar = ([^;]+);/)[1];
  const zero = {time: 0}, recent = {time: 100};
  const state = {bars: [zero, recent], barsByTime: new Map([[0, zero], [100, recent]]), hover: 0};
  assert.equal(runInNewContext(lookup, state), zero);
  for (const hover of [undefined, null, 50]) {
    state.hover = hover;
    assert.equal(runInNewContext(lookup, state), recent);
  }
  assert.match(source, /barsByTime = new Map\(bars\.map\(b => \[b\.time, b\]\)\)/);
  assert.match(source, /bars = \[\];\n  barsByTime\.clear\(\)/);
  assert.doesNotMatch(lookup, /\.find\(/);
});

test('timeframe changes invalidate tile signatures and unsupported intervals stay visible', () => {
  const source=swingSource('app.js');
  const sync=source.slice(source.indexOf('function syncMode()'),source.indexOf('function chooseShort'));
  const tilesSync=sync.slice(sync.indexOf('for (const [tf,tile]'),sync.indexOf("renderRanges()"));
  const tile = pressed => ({sig:'cached',button:{attrs:{'aria-pressed':pressed,'aria-disabled':'true'},
    getAttribute(k){return this.attrs[k];},setAttribute(k,v){this.attrs[k]=v;}}});
  const first=tile('true'),second=tile('false'),other=tile('false');
  runInNewContext(tilesSync,{shortTiles:new Map([['4h',first],['1h',second],['5m',other]]),timeframe:'1h',supportsTimeframe:tf=>tf==='1h'});
  assert.equal(first.button.attrs['aria-pressed'],'false');
  assert.equal(second.button.attrs['aria-pressed'],'true');
  assert.equal(first.button.attrs['aria-disabled'],'true');
  assert.equal(second.button.attrs['aria-disabled'],'false');
  assert.equal(first.sig,'');assert.equal(second.sig,'');assert.equal(other.sig,'cached');
});

test('footer presets retain real time durations and clamp latest or historical windows to loaded bars', () => {
  const hour = 3600, day = 24 * hour;
  for (const [tf, spans] of Object.entries({
    '5m':[4*hour,12*hour,day,3*day], '15m':[12*hour,day,3*day,7*day],
    '1h':[day,3*day,7*day,14*day], '4h':[7*day,21*day,60*day], '1d':[30*day,90*day,180*day],
  })) assert.deepEqual(views[tf].map(([seconds]) => seconds), [...spans,null]);
  const bars = [10, 13, 120, 210].map(time=>({time})); // gaps are not fabricated candles
  assert.deepEqual(visibleWindow(bars,50),{from:160,to:210});
  assert.deepEqual(visibleWindow(bars,50,120),{from:95,to:145});
  assert.deepEqual(visibleWindow(bars,50,13),{from:10,to:60});
  for (const span of [null,999]) assert.deepEqual(visibleWindow(bars,span,120),{from:10,to:210});
  assert.equal(visibleWindow([],null),null);
});

test('footer has ranges, live status and a collapsed-only host for the same sidebar period buttons', () => {
  const html = readFileSync(new URL('../../freqtrade/rpc/api_server/ui/swing-alerts/index.html',
    import.meta.url), 'utf8');
  const [before,rest] = html.split('id="chart-footer"');
  const footer = rest.split('</section>')[0];
  for (const id of ['ranges','compact-tf-fallback','closed','preview','next','quality','clock','latest']) {
    assert.equal(html.split('id="'+id+'"').length,2);
    assert.ok(footer.includes('id="'+id+'"'));
  }
  assert.ok(before.includes('id="panes"'));
  assert.doesNotMatch(before, /id="shorts"|data-range=|data-tf=/);
});

test('extreme labels use the locked close, stay separate from classic points and do not appear early', () => {
  for (const [kind,side,fractalSide,label] of [['XS','short','top','极值顶'],['XB','long','bottom','极值底']]) {
    const f={stage:'fractal',side:fractalSide,pivot_time:300,time:600,closed_at:900,price:98,extreme:100,delay_bars:1};
    const point={kind,side,pivot_time:300,pivot_confirmed_at:900,confirmed_at:1500,confirm_price:93};
    const data={seconds:300,closed_through:1200,chan_price:{fractals:[f],strokes:[]},chan_signals:[point]};
    assert.equal(chanMarkers(data,true,'all',true)[0].point,undefined);
    const [marked]=chanMarkers({...data,closed_through:1500},true,'all',true);
    assert.equal(marked.point,point);
    assert.equal(chartLabel(marked),label);
    assert.deepEqual([marked.time,marked.closed_at,marked.price,marked.delay_bars],[1200,1500,93,3]);
    assert.deepEqual(markersAt([marked],600,true),[]);
    assert.deepEqual(markersAt([marked],1200,true),[marked]);
  }
});

test('footer keeps an available duration across timeframe switches, falls back once, and labels partial history', () => {
  const src = readFileSync(new URL('../../freqtrade/rpc/api_server/ui/swing-alerts/app.js',import.meta.url),'utf8');
  const group = {dataset:{},children:[],replaceChildren(...children) { this.children=children; }};
  const env = {timeframe:'4h',span:21*86400,views,byId:()=>group,
    bars:[{time:0},{time:50000}],data:{timeframe:'4h'},rangeAnchor:1300,
    element:(_,label)=>({textContent:label,dataset:{},setAttribute(key,val) { this[key]=val; }}),
  };
  env.range=anchor=>{env.lastAnchor=anchor;};
  const render = runInNewContext(src.slice(src.indexOf('function renderRanges()'),src.indexOf('const currentIndicators ='))+
    ';renderRanges',env);
  render();
  const chosen=()=>group.children.find(b=>b['aria-pressed']==='true');
  assert.equal(chosen().textContent,'21天');
  const initial=group.children;group.children[0].onclick();
  assert.equal(chosen().textContent,'7天');
  assert.equal(env.lastAnchor,1300);
  assert.equal(group.children,initial);
  env.timeframe='15m';env.data={timeframe:'15m'};render();
  assert.equal(chosen().textContent,'7天');
  assert.match(chosen().title,/历史不足/);
  assert.equal(chosen()['aria-label'],chosen().title);
  env.timeframe='5m';render();
  assert.equal(chosen().textContent,'12小时');
  group.children.at(-1).onclick();env.timeframe='1d';render();
  assert.equal(chosen().textContent,'已加载全部');
});

test('watchlist persists actual membership including empty, normalizes contracts and rejects unsafe input', () => {
  const defaults=['ETHUSDT','BTCUSDT'];
  assert.deepEqual(savedWatchlist(null,defaults),defaults);
  assert.deepEqual(savedWatchlist('bad',defaults),defaults);
  assert.deepEqual(savedWatchlist('[]',defaults),[]);
  assert.deepEqual(savedWatchlist('[" dogeusdt ","DOGEUSDT",null,"A/USDT","BTCUSDT"]',defaults),['DOGEUSDT','BTCUSDT']);
  assert.equal(watchSymbol('1000pepeusdt'),'1000PEPEUSDT');
  for (const value of ['',null,'USDT','BTC','BTC USDT','BTC/USDT','A'.repeat(21)+'USDT']) assert.equal(watchSymbol(value),null);
});
test('watchlist shows unavailable quotes as unknown, true zeros as zero, and meaningful micro-prices', () => {
  for (const n of [null,undefined,NaN,Infinity]) assert.equal(quoteText(n,{percent:true}),'—');
  assert.equal(quoteText(0,{signed:true,percent:true}),'0.00%');
  assert.equal(quoteText(1.2,{signed:true,percent:true}),'+1.20%');
  assert.equal(quoteText(-2,{signed:true,percent:true}),'-2.00%');
  assert.equal(quoteText(0.0000123),'0.0000123');
});

test('watchlist batches quotes, ignores stale completions, and stops only its timers when hidden', async () => {
  const src=swingSource('app.js');
  const block=src.slice(src.indexOf('function quoteCodes()'),src.indexOf("byId('watchlist-rows').addEventListener"));
  const pending=[], timers=new Map(), status={}, env={
    watchSymbols:['ETHUSDT','BTCUSDT'],activeSymbol:'ETHUSDT',visible:true,clockCount:0,
    quotes:new Map(),quoteClock:{format:()=> '12:00:00'},access:undefined,
    quoteRequest:null,quoteTimer:undefined,clockTimer:undefined,
    AbortController,URLSearchParams,quotesVisible:()=> env.visible,syncLogin(){},
    paintQuoteValues(){},byId:()=>status,setText:(n,text)=>{n.textContent=text;},
    fetch:(url, options)=>new Promise(resolve=>pending.push({url, options, resolve})),
    updateClock:()=>env.clockCount++,setInterval:(fn,n)=>{timers.set(n,fn);return n;},
    clearInterval:id=>timers.delete(id),
  };
  const {refresh,visibility}=runInNewContext(block+';({refresh:refreshQuotes, visibility:watchVisibility})',env);
  const done=(req,code,price)=>req.resolve({ok:true,json:async()=>({updated_at:100,items:[{symbol:code,last:price}]})});
  const a=refresh(); await refresh(); assert.equal(pending.length,1);
  assert.equal(new URL(pending[0].url,'https://example.test').searchParams.get('symbols'),'ETHUSDT,BTCUSDT');
  env.watchSymbols=['DOGEUSDT'];env.activeSymbol='DOGEUSDT';const b=refresh();
  assert.equal(pending[0].options.signal.aborted,true);
  done(pending[1],'DOGEUSDT',0.1);await b;done(pending[0],'BTCUSDT',99);await a;
  assert.deepEqual([...env.quotes.keys()],['DOGEUSDT']);assert.equal(env.quotes.get('DOGEUSDT').last,0.1);
  visibility();assert.ok(timers.has(15000));assert.ok(timers.has(1000));assert.equal(env.clockCount,1);
  env.visible=false;visibility();assert.equal(timers.size,0);assert.equal(pending[2].options.signal.aborted,true);
  await refresh();assert.equal(pending.length,3);
  env.visible=true;visibility();assert.equal(pending.length,4);assert.ok(timers.has(15000));
  pending[3].resolve({ok:false,status:502});await new Promise(r=>setImmediate(r));
  assert.equal(env.quotes.size,0);assert.match(status.textContent,/502/);
});


test('selected watchlist instrument retains readable ink on its highlighted row', () => {
  const css = swingSource('style.css');
  assert.match(css, /\.watch-table th button\s*\{[^}]*color:var\(--ink\)/);
});

test('turning the overlay off removes only indicator markers, including live risk, in both strategies', () => {
  const src=swingSource('app.js'), part=src.slice(src.indexOf('const currentIndicators ='), src.indexOf('function selectedWarning()'));
  const fractal={stage:'fractal',time:1}, band={stage:'band',time:2}, risk={stage:'risk',time:3};
  const env={quant:false,preferences:{boll:true,markers:true},live:true,mode:'important',stage:'all',
    data:{boll:{alerts:[band],live:[risk]}},chanLayers:{all:false,points:true},
    currentView:()=>({}),chanMarkers:()=>[fractal],indicatorSelection,
    signalMode:()=>'boll',pendingAlert:()=>null};
  env.reviewing=()=>env.quant;env.watching=()=>env.preferences.markers;
  const ops=runInNewContext(part+';({visibleAlerts,liveIndicatorAlerts})',env);
  for(const quant of [false,true]){
    env.quant=quant;
    for(const on of [true,false]){
      env.preferences.markers=on;env.preferences.boll=!on;
      assert.deepEqual(Array.from(ops.visibleAlerts()),[...(!quant?[fractal]:[]),...(on?[band]:[])]);
      assert.deepEqual(Array.from(ops.liveIndicatorAlerts()),on?[risk]:[]);
    }
  }
  env.preferences.markers=true;env.live=false;
  assert.deepEqual(Array.from(ops.liveIndicatorAlerts()),[]);
});

test('indicator panel has independent line and marker checkboxes with six exclusive studies', () => {
  const html=swingSource('index.html'), src=swingSource('app.js');
  assert.match(html,/id="toggle-ma"[^>]*aria-pressed="false"/);
  assert.match(html,/id="toggle-boll"[^>]*aria-pressed="true"/);
  assert.match(html,/id="indicator-toggle"[^>]*aria-expanded="false"/);
  assert.match(html,/id="indicator-panel"[^>]*hidden/);
  assert.deepEqual([...html.matchAll(/type="checkbox" data-indicator="([^"]+)"/g)].map(m=>m[1]).sort(),indicatorKeys.slice().sort());
  assert.deepEqual([...html.matchAll(/name="study-indicator" value="([^"]+)"/g)].map(m=>m[1]),studyKeys);
  assert.match(src,/event.key==='Escape' && !indicatorPanel.hidden/);
  assert.match(src,/!indicatorPanel.hidden && !event.target.closest\('\.indicator-wrap'\)/);
  assert.match(src,/localStorage.setItem\('swing:indicators',JSON.stringify\(preferences\)\)/);
  assert.match(src,/indicatorCache\.get\(type\)\?\.get\(bar.time\)/);
  const readout=src.slice(src.indexOf('function readout()'),src.indexOf('function renderStudy('));
  assert.doesNotMatch(readout,/computeIndicator\(|publishedIndicator\(|indicatorMap\(|bars\.find\(/);
});

test('indicator preferences migrate old combined switches and recall independent choices', () => {
  const p=indicatorPreferences(null,'0');
  assert.equal(p.boll,false);assert.equal(p.markers,false);assert.equal(p.vol,true);assert.equal(p.ma,false);
  const saved={...p,ma:true,ema:true,boll:true,markers:false,vwap:true,vol:false,pane:'obv',liveAlerts:false};
  assert.deepEqual(indicatorPreferences(JSON.stringify(saved),'0'),saved);
  assert.equal(indicatorPreferences('invalid',null).pane,'kdj');
  assert.equal(indicatorPreferences('{"pane":"invalid"}',null).pane,'kdj');
  assert.equal(indicatorPreferences(JSON.stringify(saved),'0','?view=bands').markers,true);
});

test('main indicator render lazily creates and removes series and reuses alert-band results', () => {
  const src=swingSource('app.js');
  const part=src.slice(src.indexOf('function indicatorMap('),src.indexOf('let riskSig'));
  const b={time:1,open:10,high:12,low:9,close:11,volume:6};
  const calls=[],added=[],removed=[];
  const env={
    indicatorCache:new Map(),mainSeries:new Map(),mainDefs:{ma:[['ma5','MA5','#de0']],ema:[['ema12','EMA12','#f00']],boll:[['mid','中轨','#04f']]},
    preferences:{ma:false,ema:false,boll:false,vol:false},publishedStudies:new Set(),bars:[b],data:{seconds:1,boll:null},
    computeIndicator(type){calls.push(type);return new Map([[1,type==='ma'?{ma5:10}:type==='ema'?{ema12:11}:{mid:10}]]);},
    publishedIndicator(){throw new Error('unused study must not calculate');},macdColor:()=>'',volumePoint:v=>({time:v.time,value:v.volume}),
    chart:{addSeries(type,opts){const series={type,opts,sets:[],updates:[],setData(d){this.sets.push(d)},update(d){this.updates.push(d)},priceScale:()=>({applyOptions(){}})};added.push(series);return series;},removeSeries(series){removed.push(series)}},
    LineSeries:'line',HistogramSeries:'hist',LineStyle:{Solid:0,Dashed:2},volumes:undefined,
  };
  const render=runInNewContext(part+';renderMainIndicators',env);
  render();assert.deepEqual(calls,[]);assert.equal(added.length,0);
  env.preferences.ma=true;render(false);
  assert.deepEqual(calls,['ma']);assert.equal(added.length,1);assert.equal(added[0].sets[0][0].value,10);
  assert.equal(added[0].opts.autoscaleInfoProvider(),null);
  env.preferences.boll=true;env.data.boll={lines:new Map([[1,{mid:11}]])};render(false);
  assert.deepEqual(calls,['ma']);assert.equal(added.length,2);assert.equal(added[1].sets[0][0].value,11);
  assert.equal(added[1].opts.autoscaleInfoProvider(),null);
  assert.equal(added[0].updates.length,1);
  env.preferences.ma=false;env.preferences.vol=true;render(false);
  assert.equal(removed[0],added[0]);assert.equal(env.indicatorCache.has('ma'),false);
  assert.equal(added[2].type,'hist');assert.equal(added[2].sets[0][0].value,6);
  env.preferences.vol=false;env.preferences.boll=false;render(false);
  assert.equal(added.length,3);assert.equal(removed.length,3);assert.equal(env.mainSeries.size,0);
});

test('range preset switches re-enable Y-axis autoscaling on main and study panes', () => {
  const src = swingSource('app.js');
  const part = src.match(/function range\([\s\S]*?\r?\n\}/)?.[0] ?? '';
  assert.ok(part.startsWith('function range('));
  const scales = [];
  const makeScale = name => ({ applyOptions(opts) { scales.push([name, opts]); } });
  const env = {
    rangeAnchor: undefined, bars: [{ time: 10 }, { time: 20 }], span: 10, visibleWindow,
    candles: { priceScale: () => makeScale('candles') },
    studies: [{ series: { priceScale: () => makeScale('study') } }],
    chart: { timeScale: () => ({ fitContent() {}, setVisibleRange() {} }) },
  };
  const fn = runInNewContext(part + ';range', env);
  fn();
  assert.deepEqual(JSON.parse(JSON.stringify(scales)), [['candles', { autoScale: true }], ['study', { autoScale: true }]]);
});

test('price formatter adapts to sub-dollar decimals and jump detection spots splits', () => {
  const src = swingSource('app.js');
  const pricePart = src.slice(src.indexOf('const priceDigits ='), src.indexOf('const logScaleKey ='));
  const jumpPart = src.match(/function detectPriceJump\([\s\S]*?\r?\n\}/)?.[0] ?? '';
  assert.ok(jumpPart.startsWith('function detectPriceJump('));
  const state = { orderDigits: 5 };
  const api = runInNewContext(pricePart + jumpPart + ';({ priceDigits, price, detectPriceJump })', state);
  assert.equal(api.price(0.01357), '0.01357');
  assert.equal(api.price(Number.NaN), '—');
  state.orderDigits = 1;
  assert.equal(api.price(48023.8), '48,023.80');
  state.orderDigits = null;
  assert.equal(api.price(0.00234), '0.00234');
  assert.equal(api.detectPriceJump([{ time: 1, close: 100 }, { time: 2, close: 125 }]), null);
  assert.equal(api.detectPriceJump([{ time: 1, close: 749.14 }, { time: 2, close: 91.58 }]).time, 2);
});

test('chart legend sits outside chart-stage and price-scale controls stay reachable', () => {
  const html = swingSource('index.html');
  const stageStart = html.indexOf('id="chart-stage"');
  const keyAt = html.indexOf('id="chan-key"');
  const footerAt = html.indexOf('id="chart-footer"');
  const studyAt = html.indexOf('id="study-hud"');
  assert.ok(stageStart > 0 && studyAt > stageStart && keyAt > studyAt && footerAt > keyAt);
  const stageSlice = html.slice(stageStart, keyAt);
  assert.ok(stageSlice.includes('id="chart"') && stageSlice.includes('id="study-hud"'));
  assert.match(html, /id="scale-auto"/);
  assert.match(html, /id="scale-log"/);
  assert.match(html, /id="jump-notice"/);
  const app = swingSource('app.js');
  assert.match(app, /scaleMargins:\s*\{\s*top:\s*0\.16,\s*bottom:\s*0\.14\s*\}/);
});

test('default watchlist includes Binance gold and silver USDT perpetuals', () => {
  const app = swingSource('app.js');
  const line = app.match(/const defaultSymbols = \[[^\]]+\];/)?.[0] ?? '';
  assert.ok(line.includes("'XAUUSDT'"), 'missing XAUUSDT in defaultSymbols');
  assert.ok(line.includes("'XAGUSDT'"), 'missing XAGUSDT in defaultSymbols');
});

test('separate BOLL switches preserve alert baseline and never fetch when toggled',()=>{
  const src=swingSource('app.js');
  const part=src.slice(src.indexOf('function setIndicator('),src.indexOf("byId('toggle-ma').onclick"));
  let computations=0, redraws=0,reports=0;
  const env={indicatorKeys,preferences:{boll:true,markers:false},indicatorCache:new Map(),
    data:{closed_through:2,seconds:1,boll:null},bars:[],saveIndicators(){},syncIndicators(){},syncMode(){},
    bollingerStudy(){computations++;return {lines:new Map(),live:[]}},
    dismissToast(){},renderMainIndicators(){redraws++;},
    updateSelection(){},reportState(fresh,reset){assert.equal(fresh,false);assert.equal(reset,true);reports++;},readout(){},positionIndicatorPanel(){}};
  const change=runInNewContext(part+';setIndicator',env);
  change('boll',false);assert.equal(computations,0);assert.equal(reports,0);assert.equal(env.preferences.markers,false);
  change('markers',true);assert.equal(computations,1);assert.equal(reports,1);assert.equal(env.preferences.boll,false);
  change('markers',false);assert.equal(env.data.boll,null);
  assert.equal(redraws,3);assert.equal(reports,2);
  assert.doesNotMatch(part,/fetch\(|refresh\(|\.click\(/);
});



test('weekly selected protective levels scale only their visible historical interval', () => {
  const levels = [
    {control:'tradeLevels',trade_id:'a',start_time:20,end_time:40,start_price:90,end_price:90},
    {control:'tradeLevels',trade_id:'a',start_time:20,end_time:30,start_price:150,end_price:150},
    {control:'tradeLevels',trade_id:'a',start_time:30,end_time:30,start_price:90,end_price:110},
    {control:'tradeLevels',trade_id:'b',start_time:20,end_time:40,start_price:1,end_price:300},
    {control:'trades',trade_id:'a',start_time:20,end_time:40,start_price:3,end_price:300},
  ];
  const weekly = {id:'cs_regime_weekly',lines:levels};
  const shown={tradeLevels:true};
  assert.deepEqual(weeklyScaleRange(weekly,shown,'a',25,35),{priceRange:{minValue:90,maxValue:150}});
  assert.deepEqual(weeklyScaleRange(weekly,shown,'a',31,40),{priceRange:{minValue:90,maxValue:90}});
  assert.equal(weeklyScaleRange(weekly,shown,'a',41,50),null);
  assert.equal(weeklyScaleRange(weekly,{},'a',25,35),null);
  assert.equal(weeklyScaleRange({...weekly,id:'cs_momentum'},shown,'a',25,35),null);
  assert.equal(weeklyScaleRange(weekly,shown,null,25,35),null);
});

test('weekly scale follows primitive viewport and does not rely on global chart bounds', () => {
  let primitive, callback;
  const series={attachPrimitive:p=>{primitive=p;p.attached({requestUpdate:()=>{}});}};
  const draw=alertOverlay({},series,String,String,()=>[],()=>{},(first,last)=>{
    callback=[first,last];
    return {priceRange:{minValue:90,maxValue:150}};
  });
  assert.equal(primitive.autoscaleInfo(0,1),null);
  draw([{time:10},{time:20},{time:30},{time:40}],[],null);
  assert.deepEqual(primitive.autoscaleInfo(1,2),{priceRange:{minValue:90,maxValue:150}});
  assert.deepEqual(callback,[20,30]);
  assert.equal(primitive.autoscaleInfo(4,7),null);
});

test('dense cluster clicking keeps prior member sequence after layout separates an event',()=>{
  const a={id:'a'},b={id:'b'},c={id:'c'},other={id:'other'};
  const byId=new Map([a,b,c,other].map(m=>[m.id,m]));
  const cycle={anchor:'a',ids:['a','b','c']};
  assert.deepEqual(markerCycleMembers([a],cycle,'b',byId,()=>true),[a,b,c]);
  assert.equal(markerHitChoice(markerCycleMembers([a],cycle,'b',byId,()=>true),'b'),c);
  assert.deepEqual(markerCycleMembers([a],cycle,'b',byId,m=>m.id!=='b'),[a,c]);
  assert.deepEqual(markerCycleMembers([other],cycle,'b',byId,()=>true),[other]);
});

test('archived history uses bounded non-overlapping pages and never expands live All',()=>{
  const archive={start:0,end:1200},window={window_start:300,window_end:900};
  assert.equal(historyPageStart(-1,window,archive,2,300),0);
  assert.equal(historyPageStart(1,window,archive,2,300),900);
  assert.equal(historyPageStart(-1,{window_start:0,window_end:600},archive,2,300),null);
  assert.equal(historyPageStart(1,{window_start:600,window_end:1200},archive,2,300),null);
  assert.equal(historyPageStart(1,{window_start:600,window_end:1500},archive,2,300),null);
  assert.equal(historyPageStart(1,window,archive,-1,300),null);
  const main=swingSource('app.js');
  assert.match(main,/history\?'\+query/);
  assert.match(main,/span = duration; renderRanges\(\); range\(rangeAnchor\)/);
  const h=swingSource('history.js');
  assert.match(h,/API='\/api\/v1\/swing-alerts\/history'/);
  assert.match(h,/query.trade_id=trade.id/);
  assert.match(h,/portfolioMetrics\(payload.portfolio\);contributionMetrics\(payload.contribution,payload.symbol\)/);
  assert.doesNotMatch(h,/\/api\/v1\/swing-alerts\?[^']+/);
});

test('archive selected guard levels use the same actual prices without changing live weekly policy',()=>{
  const a={id:'swing_5m',lines:[
    {control:'tradeLevels',trade_id:'a',start_time:20,end_time:40,start_price:90,end_price:110},
    {control:'tradeLevels',trade_id:'b',start_time:20,end_time:40,start_price:1,end_price:999}]};
  assert.deepEqual(selectedTradeScaleRange(a,{tradeLevels:true},'a',25,35),{priceRange:{minValue:90,maxValue:110}});
  assert.equal(selectedTradeScaleRange(a,{},'a',25,35),null);
  assert.equal(weeklyScaleRange(a,{tradeLevels:true},'a',25,35),null);
});


test('MACD updates the latest bar independently, removes missing previews, and replaces on a new candle',()=>{
  const src=swingSource('app.js');
  const part=src.slice(src.indexOf('function indicatorRows('),src.indexOf('function renderMainIndicators('));
  const env={bars:[{time:300}],macdColor:()=> '#009879'};
  const sync=runInNewContext(part+';syncSeries',env);
  const calls=[]; const item={key:'hist',histogram:true,series:{setData:rows=>calls.push(['set',Array.from(rows,x=>[x.time,x.value])]),update:row=>calls.push(['update',row.time,row.value])}};
  const confirmed=new Map([[0,{hist:.83175565}]]);
  sync(item,new Map([...confirmed,[300,{hist:.65528042}]]),true);
  sync(item,new Map([...confirmed,[300,{hist:.70122914}]]),false);
  sync(item,confirmed,false); // no valid point at 300: remove the stale preview from the canvas
  sync(item,new Map([...confirmed,[300,{hist:.6}]]),false);
  env.bars=[{time:600}];
  sync(item,new Map([...confirmed,[300,{hist:.66}],[600,{hist:.7}]]),true);
  assert.deepEqual(calls,[['set',[[0,.83175565],[300,.65528042]]],['update',300,.70122914],['set',[[0,.83175565]]],
    ['update',300,.6],['set',[[0,.83175565],[300,.66],[600,.7]]]]);
});

test('MACD readout labels live preview and historical close separately; missing does not fall back',()=>{
  const src=swingSource('app.js');
  const part=src.slice(src.indexOf('let readoutSig'),src.indexOf('function renderStudy('));
  const node=()=>({hidden:false,children:[],text:'',get textContent(){return this.text},set textContent(s){this.text=s;this.children=[]},replaceChildren(...n){this.children=n;this.text=''},style:{}});
  const nodes=Object.fromEntries(['readout','indicator-values','values'].map(id=>[id,node()]));
  const old={time:0,open:10,high:12,low:9,close:11,volume:2}; const current={...old,time:300,close:12};
  const env={byId:id=>nodes[id],element:(tag,text)=>({textContent:text,style:{}}),quoteText:String,price:String,volume:{format:String},
    hover:null,bars:[old,current],barsByTime:new Map([[0,old],[300,current]]),preferences:{vol:false}, mainDefs:{},
    activePane:'macd', publishedStudies:new Set(['macd','kdj','rsi']),eventsAt:()=>[],quantEventsByTime:new Map(),
    stamp:v=>String(v),seenFormatter:{format:v=>String(v)},macdColor:()=>'',layouts:{macd:{series:[['hist','HIST'],['dif','DIF'],['dea','DEA']]},kdj:{series:[['k','K']]}},
    data:{closed_through:300,seconds:300,as_of:420,candles:[[0],[300]],macd:[[0,1.20025814,.36850249,.83175565]],macd_preview:[300,1.18760301,.53232259,.65528042],oscillators:[[0,49,50,51,52]]}};
  env.indicatorCache=new Map(['macd','kdj'].map(type=>[type,publishedIndicator(type,env.data)]));
  const readout=runInNewContext(part+';readout',env);
  const printed=()=>nodes.values.children.map(el=>el.textContent).join('|');
  readout();assert.match(printed(),/DIF 1\.1876/);assert.match(printed(),/DEA 0\.5323/);assert.match(printed(),/HIST 0\.6553/);
  assert.match(printed(),/420000.*\u672a\u6536\u76d8.*\u5b9e\u65f6\u9884\u89c8/);
  env.hover=0;readout();assert.match(printed(),/DIF 1\.2003/);assert.match(printed(),/300 \u6536\u76d8/);
  assert.doesNotMatch(printed(),/\u5b9e\u65f6\u9884\u89c8/);
  env.hover=null;env.data.macd_preview=null;env.indicatorCache.set('macd',publishedIndicator('macd',env.data));
  readout();assert.match(nodes.values.textContent,/MACD.*\u9884\u89c8\u4e0d\u53ef\u7528/);
  env.activePane='kdj';readout();assert.match(printed(),/K 49\.0/);assert.match(printed(),/300 \u6536\u76d8/);
});
