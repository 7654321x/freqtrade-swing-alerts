import {
  AreaSeries, BaselineSeries, ColorType, HistogramSeries, LineSeries, LineStyle, LineType, createChart,
} from './lightweight-charts-5.2.0.mjs';
import {
  average, buildReport, durationKey, entryKey, groupTrades, periodResults, reportOutliers, returnHistogram,
} from './report-math.js';

const colors = { positive: '#48c5a0', negative: '#f17d8e', neutral: '#899bb6', benchmark: '#b098f2' };
const amount = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });
const localTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});
const date = (time) => localTime.format(time * 1000);
const num = (value) => value == null ? '—' : amount.format(value === 0 ? 0 : value);
const pct = (value) => value == null ? '—' : `${num(value * 100)}%`;
const duration = (seconds) => seconds == null ? '—' : `${num(seconds / 60)} 分钟`;
const winRate = (row) => pct(row.winRate);
const outcomes = (row) => `${row.winners.length} / ${row.losers.length} / ${row.flat}`;
const escapeTag = (tag) => tag?.startsWith('V11_BB:') ? 'V11 买入' : tag?.startsWith('V11_DD:') ? 'V11 卖出' :
  ({ rules_long: '条件开多', rules_short: '条件开空' }[tag] ?? tag ?? '无入场标签');

let disposeReport = () => {};

function element(name, className, content) {
  const node = document.createElement(name);
  if (className) node.className = className;
  if (content != null) node.append(content);
  return node;
}

function tiles(entries) {
  const list = element('dl', 'stats report-stats');
  for (const [label, value] of entries) {
    const tile = element('div');
    tile.append(element('dt', '', label), element('dd', '', value));
    list.append(tile);
  }
  return list;
}

function table(caption, headings, rows) {
  const wrapper = element('div', 'table-wrap report-table');
  const table = element('table');
  table.createCaption().textContent = caption;
  const header = table.createTHead().insertRow();
  for (const name of headings) {
    const cell = element('th', '', name);
    cell.scope = 'col';
    header.append(cell);
  }
  const body = table.createTBody();
  for (const values of rows) {
    const row = body.insertRow();
    for (const value of values) row.insertCell().append(value);
  }
  wrapper.append(table);
  return wrapper;
}

function choose(label, options, selected, onChange) {
  const control = element('label', 'report-select', label);
  const select = document.createElement('select');
  select.replaceChildren(...options.map(([key, text]) => new Option(text, key)));
  select.value = selected;
  select.addEventListener('change', () => onChange(select.value, control));
  control.append(select);
  return control;
}

function withChoice(panel, label, options, initial, paint) {
  const detail = element('div', 'report-detail');
  let cleanup;
  function update(value) {
    cleanup?.();
    detail.replaceChildren();
    cleanup = paint(detail, value);
  }
  panel.append(choose(label, options, initial, update), detail);
  update(initial);
  return () => cleanup?.();
}

function chartIn(panel, label, percent = false, useTime = true) {
  const host = element('div', 'report-chart');
  host.setAttribute('role', 'img');
  host.setAttribute('aria-label', label);
  panel.append(host);
  return createChart(host, {
    autoSize: true,
    layout: { background: { type: ColorType.Solid, color: '#111a27' }, textColor: '#a8b8cc', attributionLogo: true },
    grid: { vertLines: { color: '#202e42' }, horzLines: { color: '#202e42' } },
    timeScale: { visible: useTime, timeVisible: true, secondsVisible: false, tickMarkFormatter: date },
    localization: { timeFormatter: date, priceFormatter: percent ? (value) => pct(value) : num },
  });
}

