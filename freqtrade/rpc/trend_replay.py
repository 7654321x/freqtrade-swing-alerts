# Display strings intentionally use full-width Chinese punctuation.
# ruff: noqa: RUF001
"""Read-only trend candidate chart adapter using the same causal candidate replay."""

from types import SimpleNamespace

import pandas as pd

from freqtrade.rpc.strategy_replay import trade_overlay, transaction_fields
from freqtrade.strategy.chan_structure import SECONDS
from freqtrade.strategy.price_action import WARMUP
from freqtrade.strategy.trend_breakout import TREND_HORIZON_HOURS, trend_frame


def trend_overlay(ctx):
    from freqtrade.strategy.swing_candidates import (
        CandidateParams,
        prepare_from_frame,
        replay_candidates,
    )

    hours = TREND_HORIZON_HOURS[ctx.timeframe]
    interval = pd.Timedelta(seconds=SECONDS[ctx.timeframe])
    assumptions = (
        f"仅使用当前 {ctx.timeframe} 已收盘K线模拟单合约；"
        f"初始权益1000，风险预算0.75%，{ctx.cost_tier} 成本档，限价严格穿越成交。"
        f"最后{hours}小时信号不入场以避免窗口截断造成虚假平仓；"
        "回撤按K线收盘盯市权益计算，不含未观测的盘中极值。"
        "分批平仓时历史记录显示加权均价，图上标记各次成交价格。"
        "当前图表没有资金费历史，且执行粒度不同于组合研究的5m回测，"
        "不代表交易所成交或实盘业绩。"
    )

    def unavailable(message):
        return trade_overlay(
            [],
            title="趋势突破 · K线模拟",
            assumptions=assumptions,
            message=message,
            available=False,
        )

    def closed(rows, delta):
        return rows.loc[rows.date + delta <= ctx.as_of].reset_index(drop=True)

    bars = closed(ctx.bars, interval)
    hourly = closed(ctx.hourly(), pd.Timedelta(hours=1))
    daily = None
    if ctx.timeframe == "1h":
        if ctx.daily is None:
            return unavailable("缺少日线数据，不能核实高周期趋势。")
        daily = closed(ctx.daily(), pd.Timedelta(days=1))
    if len(bars) <= WARMUP + 1 or not bars.volume.gt(0).all():
        return unavailable("已收盘K线历史不足或存在无成交量K线，不能核实模拟成交。")
    if not hourly.volume.gt(0).all() or (daily is not None and not daily.volume.gt(0).all()):
        return unavailable("高周期历史存在无成交量K线，不能核实趋势。")

    frame = trend_frame(bars, ctx.timeframe, source_tf=ctx.timeframe, hourly=hourly, daily=daily)
    ready = frame.loc[frame.index >= WARMUP, "trend_ready"]
    ready = ready[ready]
    end = int((bars.date.iat[-1] + interval).timestamp())
    if (
        ready.empty
        or end - int(bars.date.iloc[ready.index[0]].timestamp())
        <= hours * 3600 + interval.total_seconds()
    ):
        return unavailable("高周期趋势预热后没有足够的完整交易观察窗口。")
    start = int(bars.date.iloc[ready.index[0]].timestamp())
    market = SimpleNamespace(candles=bars, funding=pd.Series(dtype=float))
    prepared = prepare_from_frame(market, ctx.symbol, ctx.timeframe, "trend", frame, hours, 2.5)
    params = CandidateParams()
    result = replay_candidates([prepared], start, end, ctx.cost_tier, params=params)
    # The signal tape carries the posted limit separately from the potentially
    # improved opening fill. This is the original price, not a fitted candle label.
    entry_limits = {
        (sig[0], "long" if sig[2] > 0 else "short"): float(sig[3]) for sig in prepared.signals
    }
    return _chart_result(result, params, ctx.timeframe, assumptions, entry_limits=entry_limits)


def _chart_result(result, params, timeframe, assumptions, *, entry_limits=None):
    labels = {"stop": "止损", "trail": "跟踪止损", "opposite": "趋势退出", "time_limit": "超时平仓"}

    trades = []
    for row in result["trades"]:
        stop = row["initial_stop"]
        entry = row["entry_price"]
        direction = 1 if row["side"] == "long" else -1
        trades.append(
            dict(
                id=f"trend:{row['entry_time']}",
                side=row["side"],
                entry_time=row["entry_time"],
                exit_time=row["exit_time"],
                entry_price=entry,
                entry_order_type="limit",
                **(
                    {"entry_limit_price": entry_limits[(row["entry_time"], row["side"])]}
                    if entry_limits is not None and (row["entry_time"], row["side"]) in entry_limits
                    else {}
                ),
                exit_order_type="market",
                exit_price=row["exit_price"],  # quantity-weighted; actual exit marker is separate
                stop_price=stop,
                target_price=entry + direction * abs(entry - stop) * params.tp_r,
                exit_reason=labels[row["exit_reason"]],
                pnl_pct=float(100 * row["net"] / row["notional"]),
                wallet_pct=float(100 * row["net"] / 1000),
            )
        )

    overlay = trade_overlay(
        trades,
        title="趋势突破 · K线模拟",
        assumptions=assumptions,
        message="" if trades else "本窗口没有符合全部入场和成交条件的已平仓交易。",
    )
    equity = result["equity"]
    summary = overlay["drawer"]["summary"]
    summary["net_pct"] = float(100 * (equity.iat[-1] / equity.iat[0] - 1))
    summary["max_drawdown_pct"] = float(100 * (1 - equity / equity.cummax()).max())

    # Mark actual fill prices. An intrabar fill has conservative end-of-candle
    # simulated time, but the chart coordinates must use the containing bar open.
    step = SECONDS[timeframe]
    rows = {trade["id"]: row for trade, row in zip(trades, result["trades"], strict=True)}
    for marker in list(overlay["markers"]):
        if marker["kind"] != "exit":
            continue
        row = rows[marker["trade_id"]]
        marker["price"] = row["last_exit_price"]
        marker["time"] = row["exit_time"] // step * step
        if row["partial_time"] is not None:
            # Keep the entry/exit renderer contract, label the distinct half-close.
            overlay["markers"].append(
                dict(
                    id=f"{marker['trade_id']}:partial",
                    trade_id=marker["trade_id"],
                    kind="exit",
                    side=row["side"],
                    label="半仓止盈",
                    control="trades",
                    time=row["partial_time"] // step * step,
                    price=row["partial_price"],
                    **transaction_fields(
                        row["side"], "exit", order_type="limit", limit_price=row["partial_price"]
                    ),
                )
            )
    for line in overlay["lines"]:
        row = rows[line["trade_id"]]
        line["end_time"] = row["exit_time"] // step * step
        if line["id"].endswith(":path"):
            line["end_price"] = row["last_exit_price"]
    return overlay
