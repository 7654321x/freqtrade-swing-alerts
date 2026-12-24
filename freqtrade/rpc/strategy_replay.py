# Display strings intentionally use full-width Chinese punctuation.
# ruff: noqa: RUF001
"""Read-only chart adapters. An OHLC simulation is not an exchange or native bot result."""

from datetime import timedelta
from math import isfinite
from numbers import Real
from types import SimpleNamespace

import pandas as pd
from pydantic import ValidationError

from freqtrade.rpc.api_server.rule_backtest import BEIJING, RuleRequest
from freqtrade.strategy.chan_structure import SECONDS
from freqtrade.strategy.swing_5m_core import COSTS, NOTIONAL, WALLET
from freqtrade.strategy.swing_entries import mark_swings
from user_data.strategies.RuleBacktestStrategy import RuleBacktestStrategy
from user_data.strategies.Swing4hPaper import Swing4hPaper


def transaction_fields(side, kind, *, order_type=None, limit_price=None):
    """Display metadata for simulated transactions, not exchange order claims.

    The original side is the position direction. A close (including a partial
    close) executes in the opposite direction. Pre-trade vetoes remain vetoes
    rather than submitted orders. Unknown order types/prices are not inferred.
    """
    if side not in ("long", "short") or kind not in ("entry", "exit", "veto"):
        raise ValueError("Unknown transaction direction")
    buying = (side == "short") if kind == "exit" else (side == "long")
    out = dict(
        order_side="buy" if buying else "sell",
        order_status="vetoed" if kind == "veto" else "filled",
    )
    if order_type in ("limit", "market"):
        out["order_type"] = order_type
        if (
            order_type == "limit"
            and isinstance(limit_price, Real)
            and not isinstance(limit_price, bool)
            and isfinite(limit_price)
            and limit_price > 0
        ):
            out["limit_price"] = float(limit_price)
    return out


def trade_overlay(trades, vetoed=(), *, title, assumptions, message="", available=True):
    markers, lines = [], []
    for trade in trades:
        trade_id, side = trade["id"], trade["side"]
        for kind in ("entry", "exit"):
            label = (
                ("开多" if side == "long" else "开空") if kind == "entry" else trade["exit_reason"]
            )
            markers.append(
                dict(
                    id=f"{trade_id}:{kind}",
                    trade_id=trade_id,
                    kind=kind,
                    side=side,
                    label=label,
                    control="trades",
                    time=trade[kind + "_time"],
                    price=trade[kind + "_price"],
                    **transaction_fields(
                        side,
                        kind,
                        order_type=trade.get(kind + "_order_type"),
                        limit_price=trade.get(kind + "_limit_price"),
                    ),
                )
            )
        lines.append(
            dict(
                id=f"{trade_id}:path",
                trade_id=trade_id,
                control="trades",
                dash=True,
                color="#008c76" if trade["pnl_pct"] >= 0 else "#c43850",
                start_time=trade["entry_time"],
                end_time=trade["exit_time"],
                start_price=trade["entry_price"],
                end_price=trade["exit_price"],
            )
        )
        for field, label, color in (
            ("stop_price", "止损", "#c43850"),
            ("target_price", "止盈", "#008c76"),
            ("breakeven_price", "保本", "#778493"),
        ):
            price = trade.get(field)
            if price is not None:
                lines.append(
                    dict(
                        id=f"{trade_id}:{field}",
                        trade_id=trade_id,
                        label=label,
                        color=color,
                        start_time=trade["entry_time"],
                        end_time=trade["exit_time"],
                        start_price=price,
                        end_price=price,
                        control="tradeLevels",
                        selected_only=True,
                    )
                )
    for i, event in enumerate(vetoed):
        markers.append(
            dict(
                id=f"veto:{i}:{event['time']}",
                kind="veto",
                control="vetoed",
                **{k: event[k] for k in ("time", "price", "label", "side")},
                **transaction_fields(
                    event["side"],
                    "veto",
                    order_type=event.get("order_type"),
                    limit_price=event.get("limit_price"),
                ),
            )
        )
    equity = peak = 100.0
    drawdown = 0.0
    for t in sorted(trades, key=lambda t: t["exit_time"]):
        equity += t["wallet_pct"]
        peak = max(peak, equity)
        drawdown = max(drawdown, (peak - equity) / peak * 100)
    count = len(trades)
    summary = dict(
        trades=count if available else None,
        win_pct=100 * sum(t["pnl_pct"] > 0 for t in trades) / count
        if available and count
        else None,
        net_pct=equity - 100 if available else None,
        max_drawdown_pct=drawdown if available else None,
    )
    return dict(
        markers=markers,
        lines=lines,
        drawer=dict(
            title=title, message=message, assumptions=assumptions, summary=summary, trades=trades
        ),
    )