function section(container, id, title, views, report) {
  const section = element('section', 'report-section');
  const heading = element('h3', '', title);
  heading.id = `${id}-heading`;
  section.setAttribute('aria-labelledby', heading.id);
  section.append(heading);
  const tablist = element('div', 'report-tabs');
  tablist.setAttribute('role', 'tablist');
  tablist.setAttribute('aria-labelledby', heading.id);
  const body = element('div', 'report-panel');
  body.setAttribute('role', 'tabpanel');
  body.tabIndex = 0;
  const tabs = views.map(([label], index) => {
    const tab = element('button', '', label);
    tab.type = 'button';
    tab.id = `${id}-${index}`;
    tab.setAttribute('role', 'tab');
    tab.setAttribute('aria-selected', String(index === 0));
    tab.tabIndex = index === 0 ? 0 : -1;
    tab.addEventListener('click', () => activate(index));
    return tab;
  });
  let selected = -1;
  let cleanup;
  function activate(index, focus = false) {
    if (index !== selected) {
      cleanup?.();
      selected = index;
      tabs.forEach((tab, position) => {
        tab.setAttribute('aria-selected', String(position === index));
        tab.tabIndex = position === index ? 0 : -1;
      });
      body.replaceChildren();
      body.setAttribute('aria-labelledby', tabs[index].id);
      cleanup = views[index][1](body, report);
    }
    if (focus) tabs[index].focus({ preventScroll: true });
    const boundary = tablist.getBoundingClientRect();
    const tab = tabs[index].getBoundingClientRect();
    if (tab.left < boundary.left) tablist.scrollLeft += tab.left - boundary.left;
    if (tab.right > boundary.right) tablist.scrollLeft += tab.right - boundary.right;
  }
  tablist.addEventListener('keydown', (event) => {
    const steps = { ArrowLeft: (selected + tabs.length - 1) % tabs.length, ArrowRight: (selected + 1) % tabs.length, Home: 0, End: tabs.length - 1 };
    if (!Object.hasOwn(steps, event.key)) return;
    event.preventDefault();
    activate(steps[event.key], true);
  });
  tablist.append(...tabs);
  section.append(tablist, body);
  container.append(section);
  activate(0);
  return () => cleanup?.();
}

function seriesData(rows, key, scale = 1) {
  return rows.map((row) => ({ time: row.time, value: row[key] / scale }));
}

function valueAt(series, time) {
  let left = 0;
  let right = series.length;
  while (left < right) {
    const middle = Math.floor((left + right) / 2);
    if (series[middle].time <= time) left = middle + 1;
    else right = middle;
  }
  return series[Math.max(0, left - 1)].value;
}

function overview(container, report) {
  const heading = element('h3', '', '已实现表现');
  heading.id = 'equity-heading';
  const frame = element('section', 'report-section');
  frame.setAttribute('aria-labelledby', heading.id);
  const controls = element('div', 'report-toolbar');
  const body = element('div', 'report-detail');
  const toggle = element('label', 'benchmark-toggle');
  const checkbox = document.createElement('input');
  checkbox.type = 'checkbox';
  toggle.append(checkbox, '显示买入持有');
  let chart;
  let mode = 'profit';
  let unit = 'money';
  function draw() {
    chart?.remove();
    body.replaceChildren();
    toggle.hidden = mode !== 'profit';
    const percent = unit === 'percent';
    const format = percent ? pct : num;
    const scale = percent ? report.initial : 1;
    const drawdown = mode === 'drawdown';
    const title = drawdown ? '已平仓资金回撤' : '累计净盈亏';
    const readout = element('p', 'report-readout');
    body.append(readout);
    if (drawdown) body.append(tiles([['当前回撤', format(percent ? report.curve.at(-1).ddRatio : report.curve.at(-1).dd)],
      ['最大金额回撤', num(report.summary.max_drawdown_abs)], ['最高回撤比例', pct(report.summary.max_relative_drawdown)]]));
    chart = chartIn(body, title, percent);
    const priceFormat = { type: 'custom', formatter: format, minMove: percent ? .00001 : .01 };
    const line = drawdown ? chart.addSeries(AreaSeries, {
      priceFormat, lineColor: colors.negative, topColor: '#f17d8e0c', bottomColor: '#f17d8e78', lineType: LineType.WithSteps,
    }) : chart.addSeries(BaselineSeries, {
      priceFormat, baseValue: { type: 'price', price: 0 }, topLineColor: colors.positive, bottomLineColor: colors.negative,
      topFillColor1: '#48c5a061', topFillColor2: '#48c5a00a', bottomFillColor1: '#f17d8e0a',
      bottomFillColor2: '#f17d8e61', lineType: LineType.WithSteps,
    });
    const data = drawdown ? seriesData(report.curve, percent ? 'ddRatio' : 'dd') : seriesData(report.curve, 'net', scale);
    line.setData(data);
    const benchmark = !drawdown && checkbox.checked ? chart.addSeries(LineSeries, { priceFormat, color: colors.benchmark, lineStyle: LineStyle.Dashed, lineWidth: 1 }) : null;
    const marketData = benchmark ? seriesData(report.benchmark, 'value', scale) : [];
    if (benchmark) benchmark.setData(marketData);
    const caption = (point = data.at(-1).value, market = report.benchmark.at(-1).value / scale, time) => {
      readout.textContent = `${time ? `${date(time)} · ` : ''}${title} ${format(point)}${benchmark ? `   ·   买入持有 ${format(market)}` : ''}`;
    };
    caption();
    chart.subscribeCrosshairMove(({ time }) => {
      if (typeof time !== 'number') return caption();
      caption(valueAt(data, time), benchmark ? valueAt(marketData, time) : undefined, time);
    });
    chart.timeScale().fitContent();
    body.append(element('p', 'report-note', drawdown ? '回撤从已平仓资金峰值计算。' :
      '盈亏只在成交平仓后变动。买入持有以起始资金买入首根 K 线开盘价，按收盘价估值，未扣成本。'));
  }
  controls.append(
    choose('曲线', [['profit', '累计盈亏'], ['drawdown', '回撤']], mode, (value) => { mode = value; draw(); }),
    choose('单位', [['money', report.currency], ['percent', '%']], unit, (value) => { unit = value; draw(); }),
    toggle,
  );
  checkbox.addEventListener('change', draw);
  frame.append(heading, controls, body);
  container.append(frame);
  draw();
  return () => chart?.remove();
}

