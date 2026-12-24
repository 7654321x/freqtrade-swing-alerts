# 策略迭代实验日志

每轮只改变一个核心变量。把这份模板复制到本机 `user_data/study_reports/` 中填写。公开仓库只留空模板。不要把账户、密钥、订单、原始交易或研究结果写入公开文档。

## 版本台账

同一表只比较同一周期、同一批合约、同一组 UTC 窗口。以 `sample=oos`、`coin=ALL`、`rule=selected` 为准，金额单位为 USDT。

| 编号 | 因子版本 | 相对基线的唯一变化 | 笔数 | 胜率 | 平均盈亏比 | PF | 净收益 | 净收益差 | 最大回撤 | 决策 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| EXP-001 | `swing-factors-v1` | 固定 3% 止损、6% 目标、6 根持有期 | — | — | — | — | — | — | — | 基线 |
| EXP-002 | `swing-factors-v2` | 仅屏蔽极端负资金费率的顶空 | — | — | — | — | — | — | — | 待验证 |
| EXP-003 | `swing-factors-v2` | 仅启用 1.5 倍 ATR 止损与 1R 保本 | — | — | — | — | — | — | — | 待验证 |
| EXP-004 | `swing-factors-v1` | 只过滤高波动 | — | — | — | — | — | — | — | 本机记录 |
| EXP-005 | `swing-factors-v2` | 只过滤 90 天极端费率 | — | — | — | — | — | — | — | 本机记录 |

## 复现实验

1. 在看结果前选择最近 3–6 个月作为最终盲测期，记下起始日。已查看、用于调参或曾在其他报告中评估的行情只能作历史对照。此时应另外预留未来数据。
2. 下列命令中的 `2026-09-21` 为示例，替换成同一个截止日。`--until` 不包含当天。三个实验使用同一份行情快照，不在中途追加数据。需要复核旧结果时保留原快照。
3. 默认十个币种、五个周期，每轮训练 180 天、测试 30 天。报告按最后一个完整 UTC 日向前对齐。示例只跑 4h，去掉所有命令的 `--timeframes 4h` 可比较全部周期。

```sh
python scripts/download_swing_data.py --days 540 --pairs BTC ETH SOL BNB XRP DOGE ADA LINK LTC AVAX
python scripts/batch_swing_study.py --until 2026-09-21 --timeframes 4h --factor-version swing-factors-v1 --output user_data/study_reports/EXP-001
python scripts/batch_swing_study.py --until 2026-09-21 --timeframes 4h --factor-version swing-factors-v2 --output user_data/study_reports/EXP-002
python scripts/batch_swing_study.py --until 2026-09-21 --timeframes 4h --factor-version swing-factors-v2 --no-funding-filter --atr-exit --output user_data/study_reports/EXP-003
```

逐次把 `报告.json` 替换成上一步生成的实验 JSON 路径。省略 `--output-dir` 时，归因文件保存在输入文件旁。

```sh
python scripts/analyze_swing_attribution.py --input 报告.json --timeframe 4h
```

### 怎么核对报告

