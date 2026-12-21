"""Past-only, fixed-window features shared by all research periods and the read-only panel."""

import numpy as np
import pandas as pd
import talib

from freqtrade.strategy.chan_momentum import kdj_lines, macd_lines
from freqtrade.strategy.swing_entries import FOLLOW_BARS


FACTOR_VERSION = "swing-factors-v1"
WINDOW = 64
FEATURES = (
    "peak_rsi",
    "rsi_drop",
    "rsi_divergence",
    "peak_k",
    "k_drop",
    "j_change",
    "macd_change",
    "macd_cross",
    "atr_pct",
    "volume_ratio",
    "upper_wick",
    "ma_distance",
    "ma_slope",
    "break_atr",
    "delay",
)


FACTOR_V2 = "swing-factors-v2"
FACTOR_VERSIONS = {FACTOR_VERSION: FEATURES, FACTOR_V2: (*FEATURES, "funding_rate")}


def funding_snapshot(
    funding_series, as_of, short_threshold=-0.0005, long_threshold=0.001, *, side="short"
):
    """Join only the most recent settlement at or before each timezone-aware decision."""
    if side not in {"short", "long"}:
        raise ValueError("Expected short or long")
    if not (
        np.isfinite(short_threshold)
        and np.isfinite(long_threshold)
        and short_threshold < 0 < long_threshold
    ):
        raise ValueError("Expected finite negative short and positive long thresholds")
    decisions = pd.DatetimeIndex(as_of)
    if decisions.tz is None or decisions.hasnans:
        raise ValueError("Funding decisions require timezone-aware timestamps")
    rates = funding_series
    if isinstance(rates, pd.DataFrame):
        column = "funding_rate" if "funding_rate" in rates else "open"
        rates = rates.set_index("date")[column] if "date" in rates and column in rates else None
    values = np.full(len(decisions), np.nan)
    stale = np.zeros(len(decisions), dtype=bool)
    if rates is not None and not rates.empty:
        if (
            not isinstance(rates.index, pd.DatetimeIndex)
            or rates.index.tz is None
            or rates.index.hasnans
        ):
            raise ValueError("Funding settlements require timezone-aware timestamps")
        if not rates.index.is_monotonic_increasing:
            rates = rates.sort_index(kind="stable")
        # Only fetch the values of the selected past rows. Never backfill from the next row.
        loc = rates.index.searchsorted(decisions, side="right") - 1
        seen = loc >= 0
        latest = rates.iloc[loc[seen]]
        values[seen] = pd.to_numeric(latest, errors="coerce").to_numpy(dtype=float, na_value=np.nan)
        stale[seen] = decisions[seen] - latest.index > pd.Timedelta(hours=8)
    missing = ~np.isfinite(values)
    values[stale | missing] = np.nan
    blocked = values <= short_threshold if side == "short" else values >= long_threshold
    extreme = "extreme_negative_funding" if side == "short" else "extreme_positive_funding"
    reason = np.select(
        [missing, stale, blocked], ["missing_funding", "stale_funding", extreme], default=""
    )
    return pd.DataFrame({"funding_rate": values, "funding_skip": blocked, "funding_reason": reason})


def funding_extreme_skip(
    funding_series, as_of, short_threshold=-0.0005, long_threshold=0.001, *, side="short"
):
    """Missing or stale settlements are flagged, never treated as a zero rate."""
    row = funding_snapshot(
        funding_series, [as_of], short_threshold, long_threshold, side=side
    ).iloc[0]
    return bool(row.funding_skip), row.funding_reason or None