function signedBars(groups, series) {
  const list = element('div', 'report-bars');
  const max = groups.reduce((maximum, row) => Math.max(maximum, ...series.map(({ key }) => Math.abs(row[key]))), 1e-9);
  for (const row of groups) {
    const item = element('div', 'report-bar-row');
    item.append(element('span', 'report-bar-label', row.label));
    const tracks = element('div', 'report-bar-tracks');
    for (const { key, label, color } of series) {
      const value = row[key];
      const track = element('div', 'report-bar-track');
      const bar = element('span', 'report-bar');
      bar.style.setProperty('--width', `${Math.abs(value) / max * 50}%`);
      bar.style.setProperty('--bar-color', color ?? (value < 0 ? colors.negative : colors.positive));
      bar.classList.toggle('is-negative', value < 0);
      track.title = `${label} ${num(value)}`;
      track.append(bar);
      tracks.append(track);
    }
    item.append(tracks, element('span', 'report-bar-value', series.map(({ key }) => num(row[key])).join(' / ')));
    list.append(item);
  }
  return list;
}

function grouping(panel, report) {
  const options = [['side', '按多空方向'], ['entry', '按入场信号'], ['exit', '按离场原因']];
  return withChoice(panel, '分组', options, 'side', (body, value) => {
    const rows = groupTrades(report.trades, (t) => value === 'side' ? (t.is_short ? '做空' : '做多') :
      value === 'entry' ? escapeTag(t.tag) : t.reason ?? '未记录', value === 'side' ? ['做多', '做空'] : []);
    body.append(tiles([['盈利交易合计', num(report.shape.gain)], ['亏损交易合计', num(report.shape.loss)],
      ['手续费', num(report.summary.fees)], ['资金费净收支', num(report.summary.funding)]]));
    body.append(signedBars(rows, [{ key: 'gain', label: '盈利交易' }, { key: 'loss', label: '亏损交易' }]));
    body.append(table('分组盈亏', ['分组', '笔数', '胜 / 负 / 平', '胜率', '盈利合计', '亏损合计', '净盈亏'],
      rows.map((row) => [row.label, String(row.count), outcomes(row), winRate(row), num(row.gain), num(row.loss), num(row.net)])));
  });
}

