import { CandlestickSeries, LineSeries, createChart } from './chart.mjs';
import { alertOverlay, drawRegistryOverlay, candlePriceDigits, orderPrice, indexQuantMarkers,
  markerHitChoice, quantMarkerDetail, hitRegistryAt, historyPageStart, selectedTradeScaleRange } from './signals.js?v=archive-126';
import { localLogin } from './session.js';

const $=id=>document.getElementById(id);
const text=(id,v)=>{$(id).textContent=v;};
const STEP=300, LIMIT=512, PAGE_SIZE=50;
const API='/api/v1/swing-alerts/history';
const count=n=>Number.isFinite(n)?n.toLocaleString('zh-CN'):'—';
const num=(v,d=2)=>Number.isFinite(v)?v.toLocaleString('zh-CN',{minimumFractionDigits:d,maximumFractionDigits:d}):'—';
const ratio=v=>Number.isFinite(v)?num(v*100)+'%':'—';
const price=v=>orderPrice(v,null);
const utc=t=>new Date(t*1000).toISOString().slice(0,16).replace('T',' ')+' UTC';
const china=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
const local=t=>china.format(t*1000);
const isoDay=t=>new Date(t*1000).toISOString().slice(0,10);
const positiveClass=v=>v>0?'positive':v<0?'negative':'';
const sides=t=>t.side==='long'?'多':t.side==='short'?'空':'—';
const fields=(t,precision)=>[
  t.symbol??'',sides(t)+' · 开仓 '+orderPrice(t.entry_price,precision),local(t.entry_time),
  orderPrice(t.exit_price,precision)+' · '+(t.exit_reason??''),local(t.exit_time)
];

let catalog=null, report=null, reportRequest=null, chartRequest=null;
let chartSymbol=null, chartResult=null, chartOverlay=null, bars=[], barMap=new Map(), eventIndex=new Map(), tradesById=new Map();
let selectedTrade=null, selectedId=null, selectedMarker=null, hits=[], digits=null;
const layers={trades:true,tradeLevels:true,vetoed:false};

async function get(path,params,signal){
  const query=new URLSearchParams(params);
  const url=API+path+(query.size?'?'+query:'');
  const login=localLogin(window,location.origin);
  const response=await fetch(url,{signal,cache:'no-store',redirect:'error',
    headers:login?.access?{Authorization:'Bearer '+login.access}:{}});
  const payload=await response.json();
  if(!response.ok)throw new Error(typeof payload.detail==='string'?payload.detail:'归档请求失败（'+response.status+'）');
  return payload;
}
function error(id,message=''){$(id).hidden=!message;text(id,message);}
function fillSelect(id,values,labels,chosen){
  $(id).replaceChildren(...values.map(v=>{const o=document.createElement('option');o.value=v;o.textContent=labels[v]??v;return o;}));
  $(id).value=chosen;$(id).disabled=false;
}
function metric(name,value,sign=0){
  const box=document.createElement('div');box.className='metric';
  const label=document.createElement('span');label.textContent=name;
  const strong=document.createElement('strong');strong.textContent=value;strong.className=positiveClass(sign);
  box.append(label,strong);return box;
}
function portfolioMetrics(p){
  $('portfolio-metrics').replaceChildren(
    metric('全组合交易',count(p.trades)),metric('初始权益 U',num(p.initial_equity)),metric('期末权益 U',num(p.final_equity)),
    metric('累计净收益',ratio(p.net_return),p.net_return),metric('年化 CAGR',ratio(p.cagr),p.cagr),
    metric('最大回撤',ratio(p.max_drawdown),-p.max_drawdown),metric('Calmar',num(p.calmar)),metric('盈利因子 PF',num(p.profit_factor)),metric('胜率',ratio(p.win_rate))
  );
}
function contributionMetrics(c,symbol){
  text('contribution-title',symbol==='ALL'?'全部币种 · 组合成交统计':symbol+' · 组合内净贡献');
  $('contribution-metrics').replaceChildren(metric('筛选成交笔数',count(c.trades)),
    metric('净贡献 U',num(c.net),c.net),metric('交易毛盈亏 U',num(c.gross),c.gross),
    metric('资金费净额 U',num(c.funding),c.funding),metric('手续费 U',num(c.fees)),metric('滑点 U',num(c.slippage)),
    metric('胜 / 负',count(c.wins)+' / '+count(c.losses)),metric('胜率',c.trades?ratio(c.wins/c.trades):'—'));
}
const equityChart=createChart($('equity-chart'),{autoSize:true,layout:{textColor:'#607887',fontSize:11},
  grid:{vertLines:{color:'#f0f4f6'},horzLines:{color:'#edf2f4'}},rightPriceScale:{borderVisible:false},
  timeScale:{borderVisible:false,timeVisible:false},localization:{timeFormatter:utc}});
