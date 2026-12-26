"""Closed-candle readings for trend strength, volatility compression and lower-band tests."""

import numpy as np
import talib


def _read_segment(bars):
    close = bars.close.to_numpy(dtype=float)
    high = bars.high.to_numpy(dtype=float)
    low = bars.low.to_numpy(dtype=float)
    adx = talib.ADX(high, low, close, timeperiod=14)
    plus_di = talib.PLUS_DI(high, low, close, timeperiod=14)
    minus_di = talib.MINUS_DI(high, low, close, timeperiod=14)

    basis = bars.close.rolling(20).mean().to_numpy()
    width = 2 * bars.close.rolling(20).std(ddof=0).to_numpy()
    upper, lower = basis + width, basis - width
    ema = talib.EMA(close, timeperiod=20)
    atr = talib.ATR(high, low, close, timeperiod=20)
    channel_width = 1.5 * atr
    ready = np.isfinite(width) & np.isfinite(atr)
    compressed = ready & (upper < ema + channel_width) & (lower > ema - channel_width)
    momentum = talib.LINEARREG(close - basis, timeperiod=20)
    percent_b = np.divide(
        close - lower, upper - lower, out=np.full(len(bars), np.nan), where=upper > lower
    )
    prior_volume = bars.volume.shift().rolling(20).mean()
    relative_volume = (bars.volume / prior_volume).to_numpy()

    for i, t in enumerate(bars.date):
        row = {"time": int(t.timestamp())}
        if np.isfinite(adx[i]):
            row.update(adx=float(adx[i]), plus_di=float(plus_di[i]), minus_di=float(minus_di[i]))
        if ready[i]:
            if compressed[i]:
                row["squeeze_state"] = "compressed"
            elif i and compressed[i - 1]:
                row["squeeze_state"] = "released"
            else:
                row["squeeze_state"] = "open"
            if np.isfinite(momentum[i]):
                row["squeeze_momentum"] = float(momentum[i])
        if np.isfinite(percent_b[i]):
            row["bollinger_percent_b"] = float(percent_b[i])
            if percent_b[i] < 0:
                row["lower_band_state"] = "below"
            elif i and percent_b[i - 1] < 0:
                row["lower_band_state"] = "reclaimed"
            else:
                row["lower_band_state"] = "above_or_at"
        if np.isfinite(relative_volume[i]):
            row["relative_volume_20"] = float(relative_volume[i])
            row["selloff_volume_spike"] = bool(
                close[i] < bars.open.iat[i] and relative_volume[i] >= 2
            )
        if len(row) > 1:
            yield row


def market_indicator_rows(bars, interval, *, as_of):
    """Compute past-only readings. Missing and zero-volume candles reset each study."""
    known = bars.loc[(bars.date + interval <= as_of) & bars.volume.gt(0)]
    groups = known.date.diff().ne(interval).cumsum()
    return [row for _, run in known.groupby(groups, sort=False) for row in _read_segment(run)]