function periods(panel, report, compare = false) {
  const options = [['day', '日'], ['week', '周'], ['month', '月']];
  const days = (report.last - report.first) / 86400;
  return withChoice(panel, '统计周期', options, days > 90 ? 'month' : days > 21 ? 'week' : 'day', (body, period) => {
    const groups = periodResults(report, period);
    const chart = chartIn(body, compare ? '分期策略超额盈亏' : '分期已实现盈亏');
    chart.addSeries(HistogramSeries).setData(groups.map((row) => {
      const value = compare ? row.net - row.benchmark : row.net;
      return { time: row.time, value, color: value < 0 ? colors.negative : colors.positive };
    }));
    chart.timeScale().fitContent();
    if (compare) {
      const held = report.benchmark.at(-1).value;
      body.prepend(tiles([['策略净盈亏', num(report.shape.net)], ['买入持有', num(held)], ['策略相对基准', num(report.shape.net - held)]]));
      body.append(signedBars(groups, [{ key: 'net', label: '策略净盈亏' }, { key: 'benchmark', label: '买入持有', color: colors.benchmark }]));
      body.append(table('分期对比 · 买入持有未扣成本', ['周期', '策略', '买入持有', '差额'],
        groups.map((row) => [row.label, num(row.net), num(row.benchmark), num(row.net - row.benchmark)])));
    } else {
      body.append(table('分期已实现交易 · 以平仓时间分组', ['周期', '笔数', '胜 / 负 / 平', '净盈亏', '平均最大浮盈', '平均最大浮亏'],
        groups.map((row) => [row.label, String(row.count), outcomes(row), num(row.net), num(row.favorable), num(row.adverse)])));
    }
    return () => chart.remove();
  });
}

function capital(panel, report) {
  const max = report.peakStake;
  panel.append(tiles([['平均占用 · 按时长', `${num(report.averageStake)} · ${pct(report.averageStake / report.initial)}`],
    ['最高占用', `${num(max)} · ${pct(max / report.initial)}`],
    ['强平笔数', String(report.trades.filter((trade) => trade.reason === 'liquidation').length)]]));
  const chart = chartIn(panel, '资金或保证金占用率', true);
  chart.addSeries(AreaSeries, { priceFormat: { type: 'custom', formatter: pct, minMove: .0001 }, lineColor: '#83adf3', topColor: '#83adf365', bottomColor: '#83adf307', lineType: LineType.WithSteps })
    .setData(seriesData(report.curve, 'stake', report.initial));
  chart.timeScale().fitContent();
  panel.append(element('p', 'report-note', '占用率以起始资金为分母。现货按持仓资金，合约按回测记录的保证金，按开平仓时间更新。'));
  return () => chart.remove();
}

function runChart(panel, runs, property, label) {
  if (!runs.length) return null;
  const detail = element('p', 'report-readout');
  panel.append(detail);
  const chart = chartIn(panel, label, false, false);
  const bars = chart.addSeries(HistogramSeries);
  bars.setData(runs.map((run, index) => ({ time: index + 1, value: property === 'count' ? run.sign * run.count : run.net,
    color: run.sign < 0 ? colors.negative : run.sign > 0 ? colors.positive : colors.neutral })));
  const read = (index) => {
    const run = runs[index];
    if (run) detail.textContent = `${date(run.start)} 至 ${date(run.end)} · ${run.count} 笔 · ${num(run.net)} 净盈亏`;
  };
  read(runs.length - 1);
  chart.subscribeCrosshairMove(({ time }) => { if (typeof time === 'number') read(time - 1); });
  chart.timeScale().fitContent();
  return chart;
}

function phases(panel, report) {
  const runs = report.streaks.filter((run) => run.sign);
  const rows = [1, -1].map((sign) => {
    const side = runs.filter((run) => run.sign === sign).map((run) => run.net);
    const extreme = side.reduce((value, net) => sign < 0 ? Math.min(value, net) : Math.max(value, net), 0);
    return [sign === 1 ? '上行' : '下行', String(side.length), side.length ? num(extreme) : '—', num(average(side)), num(side.at(-1))];
  });
  panel.append(table('累计净盈亏的连续升降段', ['方向', '段数', '最大幅度', '平均幅度', '最近一段'], rows));
  const chart = runChart(panel, runs, 'net', '逐段资金上升与下降');
  return () => chart?.remove();
}