const equitySeries=equityChart.addSeries(LineSeries,{color:'#28749e',lineWidth:2,lastValueVisible:true,priceLineVisible:false});

const chart=createChart($('history-chart'),{autoSize:true,layout:{textColor:'#607887',fontSize:12},grid:{vertLines:{color:'#f0f4f6'},horzLines:{color:'#edf2f4'}},
  rightPriceScale:{borderVisible:false,scaleMargins:{top:.16,bottom:.22}},
  timeScale:{borderVisible:false,timeVisible:true,secondsVisible:false},localization:{timeFormatter:local}});
const candles=chart.addSeries(CandlestickSeries,{upColor:'#009879',downColor:'#df4561',wickUpColor:'#009879',wickDownColor:'#df4561',borderVisible:false});
const draw=alertOverlay(chart,candles,price,local,()=>[],(ctx,size)=>{
  hits=drawRegistryOverlay(ctx,chartOverlay,t=>chart.timeScale().timeToCoordinate(Math.floor(t/STEP)*STEP),v=>candles.priceToCoordinate(v),
    size,layers,selectedId,selectedMarker,{barsByTime:barMap,seconds:STEP,digits,formatTime:local});
},(first,last)=>selectedTradeScaleRange(chartOverlay,layers,selectedId,first,last));

