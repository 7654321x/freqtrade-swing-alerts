import { CandlestickSeries, ColorType, createChart, createSeriesMarkers } from './lightweight-charts-5.2.0.mjs';
import { renderReport } from './report.js';

const byId = (id) => document.getElementById(id);
const status = byId('status');
const form = byId('backtest');
const login = byId('login');
const events = {
  cross_up: '上穿', cross_down: '下穿', above: '高于', below: '低于',
  above_upper: '价格高于上轨', below_lower: '价格低于下轨',
  cross_upper: '价格上穿上轨', cross_lower: '价格下穿下轨',
};
const dateFormat = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});
const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 5 });
let token = sessionStorage.getItem('ruleBacktestToken');
let datasets = [];
let rules = {};
let chart;
let candles;
let markers;

function option(value, label) {
  return new Option(label, value);
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers);
  if (!headers.has('Authorization') && token) headers.set('Authorization', `Bearer ${token}`);
  const response = await fetch(`/api/v1/${path}`, { ...options, headers });
  const result = await response.json();
  if (response.status === 401) {
    sessionStorage.removeItem('ruleBacktestToken');
    token = null;
    login.hidden = false;
    if (path !== 'token/login') throw new Error('请使用现有 Freqtrade API 账号登录。');
  }
  if (!response.ok) {
    const details = Array.isArray(result.detail) ? result.detail.map((error) => error.msg).join(' · ') : result.detail;
    throw new Error(details || result.error || `请求失败（${response.status}）`);
  }
  return result;
}

login.addEventListener('submit', async (event) => {
  event.preventDefault();
  const values = new FormData(login);
  const submit = login.querySelector('button[type=submit], button');
  submit.disabled = true;
  try {
    const result = await api('token/login', { method: 'POST', headers: {
      Authorization: `Basic ${btoa(`${values.get('username')}:${values.get('password')}`)}`,
    } });
    token = result.access_token;
    sessionStorage.setItem('ruleBacktestToken', token);
    login.reset();
    login.hidden = true;
    await initialize();
  } catch (error) {
    status.textContent = error.message;
  } finally {
    submit.disabled = false;
  }
});

function labelControl(text, control) {
  const label = document.createElement('label');
  label.append(text, control);
  return label;
}

function updateRemoveButtons(list) {
  list.querySelectorAll('.remove').forEach((button) => { button.disabled = list.children.length < 2; });
  list.parentElement.querySelector('.add').disabled = list.children.length >= 8;
}

function addCondition(group, initialEvent = 'cross_up') {
  const list = group.querySelector('.conditions');
  const row = document.createElement('div');
  row.className = 'condition';
  const selector = document.createElement('select');
  selector.name = 'indicator';
  selector.replaceChildren(...Object.entries(rules).map(([id, rule]) => option(id, rule.label)));
  const event = document.createElement('select');
  event.name = 'event';
  const parameters = document.createElement('div');
  parameters.className = 'fields';
  const remove = document.createElement('button');
  remove.type = 'button';
  remove.className = 'remove';
  remove.textContent = '删除条件';
  remove.addEventListener('click', () => { row.remove(); updateRemoveButtons(list); });
  function fill(preferred = event.value) {
    const indicator = selector.value;
    event.replaceChildren(...Object.entries(events)
      .filter(([key]) => indicator === 'boll' || !key.endsWith('upper') && !key.endsWith('lower'))
      .map(([key, text]) => option(key, text)));
    if ([...event.options].some((item) => item.value === preferred)) event.value = preferred;
    parameters.replaceChildren(...rules[indicator].params.map(([name, value, low, high]) => {
      const input = document.createElement('input');
      Object.assign(input, { type: 'number', name: 'parameter', required: true, value, min: low, max: high, step: 'any' });
      return labelControl(name, input);
    }));
  }
  selector.addEventListener('change', () => fill());
  fill(initialEvent);
  const rowControls = document.createElement('div');
  rowControls.className = 'fields';
  rowControls.append(labelControl('指标', selector), labelControl('条件', event));
  row.append(rowControls, parameters, remove);
  list.append(row);
  updateRemoveButtons(list);
}

