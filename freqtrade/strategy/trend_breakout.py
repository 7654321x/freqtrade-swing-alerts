"""Fixed, causal trend-breakout candidate. No live strategy or orders.

The 1h and 4h trends must agree; 1h decisions additionally require a daily trend.
Breakout, relative volume and range expansion are evaluated at the signal close.
All price/volume references exclude the signal candle. Previous completed channel
width is a conservative opportunity proxy, not a predicted future return.
"""

import numpy as np
import pandas as pd
import talib

from freqtrade.strategy.chan_structure import SECONDS


TREND_HORIZON_HOURS = {"15m": 24, "1h": 48}


def _complete_bars(bars, source_tf, target_tf):
    source, target = SECONDS[source_tf], SECONDS[target_tf]
    if target < source or target % source:
        raise ValueError("Incompatible trend timeframe")
    bars = bars.copy()
    bars["date"] = bars.date.dt.tz_convert("UTC")
    if target == source:
        return bars.reset_index(drop=True)
    grouped = bars.set_index("date").resample(pd.Timedelta(seconds=target))
    frame = grouped.agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    # A partial first or last bucket is not a closed higher candle.
    return frame.loc[grouped.size().eq(target // source)].reset_index()


def _atr(bars):
    return pd.Series(
        talib.ATR(
            bars.high.to_numpy(dtype=float),
            bars.low.to_numpy(dtype=float),
            bars.close.to_numpy(dtype=float),
            timeperiod=14,
        ),
        index=bars.index,
    )


def _ema(bars, period):
    return pd.Series(
        talib.EMA(bars.close.to_numpy(dtype=float), timeperiod=period), index=bars.index
    )


def _trend(bars, scale):
    # Both lookback and threshold participate in fixed +/-20% robustness perturbations.
    slow = _ema(bars, round(50 * scale))
    fast = _ema(bars, 20)
    slope = slow.diff(3) / _atr(bars).replace(0, np.nan)
    direction = pd.Series(np.nan, index=bars.index)
    measurable = slope.notna() & fast.notna()
    direction.loc[measurable] = 0
    direction.loc[measurable & fast.gt(slow) & slope.gt(0.10 * scale)] = 1
    direction.loc[measurable & fast.lt(slow) & slope.lt(-0.10 * scale)] = -1
    return direction


def _closed_trend(frame, bars, timeframe, target_tf, scale):
    length = pd.Timedelta(seconds=SECONDS[target_tf])
    close = frame.date + pd.Timedelta(seconds=SECONDS[timeframe])
    # Exact timestamp of the most recent completed higher bar; no stale forward-fill.
    keyed = pd.Series(_trend(bars, scale).to_numpy(), index=bars.date + length)
    return pd.Series(
        keyed.reindex(pd.DatetimeIndex(close.dt.floor(length))).to_numpy(), index=frame.index
    )


def trend_frame(bars, timeframe, *, source_tf="5m", hourly=None, daily=None, trend_scale=1.0):
    """Input contains only observed closed source candles. Output date = bar open."""
    if timeframe not in TREND_HORIZON_HOURS or not np.isfinite(trend_scale) or trend_scale <= 0:
        raise ValueError("Invalid trend strategy parameters")
    frame = _complete_bars(bars, source_tf, timeframe)
    hours = _complete_bars(bars, source_tf, "1h") if hourly is None else hourly
    four_hours = _complete_bars(hours, "1h", "4h")
    direction_h = _closed_trend(frame, hours, timeframe, "1h", trend_scale)
    direction_4h = _closed_trend(frame, four_hours, timeframe, "4h", trend_scale)
    ready = direction_h.notna() & direction_4h.notna()
    aligned_long = direction_h.eq(1) & direction_4h.eq(1)
    aligned_short = direction_h.eq(-1) & direction_4h.eq(-1)
    if timeframe == "1h":
        days = _complete_bars(hours, "1h", "1d") if daily is None else daily
        direction_d = _closed_trend(frame, days, timeframe, "1d", trend_scale)
        ready &= direction_d.notna()
        aligned_long &= direction_d.eq(1)
        aligned_short &= direction_d.eq(-1)

    atr = _atr(frame)
    tr = pd.Series(
        talib.TRANGE(
            frame.high.to_numpy(dtype=float),
            frame.low.to_numpy(dtype=float),
            frame.close.to_numpy(dtype=float),
        ),
        index=frame.index,
    )
    prior_high = frame.high.shift().rolling(20).max()
    prior_low = frame.low.shift().rolling(20).min()
    prior_volume = frame.volume.shift().rolling(20).mean()
    expanding = frame.volume.gt(1.5 * prior_volume) & tr.gt(atr.shift())
    valid = ready & atr.gt(0) & prior_volume.gt(0) & expanding
    frame["trend_ready"] = ready
    frame["entry_atr"] = atr
    frame["expected_move_pct"] = (prior_high - prior_low) / frame.close
    frame["enter_long"] = valid & aligned_long & frame.close.gt(prior_high)
    frame["enter_short"] = valid & aligned_short & frame.close.lt(prior_low)
    frame["enter_tag"] = np.where(
        frame.enter_long, "breakout_long", np.where(frame.enter_short, "breakout_short", "")
    )
    frame["vol_bucket"] = "range_expansion"
    ema20 = _ema(frame, 20)
    frame["exit_long"] = frame.close.lt(ema20) | direction_4h.eq(-1)
    frame["exit_short"] = frame.close.gt(ema20) | direction_4h.eq(1)
    return frame


def prepare_trend(market, pair, timeframe, *, trend_scale=1.0):
    """Historical research adapter using the shared five-minute execution tape."""
    from freqtrade.strategy.swing_candidates import prepare_from_frame

    return prepare_from_frame(
        market,
        pair,
        timeframe,
        "trend",
        trend_frame(market.candles, timeframe, trend_scale=trend_scale),
        TREND_HORIZON_HOURS[timeframe],
        2.5,
    )
