# ruff: noqa: E501, RUF001
"""Render the immutable v1.23 result without a second strategy replay."""

from scripts.swing_study.v122_report import show


ORDER = ("Dev", "Fresh", "Sealed")
TIERS = ("maker", "mixed", "taker")


def _row(name, segment, cost, m):
    comp = m["components"]
    return "|".join(
        (
            name,
            segment,
            cost,
            str(m["trades"]),
            show(m["trades_year"], digits=1),
            f"{m['initial_equity']:.2f}→{m['final_equity']:.2f}",
            show(m["net_return"], True),
            show(m["cagr"], True),
            show(m["max_drawdown"], True),
            show(m["carried_peak_drawdown"], True),
            show(m.get("dense_drawdown"), True),
            show(m.get("dense_carried_drawdown"), True),
            show(m.get("hourly_calmar", m["calmar"]), digits=3)
            + "/"
            + show(m["calmar"] if "dense_drawdown" in m else None, digits=3),
            show(m["profit_factor"], digits=3),
            show(m["friction_vs_abs_gross"], True),
            f"{comp['fees'] + comp['slippage']:.2f}",
            f"{comp['funding']:+.2f}",
        )
    )


def _metrics_lines(name, center, extras):
    lines = []
    for label in ORDER:
        if label not in center:
            continue
        m = center[label]["mixed"]
        comp = m["components"]
        lines += [
            f"- **{label}** "
            + "；".join(
                f"{k} {v['days']}天 {show(v['return'], True)}" for k, v in m["by_regime"].items()
            )
            + f"；毛盈亏 {comp['gross']:+.2f}、手续费 {comp['fees']:.2f}、滑点 {comp['slippage']:.2f}、资金费 {comp['funding']:+.2f}、跨段浮盈/归属差额 {m['boundary_mtm_residual']:+.2f} USDT。",
            "  按币种已平仓净P&L："
            + "，".join(f"{k} {v['net']:+.2f}" for k, v in sorted(m["by_pair"].items()))
            + "。",
        ]
        if "fill_count" in m:
            lines.append(
                f"  执行 {m['fill_count']} 笔，名义换手 {m['turnover_usdt']:,.2f} USDT；年化名义换手 {m['notional_turnover_per_year']:.2f} 倍段内平均权益。"
            )
        if "fill_reasons" in m:
            lines.append(
                "  成交原因："
                + "、".join(f"{k} {v}" for k, v in sorted(m["fill_reasons"].items()))
                + "。"
            )
    if extras:
        for tier, v in extras.items():
            d = v["diagnostics"]
            lines.append(
                f"- {tier} 全期成交执行 {d.get('fills', '—')} 笔（Maker {d.get('maker_fills', '—')}；Taker {d.get('taker_fills', '—')}），限价入场 {d.get('entry_limit_count', '—')}，超时转市价 {d.get('entry_timeout_count', '—')}；观察杠杆安全：{d.get('observed_leverage_cap_ok', '—')}。"
            )
        before = extras["mixed"].get("pre_prior")
        if before:
            lines.append(
                f"- 2024-07-01 至 2025-06-29 子段 Mixed：净收益 {show(before['net_return'], True)}、Calmar {show(before['calmar'], digits=3)}、段内DD {show(before['max_drawdown'], True)}、继承DD {show(before['carried_peak_drawdown'], True)}。"
            )
    return lines


