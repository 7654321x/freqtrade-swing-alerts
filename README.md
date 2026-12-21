# Freqtrade 多周期顶底预警

[最新版本](https://github.com/7654321x/freqtrade-swing-alerts/releases/latest) · [使用说明](docs/4h-swing-alerts.md) · [布林预警复核](docs/swing-bands.md) · [顶空研究](docs/swing-study.md)

本项目基于 [Freqtrade 2026.9](https://github.com/freqtrade/freqtrade)，面向币安 USDT 永续合约的行情观察与模拟研究。项目首次公开发布于 2026-12-21，版本为 **1.0**。保留上游框架版本号，扩展的版本以本仓库的 Git 标签和 GitHub Releases 为准。

| 功能 | 说明 |
| --- | --- |
| 盘中预警 | 5m、15m、1H、4H、1D 分别计算布林带和本根预警位，空心菱形表示触发预警。 |
| 顶底确认 | 实心三角落在实际确认的 K 线上。回放保留未确认的预警，可与原分型比较。 |
| 趋势和动能 | 在主图查看布林带与趋势，副图可切换 MACD、KDJ、RSI。 |
| 模拟策略 | [Swing4hPaper](user_data/strategies/Swing4hPaper.py) 仅允许模拟盘和回测。看板中的盘中预警不会触发交易。 |

## 快速开始

### 启动只读看板

使用满足 [项目依赖](pyproject.toml) 的 Python 3.11 或更高版本，在项目根目录运行。独立查看器默认只监听本机端口，使用币安公开行情，无需交易账户密钥，也不启动交易机器人。

```sh
python -m uvicorn swing_viewer:app --host 127.0.0.1 --port 8097
```

打开 [本机预警页](http://127.0.0.1:8097/swing-alerts)。页内提醒需要保持浏览器运行，也可以单独运行后台预警。Windows 下已有项目虚拟环境的用户可双击 `启动4H顶底预警.cmd`。

### 初始化 4H 模拟盘和历史行情

在全新工作区执行以下命令。已有配置时跳过第一步。初始化只复制两份 `.example.json`，改好文件引用，为 127.0.0.1:8087 生成独立登录凭据，保存在本机的 `user_data/config-futures-dryrun.json`。任一目标已存在就拒绝覆盖。不要填写交易所密钥。

```sh
python scripts/init_swing_paper.py
python scripts/download_swing_data.py
python -m freqtrade trade --config user_data/config-swing4h-dryrun.json --dry-run
```

也可在空目录结构中手工复制，以下方式默认关闭机器人 API。复制后将第二个文件的 `add_config_files` 改为 `["config-futures-dryrun.json"]`。

```sh
cp -n user_data/config-futures-dryrun.example.json user_data/config-futures-dryrun.json
cp -n user_data/config-swing4h-dryrun.example.json user_data/config-swing4h-dryrun.json
```

Windows 可用 `启动4H模拟机器人.cmd` 代替最后的交易命令，不要同时启动两个机器人。模板合并后为 1000 USDT 虚拟资金、每笔 150、最多两笔，BTC 和 ETH 永续逐仓，策略沿用框架默认 1 倍杠杆。

下载独立使用公开模板，默认取最近 365 个完整 UTC 日的 5m、15m、1h、4h、1d 和标记价、资金费，写到 `user_data/data/swing/futures/`。已有数据时按需回填再追加。可用 `python scripts/download_swing_data.py --pairs BTC ETH SOL --days 90` 自定义，增加 `--preview` 只查看命令。下载不改变交易白名单，未覆盖请求时段会返回失败。

### 后台预警

需要 Node.js 22.12+ 和 Python 项目环境。在根目录运行 `python scripts/run_alert_notifier.py --once --dry-run` 扫描一轮，只预览，不写回执、不发送。配置好下表的进程环境变量后，运行 `python scripts/run_alert_notifier.py` 才会持续推送，每轮结束后默认等 30 秒，可用 `--interval` 修改。脚本不会自行加载磁盘上的 `.env`。

| 环境变量 | 用途 |
| --- | --- |
| `ALERT_SYMBOLS` | 默认 `BTCUSDT,ETHUSDT`，每个合约独立检查五个周期。 |
| `ALERT_WEBHOOK_URL` | HTTPS 机器人地址。按域名识别[飞书](https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot)和[钉钉](https://open.dingtalk.com/document/robots/custom-robot-access)，其他地址接收包含 text 和事件字段的 JSON。支持无额外签名的文本机器人。 |
| `ALERT_WEBHOOK_FORMAT` | 可选 `auto`、`feishu`、`dingtalk`、`json`。 |
| `TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID` | [Telegram](https://core.telegram.org/bots/api#sendmessage) 需同时设置两项，可与 Webhook 并用。 |

后台通过 Node 直接调用图表的 `bollingerStudy`。启动时只检查当前未收盘预警和最近 180 秒内的最新收盘确认，不补发历史。通知中的时间为 UTC，K 线起点不代表首次触发时刻。每次请求超时 8 秒，失败再试 3 次。默认在 `user_data/swing_alerts_state.sqlite` 按合约、周期、信号类型及方向、K 线起点分别保存各渠道的成功回执。数据库使用 [SQLite WAL](https://www.sqlite.org/wal.html)。同一条提醒在同一渠道先占位 90 秒，发送期间释放写锁，成功才记回执。失败释放占位，进程崩溃后占位会过期。失败的渠道在信号有效期内可重试。网络超时、发送超过占位期限或远端收到后本地写回执前崩溃仍可能重复。连续停机可能漏报。预警与交易完全分开。

### Linux、macOS 与容器

在已有依赖环境运行 `sh scripts/start_viewer.sh` 或 `sh scripts/start_paper_bot.sh`。脚本优先使用 `.venv/bin/python`，也可指定 `PYTHON`。机器人要求先完成本机初始化，始终传入 `--dry-run`。Windows 的两个启动脚本保持不变。

看板以 `python swing_viewer.py --no-browser` 启动时读取 `SWING_VIEWER_HOST`、`SWING_VIEWER_PORT` 和 `SWING_VIEWER_ALLOWED_HOSTS`，默认值分别为 `127.0.0.1`、`8097` 和 `127.0.0.1,localhost`。允许主机列表使用逗号分隔的明确域名或 IPv4，不含协议、端口和通配符。独立看板无登录页，对外提供访问时在反向代理设置认证和 HTTPS，并把代理转发的 Host 加入允许列表。

在已具备 Docker Compose 的机器上，`docker compose up -d --build` 默认只开本机只读看板，宿主机端口可用 `SWING_VIEWER_PORT` 覆盖。两个可选服务采用 [Compose profiles](https://docs.docker.com/compose/how-tos/profiles/)，按需单独启用。

- `docker compose --profile alerts up -d --build` 会按环境变量发送真实提醒，回执存在独立的 `alert-state` 卷。不要和本机通知进程同时运行，两个数据库不会互相去重。
- `docker compose --profile paper up -d --build` 会运行模拟盘。先在宿主机准备本地配置，停止同一配置的其他实例。仅模拟盘挂载 `./user_data`，Linux 下可设置 `SWING_UID`、`SWING_GID` 对应文件所有者，默认均为 1000。未映射机器人 API 端口。缺少 `config-swing4h-dryrun.json` 时容器会提示先运行 `python scripts/init_swing_paper.py` 并以非零状态退出，失败最多重启三次。
- `docker compose --profile alerts --profile paper down` 停止这组服务并保留回执卷。构建上下文排除了本机配置、私有数据和已安装的 FreqUI。

### 五周期滚动回测

前面的默认下载可直接配合 `python scripts/batch_swing_study.py --pairs BTC ETH`。下列命令用于十个合约的完整实验，数据和报告均保存在本机。

```sh
python scripts/download_swing_data.py --pairs BTC ETH SOL BNB XRP DOGE ADA LINK LTC AVAX
python scripts/batch_swing_study.py --train-days 180 --test-days 30
```

脚本默认读取 `user_data/data/swing/futures/`，可用 `--pairs`、`--timeframes 1h 4h` 和 `--datadir` 调整。使用共同覆盖的完整 UTC 日，逐笔信号由连续 5 分钟数据聚合，开仓取信号收盘后的下一根开盘。每交易对和周期分别限制一笔持仓。所有合约使用同一组日期，每个周期单独选规则。最近 365 天按默认参数生成 6 轮，最早的 5 天用于预热。日线等长周期的因子需积累 64 根，未就绪时不进入趋势过滤组。

- 训练段比较原顶空规则和只保留下跌、震荡环境的规则。后者至少有 30 笔，且净收益为正并高于原规则时才选用。下一段固定规则，测试段之间不重叠。需要到下一段才能完整观察的 6 根持有期一律剔除。
- 每笔独立名义仓位 150 USDT，止损 3%，目标 6%，计入单边 0.05% 手续费、0.02% 滑点及历史资金费。跨币统计没有模拟共用资金上限，不能当作 1000 USDT 账户收益。这里评估的是顶空信号，未加入多单或 ATR 仓位。
- `user_data/study_reports/` 中的 UTC 时间戳 JSON 和 CSV 记录因子版本、参数和各轮结果。筛选 `sample=oos`、`coin=ALL` 对比 `base` 和 `selected`。净收益和已实现回撤单位为 USDT，`under_30=true` 表示样本不足 30 笔。相关币种的信号可能同时出现，样本数不代表独立观察次数。

#### 亏损归因与 v2 对照

按[实验日志模板](docs/experiment-log.md)先固定未参与研究的时间段，再用 `--until YYYY-MM-DD` 排除该 UTC 日期及以后的行情。默认 `swing-factors-v1` 保留原有规则。选用 `--factor-version swing-factors-v2` 时，脚本会在相同窗口另跑 v1。`comparison` 按周期汇总，`results` 逐行给出基准规则、基准净收益、过滤笔数和净收益差。正差额代表本轮优于 v1。

- v2 默认用[已结算资金费率](https://developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api/Get-Funding-Rate-History)做研究。费率不高于 −0.05% 时跳过顶空。`--no-funding-filter --atr-exit` 单独测试动态止损。关闭过滤仍计入实际历史资金费。该过滤器仅用于批量研究。
- 将实验 JSON 传给 `python scripts/analyze_swing_attribution.py --input 报告.json --timeframe 4h`。它只统计每轮选定规则实际入场的样本外交易，输出 Markdown 和 JSON。旧版汇总缺少逐笔明细，需要重跑。各周期的资金独立，建议逐周期查看。

### 高波动过滤和 5 分钟多周期研究

十币顶空脚本增加 `--skip-high-vol`。滚动资金费率实验使用 `--factor-version swing-factors-v2 --funding-mode rolling`。两项均会对照相同窗口的 v1。旧归因报告的高波动档和新入场条件使用不同的统计窗口，必须重跑才能评估收益变化。

[5 分钟模拟策略](user_data/strategies/Swing5mPaper.py)读取已收盘的 1h 行情，在 5m 形态收盘确认后才考虑入场。默认研究 BTC、ETH、SOL、BNB 四个 USDT 永续。准备好本机行情后，可以直接离线测试。

```sh
python scripts/download_swing_data.py --pairs BTC ETH SOL BNB --days 365
python scripts/batch_swing_5m_study.py --train-days 45 --test-days 15
```

如已划定保留期，回测命令须追加 `--until YYYY-MM-DD`。脚本在 `user_data/study_reports/swing5m_*/` 生成 `summary.md` 和 `summary.json`，另有每档成本的逐笔文件和亏损归因。详见[实验口径和四项晋级条件](docs/experiment-log.md#5-分钟多周期实验)。研究脚本不会启动机器人。

[独立模拟配置](user_data/config-swing5m-dryrun.example.json)关闭 API 服务，使用单独的模拟数据库。默认策略名为 `Swing5mPaper`，研究名 `Swing5mMultiTF` 使用相同实现。两个名称选一个即可。5 分钟策略拒绝实盘，原 4H 模拟配置保持独立。

### 4H 模拟盘的仓位和出场

`swing_atr_sizing` 默认关闭。开启时，在本机模拟配置中设为 JSON 布尔值 `true`，`swing_atr_risk_usdt` 设为正数，模板为 4.5。只取连续 15 根已收盘 4H 线，用前一收盘价计算后 14 根真实波幅的均值。仓位上限为风险预算除以 `max(止损绝对值, 2 × ATR × 杠杆 / 入场价)`，再取原建议仓位和可用上限中较小者。低于交易所最小值、数据断档或过期时跳过该次入场。此开关不移动止损，跳空和费用可能使实际损失超过预算。

`swing_atr_exit` 是独立的出场开关，默认关闭。开启后按入场时已收盘的 4H 行情锁定 ATR，初始距离取 `1.5 × ATR` 和原止损距离中较小者。浮盈覆盖 `1R` 和双边手续费后，保护价移到含手续费的保本位，后续回撤不会放宽止损。滑点、资金费和跳空仍可能带来亏损。缺失入场行情时保留原保护。`swing_atr_stop_mult` 和 `swing_atr_breakeven_r` 必须为正有限数。详见 [Freqtrade 止损回调](https://www.freqtrade.io/en/stable/strategy-callbacks/)。

新模拟模板将 `swing_max_same_side_trades` 设为 2，与默认总仓位上限一致。设为 1 后，已有空仓时只允许新开多仓，反之亦然，仍受总仓位上限约束。仓位查询失败时跳过入场。旧配置省略该字段时继续使用原总仓位限制。初始化不会改写现有配置。

### 源码范围与复核

- 仓库包含修改过的框架源码、图表组件、[FreqUI 源码补丁](freqtrade/rpc/api_server/ui/source-patches/README.md)、研究脚本和测试。独立看板和命令行模拟机器人不需要预装 FreqUI。使用嵌入式面板时需另行准备 FreqUI。
- 个人策略、交易所凭据、登录配置、数据库、历史行情和回测输出均不随源码发布。文档中的本地配置及报告路径仅用于复现。通用回测的自定义规则可用，个人「策略1」需自行提供。
- 测试使用 Python 的 unittest 和支持 ES 模块的 Node.js。以下命令在仓库根目录执行，不读取币安账户。

```sh
node --test tests/rpc/swing_alerts.test.mjs
python -m unittest discover -s tests
```

### 测试门禁与发布

[CI](.github/workflows/ci.yml) 在 push 和 pull request 时执行前端、Python、Shell 语法和 Compose 配置检查。[发布工作流](.github/workflows/release.yml) 通过 [可复用工作流](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows) 要求同一提交通过检查后，才允许自动创建标签和 Release。测试任务仅有源码读取权限。

合并拦截需要在 GitHub 启用[仓库规则集](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/creating-rulesets-for-a-repository)。首次 CI 正常运行后，在 Settings → Rules → Rulesets 导入 [main 分支规则模板](.github/swing-main-ruleset.json)，核对必需检查为 `swing-tests` 并启用。只保存本地文件不会改变远端配置。规则启用后，更新 main 需要先在其他分支通过检查。

代码推送到 `main` 并通过检查后，工作流自动为对应提交创建数字标签和同名 Release，依次为 `1.0`、`1.1`、`1.2`。一次推送对应一个版本。仅修改 Markdown 或 `docs/` 时跳过。重新运行同一次工作流保留原编号，遇到指向其他提交的同名标签会停止。序号来自 [GitHub Actions 工作流运行编号](https://docs.github.com/en/actions/reference/workflows-and-actions/variables)，失败后未重跑的编号可能留空。

### 许可和风险

项目沿用 [GPL-3.0](LICENSE)。本仓库修改了行情接口、模拟盘图表、策略与复核工具。图表使用 [TradingView Lightweight Charts™](https://www.tradingview.com/) 5.2.0，保留其 [Apache 2.0 许可](freqtrade/rpc/api_server/ui/rule-backtest/lightweight-charts-LICENSE.txt) 和 [声明](freqtrade/rpc/api_server/ui/rule-backtest/lightweight-charts-NOTICE.txt)。盘中触发仍可能延续原趋势，历史方向吻合率不代表交易胜率。

<details>
<summary>上游 Freqtrade 项目说明</summary>

## ![freqtrade](https://raw.githubusercontent.com/freqtrade/freqtrade/develop/docs/assets/freqtrade_poweredby.svg)

[![Freqtrade CI](https://github.com/freqtrade/freqtrade/actions/workflows/ci.yml/badge.svg?branch=develop)](https://github.com/freqtrade/freqtrade/actions/workflows/ci.yml)
[![DOI](https://joss.theoj.org/papers/10.21105/joss.04864/status.svg)](https://doi.org/10.21105/joss.04864)
[![codecov](https://codecov.io/gh/freqtrade/freqtrade/branch/develop/graph/badge.svg)](https://codecov.io/gh/freqtrade/freqtrade)
[![Documentation](https://readthedocs.org/projects/freqtrade/badge/)](https://www.freqtrade.io)
[![Discord Server](https://img.shields.io/badge/Freqtrade_Discord-4E4E4E?logo=discord)](https://discord.gg/p7nuUNVfP7)

Freqtrade is a free and open source crypto trading bot written in Python. It is designed to support all major exchanges and be controlled via Telegram or webUI. It contains backtesting, plotting and money management tools as well as strategy optimization by machine learning.

![freqtrade](https://raw.githubusercontent.com/freqtrade/freqtrade/develop/docs/assets/freqtrade-screenshot.png)

## Disclaimer

This software is for educational purposes only. Do not risk money which
you are afraid to lose. USE THE SOFTWARE AT YOUR OWN RISK. THE AUTHORS
AND ALL AFFILIATES ASSUME NO RESPONSIBILITY FOR YOUR TRADING RESULTS.

Always start by running a trading bot in Dry-Run and do not engage money
before you understand how it works and what profit/loss you should
expect.

We strongly recommend you to have coding and Python knowledge. Do not
hesitate to read the source code and understand the mechanism of this bot.

## Supported Exchange marketplaces

Please read the [exchange-specific notes](https://www.freqtrade.io/en/stable/exchanges/) to learn about special configurations that maybe needed for each exchange.

### Supported Spot Exchanges

- [X] [Binance](https://www.binance.com/)
- [X] [BingX](https://bingx.com/invite/0EM9RX)
- [X] [Bitget](https://www.bitget.com/)
- [X] [Bybit EU](https://bybit.eu/)
- [X] [Bybit](https://bybit.com/)
- [X] [Gate EU](https://www.gate.com/en-eu)
- [X] [Gate](https://www.gate.com/ref/6266643)
- [X] [HTX](https://www.htx.com/)
- [X] [Hyperliquid](https://hyperliquid.xyz/) (A decentralized exchange, or DEX)
- [X] [Kraken](https://kraken.com/)
- [X] [MyOKX](https://okx.com/) (OKX EEA)
- [X] [OKX](https://okx.com/)
- [ ] [potentially many others](https://github.com/ccxt/ccxt/). _(We cannot guarantee they will work)_

### Supported Futures Exchanges

- [X] [Binance](https://www.binance.com/)
- [X] [Bitget](https://www.bitget.com/)
- [X] [Bybit](https://bybit.com/)
- [X] [Gate](https://www.gate.com/ref/6266643)
- [X] [Hyperliquid](https://hyperliquid.xyz/) (A decentralized exchange, or DEX)
- [X] [Kraken](https://www.kraken.com/features/futures)
- [X] [OKX](https://okx.com/)

Please make sure to read the [exchange specific notes](https://www.freqtrade.io/en/stable/exchanges/), as well as the [trading with leverage](https://www.freqtrade.io/en/stable/leverage/) documentation before diving in.

### Community tested

Exchanges confirmed working by the community:

- [X] [Bitvavo](https://bitvavo.com/)
- [X] [Kucoin](https://www.kucoin.com/)

## Documentation

We invite you to read the bot documentation to ensure you understand how the bot is working.

Please find the complete documentation on the [freqtrade website](https://www.freqtrade.io).

## Features

- [x] **Based on Python 3.11+**: For botting on any operating system - Windows, macOS and Linux.
- [x] **Persistence**: Persistence is achieved through sqlite.
- [x] **Dry-run**: Run the bot without paying money.
- [x] **Backtesting**: Run a simulation of your buy/sell strategy.
- [x] **Strategy Optimization by machine learning**: Use machine learning to optimize your buy/sell strategy parameters with real exchange data.
- [X] **Adaptive prediction modeling**: Build a smart strategy with FreqAI that self-trains to the market via adaptive machine learning methods. [Learn more](https://www.freqtrade.io/en/stable/freqai/)
- [x] **Whitelist crypto-currencies**: Select which crypto-currency you want to trade or use dynamic whitelists.
- [x] **Blacklist crypto-currencies**: Select which crypto-currency you want to avoid.
- [x] **Builtin WebUI**: Builtin web UI to manage your bot.
- [x] **Manageable via Telegram**: Manage the bot with Telegram.
- [x] **Display profit/loss in fiat**: Display your profit/loss in fiat currency.
- [x] **Performance status report**: Provide a performance status of your current trades.

## Quick start

Please refer to the [Docker Quickstart documentation](https://www.freqtrade.io/en/stable/docker_quickstart/) on how to get started quickly.

For further (native) installation methods, please refer to the [Installation documentation page](https://www.freqtrade.io/en/stable/installation/).

## Basic Usage

### Bot commands

```
usage: freqtrade [-h] [-V]
                 {trade,create-userdir,new-config,show-config,new-strategy,download-data,convert-data,convert-trade-data,trades-to-ohlcv,list-data,backtesting,backtesting-show,backtesting-analysis,edge,hyperopt,hyperopt-list,hyperopt-show,list-exchanges,list-markets,list-pairs,list-strategies,list-hyperoptloss,list-freqaimodels,list-timeframes,show-trades,test-pairlist,convert-db,install-ui,plot-dataframe,plot-profit,webserver,strategy-updater,lookahead-analysis,recursive-analysis}
                 ...

Free, open source crypto trading bot

positional arguments:
  {trade,create-userdir,new-config,show-config,new-strategy,download-data,convert-data,convert-trade-data,trades-to-ohlcv,list-data,backtesting,backtesting-show,backtesting-analysis,edge,hyperopt,hyperopt-list,hyperopt-show,list-exchanges,list-markets,list-pairs,list-strategies,list-hyperoptloss,list-freqaimodels,list-timeframes,show-trades,test-pairlist,convert-db,install-ui,plot-dataframe,plot-profit,webserver,strategy-updater,lookahead-analysis,recursive-analysis}
    trade               Trade module.
    create-userdir      Create user-data directory.
    new-config          Create new config
    show-config         Show resolved config
    new-strategy        Create new strategy
    download-data       Download backtesting data.
    convert-data        Convert candle (OHLCV) data from one format to
                        another.
    convert-trade-data  Convert trade data from one format to another.
    trades-to-ohlcv     Convert trade data to OHLCV data.
    list-data           List downloaded data.
    backtesting         Backtesting module.
    backtesting-show    Show past Backtest results
    backtesting-analysis
                        Backtest Analysis module.
    hyperopt            Hyperopt module.
    hyperopt-list       List Hyperopt results
    hyperopt-show       Show details of Hyperopt results
    list-exchanges      Print available exchanges.
    list-markets        Print markets on exchange.
    list-pairs          Print pairs on exchange.
    list-strategies     Print available strategies.
    list-hyperoptloss   Print available hyperopt loss functions.
    list-freqaimodels   Print available freqAI models.
    list-timeframes     Print available timeframes for the exchange.
    show-trades         Show trades.
    test-pairlist       Test your pairlist configuration.
    convert-db          Migrate database to different system
    install-ui          Install FreqUI
    plot-dataframe      Plot candles with indicators.
    plot-profit         Generate plot showing profits.
    webserver           Webserver module.
    strategy-updater    updates outdated strategy files to the current version
    lookahead-analysis  Check for potential look ahead bias.
    recursive-analysis  Check for potential recursive formula issue.

options:
  -h, --help            show this help message and exit
  -V, --version         show program's version number and exit
```

### Telegram RPC commands

Telegram is not mandatory. However, this is a great way to control your bot. More details and the full command list on the [documentation](https://www.freqtrade.io/en/stable/telegram-usage/)

- `/start`: Starts the trader.
- `/stop`: Stops the trader.
- `/stopentry`: Stop entering new trades.
- `/status <trade_id>|[table]`: Lists all or specific open trades.
- `/profit [<n>]`: Lists cumulative profit from all finished trades, over the last n days.
- `/profit_long [<n>]`: Lists cumulative profit from all finished long trades, over the last n days.
- `/profit_short [<n>]`: Lists cumulative profit from all finished short trades, over the last n days.
- `/forceexit <trade_id>|all`: Instantly exits the given trade (Ignoring `minimum_roi`).
- `/fx <trade_id>|all`: Alias to `/forceexit`
- `/performance`: Show performance of each finished trade grouped by pair
- `/balance`: Show account balance per currency.
- `/daily <n>`: Shows profit or loss per day, over the last n days.
- `/help`: Show help message.
- `/version`: Show version.


## Development branches

The project is currently setup in two main branches:

- `develop` - This branch has often new features, but might also contain breaking changes. We try hard to keep this branch as stable as possible.
- `stable` - This branch contains the latest stable release. This branch is generally well tested.
- `feat/*` - These are feature branches, which are being worked on heavily. Please don't use these unless you want to test a specific feature.

## Support

### Help / Discord

For any questions not covered by the documentation or for further information about the bot, or to simply engage with like-minded individuals, we encourage you to join the Freqtrade [discord server](https://discord.gg/p7nuUNVfP7).

### [Bugs / Issues](https://github.com/freqtrade/freqtrade/issues?q=is%3Aissue)

If you discover a bug in the bot, please
[search the issue tracker](https://github.com/freqtrade/freqtrade/issues?q=is%3Aissue)
first. If it hasn't been reported, please
[create a new issue](https://github.com/freqtrade/freqtrade/issues/new/choose) and
ensure you follow the template guide so that the team can assist you as
quickly as possible.

For every [issue](https://github.com/freqtrade/freqtrade/issues/new/choose) created, kindly follow up and mark satisfaction or reminder to close issue when equilibrium ground is reached.

--Maintain github's [community policy](https://docs.github.com/en/site-policy/github-terms/github-community-code-of-conduct)--

### [Feature Requests](https://github.com/freqtrade/freqtrade/labels/enhancement)

Have you a great idea to improve the bot you want to share? Please,
first search if this feature was not [already discussed](https://github.com/freqtrade/freqtrade/labels/enhancement).
If it hasn't been requested, please
[create a new request](https://github.com/freqtrade/freqtrade/issues/new/choose)
and ensure you follow the template guide so that it does not get lost
in the bug reports.

### [Pull Requests](https://github.com/freqtrade/freqtrade/pulls)

Feel like the bot is missing a feature? We welcome your pull requests!

Please read the
[Contributing document](https://github.com/freqtrade/freqtrade/blob/develop/CONTRIBUTING.md)
to understand the requirements before sending your pull-requests.

Coding is not a necessity to contribute - maybe start with improving the documentation?
Issues labeled [good first issue](https://github.com/freqtrade/freqtrade/labels/good%20first%20issue) can be good first contributions, and will help get you familiar with the codebase.

**Note** before starting any major new feature work, *please open an issue describing what you are planning to do* or talk to us on [discord](https://discord.gg/p7nuUNVfP7) (please use the #dev channel for this). This will ensure that interested parties can give valuable feedback on the feature, and let others know that you are working on it.

**Important:** Always create your PR against the `develop` branch, not `stable`.

## Requirements

### Up-to-date clock

The clock must be accurate, synchronized to a NTP server very frequently to avoid problems with communication to the exchanges.

### Minimum hardware required

To run this bot we recommend you a cloud instance with a minimum of:

- Minimal (advised) system requirements: 2GB RAM, 1GB disk space, 2vCPU

### Software requirements

- [Python >= 3.11](http://docs.python-guide.org/en/latest/starting/installation/)
- [pip](https://pip.pypa.io/en/stable/installing/)
- [git](https://git-scm.com/book/en/v2/Getting-Started-Installing-Git)
- [TA-Lib](https://ta-lib.github.io/ta-lib-python/)
- [virtualenv](https://virtualenv.pypa.io/en/stable/installation.html) (Recommended)
- [Docker](https://www.docker.com/products/docker) (Recommended)

</details>
