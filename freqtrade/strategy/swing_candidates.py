"""Closed-bar, opt-in research preparation for the reversal and trend portfolios.

The chart can supply coarser execution OHLCV than the historical five-minute tapes.
No order placement, authenticated exchange, or live bot configuration is used.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd
import talib

from freqtrade.strategy.chan_structure import SECONDS
from freqtrade.strategy.price_action import WARMUP, price_action_snapshot, validated_bars
from freqtrade.strategy.swing_5m_core import CandidateParams
from freqtrade.strategy.swing_candidate_replay import replay_candidates
from freqtrade.strategy.swing_entries import follow_offsets, mark_swings
from freqtrade.strategy.swing_factors import closed_atr_series, volatility_regime_filter


__all__ = [
    "CandidateParams",
    "PreparedEngine",
    "prepare_from_frame",
    "prepare_reversal",
    "replay_candidates",
]


@dataclass(eq=False)
class PreparedEngine:
    pair: str
    timeframe: str
    engine: str
    horizon: int
    trail_mult: float
    step: int
    dates: np.ndarray
    opening: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    # Indexed by execution candle OPEN. Only information already closed at that open.
    atr_at_open: np.ndarray
    exit_long: np.ndarray
    exit_short: np.ndarray
    funding: np.ndarray
    signals: list


def _sec(series):
    index = pd.DatetimeIndex(series)
    if index.tz is None:
        raise ValueError("Candidate replay requires timezone-aware dates")
    return index.as_unit("s").asi8


def _funding_tape(rates, dates, step):
    # If no rate history is available for a chart, its caller must label funding omitted.
    funding = np.zeros(len(dates), dtype=float)
    if len(rates):
        ts = _sec(rates.index)
        vals = rates.to_numpy(dtype=float)
        if not np.isfinite(vals).all() or np.any(np.diff(ts) <= 0):
            raise ValueError("Invalid or duplicate funding settlement")
        keep = (ts >= dates[0]) & (ts < dates[-1] + step)
        pos = np.searchsorted(dates, ts[keep])
        if np.any(pos >= len(dates)) or not np.array_equal(dates[pos], ts[keep]):
            raise ValueError("A funding settlement falls inside an unresolved execution candle")
        funding[pos] = vals[keep]
    return funding


def prepare_from_frame(market, pair, timeframe, engine, frame, horizon_hours, trail_mult):
    """Bind closed decisions to the NEXT execution-candle open, never their own OHLCV."""
    bars = market.candles
    dates = _sec(bars.date)
    if len(dates) < 2:
        raise ValueError("At least two execution candles are required")
    step = int(dates[1] - dates[0])
    interval = SECONDS[timeframe]
    if step <= 0 or interval % step or not np.all(np.diff(dates) == step):
        raise ValueError("Incomplete or incompatible execution timeline")
    validated_bars(bars, last_open=bars.date.iloc[-1], interval=pd.Timedelta(seconds=step))
    volume = bars.volume.to_numpy(dtype=float)
    if not np.isfinite(volume).all() or np.any(volume < 0):
        raise ValueError("Invalid execution volume")
    if horizon_hours <= 0 or not np.isfinite(trail_mult) or trail_mult <= 0:
        raise ValueError("Invalid candidate exit policy")
    closed = _sec(frame.date) + interval
    if len(closed) and (np.any(np.diff(closed) != interval) or np.any(closed % interval != 0)):
        raise ValueError("Signal candles must be a consecutive aligned timeline")
    if len(closed) and (closed[-1] > dates[-1] + step or closed[0] < dates[0]):
        raise ValueError("Signal data lies outside the execution tape")
    # A valid current signal candle may close at the very end of the supplied window.
    ixs = np.searchsorted(dates, closed)
    valid = ixs < len(dates)
    rows = np.flatnonzero(valid)
    if not np.array_equal(dates[ixs[valid]], closed[valid]):
        raise ValueError("Signal close not aligned to executable open")
    atr = frame.entry_atr.to_numpy(dtype=float)
    observed = np.searchsorted(closed, dates, side="right") - 1
    current_atr = np.full(len(dates), np.nan)
    seen = observed >= 0
    current_atr[seen] = atr[observed[seen]]
    exits = []
    for field in ("exit_long", "exit_short"):
        result = np.zeros(len(dates), dtype=bool)
        result[ixs[valid]] = frame[field].fillna(False).to_numpy(dtype=bool)[rows]
        exits.append(result)
    funding = _funding_tape(market.funding, dates, step)
    signals = []
    tags = frame.enter_tag.to_numpy()
    buckets = (
        frame.vol_bucket.to_numpy()
        if "vol_bucket" in frame
        else np.full(len(frame), "unspecified", dtype=object)
    )
    long = frame.enter_long.fillna(False).to_numpy(dtype=bool)
    short = frame.enter_short.fillna(False).to_numpy(dtype=bool)
    if np.any(long & short):
        raise ValueError("Ambiguous simultaneous long/short signal")
    for j in np.flatnonzero((long | short) & valid):
        if not np.isfinite(atr[j]) or atr[j] <= 0:
            raise ValueError("Non-positive entry ATR")
        # (when, local execution index, signed direction, quote, ATR, estimated room, tag, regime)
        signals.append(
            (
                int(closed[j]),
                int(ixs[j]),
                -1 if short[j] else 1,
                float(frame.close.iat[j]),
                float(atr[j]),
                float(frame.expected_move_pct.iat[j]),
                str(tags[j]),
                str(buckets[j]),
            )
        )
    return PreparedEngine(
        pair,
        timeframe,
        engine,
        int(horizon_hours * 3600),
        trail_mult,
        step,
        dates,
        *(bars[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close")),
        volume,
        current_atr,
        *exits,
        funding,
        signals,
    )


def _bars(bars, seconds):
    groups = bars.set_index("date").resample(pd.Timedelta(seconds=seconds))
    data = groups.agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    dates = _sec(bars.date)
    step = int(dates[1] - dates[0])
    if seconds % step:
        raise ValueError("Unsupported source cadence")
    return data.loc[groups.size().eq(seconds // step)].reset_index()


def prepare_reversal(market, pair, timeframe, params=None):
    """Frozen deep-sweep/follow-through signal; informative trend is 1h/4h/1d respectively.

    Volatility is classified on closed 1h information for 5m and 15m, 4h for 1h.
    This avoids a 180-day daily-regime warmup; daily EMA50 still needs 53 prior days.
    No training or selection is performed here.
    """
    p = params or CandidateParams()
    tf, slow, vol, horizon = {
        "5m": (300, 3600, 3600, 12),
        "15m": (900, 14400, 3600, 24),
        "1h": (3600, 86400, 14400, 48),
    }[timeframe]
    step = pd.Timedelta(seconds=tf)
    frame = _bars(market.candles, tf)
    slowbars = _bars(market.candles, slow)
    volbars = slowbars if vol == slow else _bars(market.candles, vol)
    cutoff = frame.date.iloc[-1] + step
    events, _ = price_action_snapshot(frame, as_of=cutoff, interval=step)
    frame = mark_swings(frame, events, cutoff, interval=step)
    frame["entry_atr"] = closed_atr_series(frame, step)
    frame["decision"] = frame.date + step
    slowbars = slowbars.copy()
    ema = pd.Series(
        talib.EMA(slowbars.close.to_numpy(dtype=float), timeperiod=50), index=slowbars.index
    )
    slowbars["slope"] = ema.diff(3) / closed_atr_series(
        slowbars, pd.Timedelta(seconds=slow)
    ).replace(0, np.nan)
    slowbars["support"] = slowbars.low.rolling(12).min()
    slowbars["resistance"] = slowbars.high.rolling(12).max()
    slowbars["decision"] = slowbars.date + pd.Timedelta(seconds=slow)
    frame = pd.merge_asof(
        frame,
        slowbars[["decision", "slope", "support", "resistance"]],
        on="decision",
        tolerance=pd.Timedelta(seconds=slow - 1),
    )
    vf = volatility_regime_filter(volbars, cutoff, interval=pd.Timedelta(seconds=vol))
    vf["decision"] = vf.date + pd.Timedelta(seconds=vol)
    frame = pd.merge_asof(
        frame,
        vf[["decision", "vol_ready", "is_high_vol", "vol_pct"]],
        on="decision",
        tolerance=pd.Timedelta(seconds=vol - 1),
    )
    ready = (
        frame.vol_ready.eq(True)
        & frame.is_high_vol.eq(False)
        & frame.entry_atr.gt(0)
        & frame.volume.gt(0).rolling(WARMUP + 1).sum().eq(WARMUP + 1)
    )
    frame["enter_tag"] = ""
    frame["vol_bucket"] = np.where(frame.vol_pct.lt(0.33), "low", "normal")
    frame["expected_move_pct"] = np.nan
    for name in ("long", "short"):
        short = name == "short"
        aligned = frame.slope.le(p.slope) if short else frame.slope.ge(-p.slope)
        room = (
            (frame.close - frame.support) if short else (frame.resistance - frame.close)
        ) / frame.close
        ofs = follow_offsets(frame, short=short, interval=step)
        take = ready & aligned & room.ge(0.012) & ofs.gt(0)
        frame["enter_" + name] = take
        frame.loc[take, "expected_move_pct"] = room[take]
        ix = np.flatnonzero(take)
        frame.loc[take, "enter_tag"] = np.where(
            frame.swing_turn.to_numpy()[ix - ofs.to_numpy()[ix]], "turn_" + name, "sweep_" + name
        )
    frame["exit_long"], frame["exit_short"] = frame.swing_top, frame.swing_bottom
    return prepare_from_frame(market, pair, timeframe, "reversal", frame, horizon, 2.2)
