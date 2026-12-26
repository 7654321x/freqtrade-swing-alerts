"""Read-only lower-timeframe evidence for swing charts. Never access a bot account."""

import logging
from functools import lru_cache
from math import isfinite

import ccxt
import pandas as pd

from freqtrade.rpc.swing_market_data import public_page
from freqtrade.strategy.chan_focus import select_focus_signals
from freqtrade.strategy.chan_hierarchy import chan_hierarchy
from freqtrade.strategy.chan_momentum import MACD_SIGNAL, MACD_SLOW, macd_lines
from freqtrade.strategy.chan_nesting import nested_early_signals, parent_timeline
from freqtrade.strategy.chan_price import detect_early_warning, price_structure
from freqtrade.strategy.chan_signals import chan_analysis
from freqtrade.strategy.chan_structure import LOWER, SECONDS, chan_chart, chan_macd
from freqtrade.strategy.price_action import WARMUP


logger = logging.getLogger(__name__)


@lru_cache(maxsize=32)
def _lower_bars(symbol: str, timeframe: str, end: int, begin: int | None = None) -> dict:
    """Fetch at most 500 closed parent intervals. Cache by the last close, not poll time."""
    step = SECONDS[LOWER[timeframe]]
    result = {}
    if begin is None:
        begin = end - 500 * SECONDS[timeframe]
    for start in range(begin, end, 1000 * step):
        stop = min(start + 1000 * step, end)
        rows = public_page(
            {
                "symbol": symbol,
                "interval": LOWER[timeframe],
                "limit": (stop - start) // step,
                "startTime": start * 1000,
                "endTime": stop * 1000 - 1,
            },
            timeout=5500,
        )
        for row in rows:
            epoch = int(row[0])
            ts = epoch // 1000
            o, h, low, c, volume = map(float, row[1:6])
            if (
                epoch % (step * 1000)
                or not start <= ts < stop
                or ts in result
                or not all(map(isfinite, (o, h, low, c, volume)))
                or not 0 < low <= min(o, c) <= max(o, c) <= h
                or volume < 0
            ):
                raise ValueError("Invalid lower candle")
            if volume > 0:
                result[ts] = (o, h, low, c)
    if end - step not in result:
        raise ValueError("Lower timeframe has not closed yet")
    return result


def _aligned_means(bars: pd.DataFrame, timeframe: str, lower: dict) -> dict:
    """Never substitute a partial group or an hour from a different price feed."""
    step, width = SECONDS[LOWER[timeframe]], SECONDS[timeframe]
    result = {}
    for b in bars.itertuples(index=False):
        ts = int(b.date.timestamp())
        group = [lower.get(i) for i in range(ts, ts + width, step)]
        if None in group:
            continue
        prices = (group[0][0], max(q[1] for q in group), min(q[2] for q in group), group[-1][3])
        if prices == (b.open, b.high, b.low, b.close):
            result[ts] = sum(q[3] for q in group) / len(group)
    return result


def live_macd_preview(bars, timeframe, now):
    """The one provisional MACD point, from the same verified price snapshot.

    Match the confirmed chart's last 500 closed candles and first-close EMA seed.
    Include the current close proxy only in this isolated preview. Missing or
    empty-volume candles restart the EMA run just as in the confirmed chart.
    """
    interval = pd.Timedelta(seconds=SECONDS[timeframe])
    current = now.floor(interval)
    if bars.empty or bars.date.iloc[-1] != current:
        return None
    # 500 *closed* candles, plus the still-open candle; a 500-total slice would
    # drop the first candle of the confirmed MACD's seed window.
    source = bars.tail(501)
    source = source.loc[source.volume.gt(0) & source.volume.map(isfinite)]
    if source.empty or source.date.iloc[-1] != current:
        return None
    groups = source.date.diff().ne(interval).cumsum()
    run = source.loc[groups == groups.iat[-1]]
    if (
        len(run) < MACD_SLOW + MACD_SIGNAL - 1
        or not run.close.gt(0).all()
        or not run.close.map(isfinite).all()
    ):
        return None
    lines = macd_lines(run.close)
    values = [round(float(line.iat[-1]), 8) for line in lines]
    if not all(map(isfinite, values)):
        return None
    return [int(current.timestamp()), *values]


