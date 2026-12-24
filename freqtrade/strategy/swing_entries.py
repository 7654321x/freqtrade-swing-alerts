"""Shared closed-bar rules for the paper strategy and read-only chart signals."""

import numpy as np
import pandas as pd
from pandas import DataFrame, Series

from freqtrade.strategy.price_action import BAR, WARMUP


FOLLOW_BARS = 3


def mark_swings(
    frame: DataFrame, events: DataFrame, as_of: pd.Timestamp, interval: pd.Timedelta = BAR
) -> DataFrame:
    deep = events.loc[events.deep & (events.closed_at <= as_of)]
    frame["swing_top"] = frame.index.isin(deep.index[deep.side == "top"])
    frame["swing_bottom"] = frame.index.isin(deep.index[deep.side == "bottom"])
    frame["swing_turn"] = frame.index.isin(deep.index[deep.pattern == "turn"])
    frame["swing_extreme"] = deep.extreme.reindex(frame.index)
    frame["swing_closed"] = frame.date + interval <= as_of
    return frame


def follow_offsets(frame: DataFrame, *, short: bool, interval: pd.Timedelta = BAR) -> Series:
    """Return the distance to the setup at its first valid break, otherwise zero."""
    fresh = frame.swing_bottom | frame.swing_top
    valid = frame.swing_closed & (frame.volume > 0) & frame.date.diff().eq(interval)
    waiting = frame.swing_top if short else frame.swing_bottom
    boundary = frame.low if short else frame.high
    offsets = pd.Series(0, index=frame.index)
    for offset in range(1, FOLLOW_BARS + 1):
        waiting = waiting.shift(fill_value=False) & ~fresh & valid
        level = boundary.shift(offset)
        extreme = frame.swing_extreme.shift(offset)
        if short:
            follows, invalid = frame.close < level, frame.close > extreme
        else:
            follows, invalid = frame.close > level, frame.close < extreme
        offsets.loc[waiting & follows] = offset
        waiting &= ~(follows | invalid)
    return offsets


def short_skip_reasons(frame: DataFrame, follow: Series) -> Series:
    # The actual peak precedes a turn by one bar, including an equal-high retest.
    higher = frame.high.diff().gt(0) & frame.low.diff().gt(0)
    rising = higher.shift(1, fill_value=False) & higher.shift(2, fill_value=False)
    rising = rising.where(~frame.swing_turn, rising.shift(1, fill_value=False))
    valid = frame.volume.gt(0) & frame.swing_closed
    complete = valid.rolling(WARMUP + 1).sum().eq(WARMUP + 1)
    reason = pd.Series("", index=frame.index, dtype="object")
    reason.loc[rising] = "rising_highs_lows"
    reason.loc[~complete] = "missing_volume"
    reason = reason.where(frame.swing_top).ffill(limit=FOLLOW_BARS)
    return reason.where(follow, "")


def top_short_events(
    bars: DataFrame,
    events: DataFrame,
    *,
    as_of: pd.Timestamp,
    interval: pd.Timedelta,
    latest_only: bool = False,
) -> list[dict]:
    """Keep the trigger, original peak and setup separate. Never modify the bot's cached data."""
    frame = mark_swings(
        bars[["date", "high", "low", "close", "volume"]].copy(), events, as_of, interval
    )
    offsets = follow_offsets(frame, short=True, interval=interval)
    follow = offsets.gt(0)
    allowed = follow & short_skip_reasons(frame, follow).eq("")
    result = []
    selected = np.flatnonzero(allowed)
    for i in selected[-1:] if latest_only else selected:
        delay = int(offsets.iat[i])
        origin = i - delay
        turn = bool(frame.swing_turn.iat[origin])
        result.append(
            {
                "stage": "short",
                "side": "top",
                "time": int(frame.date.iat[i].timestamp()),
                "closed_at": int((frame.date.iat[i] + interval).timestamp()),
                "price": float(frame.close.iat[i]),
                "pivot_time": int(frame.date.iat[origin - int(turn)].timestamp()),
                "extreme": float(frame.swing_extreme.iat[origin]),
                "setup_time": int(frame.date.iat[origin].timestamp()),
                "level": float(frame.low.iat[origin]),
                "delay_bars": delay,
                "pattern": "turn" if turn else "sweep",
            }
        )
    return result
