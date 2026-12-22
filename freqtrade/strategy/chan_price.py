"""Price-only Chan geometry. No oscillators, signal grades or trading decisions."""

from dataclasses import dataclass, field
from itertools import pairwise
from typing import NamedTuple

import pandas as pd

from freqtrade.strategy.price_action import validated_bars


TOP, BOTTOM = "top", "bottom"


class Block(NamedTuple):
    high: float
    low: float
    high_at: int
    low_at: int


class Pivot(NamedTuple):
    at: int
    side: str
    price: float


def _merge(previous: Block, last: Block, current: Block) -> Block:
    choose = max if last.high > previous.high else min
    high, low = choose(last.high, current.high), choose(last.low, current.low)
    return Block(
        high,
        low,
        last.high_at if high == last.high else current.high_at,
        last.low_at if low == last.low else current.low_at,
    )


def _indexed_fractals(highs, lows):
    """Emit only on the first right-hand close, tracking the original source of each extreme."""
    blocks: list[Block] = []
    merged = 0
    for t, (high, low) in enumerate(zip(highs, lows, strict=True)):
        current = Block(high, low, t, t)
        if blocks:
            last = blocks[-1]
            if (high <= last.high and low >= last.low) or (high >= last.high and low <= last.low):
                # A direction before the first non-containing pair is unknowable.
                blocks[-1] = _merge(blocks[-2], last, current) if len(blocks) > 1 else current
                continue
        if len(blocks) == 2:
            a, b = blocks
            if b.high < min(a.high, high) and b.low < min(a.low, low):
                yield merged - 1, t, Pivot(b.low_at, BOTTOM, b.low)
            elif b.high > max(a.high, high) and b.low > max(a.low, low):
                yield merged - 1, t, Pivot(b.high_at, TOP, b.high)
            blocks.pop(0)
        blocks.append(current)
        merged += 1


def fractals(highs, lows):
    for _, t, pivot in _indexed_fractals(highs, lows):
        yield t, pivot


def overlap(pivots: list[Pivot]) -> tuple[float, float] | None:
    """Three overlapping swings. A local range proxy, not a recursive Chan centre."""
    if len(pivots) < 4:
        return None
    prices = [p.price for p in pivots[-4:]]
    legs = list(pairwise(prices))
    lower, upper = max(map(min, legs)), min(map(max, legs))
    return (lower, upper) if lower < upper else None


class _Endpoint(NamedTuple):
    index: int  # Time in merged candles, not the raw row number.
    pivot: Pivot
    first_seen: int  # Extending this endpoint must not change when the previous one locked.


@dataclass
class _StrokeRun:
    ends: list[_Endpoint] = field(default_factory=list)
    skipped: float | None = None

    def add(self, point: _Endpoint) -> bool:
        """Return False if a fast reversal breaks the origin before a legal next leg."""
        if not self.ends:
            self.ends.append(point)
            return True
        last, pivot = self.ends[-1], point.pivot
        direction = 1 if pivot.side == TOP else -1
        if direction * (pivot.price - last.pivot.price) <= 0:
            return True
        if pivot.side == last.pivot.side:
            self.ends[-1] = point._replace(first_seen=last.first_seen)
            self.skipped = None
        elif self.skipped is not None and direction * (pivot.price - self.skipped) < 0:
            # A later, weaker fractal must not draw a leg through an earlier extreme.
            return True
        elif point.index - last.index >= 4:
            # Leave one free merged candle between the two three-candle fractals.
            self.ends.append(point)
            self.skipped = None
        elif len(self.ends) > 1 and direction * (pivot.price - self.ends[-2].pivot.price) > 0:
            return False
        else:
            self.skipped = pivot.price
        return True


def _geometry(ends, times, strokes, zones, stopped_at=None):
    """Only the last leg can extend. Freeze a zone's bounds on the third locked stroke."""
    start = 0
    active = None
    for i, (a, b) in enumerate(pairwise(ends)):
        locked = ends[i + 2].first_seen if i + 2 < len(ends) else stopped_at
        left, right = times[a.pivot.at], times[b.pivot.at]
        prices = float(a.pivot.price), float(b.pivot.price)
        strokes.append(
            {
                "start": left,
                "end": right,
                "from_price": prices[0],
                "to_price": prices[1],
                "locked_at": locked,
            }
        )
        if locked is None:
            continue
        if active:
            if min(prices) < active["high"] and max(prices) > active["low"]:
                active["end"] = right
                continue
            active = None
            start = i
        if i - start < 2:
            continue
        window = [p.pivot for p in ends[i - 2 : i + 2]]
        bounds = overlap(window)
        if bounds:
            active = {
                "start": times[window[0].at],
                "end": right,
                "low": float(bounds[0]),
                "high": float(bounds[1]),
                "confirmed_at": locked,
            }
            zones.append(active)


def price_structure(candles: pd.DataFrame, *, interval: pd.Timedelta, as_of: pd.Timestamp) -> dict:
    """Return immutable fractals and a separate, as-of drawing of strokes and overlaps."""
    bars = validated_bars(candles, last_open=as_of - interval, interval=interval)
    events, strokes, zones = [], [], []
    seconds = int(interval.total_seconds())
    for _, group in bars.groupby(bars.date.diff().ne(interval).cumsum(), sort=False):
        times = [int(date.timestamp()) for date in group.date]
        closes = group.close.to_numpy()
        run = _StrokeRun()
        for index, t, pivot in _indexed_fractals(group.high, group.low):
            known = times[t] + seconds
            events.append(
                {
                    "stage": "fractal",
                    "side": pivot.side,
                    "time": times[t],
                    "closed_at": known,
                    "price": float(closes[t]),
                    "pivot_time": times[pivot.at],
                    "extreme": float(pivot.price),
                    "delay_bars": t - pivot.at,
                }
            )
            point = _Endpoint(index, pivot, known)
            if not run.add(point):
                # Keep the existing legs, but never bridge a too-short reversal or
                # let a three-stroke box span the break.
                _geometry(run.ends, times, strokes, zones, known)
                run = _StrokeRun([point])
        _geometry(run.ends, times, strokes, zones)
    return {"fractals": events, "strokes": strokes, "zones": zones}
