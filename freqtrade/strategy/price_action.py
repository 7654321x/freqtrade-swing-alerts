"""Price action alerts. A signal is dated at the bar that made it knowable."""

import numpy as np
import pandas as pd
from pandas import DataFrame, Series


BAR = pd.Timedelta(hours=4)
LOOKBACK = 12
QUIET_BARS = 3
# One extra bar for the two-candle pattern. Quiet bars use raw, not emitted, events
# so rolling a fixed-size exchange window forward cannot change an old signal.
WARMUP = LOOKBACK + 1 + QUIET_BARS


def _reversals(
    high: Series, low: Series, opening: Series, close: Series, unit: Series
) -> tuple[Series, Series, Series]:
    """Detect tops. Reflect OHLC around zero to apply the identical rule to bottoms."""
    level = high.shift().rolling(LOOKBACK).max()
    floor = low.shift().rolling(LOOKBACK).min()
    broke = (high > level) & (low >= floor)
    spread = high - low
    active = (unit > 0) & (spread >= unit * 0.65)
    wick = high - np.maximum(opening, close)
    sweep = (
        broke
        & (close < level)
        & (close <= low + spread * 0.40)
        & ((wick >= spread * 0.25) | (opening - close >= spread * 0.50))
    )
    turn = (
        broke.shift(fill_value=False)
        & (high <= high.shift())
        & (close < low.shift())
        & (close < level.shift())
        & (close < opening)
    )
    raw = active & (sweep | turn)
    emit = raw & raw.shift().rolling(QUIET_BARS).max().eq(0)
    return emit, sweep, level


def price_action_4h(candles: DataFrame, *, as_of: pd.Timestamp) -> DataFrame:
    """Return only alerts on closed UTC 4h bars, retaining the source index and open date.

    Input is Freqtrade OHLCV with timezone-aware opening dates. Price is the signal
    close, not the extreme. No candle following the signal participates in a decision.
    The deep flag selects a subset after the original cooldown, on the same close.
    """
    return _patterns(candles, last_open=as_of - BAR)


def price_action_snapshot(
    candles: DataFrame, *, as_of: pd.Timestamp, interval: pd.Timedelta = BAR
) -> tuple[DataFrame, DataFrame]:
    """Split a live snapshot into confirmed alerts and the one mutable, open-bar candidate.

    The caller supplies the actual in-progress OHLC, never future completed OHLC.
    The candidate is for display only and must not enter replay or notification history.
    """
    events = _patterns(candles, last_open=as_of, interval=interval)
    closed = events.closed_at <= as_of
    return events.loc[closed], events.loc[~closed]


def validated_bars(
    candles: DataFrame, *, last_open: pd.Timestamp, interval: pd.Timedelta = BAR
) -> DataFrame:
    """Use identical price and time checks for the independent chart indicators."""
    if last_open.tzinfo is None or candles["date"].dt.tz is None:
        raise ValueError("Expected timezone-aware timestamps")
    bars = candles.loc[candles["date"] <= last_open]
    date = bars["date"].dt.tz_convert("UTC")
    if (
        not date.is_monotonic_increasing
        or date.duplicated().any()
        or not date.eq(date.dt.floor(interval)).all()
    ):
        raise ValueError(f"Expected ordered, unique UTC candle opens aligned to {interval}")
    o, h, low, c = (bars[key] for key in ("open", "high", "low", "close"))
    if (
        not np.isfinite(bars[["open", "high", "low", "close"]]).all().all()
        or (low <= 0).any()
        or (low > np.minimum(o, c)).any()
        or (h < np.maximum(o, c)).any()
    ):
        raise ValueError("Invalid OHLC prices")

    return bars


def _patterns(
    candles: DataFrame, *, last_open: pd.Timestamp, interval: pd.Timedelta = BAR
) -> DataFrame:
    bars = validated_bars(candles, last_open=last_open, interval=interval)
    date = bars["date"].dt.tz_convert("UTC")
    o, h, low, c = (bars[key] for key in ("open", "high", "low", "close"))
    unit = (h - low).shift().rolling(LOOKBACK).mean()
    top, top_sweep, resistance = _reversals(h, low, o, c, unit)
    bottom, bottom_sweep, support = _reversals(-low, -h, -o, -c, unit)
    # Require the whole finite dependency window. Never infer a pattern across a gap.
    continuous = date.diff(WARMUP).eq(WARMUP * interval)
    selected = continuous & (top ^ bottom) & ~((h > resistance) & (low < -support))
    sweep = (top & top_sweep) | (bottom & bottom_sweep)
    level = resistance.where(sweep, resistance.shift()).where(
        top, -support.where(sweep, support.shift())
    )
    extreme = h.where(sweep, h.shift()).where(top, low.where(sweep, low.shift()))
    return DataFrame(
        {
            "date": date,
            "closed_at": date + interval,
            "side": np.where(top, "top", "bottom"),
            "pattern": np.where(sweep, "sweep", "turn"),
            "price": c,
            "reference": level,
            "extreme": extreme,
            "unit": unit,
            "deep": (extreme - c).abs() >= unit,
        },
        index=bars.index,
    ).loc[selected]
