"""Research inputs and reporting for the shared 5m replay engine."""

import numpy as np
import pandas as pd

from freqtrade.strategy.swing_5m import HORIZON, STEP, entries, exits, indicators
from freqtrade.strategy.swing_5m_core import (
    COSTS,
    MAX_OPEN,
    STEP_SECONDS,
    WALLET,
    Path,
    Signal,
    limit_outcome,
    portfolio,
)
from scripts.swing_study.history import resample
from scripts.swing_study.inputs import contract
from scripts.swing_study.replay import entry_volatility, performance


__all__ = [
    "COSTS",
    "MAX_OPEN",
    "WALLET",
    "Path",
    "Signal",
    "eligible",
    "limit_outcome",
    "portfolio",
    "prepare_5m",
    "stats",
]


def prepare_5m(market, coin, rules, *, slope_threshold=0.25):
    bars = market.candles
    hourly = resample(bars, "1h")
    frame = exits(
        entries(
            indicators(bars, hourly, bars.date.iloc[-1] + STEP),
            rules,
            slope_threshold=slope_threshold,
        )
    )
    buckets = entry_volatility(bars, STEP_SECONDS).vol_bucket.to_numpy()
    dates = pd.DatetimeIndex(frame.date).as_unit("s").asi8
    signals = []
    pair = contract(coin)
    for j in np.flatnonzero(frame.enter_long | frame.enter_short):
        i = int(j) + 1
        if i + HORIZON >= len(frame):
            continue
        signals.append(
            Signal(
                pair,
                i,
                int(dates[i]),
                bool(frame.enter_short.iat[j]),
                frame.enter_tag.iat[j].split("_")[0],
                float(frame.entry_atr.iat[j]),
                str(buckets[j]),
                float(frame.expected_move_pct.iat[j]),
            )
        )
    path = Path(
        *(
            frame[k].to_numpy()
            for k in ("open", "high", "low", "close", "volume", "exit_long", "exit_short")
        ),
        market.funding.index.as_unit("s").asi8,
        np.r_[0.0, market.funding.to_numpy().cumsum()],
    )
    return path, signals


def eligible(signals, start, end):
    """The maximum label horizon, even for an early exit, must precede the split."""
    left, right = int(start.timestamp()), int(end.timestamp())
    return [s for s in signals if left <= s.entry_time and s.label_at < right]


def stats(rows):
    result = performance(pd.DataFrame(rows))
    dd = result["drawdown"]
    result["net_drawdown"] = result["net"] / dd if dd else None
    return result