def render(s):  # noqa: C901
    groups = s["models"]
    labels = [k for k in ORDER if k in next(iter(groups.values()))["centers"]]
    out = [
        "# Freqtrade Swing Alerts v1.23｜B2 周频低换手终局实验",
        "",
        f"实验状态：{s['status']}；协议指纹：`{s['lock_id']}`；场景数：{s['scenario_count']}。",
        "",
    ]
    if s["status"] == "COMPLETE":
        if s["promoted"]:
            out.append(
                "**裁决：达到全部经济与安全红线的模拟观察候选**："
                + "、".join(s["promoted"])
                + "。未自动启动模拟盘/实盘；换手验收另列。"
            )
        else:
            out.append(
                "**最终裁决：0 晋级（10 币方向性全自动赛道结案）**。不再在当前 10 币 2022–2026 数据集微调参数，不将样本内局部胜利当作新假设已通过。"
            )
    else:
        out.append("**预览：尚未裁决，封印段未开启。**")
    out += [
        "",
        "## 冻结口径",
        "",
        "- 数据与区间严格沿用1.22：10个指定 Binance USD-M 永续；Dev 2022-01-01→2024-07-01、Fresh →2025-08-13、Sealed→2026-12-21（UTC右开，495天）。初始1000 USDT，分段不重置仓位、权益、高水位或降速状态；真实结算资金费延续旧数据。Dev部分缺精确结算mark的事件仍沿用1.22已记录的官方mark K线开盘代理，Fresh/Sealed是实际结算mark。",
        "- 五分钟执行带为本次唯一新增历史数据：10币×522,720根，共5,227,200根。784个官方归档压缩段通过SHA256及CRC；6个异常缺档月使用官方REST完整补齐。5m聚合与冻结1h原带初有126币-小时/222字段差异，独立REST精确匹配冻结1h时修正78币-小时；保留剩余48币-小时/132字段（43 volume、89 OHLC），全在封印段之前。所有差异与官方来源保留于新数据manifest；不重写1.22小时带，指标仅使用原小时聚合的已收盘日线，执行仅使用实际5m带。此数据残差影响精确撮合对照。另独立核对1.21封印段原5m带：495天十币1,425,600根OHLCV与新带逐字段一致（rtol=1e-10、atol=1e-8），零差异；相同价格带不等于相同撮合逻辑。",
        "- 同一历史数据已经参与了1.21/1.22大量研究；Fresh也已被1.22研究。因此新协议属于再次封印的终局假设，不是第一次独立盲测，不能外推为真实未来结果。",
        "- 本轮不是严格的单变量因果实验：同时改变周频排名评估、动量及波动窗口、震荡政策，并加入初始止损10%封顶、2.5R半仓止盈及保本、限价超时再市价。只检验这套冻结的组合规则是否通过，不把效果归于单一变量。",
        "- 新 daily_5m 为同一真实5分钟执行网格上的日频旧规则对照：7/21/14日，BTC EMA20/50，震荡空仓，3ATR追踪。不引入周频专有半仓止盈。旧1.22 flat/neutral为原始实际小时执行回执，独立列示；不可声称精准复现。两种时钟与出入场机制不同。",
        "- 周频为固定周一UTC00:00、21/60日动量与30日波动率，强/弱前三；留仓Top4/Bottom4、极端资金费过滤。仍合格的仓位保留真实数量和已半仓残余，不重新买回止盈部分；剩余预算反波动率分配新腿。BTC已收盘日线转震荡/反向状态时立即保护性退出，止损/平仓后下个周一前不重新入场。",
        "- 新开仓先用决策时已知上一根收盘价限定被动单；5分钟内未穿价成交则转下一可执行bar的开盘市价。OHLC不能证明盘口挂单顺位、分钟内连续净值峰谷或逐笔成交；市价成本与Taker主裁决不美化为Maker。实际资金费毫秒级结算，执行bar内的先后按保守可验证的模型安排。",
        "- 初始止损为2.5×ATR_1d且不超10%，止损/轮动退出/尾部追踪均市价，+2.5R穿价半仓且余仓止损保本（计双边费用），尾仓3ATR追踪。动态风险12%回撤减速直到严格新高；观察开盘跳空/实际资金费后及时触发减速，首次超过阈值亦将超预算已有名义敞口减持，与旧风险保护一致；总名义上限2.5x，观察到的违反一律作为有效性失败，不宣称能证明分钟内部逐笔强平。",
        "- 段内与继承峰值回撤均报告；新增真实5分钟权益回撤作为严格安全补充。原1.22小时标记权益Calmar独立列出；新增真实5m收盘标记段内回撤作主裁决Calmar分母，压力保留基准50%也使用该值。任一回撤含5分钟超25%即未满足约束。成交笔数是完整已平仓持仓episode，非订单/部分平仓数。",
        "- 费率与费用均分开统计：摩擦成本占比=(已平仓费用+滑点)/|已平仓毛盈亏|，毛盈亏近零时比率可能极大，不另造分母。跨段仓位账本归属性能与mark-to-market现金收益并非同一口径。",
        "- 预声明 2个杠杆×3档成本×2节奏=12中心；Weekly的8个因子21d/60d/30d、EMA20/50、初始2.5ATR/2.5R/尾部3ATR分别±15%（整数四舍五入）；32条单因子Mixed压力。没有网格搜索、未删除失败。",
        "- 红线：Fresh与Sealed均须Taker净收益>0、Mixed Calmar≥1.5、PF≥1.35、双回撤≤25%、全部16个压力净收益>0且Calmar保留至少一半、牛/熊/震荡三态至少两态盈利；总暴露安全须全部情景通过。年交易30–60及笔数减少≥75%单列验收；主裁决Taker和参照Mixed相对日频5m及归档flat，三段均须达标，未达标不晋级观察。",
        "- 震荡态没有新风险；若跨日剩余仓位在震荡日首bar执行退出，其实际过渡P&L与费用仍必须入账，不把模型边界过渡损益伪造为0。真正全天空仓状态收益0%。准入判定按用户要求将震荡空仓态视为0%，不以过渡平仓的偶然正收益替代牛/熊双态盈利；所有真实过渡损益仍计总净收益与归因。",
        "",
        "## 完整对照表",
        "",
        "archive_flat / archive_neutral 为1.22原始只读参考，不是重新测试；新daily_5m与weekly同执行网格。单位USDT，5m不可得的旧值保留“—”。",
        "",
        "|方案:杠杆|期|成本|平仓数|年均|段首→段末权益|净收益|CAGR|1h段内DD|1h继承DD|5m段内DD|5m继承DD|Calmar 1h/主裁决|PF|摩擦/绝对毛利|摩擦额|资金费净额|",
        "|---|---|---|" + "---:|" * 14,
    ]
    for name, center in (
        {n: r["centers"] for n, r in groups.items()} | s["archived_daily"]
    ).items():
        for seg in labels:
            for tier in TIERS:
                out.append("|" + _row(name, seg, tier, center[seg][tier]) + "|")
    out += [
        "",
        "## 交易频率验收（全部成本档）",
        "",
        "|方案|段|成本|日频5m平仓数|1.22 flat平仓数|周频平仓数|周频年均|同5m降幅|vs归档降幅|30–60|同5m降≥75%|归档降≥75%|",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---|---|---|",
    ]
    for name, seg in s["turnover_goals"].items():
        for label in labels:
            for tier in TIERS:
                v = seg[label][tier]
                out.append(
                    "|"
                    + "|".join(
                        (
                            name,
                            label,
                            tier,
                            str(v["daily_5m_trades"]),
                            str(v["archive_daily_trades"]),
                            str(v["weekly_trades"]),
                            show(v["weekly_per_year"], digits=1),
                            show(v["reduction_daily_5m"], True),
                            show(v["reduction_archive"], True),
                            *[
                                "达标" if v[k] else "未达标"
                                for k in (
                                    "annual_30_60",
                                    "reduction_ge_75pct_5m",
                                    "reduction_ge_75pct_archive",
                                )
                            ],
                        )
                    )
                    + "|"
                )
    out += ["", "## 各策略归因、压力及红线", ""]
    for name, r in groups.items():
        out += ["", f"### {name}"]
        decision = r.get("promotion")
        if decision is not None:
            failed = [k for k, v in decision["checks"].items() if not v]
            out.append("红线：" + ("全通过" if not failed else "未通过 " + "、".join(failed)))
            out.append(
                "主裁决及参照成本三段换手验收："
                + ("通过" if r["frequency_goal_verified"] else "未通过")
            )
        failcap = [k for k, v in r["cap_verified"].items() if not v]
        if failcap:
            out.append("未能证明杠杆上限合格的实际路径：" + "、".join(failcap))
        out += _metrics_lines(name, r["centers"], r["extra"])
        if not r["stress"]:
            continue
        out += [
            "",
            "|Mixed ±15%|" + "|".join(k + " 净收益 / Calmar" for k in labels) + "|",
            "|---|" + "---:|" * len(labels),
        ]
        for setting in sorted(r["stress"][labels[0]]):
            out.append(
                "|"
                + setting
                + "|"
                + "|".join(
                    f"{show(r['stress'][k][setting]['net_return'], True)} / {show(r['stress'][k][setting]['calmar'], digits=3)}"
                    for k in labels
                )
                + "|"
            )
        for label in labels:
            val = list(r["stress"][label].values())
            ret = [v["net_return"] for v in val]
            cal = [v["calmar"] for v in val if v["calmar"] is not None]
            span = "—" if not cal else f"{min(cal):.3f} 至 {max(cal):.3f}"
            out.append(
                f"- {label} 压力净收益区间 {show(min(ret), True)} 至 {show(max(ret), True)}；Calmar区间 {span}；正收益 {sum(x > 0 for x in ret)}/{len(ret)}。"
            )
    out += [
        "",
        "全部情景的原始证据、两种执行周期的权益、逐笔执行、15日滚动子段与校验指纹见同目录 v1_23_weekly/。",
        "图表仅展示预声明weekly 1.0x Mixed/Taker已平仓真实研究账本，不是实时买卖信号。本研究不构成投资建议。",
        "",
    ]
    return "\n".join(out)
