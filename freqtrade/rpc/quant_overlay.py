"""Single-market, public-candle replay using the study's fills and portfolio clock."""

import numpy as np

from freqtrade.strategy.swing_5m import HOUR, STEP, Rules, entries, exits, indicators, levels
from freqtrade.strategy.swing_5m_core import (
    COSTS,
    NOTIONAL,
    WALLET,
    CostTier,
    Path,
    Signal,
    portfolio,
)


REASONS = {
    "high_vol": "1H高波动",
    "trend_veto": "1H逆大势",
    "not_ready": "数据未就绪",
    "cooldown": "止损冷却中",
    "same_side": "同向满仓",
    "daily_limit": "单日熔断",
    "unfilled": "限价未成交",
    "pair_busy": "已有持仓或挂单",
    "capacity": "仓位或资金不足",
}
EXITS = {
    "target": "止盈",
    "breakeven": "保本",
    "stop": "止损",
    "opposite_deep": "反向平",
    "time_4h": "4h超时",
}


def build_quant_5m_overlay(bars_5m, bars_1h, as_of, rules=None, *, cost_tier: CostTier = "mixed"):
    if cost_tier not in COSTS:
        raise ValueError(f"Unknown cost tier: {cost_tier!r}")
    cost = COSTS[cost_tier]
    rules = rules or Rules()
    bars = bars_5m.loc[bars_5m.date + STEP <= as_of].reset_index(drop=True)
    hourly = bars_1h.loc[bars_1h.date + HOUR <= as_of].reset_index(drop=True)
    if bars.empty or not bars.date.diff().iloc[1:].eq(STEP).all():
        return {"supported": False, "message": "5m 已收盘行情不足或不连续"}
    frame = indicators(bars, hourly, as_of)
    candidates, vetoed = [], []
    reasons = {**REASONS, "low_space": f"空间不足{rules.min_space * 100:g}%"}

    def veto(j, side, codes, **order):
        bar = bars.iloc[j]
        vetoed.append(
            dict(
                time=int(bar.date.timestamp()),
                side=side,
                price=float(bar.low if side == "long" else bar.high),
                codes=codes,
                label=" / ".join(reasons[c] for c in codes),
                **order,
            )
        )

    def audit(j, side, codes):
        if codes:
            veto(j, side, codes)
        elif j + 1 < len(bars):
            candidates.append((j, side))

    exits(entries(frame, rules, audit=audit))
    signals = [
        Signal(
            "chart",
            j + 1,
            int(bars.date.iat[j + 1].timestamp()),
            side == "short",
            frame.enter_tag.iat[j].split("_")[0],
            float(frame.entry_atr.iat[j]),
            "chart",
            float(frame[side + "_space"].iat[j]),
        )
        for j, side in sorted(candidates)
    ]
    # Public OHLCV has no funding series. Keep study fees, slippage and sizing.
    path = Path(
        *(
            frame[k].to_numpy()
            for k in ("open", "high", "low", "close", "volume", "exit_long", "exit_short")
        ),
        np.array([], dtype=np.int64),
        np.zeros(1),
    )

    def submitted_limit(signal):
        # The frozen Swing5mPaper custom_entry_price takes the better same-side
        # quote or previous close. The replay's quote proxy is the next open.
        closed_price = path.close[signal.index - 1]
        quote = path.opening[signal.index]
        return float(max(quote, closed_price) if signal.short else min(quote, closed_price))

    def skipped(signal, reason):
        # Portfolio vetoes belong to the signal candle. Only "unfilled" represents
        # an actually modeled limit attempt; other filters never submit an order.
        order = (
            dict(order_type="limit", limit_price=submitted_limit(signal))
            if reason == "unfilled"
            else {}
        )
        veto(signal.index - 1, "short" if signal.short else "long", [reason], **order)

    records, _ = portfolio(signals, {"chart": path}, cost, rules, on_skip=skipped)
    limits = {
        (signal.entry_time, "short" if signal.short else "long"): submitted_limit(signal)
        for signal in signals
    }
    trades = []
    for row in records:
        _, _, neutral, _ = levels(
            row["entry_price"], row["entry_atr"], row["side"] == "short", cost[0], cost[0]
        )
        trades.append(
            dict(
                id=str(row["entry_time"]),
                side=row["side"],
                pattern=row["pattern"],
                entry_time=row["entry_time"],
                entry_price=row["entry_price"],
                entry_order_type="limit",
                entry_limit_price=limits[(row["entry_time"], row["side"])],
                exit_time=row["exit_time"],
                exit_price=row["exit_price"],
                exit_reason=EXITS[row["exit_reason"]],
                exit_order_type="market",
                pnl_pct=100 * row["net"] / NOTIONAL,
                wallet_pct=100 * row["net"] / WALLET,
                stop_price=row["initial_stop"],
                breakeven_price=neutral,
                target_price=row["target"],
            )
        )
    count = len(trades)
    return dict(
        supported=True,
        trades=trades,
        vetoed=sorted(vetoed, key=lambda v: v["time"]),
        stats=dict(
            count=count,
            win_rate=100 * sum(t["pnl_pct"] > 0 for t in trades) / count if count else None,
            net_pct=sum(t["wallet_pct"] for t in trades),
        ),
    )