function applyMarket() {
  const market = datasets[Number(byId('market').value)];
  if (!market) return;
  const end = new Date(`${market.end}T00:00:00Z`);
  const proposed = new Date(end.valueOf() - 6 * 86400000).toISOString().slice(0, 10);
  const startField = byId('start');
  const endField = byId('end');
  for (const input of [startField, endField]) {
    input.min = market.start;
    input.max = market.end;
  }
  startField.value = proposed < market.start ? market.start : proposed;
  endField.value = market.end;
  const futures = market.pair.includes(':');
  byId('strategy').options[1].disabled = !futures;
  if (!futures) {
    byId('strategy').value = 'rules';
    byId('side').value = 'long';
  }
  applyStrategy();
}

function applyStrategy() {
  const locked = byId('strategy').value === 'v11';
  const conditions = byId('conditions');
  const market = datasets[Number(byId('market').value)];
  conditions.hidden = locked;
  conditions.querySelectorAll('input, select').forEach((control) => { control.disabled = locked; });
  byId('side').disabled = locked || !market.pair.includes(':');
}

async function initialize() {
  const result = await api('rule-backtest/datasets');
  datasets = result.datasets;
  rules = result.rules;
  const market = byId('market');
  market.replaceChildren(...datasets.map((item, index) => option(index, `${item.pair} · ${item.timeframe}`)));
  if (!datasets.length) throw new Error('暂无本地行情。请先在 Freqtrade 下载所需交易对和周期。');
  for (const group of form.querySelectorAll('[data-group]')) {
    if (!group.querySelector('.condition')) addCondition(group, group.dataset.group === 'exit' ? 'cross_down' : 'cross_up');
  }
  applyMarket();
  byId('workspace').hidden = false;
  status.textContent = '';
}

for (const group of form.querySelectorAll('[data-group]')) {
  group.querySelector('.add').addEventListener('click', () => addCondition(group, group.dataset.group === 'exit' ? 'cross_down' : 'cross_up'));
}
byId('market').addEventListener('change', applyMarket);
byId('strategy').addEventListener('change', applyStrategy);

function getConditions(group) {
  return [...form.querySelectorAll(`[data-group=${group}] .condition`)].map((row) => ({
    indicator: row.querySelector('[name=indicator]').value,
    event: row.querySelector('[name=event]').value,
    params: [...row.querySelectorAll('[name=parameter]')].map((field) => field.valueAsNumber),
  }));
}