def short_factors(bars, events, seconds):
    """Index by trigger open time. Score only complete windows ending at the trigger close."""
    empty = pd.DataFrame(columns=[*FEATURES, "regime"]).rename_axis("time")
    if not events or len(bars) < WINDOW:
        return empty
    times = pd.DatetimeIndex(bars.date).as_unit("s").asi8
    signals = pd.DataFrame(events).set_index("time")
    indices = pd.Index(times).get_indexer(signals.index)
    mask = (indices >= WINDOW - 1) & (
        signals.closed_at.to_numpy() == signals.index.to_numpy() + seconds
    )
    windows = indices[mask, None] + np.arange(1 - WINDOW, 1)
    volume = bars.volume.to_numpy()[windows]
    good = (
        (np.diff(times[windows]) == seconds).all(axis=1)
        & (volume > 0).all(axis=1)
        & np.isfinite(volume).all(axis=1)
    )
    if not good.any():
        return empty
    windows = windows[good]
    signals = signals.loc[mask].loc[good]
    high, low, close, opening = (
        bars[name].to_numpy(dtype=float)[windows] for name in ("high", "low", "close", "open")
    )
    volume = volume[good]
    rows = np.arange(len(windows))
    offset = (signals.index.to_numpy() - signals.pivot_time.to_numpy()) // seconds
    if np.any((offset < 1) | (offset > FOLLOW_BARS + 1)):
        raise ValueError("Unexpected peak before top short")
    pivot = WINDOW - 1 - offset
    prior = pivot[:, None] + np.arange(-12, 0)
    prior_peak = pivot - 12 + high[rows[:, None], prior].argmax(axis=1)
    prices = pd.DataFrame(close.T)
    k, _, j = kdj_lines(pd.DataFrame(low.T), pd.DataFrame(high.T), prices)
    hist = macd_lines(prices)[2].to_numpy().T
    k, j = k.to_numpy().T, j.to_numpy().T
    rsi = np.stack([talib.RSI(c, timeperiod=14) for c in close])
    atr = np.array(
        [talib.ATR(h, lo, c, timeperiod=14)[-1] for h, lo, c in zip(high, low, close, strict=True)]
    )
    peak_rsi = rsi[rows, pivot]
    peak_k = k[rows, pivot]
    current = close[:, -1]
    ma = close[:, -20:].mean(axis=1)
    peak = high[rows, pivot]
    body = np.maximum(opening[rows, pivot], close[rows, pivot])
    with np.errstate(divide="ignore", invalid="ignore"):
        slope = (ma - close[:, -26:-6].mean(axis=1)) / atr
        out = pd.DataFrame(
            {
                "peak_rsi": peak_rsi,
                "rsi_drop": peak_rsi - rsi[:, -1],
                "rsi_divergence": (
                    (peak > high[rows, prior_peak]) & (peak_rsi < rsi[rows, prior_peak])
                ).astype(float),
                "peak_k": peak_k,
                "k_drop": peak_k - k[:, -1],
                "j_change": j[:, -1] - j[:, -2],
                "macd_change": (hist[:, -1] - hist[:, -2]) / atr,
                "macd_cross": ((hist[:, -2] >= 0) & (hist[:, -1] < 0)).astype(float),
                "atr_pct": atr / current * 100,
                "volume_ratio": volume[:, -1] / volume[:, -21:-1].mean(axis=1),
                "upper_wick": (peak - body) / (peak - low[rows, pivot]),
                "ma_distance": (current - ma) / atr,
                "ma_slope": slope,
                "break_atr": (signals.level.to_numpy() - current) / atr,
                "delay": signals.delay_bars.to_numpy(),
                "regime": np.select(
                    [(slope > 0.5) & (current > ma), (slope < -0.5) & (current < ma)],
                    ["up", "down"],
                    default="range",
                ),
            },
            index=signals.index,
        )
    return out.loc[np.isfinite(out[list(FEATURES)]).all(axis=1)]


def probabilities(frame, model):
    """Apply only frozen training statistics. Arguments contain no label or realized return."""
    x = frame[list(FEATURES)].to_numpy(dtype=float)
    z = np.clip((x - model["mean"]) / model["scale"], -4, 4)
    logits = z @ np.array(model["weights"]) + model["bias"]
    return 1 / (1 + np.exp(-np.clip(logits, -30, 30)))