def chan_snapshot(bars, timeframe, now, *, chart=None, lower=None, summary_only=False):
    """Shared by summary tiles, the chart and the opt-in notifier without sub-bar requests."""
    interval = pd.Timedelta(seconds=SECONDS[timeframe])
    closed = bars.loc[bars.date + interval <= now].tail(500)
    if summary_only:
        macd = chan_macd(closed, timeframe, now)
    else:
        if chart is None:
            chart = chan_chart(closed, timeframe, as_of=now, breaches=False)
        macd = chart["macd"]
    visible = closed.iloc[WARMUP:]
    if "volume" in visible:
        visible = visible.loc[visible.volume.gt(0)]
    changes = {} if lower else None
    result = chan_analysis(visible, interval, now, macd, changes=changes)
    current = not visible.empty and visible.date.iloc[-1] + interval == now.floor(interval)
    if summary_only:
        return {
            "chan_signals": result["chan_signals"][-1:],
            "chan_position": result["chan_position"] if current else "none",
        }
    result.update(chan_nested=[], chan_early_warning=None)
    result["chan_focus"] = select_focus_signals(result["chan_price"], result["chan_signals"], [])
    if not current:
        result["chan_price"]["key_levels"] = []
        result["chan_position"] = "none"
        result["latest_pullback"] = None
        return result
    live = bars.loc[bars.date == now.floor(interval)]
    if len(live) == 1:
        result["chan_early_warning"] = detect_early_warning(visible, live.iloc[0], interval, now)
    if lower:
        child = pd.DataFrame(
            [
                (pd.Timestamp(t, unit="s", tz="UTC"), *ohlc)
                for t, ohlc in sorted(lower.items())
                if t >= visible.date.iloc[0].timestamp()
            ],
            columns=["date", "open", "high", "low", "close"],
        )
        parent = dict(timeframe=timeframe, bands=parent_timeline(visible, interval, changes))
        result["chan_nested"] = nested_early_signals(
            parent, child, pd.Timedelta(seconds=SECONDS[LOWER[timeframe]]), now
        )
        result["chan_focus"] = select_focus_signals(
            result["chan_price"], result["chan_signals"], result["chan_nested"]
        )
    return result


def structure_snapshot(
    symbol: str,
    timeframe: str,
    bars: pd.DataFrame,
    now: pd.Timestamp,
    *,
    breaches: bool = True,
) -> dict:
    """Only reading a current chart can request public sub-bars. History stays offline."""
    interval = pd.Timedelta(seconds=SECONDS[timeframe])
    closed = bars.loc[bars.date + interval <= now].tail(500)
    end = now.floor(interval)
    means = {}
    lower = {}
    if not closed.empty and closed.date.iloc[-1] + interval == end:
        try:
            lower = _lower_bars(symbol, timeframe, int(end.timestamp()))
            means = _aligned_means(closed, timeframe, lower)
            # A closed-parent cache alone cannot contain any intraperiod confirmations.
            child_end = int(now.floor(pd.Timedelta(seconds=SECONDS[LOWER[timeframe]])).timestamp())
            if lower and child_end > end.timestamp():
                lower = lower | _lower_bars(symbol, timeframe, child_end, int(end.timestamp()))
        except (ccxt.BaseError, TypeError, ValueError, IndexError, OverflowError) as error:
            lower = {}
            logger.warning("No %s confirmation for %s: %s", LOWER[timeframe], symbol, error)
    chart = chan_chart(closed, timeframe, as_of=now, lower_means=means, breaches=breaches)
    return {
        **chart,
        **chan_snapshot(bars, timeframe, now, chart=chart, lower=lower),
        "lower_timeframe": LOWER[timeframe],
        "lower_missing": len(closed) - len(means),
    }


def hierarchy_snapshot(bars, timeframe, as_of, geometry, macd):
    """Extend only the segment study when the caller supplies the longer public window."""
    interval = pd.Timedelta(seconds=SECONDS[timeframe])
    closed = bars.loc[bars.date + interval <= as_of]
    if len(closed) > 498:
        visible = closed.iloc[WARMUP:].loc[lambda x: x.volume.gt(0)]
        geometry = price_structure(visible, interval=interval, as_of=as_of)
        macd = None
    if macd is None:
        macd = chan_macd(closed, timeframe, as_of)
    return chan_hierarchy(geometry["strokes"], closed, interval, as_of, macd)