function distribution(panel, report) {
  const { trades, shape } = report;
  const outliers = reportOutliers(trades);
  panel.append(tiles([['单笔期望', trades.length ? num(report.summary.expectancy) : '—'],
    ['单笔最大盈利', shape.winners.length ? num(shape.winners.reduce((max, t) => Math.max(max, t.net), 0)) : '—'],
    ['单笔最大亏损', shape.losers.length ? num(shape.losers.reduce((min, t) => Math.min(min, t.net), 0)) : '—'],
    ['异常值损益 · 1.5 IQR', outliers ? `${num(outliers.net)} · ${outliers.count} 笔` : '—'],
  ]));
  if (!trades.length) return void panel.append(element('p', 'report-note', '无已平仓交易。'));
  const layout = element('div', 'distribution-layout');
  const histogram = element('div', 'distribution-box');
  const bins = returnHistogram(trades);
  const maxCount = Math.max(1, ...bins.map((bin) => bin.count));
  histogram.append(element('h4', '', '单笔净收益率分布'));
  const bars = element('div', 'distribution-bins');
  for (const bin of bins) {
    const label = `${pct(bin.low)} 至 ${pct(bin.high)}：${bin.count} 笔`;
    const slot = element('div', 'distribution-bin');
    slot.title = label;
    const bar = element('span', bin.direction > 0 ? 'positive' : 'negative');
    bar.style.height = `${bin.count / maxCount * 100}%`;
    slot.append(bar);
    bars.append(slot);
  }
  const meanLoss = average(shape.losers.map((trade) => trade.return_ratio));
  const meanGain = average(shape.winners.map((trade) => trade.return_ratio));
  const averages = `平均亏损 ${pct(meanLoss)} · 平均盈利 ${pct(meanGain)}`;
  const axis = element('div', 'distribution-axis');
  if (bins.length) {
    axis.append(element('span', '', pct(bins[0].low)), element('span', '', pct(bins.at(-1).high)));
  }
  for (const [value, title, color] of [[meanLoss, '平均亏损', colors.negative], [meanGain, '平均盈利', colors.positive]]) {
    if (value == null || !bins.length) continue;
    const low = bins[0].low;
    const span = bins.at(-1).high - low;
    const mark = element('span', 'distribution-average');
    mark.style.insetInlineStart = `${(value - low) / span * 100}%`;
    mark.style.setProperty('--marker', color);
    mark.title = `${title} ${pct(value)}`;
    bars.append(mark);
  }
  const details = element('details', 'histogram-details');
  details.append(element('summary', '', '查看各区间笔数'), table('收益率区间', ['下界', '上界', '笔数'], bins.map((bin) => [pct(bin.low), pct(bin.high), String(bin.count)])));
  histogram.append(bins.length ? bars : element('p', 'report-note', '所有交易净收益率均为零。'), axis, element('p', 'report-note', averages), details);
  const donut = element('div', 'distribution-box');
  const ring = element('div', 'trade-ring');
  ring.style.setProperty('--win-angle', `${shape.winners.length / shape.count * 360}deg`);
  ring.style.setProperty('--loss-angle', `${(shape.winners.length + shape.losers.length) / shape.count * 360}deg`);
  ring.append(element('span', '', `${shape.count} 笔`));
  donut.append(element('h4', '', '交易分布'), ring, tiles([
    ['盈利', `${shape.winners.length} · ${pct(shape.winRate)}`], ['亏损', `${shape.losers.length} · ${pct(shape.losers.length / shape.count)}`],
    ['持平', `${shape.flat} · ${pct(shape.flat / shape.count)}`],
  ]));
  layout.append(histogram, donut);
  panel.append(layout, element('p', 'report-note', '异常交易按净收益率超出四分位数外 1.5 倍四分位距识别，汇总这些交易的净盈亏。'));
}

