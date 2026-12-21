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


def closed_atr_series(bars, interval):
    """A fixed 14-range ATR seeded only by the preceding close and consecutive bars."""
    prior = bars.close.shift(1)
    true_range = np.maximum(bars.high, prior) - np.minimum(bars.low, prior)
    valid = bars.date.diff().eq(interval) & bars.volume.gt(0)
    return true_range.where(valid & bars.volume.shift().gt(0)).rolling(14).mean()


def compute_closed_volatility_regime(
    dataframe,
    atr_window=14,
    baseline_window=100,
    ratio_cap=1.45,
    pct_window=180,
    pct_cap=0.80,
):
    """Label each row at its close. Callers align these values to decisions by close time."""
    if any(type(n) is not int or n < 2 for n in (atr_window, baseline_window, pct_window)):
        raise ValueError("Volatility windows must be integers >= 2")
    if not (np.isfinite(ratio_cap) and ratio_cap > 0 and 0 < pct_cap <= 1):
        raise ValueError("Invalid volatility thresholds")
    frame = dataframe.copy()
    atr = talib.ATR(
        *(frame[k].to_numpy(dtype=float) for k in ("high", "low", "close")), timeperiod=atr_window
    )
    natr = pd.Series(atr, index=frame.index) / frame.close.where(frame.close > 0)
    baseline = natr.rolling(baseline_window).median()
    frame["natr"] = natr
    frame["vol_ratio"] = natr / baseline.where(baseline > 0)
    frame["vol_pct"] = natr.rolling(pct_window).rank(pct=True)
    frame["vol_ready"] = np.isfinite(frame.vol_ratio) & np.isfinite(frame.vol_pct)
    frame["is_high_vol"] = (frame.vol_ratio > ratio_cap) | (frame.vol_pct > pct_cap)
    return frame


def volatility_regime_filter(
    dataframe,
    as_of,
    atr_window=14,
    baseline_window=100,
    ratio_cap=1.45,
    pct_window=180,
    pct_cap=0.80,
    *,
    interval=None,
):
    """Remove unfinished rows before computing ATR. Dates are UTC opening times."""
    cutoff = pd.Timestamp(as_of)
    if cutoff.tz is None:
        raise ValueError("Expected a timezone-aware as_of")
    if "closed_at" in dataframe:
        raw = dataframe.closed_at
        closes = (
            pd.to_datetime(raw, unit="s", utc=True)
            if pd.api.types.is_numeric_dtype(raw)
            else pd.DatetimeIndex(raw)
        )
    else:
        dates = pd.DatetimeIndex(dataframe.date if "date" in dataframe else dataframe.index)
        if interval is None:
            visible = dates[dates <= cutoff]
            if len(visible) < 2:
                raise ValueError("Supply a candle interval or closed_at")
            interval = visible[1] - visible[0]
        interval = pd.Timedelta(interval)
        if interval <= pd.Timedelta(0):
            raise ValueError("Expected a positive candle interval")
        closes = dates + interval
    closes = pd.DatetimeIndex(closes)
    if closes.tz is None:
        raise ValueError("Expected timezone-aware candles")
    eligible = closes <= cutoff
    times = closes[eligible]
    if not times.is_monotonic_increasing or times.has_duplicates:
        raise ValueError("Expected ordered unique candle closes")
    frame = compute_closed_volatility_regime(
        dataframe.loc[eligible], atr_window, baseline_window, ratio_cap, pct_window, pct_cap
    )
    if interval is not None:
        lookback = atr_window + max(baseline_window, pct_window) - 1
        complete = (
            times.to_series(index=frame.index).diff(lookback).eq(lookback * pd.Timedelta(interval))
        )
        frame["vol_ready"] &= complete
    return frame


def funding_snapshot(
    funding_series,
    as_of,
    short_threshold=-0.0005,
    long_threshold=0.001,
    *,
    side="short",
    mode="fixed",
    window_days=90,
    quantile=0.10,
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
    if mode not in {"fixed", "rolling", "auto"} or not 0 < quantile < 0.5:
        raise ValueError("Invalid funding mode or quantile")
    if type(window_days) is not int or window_days < 1:
        raise ValueError("Expected a positive funding history in days")
    decisions = pd.DatetimeIndex(as_of)
    if decisions.tz is None or decisions.hasnans:
        raise ValueError("Funding decisions require timezone-aware timestamps")
    rates = funding_series
    if isinstance(rates, pd.DataFrame):
        column = "funding_rate" if "funding_rate" in rates else "open"
        rates = rates.set_index("date")[column] if "date" in rates and column in rates else None
    values = np.full(len(decisions), np.nan)
    stale = np.zeros(len(decisions), dtype=bool)
    threshold = np.full(
        len(decisions), short_threshold if side == "short" else long_threshold, dtype=float
    )
    rolling_ready = np.zeros(len(decisions), dtype=bool)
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
        if mode != "fixed" and seen.any():
            # Snapshot the historical distribution immediately before this settlement.
            history = pd.to_numeric(rates.iloc[: loc.max() + 1], errors="coerce")
            if history.index.has_duplicates:
                raise ValueError("Expected unique funding timestamps")
            period = pd.Timedelta(days=window_days)
            q = quantile if side == "short" else 1 - quantile
            bounds = history.rolling(period, closed="left", min_periods=3 * window_days).quantile(q)
            bounds = bounds.where(history.index >= history.index[0] + period)
            historical = bounds.iloc[loc[seen]].to_numpy()
            rolling_ready[seen] = np.isfinite(historical)
            threshold[seen] = np.where(np.isfinite(historical), historical, threshold[seen])
    missing = ~np.isfinite(values)
    values[stale | missing] = np.nan
    warming = ~rolling_ready & (mode == "rolling")
    threshold[warming] = np.nan
    blocked = values <= threshold if side == "short" else values >= threshold
    extreme = "extreme_negative_funding" if side == "short" else "extreme_positive_funding"
    reason = np.select(
        [missing, stale, warming, blocked],
        ["missing_funding", "stale_funding", "funding_warmup", extreme],
        default="",
    )
    return pd.DataFrame(
        {
            "funding_rate": values,
            "funding_skip": blocked,
            "funding_reason": reason,
            "funding_threshold": threshold,
            "funding_rolling": rolling_ready,
        }
    )


def funding_extreme_skip(
    funding_series,
    as_of,
    short_threshold=-0.0005,
    long_threshold=0.001,
    *,
    side="short",
    mode="auto",
    window_days=90,
    quantile=0.10,
):
    """Default to trailing percentiles after warm-up, retaining legacy floors before then."""
    row = funding_snapshot(
        funding_series,
        [as_of],
        short_threshold,
        long_threshold,
        side=side,
        mode=mode,
        window_days=window_days,
        quantile=quantile,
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
