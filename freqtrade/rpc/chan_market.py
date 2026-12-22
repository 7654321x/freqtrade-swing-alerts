"""Read-only lower-timeframe evidence for swing charts. Never access a bot account."""

import logging
from functools import lru_cache
from math import isfinite

import ccxt
import pandas as pd

from freqtrade.strategy.chan_price import price_structure
from freqtrade.strategy.chan_structure import LOWER, SECONDS, chan_chart
from freqtrade.strategy.price_action import WARMUP


logger = logging.getLogger(__name__)


@lru_cache(maxsize=32)
def _lower_bars(symbol: str, timeframe: str, end: int) -> dict:
    """Fetch at most 500 closed parent intervals. Cache by the last close, not poll time."""
    step = SECONDS[LOWER[timeframe]]
    client = ccxt.binanceusdm({"timeout": 5500})
    result = {}
    for start in range(end - 500 * SECONDS[timeframe], end, 1000 * step):
        stop = min(start + 1000 * step, end)
        rows = client.fapiPublicGetKlines(
            {
                "symbol": symbol,
                "interval": LOWER[timeframe],
                "limit": (stop - start) // step,
                "startTime": start * 1000,
                "endTime": stop * 1000 - 1,
            }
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


def structure_snapshot(
    symbol: str, timeframe: str, bars: pd.DataFrame, now: pd.Timestamp, *, breaches: bool = True
) -> dict:
    """Only reading a current chart can request public sub-bars. History stays offline."""
    interval = pd.Timedelta(seconds=SECONDS[timeframe])
    closed = bars.loc[bars.date + interval <= now].tail(500)
    end = now.floor(interval)
    means = {}
    if not closed.empty and closed.date.iloc[-1] + interval == end:
        try:
            lower = _lower_bars(symbol, timeframe, int(end.timestamp()))
            means = _aligned_means(closed, timeframe, lower)
        except (ccxt.BaseError, TypeError, ValueError, IndexError, OverflowError) as error:
            logger.warning("No %s confirmation for %s: %s", LOWER[timeframe], symbol, error)
    return {
        **chan_chart(closed, timeframe, as_of=now, lower_means=means, breaches=breaches),
        # Match the first candle on the chart. Geometry uses only this timeframe.
        "chan_price": price_structure(closed.iloc[WARMUP:], interval=interval, as_of=now),
        "lower_timeframe": LOWER[timeframe],
        "lower_missing": len(closed) - len(means),
    }