def _closed_replay(
    frame, *, wallet, stake, stop, roi, fee, slippage, first, interval, timed_exit=None
):
    """Single-position, fixed-stake bar replay; use only completed candles and prior signals.

    Previous-bar decisions execute at the next opening, then intrabar price thresholds
    are evaluated conservatively. No assertion of native fill, cross-market capacity,
    borrowed funding, mark-to-market DD or queue priority. An unobservable position
    terminates replay, because later trades would assume unknown balance and capacity.
    Return completed trades and an explicit interruption reason (empty when none).
    """
    cols = ["enter_long", "enter_short", "exit_long", "exit_short"]
    signal = frame.reindex(columns=cols).eq(1).to_numpy()
    times = pd.DatetimeIndex(frame["date"]).as_unit("s").asi8
    prices = frame[["open", "high", "low", "volume"]].to_numpy()
    trades = []
    position = None
    balance = wallet
    for j in range(max(1, first), len(frame)):
        entry_long, entry_short, exit_long, exit_short = signal[j - 1]
        open_, high, low, volume = prices[j]
        ts = int(times[j])
        contiguous = ts - times[j - 1] == interval
        positive_volume = volume > 0 and prices[j - 1, -1] > 0
        if not contiguous or not positive_volume:
            if position is not None:
                at = pd.Timestamp(ts, unit="s", tz="UTC").strftime("%Y-%m-%d %H:%M UTC")
                return trades, f"{at} 遇到持仓期间的行情断档或零成交量，无法确认退出。"
            continue  # Do not enter off a stale signal or an unobservable fill.
        if position is None:
            # A conflicting entry/exit on the same side is not an entry.
            if (
                entry_long == entry_short
                or (exit_short if entry_short else exit_long)
                or balance < stake
            ):
                continue
            short = bool(entry_short)
            sign = -1 if short else 1
            position = dict(
                id=str(ts),
                side="short" if short else "long",
                entry_time=ts,
                entry_price=float(open_),
                entry_order_type="market",  # this adapter executes at the next open
                stop_price=float(open_ * (1 - sign * stop)),
                target_price=float(open_ * (1 + sign * roi)) if roi else None,
            )
        sign = -1 if position["side"] == "short" else 1
        price = position["entry_price"]
        protective, target = position["stop_price"], position["target_price"]
        new = ts == position["entry_time"]
        adverse, favorable = (high, low) if sign < 0 else (low, high)
        expire = timed_exit and not new and timed_exit(position, ts, float(open_))
        if sign * (open_ - protective) <= 0:
            rate, reason = open_, "跳空止损"
        elif target is not None and sign * (open_ - target) >= 0:
            rate, reason = target, "止盈"
        elif not new and ((exit_short if sign < 0 else exit_long) or expire):
            rate, reason = (
                open_,
                "信号平仓" if (exit_short if sign < 0 else exit_long) else "超时平仓",
            )
        elif sign * (adverse - protective) <= 0:
            rate, reason = protective, "止损"
        elif target is not None and sign * (favorable - target) >= 0:
            rate, reason = target, "止盈"
        else:
            continue
        net = stake / price * (sign * (rate - price) - (price + rate) * (fee + slippage))
        trades.append(
            dict(
                **position,
                exit_time=ts,
                exit_price=float(rate),
                exit_reason=reason,
                # Stops/gaps/signal-time exits use market-style prices. A ROI trigger
                # alone is not evidence that a limit order was posted.
                **({"exit_order_type": "market"} if reason != "止盈" else {}),
                pnl_pct=float(100 * net / stake),
                wallet_pct=float(100 * net / wallet),
            )
        )
        balance += net
        position = None
    return trades, ""