- JSON 中的 `oos_trades` 每笔只出现一次。`entry_time` 和 `exit_time` 是 UTC 秒。`net` 等于毛盈亏加带符号的资金费，再减双边手续费和滑点。CSV 为聚合结果，不能反推逐笔交易。
- 也可输入只含样本外交易的 JSON 数组、`trades` 数组或 CSV。每笔净盈亏用 `net`、`net_return` 或 `profit_abs` 表示，均须为同一单位的 USDT 金额。混合数据应使用 `sample` 标明 `train` 或 `oos`。缺少标记时视为样本外明细。归因字段为 `exit_reason`、`pattern`、`side`、`pair`、`vol_bucket`、`timeframe`。缺字段时归入 `unknown`。
- 波动率使用入场前最后一根收盘时的 14 根真实波幅均值除以收盘价。与此前 60 个有效连续观察值的三分位点比较，低于下界为低，高于上界为高，边界计入中档。预热不足记为未知。
- 亏损占比以全部亏损交易的净损失绝对值为分母，每张表单独合计。前三个场景按周期、出场、形态方向、合约和波动率交叉分组。先看样本量，单个场景占比高不代表有因果关系。
- `payoff` 是盈利单平均净赚除以亏损单平均净亏绝对值。`profit_factor` 是总盈利除以总亏损绝对值。无亏损时 PF 留空。`drawdown` 按同时平仓的净值变动计算，不包含持仓浮亏。各币独立计仓，不能把跨周期总和解释为单账户收益。
- `v1_net` 是原规则在相同时间范围的净收益。`net_delta` 为本轮减 v1。两者分别用各自训练段选择规则。`filter_blocked` 只计所选规则下有空位且被资金费率拦截的信号。被拒绝后可能出现其他入场机会，因此拦截数可以不同于交易数之差。
- 费率取入场决策时刻或之前最近一次结算值。缺失或超过 8 小时会被标记，因子本身不据此拦截。批量研究另行校验结算覆盖，历史缺口会中止研究。默认顶空阈值为 `--short-threshold -0.0005`。
- `--atr-exit` 默认采用 `--atr-stop-mult 1.5 --atr-breakeven-r 1`。1R 为入场时按 3% 上限截取的初始价格风险。回放中达标后下一根 5m 才启用含双边手续费的保护价。同一根内止损止盈都触发时按已有止损优先，跳空越过止损按开盘价。目标保持 6%，最多持有 6 根主周期线，只有 4h 对应 24 小时。
- 模拟机器人按框架的逐次价格回调处理，含多单、反向信号和同向持仓上限。批量回放仅评估独立顶空。模拟盘对账应使用相同策略和配置的 Freqtrade 原生回测。

## 十币高波动与费率对照

以下两条命令使用同一个截止日。数据准备、训练和测试窗口沿用基线。截止日为示例，按实际留出区间替换。

```sh
python scripts/batch_swing_study.py --timeframes 4h 5m --until 2026-09-21 --skip-high-vol --output user_data/study_reports/EXP-004
python scripts/batch_swing_study.py --timeframes 4h 5m --until 2026-09-21 --factor-version swing-factors-v2 --funding-mode rolling --output user_data/study_reports/EXP-005
```

- EXP-004 在各自周期按已收盘的 Wilder ATR(14) 除以收盘价计算 NATR。NATR 超过最近 100 根中位数的 1.45 倍，或在最近 180 根中的百分位排名超过 80%，均拦截入场。窗口包含刚收盘的一根。数据不足或窗口断档也不入场。原来的 60 根三分档仍用于归因，两类统计不能直接互换。
- EXP-005 以当前已知的最后一次结算为基准，用它之前 90 天内的原始费率计算第 10 百分位。当前结算值不参与阈值计算，达到或低于阈值时拦截顶空。历史未满 90 天或不足 270 个结算值时标为预热，不做分位拦截。多头函数对应第 90 百分位。批量脚本的 v2 仍默认使用固定阈值，便于复跑旧实验。单点函数 `funding_extreme_skip` 默认预热后转为分位模式，预热前使用旧阈值。
- 两个版本都按时间顺序重新分配仓位并独立选择训练规则。`comparison` 中 `v1_n`、`v1_net`、`v1_drawdown` 是原版笔数、净收益和已平仓最大回撤。`n`、`net`、`drawdown` 是本次实验值。`filter_blocked` 只数原本有仓位可用的拦截机会。训练所选规则发生变化时，拦截数和成交数之差可能不同。

## 5 分钟多周期实验

5m 实验使用独立的多空组合，单独建表。默认四币按 BTC、ETH、SOL、BNB 的顺序处理同时出现的信号。可用 `--pairs` 修改。只有完整的标准四币实验才用于晋级判断。

```sh
python scripts/batch_swing_5m_study.py --until 2026-09-21 --train-days 45 --test-days 15
```

### 决策时间与风控

