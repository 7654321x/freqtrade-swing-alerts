"""Shared, unauthenticated USD-M candle and ticker transport and caches."""

from collections import OrderedDict
from concurrent.futures import Future
from functools import lru_cache
from math import isfinite
from threading import Lock
from time import monotonic, time
from types import MappingProxyType

import ccxt

from freqtrade.strategy.chan_structure import SECONDS
from freqtrade.strategy.price_action import WARMUP


# One requests.Session and one ccxt rate limiter. Neither is safe for concurrent mutation.
_client_lock = Lock()


@lru_cache(maxsize=1)
def _public_exchange():
    return ccxt.binanceusdm({"timeout": 10000})


def public_page(params, *, timeout=10000):
    with _client_lock:
        exchange = _public_exchange()
        exchange.timeout = timeout
        return exchange.fapiPublicGetKlines(params)


def _public_tickers():
    # The unified fetch_tickers loads market metadata on a cold client and rejects
    # stock symbols in ccxt 4.5.84. Its USD-M transport is this same all-symbol call.
    with _client_lock:
        exchange = _public_exchange()
        exchange.timeout = 10000
        return exchange.fapiPublicGetTicker24hr({})


def _ticker_value(raw):
    if isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if isfinite(value) else None


class PublicTickers:
    """One 5s market-wide snapshot, irrespective of watchlist order or membership."""

    def __init__(self):
        self.entry = None
        self.pending = None
        self.lock = Lock()

    def latest(self):
        with self.lock:
            if self.entry and monotonic() < self.entry[0]:
                return self.entry[1]
            flight = self.pending
            if flight is None:
                self.pending = flight = Future()
                owner = True
            else:
                owner = False
        if not owner:
            return flight.result()
        try:
            rows = _public_tickers()
            observed = int(time())
            if not isinstance(rows, list) or not rows:
                raise ValueError("Missing Binance ticker batch")
            data = {}
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("symbol"), str):
                    raise ValueError("Malformed Binance ticker batch")
                data[row["symbol"]] = tuple(
                    _ticker_value(row.get(field))
                    for field in ("lastPrice", "priceChange", "priceChangePercent", "quoteVolume")
                )
            result = observed, MappingProxyType(data)
            with self.lock:
                self.entry = monotonic() + 5.0, result
            flight.set_result(result)
            return result
        except BaseException as exc:
            flight.set_exception(exc)
            raise
        finally:
            with self.lock:
                self.pending = None


public_tickers = PublicTickers()


class InvalidCandleSequence(ValueError):
    pass


def market_values(rows, step):
    values = [[int(row[0]), *map(float, row[1:6])] for row in rows]
    for i, (ts, o, h, low, c, volume) in enumerate(values):
        if (
            ts % step
            or (i and ts - values[i - 1][0] != step)
            or not all(map(isfinite, (o, h, low, c, volume)))
            or volume < 0
            or not 0 < low <= min(o, c) <= max(o, c) <= h
        ):
            raise InvalidCandleSequence("Invalid or discontinuous OHLCV history")
    return values


class PublicWindow(list):
    """Public exchange snapshot time (not the time a cache hit was served)."""

    def __init__(self, rows, fetched_at):
        super().__init__(rows)
        self.fetched_at = fetched_at


class PublicKlines:
    """Share concurrent fetches; never reuse old data across a new candle or on failure."""

    def __init__(self, capacity=64):
        self.capacity = capacity
        self.entries = OrderedDict()
        self.pending = {}
        self.lock = Lock()

    def latest(self, symbol, limit, timeframe, *, closed_only=False):
        key = symbol, timeframe, limit
        step = SECONDS[timeframe]
        # Reuse long-period history for closed summaries, not delayed live candles.
        ttl = 60.0 if closed_only and timeframe in {"1h", "4h", "1d"} else 15.0
        # A request already in flight for the previous candle is not a fresh-candle request.
        bucket = int(time()) // step
        generation = key, bucket
        with self.lock:
            entry = self.entries.get(key)
            if entry and entry[0] == bucket and monotonic() - entry[1] < ttl:
                self.entries.move_to_end(key)
                return entry[2]
            flight = self.pending.get(generation)
            if flight is None:
                self.pending[generation] = flight = Future()
                owner = True
            else:
                owner = False
        if not owner:
            return flight.result()
        try:
            rows = public_page({"symbol": symbol, "interval": timeframe, "limit": limit})
            # Short history, invalid rows and exchange-clock lag retain the normal API errors
            # but are not cached: a corrected exchange response can be used immediately.
            try:
                valid = (
                    len(rows) >= min(limit, WARMUP + 2)
                    and int(rows[-1][0]) == bucket * step * 1000
                    and market_values(rows, step * 1000)
                )
            except (ValueError, IndexError, TypeError, OverflowError):
                valid = False
            fetched_at = int(time())
            if valid:
                rows = PublicWindow(rows, fetched_at)
            with self.lock:
                if valid and fetched_at // step == bucket:
                    self.entries[key] = bucket, monotonic(), rows
                    self.entries.move_to_end(key)
                    if len(self.entries) > self.capacity:
                        self.entries.popitem(last=False)
            flight.set_result(rows)
            return rows
        except BaseException as exc:
            flight.set_exception(exc)
            raise
        finally:
            with self.lock:
                self.pending.pop(generation)


live_klines = PublicKlines()
