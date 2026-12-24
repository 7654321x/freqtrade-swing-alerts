# ruff: noqa: RUF001, E501
"""Render the complete v1.22 offline experiment from verified receipts only."""

from __future__ import annotations


def show(x, pct=False, digits=2):
    if x is None:
        return "—"
    return f"{x:.{digits}%}" if pct else f"{x:.{digits}f}"


def render_report(summary):  # noqa: C901
    groups = summary["models"]
    labels = tuple(next(iter(groups.values()))["centers"])
    # sort_keys=True in durable JSON is for hashes, not for period presentation.
    labels = [k for k in ("Dev", "Fresh", "Sealed") if k in labels]
    out = [
        "# Freqtrade Swing Alerts v1.22｜永续资金费反转与跨币种轮动",
        "",
        f"状态：{summary['status']}；规则与输入指纹：`{summary['lock_id']}`。",
        f"已完成 {summary['scenario_count']} 个预声明场景（含成本与单因子压力）。",
        "",
        "**结论**："
        + (
            f"满足全部红线 {len(summary['promoted'])} 项："
            + ("、".join(summary["promoted"]) or "无。")
            if "promoted" in summary
            else "尚未开启或完成封印对标，不给出晋级判定。"
        ),
        "",
        "## 口径与限制",
        "",
        "- UTC 左闭右开。Dev 2022-01-01 至 2024-07-01；Fresh 2024-07-01 至 2025-08-13；Sealed 2025-08-13 至 2026-12-21（495天）。",
        "- 1.21 已分析了最后495天；本次对新参数封印，但不是首次接触的盲样本。Fresh 的末45天亦与1.21准备数据相交，另列2025-06-29之前的子区间。结论仍需未来未见数据。",
        "- 该批数据中Dev早期20,125笔没有公开结算记录关联的标记价，采用同小时官方标记K线开盘作近似；Fresh的12,240笔和Sealed的14,850笔均有结算记录关联标记价。2022–2026三段各自标记来源可追溯至data manifest，早段不称精确结算。",
        "- 10个指定合约，动态按已上市可交易数据；固定池存在幸存者偏差。真实历史结算而非固定合成费率；实际频率可能不是8小时。原始资金费事件截至决策时刻，不将未结算费率向前填充。",
        "- 初始1000 USDT，单条权益曲线不中途复位。每段按段首权益计复利；PF/胜负笔数按平仓时间归属，跨段未实现盈亏单列。归因按实际1h权益，日度Sharpe与策略相关性按UTC日收益。分别报告段内回撤及承接历史峰值回撤，两者都必须不超过25%。",
        "- BTC行情分类只用日初已有的前一日数据；EMA预热不足单列，不把预热收益冒充震荡。固定标的池、没有选取最佳参数、弱结果没有剔除。",
        "- 候选：A反转两档周期，固定2ATR止损、2R半止盈；B1每日两多两空带留仓缓冲，B2顺势前三/后三，过渡期分半仓中性或空仓；C固定500+500起始资金，不按结果选权重，联合账户回撤超12%后新风险减半，严格创新高才恢复。",
        "- 1h价格路径、限价成交及小时内费用先后为模型近似，并非交易所逐笔撮合；不计队列、深度冲击和交易所实际强平引擎。杠杆上限按可观察的交易点检查，不能保证盘中连续风控。没有全路径可观察上限证据不得晋级。研究只读，未发单。",
        "- A的被动入场/半止盈按成本档；市场止损、强制减仓等为taker。B实际换仓均为市价，因此不同成本标签并不意味着B能以maker价换仓。",
        "- Gross单笔%为实际毛盈亏/入场名义金额的算术平均；摩擦%为(费用+滑点)/名义。资金费单列，可正可负；费用/绝对毛利较大时比率可能超过100%。",
        "- 压力为Mixed档、单因子±15%，整数天数四舍五入。90次观测、零费率符号、篮子数量、两档固定持仓上限、每日UTC调仓等为冻结的结构规则，不作百分比扰动。",
        "- 低参数研究的准入红线逐段独立判断：Taker>0、Mixed Calmar≥1.5/PF≥1.35/DD≤25%；所有申明压力为正且Calmar不低于基准一半；牛/熊/震荡至少两态盈利。不通过不会进入模拟或实盘。",
        "",
        "## 完整成本与样本段对比",
        "",
        "|策略/周期/风险或杠杆|样本|成本|平仓笔数|年均|段首→段末 USDT|净收益|CAGR|段内DD/继承峰值DD|Calmar|PF|日Sharpe|胜率|",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, rec in groups.items():
        for label in labels:
            for tier in ("maker", "mixed", "taker"):
                v = rec["centers"][label][tier]
                cells = [
                    name,
                    label,
                    tier,
                    str(v["trades"]),
                    show(v["trades_year"], digits=1),
                    f"{v['initial_equity']:.2f} → {v['final_equity']:.2f}",
                    show(v["net_return"], True),
                    show(v["cagr"], True),
                    show(v["max_drawdown"], True) + "/" + show(v["carried_peak_drawdown"], True),
                    show(v["calmar"], digits=3),
                    show(v["profit_factor"], digits=3),
                    show(v["sharpe"]),
                    show(v["win_rate"], True),
                ]
                out.append("|" + "|".join(cells) + "|")
    if "promoted" in summary:
        out += [
            "",
            "### 中档参数的事前诊断目标（非事后选参）",
            "",
            "|期间|A 1h 过滤交易减幅/70%目标|A 4h 减幅|B1 年均持仓交易/80–200目标|B2（趋势＋半仓中性）年均交易|",
            "|---|---:|---:|---:|---:|",
        ]
        for label in labels:
            contrasts = summary["funding_contrast"]
            cuts = [
                contrasts["A:" + tf + ":0.0075"][label]["mixed"]["trade_reduction"]
                for tf in ("1h", "4h")
            ]
            freq = [
                groups["B:" + variant + ":1.5"]["centers"][label]["mixed"]["trades_year"]
                for variant in ("cs_neutral_1d", "cs_regime_4h_1d_neutral")
            ]
            out.append(
                "|"
                + "|".join(
                    [label, *[show(v, True) for v in cuts], *[show(v, digits=1) for v in freq]]
                )
                + "|"
            )
        for tf, b in (("1h", "cs_neutral_1d"), ("4h", "cs_regime_4h_1d_neutral")):
            for label in ("Fresh", "Sealed"):
                runs = [
                    groups[n]["centers"][label]["mixed"]
                    for n in (
                        "A:" + tf + ":0.0075",
                        "B:" + b + ":1.5",
                        "C:" + tf + "+" + b + ":0.5",
                    )
                ]
                out.append(
                    f"- {label} {tf}/{b}：A/B/C 段内DD = "
                    + " / ".join(show(r["max_drawdown"], True) for r in runs)
                    + "；Calmar = "
                    + " / ".join(show(r["calmar"], digits=3) for r in runs)
                    + "。组合若未同时改善两袖，不称风险收益双提升。"
                )
    ref = summary["reference_v121"]
    if ref["available"]:
        out += [
            "",
            "### 1.21同窗口原始5分钟撮合回执（独立于当前1h执行时钟）",
            "",
            "|原始反转|成本|笔数|净收益|CAGR|DD|Calmar|PF|",
            "|---|---|---:|---:|---:|---:|---:|---:|",
        ]
        for name, tiers in ref["values"].items():
            for tier, v in tiers.items():
                out.append(
                    f"|{name}|{tier}|{v['trades']}|{show(v['net_return'], True)}|{show(v['cagr'], True)}|{show(v['max_drawdown'], True)}|{show(v['calmar'], digits=4)}|{show(v['profit_factor'], digits=4)}|"
                )
        out += [
            "",
            "原始回执从封印段首1000开始、5m执行；上表legacy为同一信号在当前1h数据及连续账户的重放。两者不是位级复现，不用1.22成本重命名旧收益。",
        ]
    elif summary["status"] == "COMPLETE":
        out.append("\n原始1.21归档未取得；不能声称复现其5m历史数字。")
    out += [
        "",
        "## 资金费过滤是否改善单笔经济性",
        "",
        "对照为同周期、相同止损追踪/风险/撮合的未过滤账户，不是用另一个资金规模替代。",
        "",
        "|A|分段|成本|笔数前→后|笔数降幅|单笔毛期望前→后|单笔摩擦后|单笔资金费后|净收益差（百分点）|",
        "|---|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, comp in summary["funding_contrast"].items():
        for label in labels:
            for tier in ("maker", "mixed", "taker"):
                v = comp[label][tier]
                a = groups[name]["centers"][label][tier]
                b = groups[name.replace("A:", "unfiltered:", 1)]["centers"][label][tier]
                out.append(
                    f"|{name}|{label}|{tier}|{v['unfiltered_trades']}→{v['filtered_trades']}|{show(v['trade_reduction'], True)}|{show(b['gross_expectancy_pct'], True, 3)}→{show(a['gross_expectancy_pct'], True, 3)}|{show(a['friction_expectancy_pct'], True, 3)}|{show(a['funding_expectancy_pct'], True, 3)}|{100 * v['net_return_delta']:.3f}|"
                )
    out += [
        "",
        "## 反转与轮动日收益相关性",
        "",
        "下表为预声明组合配对；全A/B各档完整矩阵见同目录 summary.json。",
        "",
        "|A / B|分段|Maker|Mixed|Taker|",
        "|---|---|---:|---:|---:|",
    ]
    for a, b in (
        ("A:1h:0.0075", "B:cs_neutral_1d:1.5"),
        ("A:4h:0.0075", "B:cs_regime_4h_1d_neutral:1.5"),
    ):
        for label in labels:
            matrices = summary["daily_correlations"][label]
            out.append(
                "|"
                + "|".join(
                    [
                        f"{a} / {b}",
                        label,
                        *[show(matrices[t][a][b], digits=3) for t in ("maker", "mixed", "taker")],
                    ]
                )
                + "|"
            )
    out += [
        "",
        "## 行情、币种归因与失效原因",
        "",
        "收益为相应BTC起始状态日收益的连乘；币种为按平仓归属的净USDT，不要求与包含浮盈的分段收益完全相等。",
    ]
    for name, rec in groups.items():
        out += ["", f"### {name}"]
        if "promotion" in rec:
            fail = [k for k, v in rec["promotion"]["checks"].items() if not v]
            out.append(
                "晋级结论：" + ("通过全部阈值。" if not fail else "未通过：" + "；".join(fail))
            )
        for label in labels:
            r = rec["centers"][label]["mixed"]
            regime = "；".join(
                f"{k} {v['days']}天 {show(v['return'], True)}" for k, v in r["by_regime"].items()
            )
            pairs = "；".join(f"{k} {v['net']:+.2f}" for k, v in sorted(r["by_pair"].items()))
            if "fill_count" in r:
                out.append(
                    f"- {label} B 实际成交 {r['fill_count']} 笔，名义换手 {r['turnover_usdt']:,.1f} USDT；以段内小时平均权益归一化年化 {r['notional_turnover_per_year']:.1f} 倍（非持仓交易笔数）。"
                )
            c = r["components"]
            out.append(
                f"- {label} Mixed：{regime}。净归因：{pairs or '无平仓'}。毛盈亏 {c['gross']:+.2f}，费 {c['fees']:.2f}，滑点 {c['slippage']:.2f}，资金费 {c['funding']:+.2f}，边界浮盈差 {r['boundary_mtm_residual']:+.2f} USDT。"
            )
        extra = rec.get("mixed_extra", {}).get("fresh_pre_prior_research")
        if extra:
            out.append(
                f"- 2024-07-01至2025-06-29前的Fresh子段：Mixed净收益{show(extra['net_return'], True)}，DD{show(extra['max_drawdown'], True)}。"
            )
        if rec["stress"]:
            out += [
                "",
                "|单因子压力(Mixed)|" + "|".join(f"{k}净收益 / Calmar" for k in labels) + "|",
                "|---|" + "---:|" * len(labels),
            ]
            for key in sorted(rec["stress"][labels[0]]):
                out.append(
                    "|"
                    + key
                    + "|"
                    + "|".join(
                        f"{show(rec['stress'][k][key]['net_return'], True)} / {show(rec['stress'][k][key]['calmar'], digits=3)}"
                        for k in labels
                    )
                    + "|"
                )
    out += [
        "",
        "15天滚动折、各成本档分币种、完整诊断和权益/交易回执保存在同一实验目录，无拟合与参数排行；本报告不构成投资建议。",
        "",
    ]
    return "\n".join(out)