function showSelected(t,precision=null){
  selectedTrade=t;
  $('selected-trade').title='';
  if(!t){text('selected-trade','点击下方任意历史成交，在真实 K 线中定位该笔开平仓。');return;}
  const px=v=>orderPrice(v,precision);
  $('selected-trade').title='原始开仓 '+t.entry_price+' / 原始平仓 '+t.exit_price+
    ' / 原始止损 '+(t.stop_price??'—')+' / 原始止盈 '+(t.target_price??'—');
  const items=[(t.symbol??chartSymbol)+' · '+sides(t)+'单',
    '开仓 '+local(t.entry_time)+' / '+px(t.entry_price),'平仓 '+local(t.exit_time)+' / '+px(t.exit_price),
    t.exit_reason??'', '净损益 '+num(t.net)+' U'];
  if(Number.isFinite(t.stop_price))items.push('初始止损 '+px(t.stop_price));
  if(Number.isFinite(t.target_price))items.push('止盈 '+px(t.target_price));
  if(t.entry_order_type==='limit'&&!Number.isFinite(t.entry_limit_price))items.push('原挂单价未知');
  text('selected-trade',items.join(' · '));
}
function renderRows(){
  const observed=new Map();
  for(const trade of report?.trades??[]){
    if(!observed.has(trade.symbol))observed.set(trade.symbol,[]);
    observed.get(trade.symbol).push({open:trade.entry_price});
  }
  const precision=new Map([...observed].map(([symbol,values])=>[symbol,candlePriceDigits(values)]));
  $('trade-rows').replaceChildren(...(report?.trades??[]).map(t=>{
    const row=document.createElement('tr');
    row.className=t.id===selectedId?'selected-row':'';
    const td=document.createElement('td'), button=document.createElement('button');
    button.type='button';button.textContent='定位K线';button.dataset.trade=t.id;
    button.title='定位本笔完整开平仓';button.onclick=()=>{loadChart({symbol:t.symbol,trade:t});};
    td.append(button);row.append(td);
    const data=[...fields(t,t.symbol===chartSymbol&&chartResult?digits:precision.get(t.symbol)),num(t.net),num(t.pnl_pct)+'%',num(t.funding),num(t.fees)+' / '+num(t.slippage)];
    for(const [i,value] of data.entries()){
      const cell=document.createElement('td');cell.textContent=value;
      if(i===1)cell.title='原始开仓价 '+t.entry_price;
      if(i===2)cell.title=utc(t.entry_time);
      if(i===3)cell.title='原始平仓价 '+t.exit_price;
      if(i===4)cell.title=utc(t.exit_time);
      if(i===5||i===6)cell.className=positiveClass(t.net);
      row.append(cell);
    }return row;
  }));
  $('trade-empty').hidden=!!report?.trades?.length||!report;
}
function controls(){
  const ready=!!catalog, busy=!!reportRequest, p=report?.page??1, pages=report?.pages??0;
  $('trade-prev').disabled=!report||busy||p<=1;$('trade-next').disabled=!report||busy||p>=pages;
  $('page-number').disabled=!report||busy||!pages;$('page-jump').disabled=!report||busy||!pages;
  if(report){$('page-number').max=Math.max(1,pages);$('page-number').value=p;
    text('trade-page','第 '+count(p)+' / '+count(pages)+' 页 · '+count(report.total)+' 笔完整区间成交');}
  else text('trade-page','—');
  $('chart-prev').disabled=!chartResult||!!chartRequest||chartResult.window_start<=catalog.start;
  $('chart-next').disabled=!chartResult||!!chartRequest||chartResult.window_end>=catalog.end;
  $('chart-date').disabled=!ready||!!chartRequest;$('chart-jump').disabled=!ready||!!chartRequest;
}
function filters(){return {symbol:$('history-symbol').value,sizing:$('history-sizing').value,cost_tier:$('history-cost').value};}
function clearReport(){
  report=null;portfolioMetrics({});contributionMetrics({},filters().symbol);equitySeries.setData([]);renderRows();controls();
}
async function loadReport(page=1){
  reportRequest?.abort();const request=reportRequest=new AbortController();
  const query={...filters(),page,page_size:PAGE_SIZE};
  text('report-status','正在读取完整历史…');error('report-error');controls();
  try{
    const payload=await get('',query,request.signal);
    if(request.signal.aborted||reportRequest!==request)return;
    if(payload.symbol!==query.symbol||payload.sizing!==query.sizing||payload.cost_tier!==query.cost_tier||
       payload.start!==catalog.start||payload.end!==catalog.end||!Array.isArray(payload.trades)||!Array.isArray(payload.equity))
      throw new Error('归档返回范围或筛选不匹配');
    report=payload;portfolioMetrics(payload.portfolio);contributionMetrics(payload.contribution,payload.symbol);
    equitySeries.setData(payload.equity.map(([time,value])=>({time,value})));equityChart.timeScale().fitContent();
    renderRows();text('report-status','全区间已加载');
  }catch(e){if(!request.signal.aborted&&reportRequest===request){clearReport();error('report-error',e.message);text('report-status','归档不可用');}}
  finally{if(reportRequest===request){reportRequest=null;controls();}}
}
function clearChart(){
  chartResult=null;chartOverlay=null;bars=[];barMap.clear();eventIndex.clear();tradesById.clear();hits=[];selectedId=null;selectedMarker=null;
  candles.setData([]);draw([],[],null);$('history-tip').hidden=true;text('chart-window','等待归档行情');renderRows();controls();
}
async function loadChart({symbol=chartSymbol,start,trade=null}={}){
  if(!catalog.symbols.includes(symbol))return;
  chartRequest?.abort();const request=chartRequest=new AbortController();
  chartSymbol=symbol;text('chart-symbol',symbol);showSelected(trade);clearChart();
  text('chart-status','正在读取真实K线…');error('chart-error');controls();
  const {sizing,cost_tier}=filters();
  const query={symbol,sizing,cost_tier,limit:LIMIT};
  if(trade)query.trade_id=trade.id;else if(start!=null)query.start=start;
  try{
    const payload=await get('/candles',query,request.signal);
    if(request.signal.aborted||chartRequest!==request)return;
    if(payload.symbol!==symbol||payload.start!==catalog.start||payload.end!==catalog.end||
      !Array.isArray(payload.candles)||!payload.candles.length||payload.candles.length>1000||
      payload.seconds!==STEP||payload.window_start!==payload.candles[0][0]||
      payload.window_end!==payload.candles.at(-1)[0]+STEP||
      payload.window_start<catalog.start||payload.window_end>catalog.end||
      !payload.strategy||!['markers','zones','lines'].every(k=>Array.isArray(payload.strategy[k]))||
      (trade&&payload.selected_trade_id!==trade.id))throw new Error('归档K线范围或交易定位不匹配');
    chartResult=payload;chartOverlay=payload.strategy;
    selectedId=payload.selected_trade_id??null;selectedMarker=null;
    bars=payload.candles.map(([time,open,high,low,close,volume])=>({time,open,high,low,close,volume}));
    barMap=new Map(bars.map(b=>[b.time,b]));digits=candlePriceDigits(bars)??2;
    eventIndex=indexQuantMarkers(chartOverlay,STEP);
    tradesById=new Map((chartOverlay.drawer?.trades??[]).map(t=>[t.id,t]));
    candles.applyOptions({priceFormat:{type:'custom',formatter:v=>orderPrice(v,digits),minMove:10**(-digits)}});
    candles.setData(bars);draw(bars,[],null);chart.timeScale().fitContent();
    if(trade)showSelected(trade,digits);
    text('chart-window',utc(payload.window_start)+' — '+utc(payload.window_end)+'（右开） · '+count(bars.length)+' 根 · 仅当前定位窗口');
    $('chart-date').value=isoDay(trade?.entry_time??payload.window_start);
    text('chart-status','已核验归档行情');renderRows();
  }catch(e){if(!request.signal.aborted&&chartRequest===request){error('chart-error',e.message);text('chart-status','归档行情不可用');}}
  finally{if(chartRequest===request){chartRequest=null;controls();}}
}
function selectMarker(point,time){
  const hit=hitRegistryAt(hits,point);
  return hit?.markers??(eventIndex.get(time)??[]).filter(m=>!m.control||layers[m.control]);
}
chart.subscribeCrosshairMove(({point,time})=>{
  const events=selectMarker(point,time),tip=$('history-tip');tip.hidden=!point||!events.length;
  if(tip.hidden)return;
  tip.textContent=events.map(m=>quantMarkerDetail(m,digits,tradesById.get(m.trade_id),local)).join('；');
  tip.style.left=Math.max(0,Math.min(point.x+9,$('history-chart').clientWidth-tip.offsetWidth-6))+'px';
  tip.style.top=Math.max(0,point.y-tip.offsetHeight-9)+'px';
});
chart.subscribeClick(({point,time})=>{
  const marker=markerHitChoice(selectMarker(point,time),selectedMarker);if(!marker)return;
  selectedMarker=marker.id;selectedId=marker.trade_id??null;
  const t=tradesById.get(selectedId);if(t)showSelected({...t,symbol:chartSymbol},digits);
  draw(bars,[],null);renderRows();
});
$('chart-levels').onchange=()=>{layers.tradeLevels=$('chart-levels').checked;draw(bars,[],null);};
$('chart-prev').onclick=()=>{const start=historyPageStart(-1,chartResult,catalog,LIMIT,STEP);if(start!=null)loadChart({start});};
$('chart-next').onclick=()=>{const start=historyPageStart(1,chartResult,catalog,LIMIT,STEP);if(start!=null)loadChart({start});};
$('chart-jump').onclick=()=>{
  const day=$('chart-date').value,start=Date.parse(day+'T00:00:00Z')/1000;
  if(!Number.isFinite(start)||start<catalog.start||start>=catalog.end){error('chart-error','请选择归档日期范围内的一天（UTC）');return;}
  loadChart({start});
};
$('trade-prev').onclick=()=>loadReport(report.page-1);$('trade-next').onclick=()=>loadReport(report.page+1);
$('page-jump').onclick=()=>{const page=Number($('page-number').value);if(Number.isInteger(page)&&page>=1&&page<=report.pages)loadReport(page);};
for(const id of ['history-symbol','history-sizing','history-cost'])$(id).onchange=()=>{
  clearReport();const f=filters();if(f.symbol!=='ALL')chartSymbol=f.symbol;
  loadReport(1);loadChart({symbol:chartSymbol});
};
async function init(){
  try{
    catalog=await get('/catalog',{},undefined);
    if(catalog.strategy!=='swing_5m'||!Array.isArray(catalog.symbols)||!catalog.symbols.length||
      !Number.isSafeInteger(catalog.start)||!Number.isSafeInteger(catalog.end)||catalog.start>=catalog.end)
      throw new Error('无法核验历史归档目录');
    text('archive-range',utc(catalog.start)+' 至 '+utc(catalog.end)+'（右界不含）');
    text('archive-source','归档 '+catalog.source+' · '+count((catalog.end-catalog.start)/86400)+' 天');
    const requested=new URLSearchParams(location.search).get('symbol');
    chartSymbol=catalog.symbols.includes(requested)?requested:catalog.defaults.symbol;
    if(requested&&!catalog.symbols.includes(requested)){text('symbol-notice','当前看盘合约 '+requested+' 不在固定十币归档范围；先显示 '+chartSymbol+'。');$('symbol-notice').hidden=false;}
    fillSelect('history-symbol',['ALL',...catalog.symbols],{ALL:'全部十币'},chartSymbol);
    fillSelect('history-sizing',catalog.sizings,{fixed:'固定 150 U',fractional:'权益 15% 动态'},catalog.defaults.sizing);
    fillSelect('history-cost',catalog.cost_tiers,{maker:'Maker',mixed:'Mixed（默认）',taker:'Taker'},catalog.defaults.cost_tier);
    $('chart-date').min=isoDay(catalog.start);$('chart-date').max=isoDay(catalog.end-1);
    await Promise.all([loadReport(),loadChart({symbol:chartSymbol})]);
  }catch(e){error('report-error',e.message);text('report-status','归档不可用');}
}
init();