def paper_4h_overlay(ctx):
    # Exact paper strategy (not the separate top-short variant): deep follow-through
    # entries and opposite-deep exits, using the same closed price_action events.
    strategy = Swing4hPaper({"dry_run": True, "timeframe": "4h"})
    frame = mark_swings(ctx.bars.copy(), ctx.signals, ctx.as_of)
    frame = strategy.populate_exit_trend(strategy.populate_entry_trend(frame, {}), {})
    frame = frame.loc[frame.swing_closed]
    fee, slippage = COSTS[ctx.cost_tier]

    def timed_exit(position, now, rate):
        opened = SimpleNamespace(
            open_date_utc=pd.Timestamp(position["entry_time"], unit="s", tz="UTC")
        )
        return strategy.custom_exit(
            ctx.symbol, opened, pd.Timestamp(now, unit="s", tz="UTC"), rate, 0.0
        )

    out, interruption = _closed_replay(
        frame,
        wallet=WALLET,
        stake=NOTIONAL,
        stop=abs(strategy.stoploss),
        roi=strategy.minimal_roi["0"],
        fee=fee,
        slippage=slippage,
        first=strategy.startup_candle_count + 1,
        interval=SECONDS[ctx.timeframe],
        timed_exit=timed_exit,
    )
    ready = len(frame) > strategy.startup_candle_count + 1
    return trade_overlay(
        out,
        title="4H 深度波段 · K线模拟",
        available=ready and not interruption,
        message=interruption + "仅列中断前已平仓交易，不报告全窗口绩效。"
        if interruption
        else ("已收盘K线未达到4H策略的预热长度。" if not ready else ""),
        assumptions=(
            "使用 Swing4hPaper 入场/离场信号，下一根开盘；"
            f"单合约、1倍、固定仓位 {NOTIONAL:g} / 初始资金 {WALLET:g}；"
            f"{ctx.cost_tier} 成本档、默认固定止损止盈和24小时退出，不启用可选ATR风控。"
            "同根双触先止损；不含资金费、未平仓收益。回撤仅按平仓权益计算。"
            "非 Freqtrade 原生撮合或实盘。"
        ),
    )


def rule_overlay(ctx):
    def empty(reason):
        return trade_overlay([], title="规则回测", assumptions="", message=reason, available=False)

    rules = ctx.rule_request()
    if not rules:
        return empty("未提供有效规则配置（rule_request）；本页不会生成默认交易。")
    try:
        req = RuleRequest.model_validate(rules)
    except ValidationError:
        return empty("规则配置无效：请核对已有规则的条件、周期和回测区间。")
    pair = ctx.symbol.removesuffix("USDT") + "/USDT:USDT"
    if req.strategy != "rules" or req.pair != pair or req.timeframe != ctx.timeframe:
        return empty("规则配置未匹配当前合约和周期。")
    start = pd.Timestamp(req.start, tz=BEIJING)
    end = pd.Timestamp(req.end + timedelta(days=1), tz=BEIJING)
    interval = pd.Timedelta(seconds=SECONDS[ctx.timeframe])
    frame = ctx.bars.loc[
        (ctx.bars.date + interval <= ctx.as_of) & (ctx.bars.date + interval <= end)
    ].copy()
    # Indicator initialization may use bars before the configured start.
    first = max(RuleBacktestStrategy.startup_candle_count, int(frame.date.searchsorted(start)))
    if first + 1 >= len(frame):
        return empty("当前K线窗口未覆盖可复盘区间或缺少规则策略所需的预热行情。")
    strategy = RuleBacktestStrategy(dict(trading_mode="futures", rule_request=req.model_dump()))
    frame = strategy.populate_indicators(frame, {})
    frame = strategy.populate_exit_trend(strategy.populate_entry_trend(frame, {}), {})
    trades, interruption = _closed_replay(
        frame,
        wallet=req.wallet,
        stake=req.stake,
        stop=abs(strategy.stoploss),
        roi=strategy.minimal_roi.get("0"),
        fee=req.fee_pct / 100,
        slippage=0.0,
        first=first + 1,
        interval=SECONDS[ctx.timeframe],
    )
    return trade_overlay(
        trades,
        title="规则回测 · K线模拟",
        available=not interruption,
        message=interruption + "仅列中断前已平仓交易，不报告全窗口绩效。" if interruption else "",
        assumptions=(
            "当前窗口与规则日期交集；使用 RuleBacktestStrategy 信号与配置仓位、止损止盈；"
            f"单边费率 {req.fee_pct:g}%。"
            "次根开盘、单仓、1倍；同根双触先止损；未计滑点、资金费和未平仓收益。回撤仅按平仓权益。非原生撮合/实盘。"
        ),
    )