1. 在 1h 上应用同一高波动过滤。遵循 [Freqtrade 多周期合并规则](https://www.freqtrade.io/en/stable/strategy-customization/)，11 时开盘的小时线到 12 时才可用，最早对应 11 时 55 分开盘的 5m 线收盘。未收盘、过期和预热不足的小时数据均不放行。
2. 计算 1h EMA50 相比三根之前的变化，除以 1h ATR。大于 0.25 时禁止做空，小于 −0.25 时禁止做多。使用最近 12 根完整小时线的最高、最低价估算多头上行和空头下行空间。预期空间至少 0.6%，这是本轮固定参数。基准档往返成本约为 0.16%，门槛约为其 3.75 倍。
3. 5m 深度扫高、扫低或转折后，只取接下来三根内首次收盘突破形态边界的信号。做多的限价取信号收盘和买方报价的较低值，做空取收盘和卖方报价的较高值。入场限价单 5 分钟未成交即撤，保护止损为市价单。限价委托无法保证 Maker 成交。
4. 锁定入场前 14 根已收盘真实波幅的均值。初始止损距离为其 1.8 倍，限制在入场价的 0.8% 到 2%。触及 1.2R 后移到含双边手续费的保护位。目标为 2.2R，反向深度形态确认或持有满 4 小时退出。资金费、跳空和滑点可能使保本出场仍亏损。
5. 每个币种最多一笔，同时总计最多两笔，同向上限两笔。止损后该币种冷却 12 根，跨 UTC 午夜继续计时。日初权益按模拟初始余额加此前累计已实现盈亏计算。日内已实现净亏损触及日初权益的 3% 后，停止新开仓至次日 UTC 零时。后续盈利不会提前恢复。已有持仓继续执行退出规则。

### 撮合与窗口

- 每轮固定用 45 天训练段检查已冻结的规则，随后测试 15 天。无参数拟合和按测试结果调参。样本外窗口不重叠，至少六轮。每轮从 1000 USDT 模拟余额、空仓开始，每笔名义金额 150 USDT。合计净收益为各轮损益之和，最大回撤按样本外已平仓损益串联计算，不能解释为单个资金账户连续运行的收益率或爆仓结果。
- `label_at` 为入场时刻加 48 根 5m 的最长观察期。即使很早已平仓，仍要求 `label_at < end`。训练、测试均使用此规则。未来出场的盈亏在模拟时钟到达前不改变可用余额和熔断状态。
- 回放用下一根开盘价近似当时报价。只触及限价而未穿过时按未成交处理，挂单仍占用该根的仓位。成交当根只允许不利止损和收盘确认的反向信号，不假设有利极值发生在成交之后。之后若同根触及两端，开盘已越界时优先按开盘事件处理，否则原止损优先。保本移动下一根才生效。盘中触发按该根结束前一秒记账，反向确认按下一根开盘退出。无法用 OHLCV 复原盘口队列和真实成交顺序。
- 每档分别计算成交、保本、冷却、熔断和资金费。资金费沿用历史结算时点与标记价格，空多方向相反。逐笔文件 `maker.json`、`mixed.json`、`taker.json` 均可直接交给归因脚本。`summary.json` 包含逐轮训练及测试指标、拦截计数、各币结果、成本拆分和晋级检查。

| 成本档 | 单边手续费 | 单边滑点 | 样本外笔数 | 胜率 | 平均盈亏比 | 净收益 | 回撤 | 净收益 / 回撤 | 盈利窗口 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| maker | 0.02% | 0.02% | — | — | — | — | — | — | — |
| mixed | 0.04% | 0.04% | — | — | — | — | — | — | — |
| taker | 0.05% | 0.06% | — | — | — | — | — | — | — |

### 进入模拟观察的四项条件

- [ ] mixed 样本外至少 120 笔。
- [ ] mixed 净收益与最大回撤之比、平均盈亏比均至少 1.5。未定义的比值不算通过。
- [ ] taker 净收益严格大于零。
- [ ] 标准四个币种中至少三个在 mixed 档净收益为正。

四项同时通过才考虑模拟观察。回测脚本只生成报告，始终不会启动交易或改写机器人配置。

## 每次复制下表填写

### EXP-XXX · 实验名称

| 项目 | 记录 |
| --- | --- |
| 日期、代码提交、父实验、负责人 | 待填 |
| 因子版本、命令、参数快照、报告路径 | 待填 |
| 原始数据区间、训练长度、测试长度、窗口数 | 待填 |
| 样本外起止、盲测起止、是否曾查看 | 待填 |
| 基线亏损场景、样本数、亏损占比 | 待填 |
| 只改变的变量、预期改善、预先约定的淘汰条件 | 待填 |
| 手续费、滑点、资金费、仓位和持有期 | 待填 |
| 各轮净收益差、最差窗口、已平仓最大回撤 | 待填 |
| 过滤笔数、双倍滑点净值、参数上下浮动 15% 的结果 | 待填 |
| 最终盲测的笔数、胜率、平均盈亏比、PF、净收益、回撤 | 未解封 |
| 决策与原因、下一项可验证假设 | 待填 |

| 合约 | 基线笔数 | 候选笔数 | 胜率 | 平均盈亏比 | PF | 基线净收益 | 候选净收益 | 差额 | 回撤 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| BTC | — | — | — | — | — | — | — | — | — |
| ETH | — | — | — | — | — | — | — | — | — |
| SOL | — | — | — | — | — | — | — | — | — |
| BNB | — | — | — | — | — | — | — | — | — |
| XRP | — | — | — | — | — | — | — | — | — |
| DOGE | — | — | — | — | — | — | — | — | — |
| ADA | — | — | — | — | — | — | — | — | — |
| LINK | — | — | — | — | — | — | — | — | — |
| LTC | — | — | — | — | — | — | — | — | — |
| AVAX | — | — | — | — | — | — | — | — | — |

### 晋级前核对

- [ ] 修改未来 K 线和未来费率后，已生成的信号、入场 ATR 和止损不变。
- [ ] 至少 6 个币种持平或改善，同时单列改善、持平、恶化的数量。没有拦截时不能据此认定过滤有效。
- [ ] 每次仅调整一个关键参数 ±15%，记录净收益和回撤。标明是否依赖单一参数、币种或时段。
- [ ] 先冻结参数再解封最终盲测。若按其结果重新调参，下次须使用新的未见数据。

### 模拟盘对账

观察至少 14 天，建议 2–4 周。未启动或天数不足时标为待验证。全程使用模拟配置。

| 观察期与配置 | 模拟成交 / 同期原生回测 | 漏单、额外单与原因 | 平均滑点偏差 | 资金费偏差 | 扣费净收益差 | 决策 |
| --- | --- | --- | ---: | ---: | ---: | --- |
| 待填 | — | — | — | — | — | 待验证 |

## Continuous out-of-sample portfolio research

Two offline entry points use the same historical USD-M candles, funding settlements
and a continuous account across 45-day training / 15-day test windows. Rules and
risk grids are fixed before evaluation; training windows are warmup/diagnostic,
not a license to tune on observed test folds.

```sh
python scripts/batch_swing_5m_study.py --compounding --sensitivity 0.15 \
  --datadir user_data/data/swing-v2 --pairs BTC ETH SOL BNB XRP DOGE ADA LINK LTC AVAX --until 2026-12-21
python scripts/compare_portfolio_candidates.py --datadir user_data/data/swing-v2 --until 2026-12-21
```

The legacy five-minute and four-hour rules remain the baselines; fixed $150 and
15%-of-equity positions are distinct comparisons. The candidate replay uses
risk-based compounding, partial 1.8R exits, ATR trailing, cost-aware space, and
closed-bar 15m/1h trend or reversal signals. A 50/50 dual-engine account shares
exposure limits rather than adding independent equity curves. All three modeled
fee/slippage tiers and applicable ±15% one-factor perturbations are measured.
Account drawdown uses 5-minute marks, rather than realized closures alone.
Maker fill and gap assumptions are candle approximations, not exchange fills.
Funding settlements use historical rates and marks; the chart-only trend
simulation discloses its shorter window and unavailable funding history.

Reports and ledgers stay under ignored `user_data/study_reports/`, not in Git.
The promotion gate requires mixed Calmar ≥2, PF ≥1.4, ≥120 trades, positive taker
return, ≤25% drawdown, and robust stresses; failed candidates do not become
paper/live trading defaults. Prior historical exploration is not an untouched
future holdout, so even a passing candidate would require forward monitoring.
