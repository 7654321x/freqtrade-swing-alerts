"""Compact, read-only market evidence for external analysis clients."""

from math import isfinite

import pandas as pd
import talib

from freqtrade.rpc.chan_market import chan_snapshot, hierarchy_snapshot, live_macd_preview
from freqtrade.strategy.chan_structure import SECONDS, chan_chart
from freqtrade.strategy.market_indicators import market_indicator_rows
from freqtrade.strategy.price_action import price_action_snapshot
from freqtrade.strategy.swing_entries import top_short_events
from freqtrade.strategy.swing_factors import closed_atr_series


def _macd(values):
    return dict(zip(("dif", "dea", "hist"), values, strict=True)) if values else None


def _trend(closed):
    if len(closed) < 53 or not closed.volume.tail(53).gt(0).all():
        return None
    # Use the same EMA period and three-bar change as the 5m strategy's 1h context.
    # Start the EMA after the most recent missing-volume candle.
    groups = closed.volume.le(0).cumsum()
    run = closed.loc[groups.eq(groups.iat[-1]) & closed.volume.gt(0)]
    ema = talib.EMA(run.close.to_numpy(dtype=float), timeperiod=50)
    change = float(ema[-1] - ema[-4])
    average = float(ema[-1])
    price = closed.close.iat[-1]
    direction = "mixed"
    if price > average and change > 0:
        direction = "up"
    elif price < average and change < 0:
        direction = "down"
    return {"direction": direction, "ema50": average, "ema50_change_3_bars": change}


def period_context(bars, timeframe, observed_at, *, include_preview, candle_count):
    interval = pd.Timedelta(seconds=SECONDS[timeframe])
    through = observed_at.floor(interval)
    history = bars
    bars = bars.tail(499)
    closed = bars.loc[bars.date < through]
    chart = chan_chart(closed, timeframe, as_of=through, breaches=False)
    state = chan_snapshot(bars if include_preview else closed, timeframe, observed_at, chart=chart)
    geometry = state["chan_price"]
    levels = geometry["key_levels"]
    zone = geometry["zones"][-1] if any(level["kind"] == "zg" for level in levels) else None
    candles = [
        {
            "open_time": int(row.date.timestamp()),
            "close_time": int((row.date + interval).timestamp()),
            "open": row.open,
            "high": row.high,
            "low": row.low,
            "close": row.close,
            "volume": row.volume,
        }
        for row in closed.tail(candle_count).itertuples(index=False)
    ]
    last_open = candles[-1]["open_time"]
    hist = {t: values for t, *values in chart["macd"][-2:]}
    last_macd = _macd(hist.get(last_open))
    prior_macd = hist.get(candles[-2]["open_time"])
    oscillators = chart["oscillators"]
    reading = oscillators[-1][1:5] if oscillators and oscillators[-1][0] == last_open else None
    atr = float(closed_atr_series(closed, interval).iat[-1])
    technical_rows = market_indicator_rows(closed, interval, as_of=through)
    technical = (
        technical_rows[-1] if technical_rows and technical_rows[-1]["time"] == last_open else {}
    )
    macd_change = last_macd["hist"] - prior_macd[2] if last_macd and prior_macd else None
    alerts, _ = price_action_snapshot(closed, as_of=through, interval=interval)
    shorts = top_short_events(closed, alerts, as_of=through, interval=interval, latest_only=True)
    result = {
        "observed_at": int(observed_at.timestamp()),
        "closed_through": int(through.timestamp()),
        "closed_candles": candles,
        "trend": _trend(closed),
        "momentum": {
            "macd": last_macd,
            "macd_hist_change": macd_change,
            "rsi": reading[3] if reading else None,
            "kdj": dict(zip(("k", "d", "j"), reading[:3], strict=True)) if reading else None,
        },
        "atr14": atr if isfinite(atr) else None,
        "relative_volume_20": technical.get("relative_volume_20"),
        "trend_strength": {
            "adx14": technical.get("adx"),
            "plus_di14": technical.get("plus_di"),
            "minus_di14": technical.get("minus_di"),
        },
        "volatility_squeeze": {
            "state": technical.get("squeeze_state"),
            "momentum": technical.get("squeeze_momentum"),
        },
        "bottom_observation": {
            "bollinger_percent_b": technical.get("bollinger_percent_b"),
            "lower_band_state": technical.get("lower_band_state"),
            "selloff_volume_spike": technical.get("selloff_volume_spike"),
            "rsi_oversold": reading[3] < 30 if reading and reading[3] is not None else None,
            "negative_macd_hist_recovering": last_macd["hist"] < 0 and macd_change > 0
            if macd_change is not None
            else None,
        },
        "chan": {
            "position": state["chan_position"],
            "zone": zone,
            "key_levels": levels,
            "latest_fractal": (geometry["fractals"] or [None])[-1],
            "latest_signal": (state["chan_signals"] or [None])[-1],
            "hierarchy": hierarchy_snapshot(history, timeframe, through, geometry, chart["macd"]),
        },
        "latest_top_short": shorts[-1] if shorts else None,
    }
    if include_preview:
        bar = bars.iloc[-1]
        macd = live_macd_preview(bars, timeframe, observed_at)
        result["preview"] = {
            "confirmed": False,
            "open_time": int(bar.date.timestamp()),
            "close_time": int((bar.date + interval).timestamp()),
            "price": float(bar.close),
            "volume": float(bar.volume),
            "macd": _macd(macd[1:] if macd else None),
            "chan_warning": state["chan_early_warning"],
        }
    return result