function streaks(panel, report) {
  const runs = report.streaks.filter((run) => run.sign);
  const longest = (sign) => runs.reduce((max, run) => run.sign === sign ? Math.max(max, run.count) : max, 0);
  panel.append(tiles([['最长连胜', `${longest(1)} 笔`], ['最长连亏', `${longest(-1)} 笔`]]));
  return withChoice(panel, '统计方式', [['count', '笔数'], ['net', '净盈亏']], 'count', (body, value) => {
    const chart = runChart(body, runs, value, '连胜与连亏');
    body.append(element('p', 'report-note', runs.length ? '按平仓顺序统计，持平交易会中断连胜或连亏。' : '无盈利或亏损交易。'));
    return () => chart?.remove();
  });
}

function timePatterns(panel, report) {
  panel.append(tiles([['平均持仓', duration(report.summary.holding_avg_s)], ['盈利单平均持仓', duration(report.summary.winner_holding_avg_s)],
    ['亏损单平均持仓', duration(report.summary.loser_holding_avg_s)]]));
  const options = [['duration', '持仓时长'], ['hour', '入场时段'], ['weekday', '入场星期'], ['month', '入场月份']];
  return withChoice(panel, '分组', options, 'duration', (body, group) => {
    const ordered = group === 'duration' ? [15, 30, 60, 61].map(durationKey) : group === 'weekday' ? Array.from('一二三四五六日', (day) => `周${day}`) : [];
    const rows = groupTrades(report.trades, (trade) => group === 'duration' ? durationKey(trade.minutes) : entryKey(trade.open_time, group), ordered);
    const width = rows.reduce((max, row) => Math.max(max, row.count), 1);
    const list = element('div', 'report-bars');
    for (const row of rows) {
      const line = element('div', 'report-bar-row');
      const stack = element('div', 'outcome-stack');
      for (const [kind, n] of [['positive', row.winners.length], ['negative', row.losers.length], ['neutral', row.flat]]) {
        const part = element('span', kind);
        part.style.width = `${n / width * 100}%`;
        stack.append(part);
      }
      line.append(element('span', 'report-bar-label', row.label), stack, element('span', 'report-bar-value', outcomes(row)));
      list.append(line);
    }
    body.append(list, table('按时间统计 · 胜负按净盈亏笔数', ['分组', '笔数', '胜 / 负 / 平', '胜率', '盈利合计', '亏损合计', '净盈亏'],
      rows.map((row) => [row.label, String(row.count), outcomes(row), winRate(row), num(row.gain), num(row.loss), num(row.net)])));
  });
}

function excursion(panel, report) {
  panel.append(tiles([['平均最大浮盈', num(average(report.trades.map((t) => t.favorable)))],
    ['平均最大浮亏', num(average(report.trades.map((t) => t.adverse)))],
    ['最大浮盈', report.trades.length ? num(report.trades.reduce((max, t) => Math.max(max, t.favorable), 0)) : '—'],
    ['最大浮亏', report.trades.length ? num(report.trades.reduce((min, t) => Math.min(min, t.adverse), 0)) : '—']]));
  if (!report.trades.length) return;
  const chart = chartIn(panel, '逐笔最大浮盈和最大浮亏', false, false);
  for (const [key, color] of [['adverse', colors.negative], ['favorable', colors.positive]]) {
    chart.addSeries(HistogramSeries, { color }).setData(report.trades.map((trade, index) => ({ time: index + 1, value: trade[key] })));
  }
  const right = report.trades.length;
  chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, right - 80), to: right });
  panel.append(element('p', 'report-note', '用开平仓成交价和持仓期间已完成的 K 线高低价估算；平仓所在 K 线只计成交价，不计平仓后可能出现的高低点。'));
  return () => chart.remove();
}

export function renderReport(container, result) {
  disposeReport();
  container.replaceChildren();
  container.hidden = !result.candles.length;
  if (!result.candles.length) return;
  const report = buildReport(result);
  const cleanup = [
    overview(container, report),
    section(container, 'performance', '表现分析', [
      ['盈亏拆分', grouping], ['分期表现', periods], ['基准对比', (panel, model) => periods(panel, model, true)],
      ['资金占用', capital], ['增长与回落', phases],
    ], report),
    section(container, 'trade-analysis', '交易分析', [
      ['盈亏分布', distribution], ['连胜连亏', streaks], ['时间与持仓', timePatterns], ['交易波动', excursion],
    ], report),
  ];
  disposeReport = () => { for (const stop of cleanup) stop(); };
}