function render(result, request) {
  const metrics = result.summary;
  const relative = (rate) => `${(rate * 100).toFixed(2)}%`;
  const elements = [
    ['净盈亏', `${number.format(metrics.profit_total_abs)} · ${relative(metrics.profit_total)}`], ['价格盈亏', number.format(metrics.gross)],
    ['手续费', number.format(metrics.fees)], ['资金费净收支', number.format(metrics.funding)],
    ['胜率 · 盈利笔数', `${(metrics.winrate * 100).toFixed(2)}% · ${metrics.wins}/${metrics.total_trades}`],
    ['最大回撤 · 已实现', `${number.format(metrics.max_drawdown_abs)} · ${relative(metrics.max_drawdown_account)}`],
    ['盈利因子', metrics.losses ? number.format(metrics.profit_factor) : metrics.wins ? '∞' : '—'],
  ].map(([name, value]) => {
    const item = document.createElement('div');
    const title = document.createElement('dt');
    title.textContent = name;
    const amount = document.createElement('dd');
    amount.textContent = value;
    item.append(title, amount);
    return item;
  });
  byId('stats').replaceChildren(...elements);
  byId('stats').hidden = false;
  byId('run-caption').textContent = `${request.pair} · ${request.timeframe} · ${request.strategy === 'v11' ? '策略1' : '自定义规则'} · ${result.currency}`;
  byId('candle-heading').hidden = false;
  byId('candle-link').hidden = false;
  renderReport(byId('report'), result);
  if (!chart) {
    chart = createChart(byId('chart'), {
      autoSize: true, layout: { background: { type: ColorType.Solid, color: '#141c2a' }, textColor: '#a8b8cc', attributionLogo: true },
      grid: { vertLines: { color: '#233044' }, horzLines: { color: '#233044' } },
      timeScale: { timeVisible: true, secondsVisible: false, tickMarkFormatter: (time) => dateFormat.format(time * 1000) },
      localization: { timeFormatter: (time) => dateFormat.format(time * 1000) },
    });
    candles = chart.addSeries(CandlestickSeries, { upColor: '#41c7a4', downColor: '#f47383', wickUpColor: '#41c7a4', wickDownColor: '#f47383', borderVisible: false });
    markers = createSeriesMarkers(candles, []);
  }
  const points = result.candles.map(([time, open, high, low, close]) => ({ time, open, high, low, close }));
  candles.setData(points);
  const positions = new Map(points.map((bar, index) => [bar.time, index]));
  const tradeMarkers = result.trades.flatMap((trade) => [
    { time: trade.open_time, position: trade.is_short ? 'aboveBar' : 'belowBar', color: trade.is_short ? '#f47383' : '#41c7a4', shape: trade.is_short ? 'arrowDown' : 'arrowUp', text: trade.is_short ? '开空' : '开多' },
    { time: trade.close_time, position: 'aboveBar', color: '#ffce72', shape: 'circle', text: '平仓' },
  ]).filter((mark) => positions.has(mark.time)).sort((a, b) => a.time - b.time);
  markers.setMarkers(tradeMarkers);
  chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, points.length - 120), to: points.length });
  const rows = result.trades.map((trade) => {
    const row = document.createElement('tr');
    const at = document.createElement('button');
    at.type = 'button';
    at.textContent = dateFormat.format(trade.open_time * 1000);
    at.addEventListener('click', () => {
      const index = positions.get(trade.open_time);
      const exit = positions.get(trade.close_time) ?? index;
      if (index !== undefined) {
        chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, index - 22), to: Math.min(points.length, exit + 22) });
        byId('candle-heading').scrollIntoView({ block: 'nearest' });
      }
    });
    const values = [trade.is_short ? '开空' : '开多', number.format(trade.open_rate), number.format(trade.close_rate),
      `${trade.minutes} 分钟`, number.format(trade.gross), number.format(trade.fees), number.format(trade.funding), number.format(trade.net), trade.reason];
    row.insertCell().append(at);
    for (const value of values) row.insertCell().textContent = value;
    return row;
  });
  byId('trades').replaceChildren(...rows);
  byId('ledger').hidden = !rows.length;
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  const data = new FormData(form);
  const { pair, timeframe } = datasets[Number(data.get('market'))];
  const request = { pair, timeframe };
  for (const key of ['start', 'end', 'strategy']) request[key] = data.get(key);
  for (const key of ['fee_pct', 'wallet', 'stake']) request[key] = Number(data.get(key));
  if (request.strategy === 'rules') {
    Object.assign(request, { entry: getConditions('entry'), exit: getConditions('exit'), side: data.get('side') || 'long' });
    for (const key of ['entry_mode', 'exit_mode']) request[key] = data.get(key);
    for (const key of ['stop_pct', 'target_pct']) request[key] = Number(data.get(key));
  }
  const button = byId('run');
  button.disabled = true;
  status.textContent = '回测运行中…';
  try {
    const result = await api('rule-backtest', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(request) });
    render(result, request);
    status.textContent = result.trades.length ? `回测完成，共 ${result.trades.length} 笔交易。` : '回测完成，所选规则未产生交易。';
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

initialize().catch((error) => { status.textContent = error.message; });
