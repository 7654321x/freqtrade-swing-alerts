"""Closed-bar chart study. No orders or strategy features depend on these observations."""

from dataclasses import dataclass
from itertools import pairwise
from typing import NamedTuple

import numpy as np
import pandas as pd

from freqtrade.strategy.chan_momentum import Momentum
from freqtrade.strategy.price_action import LOOKBACK, WARMUP, validated_bars


LOWER = {"1d": "4h", "4h": "1h", "1h": "15m", "15m": "5m", "5m": "1m"}
SECONDS = {"1d": 86_400, "4h": 14_400, "1h": 3_600, "15m": 900, "5m": 300, "1m": 60}
TREND_WINDOW = 12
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


def fractals(highs, lows):
    """Emit only on the first right-hand close, tracking the original source of each extreme."""
    blocks: list[Block] = []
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
                yield t, Pivot(b.low_at, BOTTOM, b.low)
            elif b.high > max(a.high, high) and b.low > max(a.low, low):
                yield t, Pivot(b.high_at, TOP, b.high)
            blocks.pop(0)
        blocks.append(current)


def _overlap(pivots: list[Pivot]) -> tuple[float, float] | None:
    """Three overlapping swings. A local range proxy, not a recursive Chan centre."""
    if len(pivots) < 4:
        return None
    prices = [p.price for p in pivots[-4:]]
    legs = list(pairwise(prices))
    lower, upper = max(map(min, legs)), min(map(max, legs))
    return (lower, upper) if lower < upper else None


def _area_ratio(pivots, candidate, histogram):
    """Compare the latest two same-direction swings anchored at opposite fractals."""
    prior = pivots[:-1] if pivots and pivots[-1].side == candidate.side else pivots
    if len(prior) < 3 or prior[-3].at < 34:
        return None
    start, previous, turn = prior[-3:]
    sign = 1 if candidate.side == TOP else -1
    if sign * (candidate.price - previous.price) <= 0:
        return None
    old = np.maximum(sign * histogram[start.at + 1 : previous.at + 1], 0).sum()
    new = np.maximum(sign * histogram[turn.at + 1 : candidate.at + 1], 0).sum()
    return float(new / old) if old > 0 and new > 0 else None


@dataclass
class Setup:
    pivot: Pivot
    unit: float
    spread: float
    wick: float
    level: float | None
    zone: tuple[float, float] | None
    ratio: float | None
    origin: int
    comparison: dict | None

    def event(self, stage, t, bar):
        time = int(bar.date.timestamp())
        return {
            "time": time,
            "stage": stage,
            "side": self.pivot.side,
            "price": float(bar.close),
            "pivot_time": self.origin,
            "extreme": float(self.pivot.price),
            "unit": self.unit,
            "multiple": self.spread / self.unit,
            "wick": self.wick,
            "ratio": self.ratio,
            "zone": self.zone,
            "level": self.level,
            "delay_bars": t - self.pivot.at,
            "comparison": self.comparison,
        }


def _setup(t, bar, side, unit, pivots, momentum):
    top = side == TOP
    pivot = Pivot(t, side, bar.high if top else bar.low)
    spread = bar.high - bar.low
    wick = bar.high - max(bar.open, bar.close) if top else min(bar.open, bar.close) - bar.low
    zone = _overlap(pivots)
    previous = next((p.price for p in reversed(pivots) if p.side != side), None)
    same_side = next((p for p in reversed(pivots) if p.side == side), None)
    level = None
    if zone and previous is not None:
        level = min(previous, zone[0]) if top else max(previous, zone[1])
    return Setup(
        pivot,
        float(unit),
        spread,
        wick / spread,
        level,
        zone,
        _area_ratio(pivots, pivot, momentum.histogram),
        int(bar.date.timestamp()),
        momentum.compare(pivot, same_side, top),
    )


@dataclass
class Retest:
    setup: Setup
    local_at: int
    broken_at: int | None = None

    def advance(self, t, bar, lower_mean):
        """A break and a retest cannot be inferred from one OHLC candle."""
        setup = self.setup
        top = setup.pivot.side == TOP
        sign = -1 if top else 1
        wick = bar.high if top else bar.low
        if t - self.local_at > TREND_WINDOW or sign * (wick - setup.pivot.price) < 0:
            return "invalid"
        outside = sign * (bar.close - setup.level) > 0
        if self.broken_at is None:
            if outside:
                self.broken_at = int(bar.date.timestamp())
            return "waiting"
        if not outside:
            return "invalid"
        if sign * (wick - setup.level) > 0.25 * setup.unit:
            return "waiting"
        if lower_mean is None or sign * (bar.close - lower_mean) <= 0:
            return "waiting"
        return "trend"


def _confirmed_local(setup, bar, rows, t):
    if setup is None or setup.spread < 1.5 * setup.unit:
        return False
    p = setup.pivot.at
    mid = (rows[p].low + rows[p].high) / 2
    if setup.pivot.side == TOP:
        return bar.close <= mid and max(b.high for b in rows[p + 1 : t + 1]) <= setup.pivot.price
    return bar.close >= mid and min(b.low for b in rows[p + 1 : t + 1]) >= setup.pivot.price


def _advance(active, t, bar, lower_mean, events):
    for side, test in list(active.items()):
        result = test.advance(t, bar, lower_mean)
        if result == "trend":
            event = test.setup.event("trend", t, bar)
            event.update(break_time=test.broken_at, lower_mean=lower_mean)
            events.append(event)
        if result != "waiting":
            del active[side]


def _segment(bars, lower_means, chart):
    bars = bars.reset_index(drop=True)
    rows = list(bars.itertuples(index=False))
    unit = (bars.high - bars.low).shift().rolling(LOOKBACK).mean().to_numpy()
    up = (bars.high > bars.high.shift().rolling(LOOKBACK).max()).to_numpy()
    down = (bars.low < bars.low.shift().rolling(LOOKBACK).min()).to_numpy()
    momentum = Momentum(bars)
    found = dict(fractals(bars.high, bars.low))
    setups, active, pivots, events = {}, {}, [], []
    for t, bar in enumerate(rows):
        pivot = found.get(t)
        if pivot:
            setup = setups.get((pivot.at, pivot.side))
            if _confirmed_local(setup, bar, rows, t):
                events.append(setup.event("local", t, bar))
                active.clear()
                if setup.level is not None:
                    active[pivot.side] = Retest(setup, t)
            pivots = [*pivots[-3:], pivot]
        _advance(active, t, bar, lower_means.get(int(bar.date.timestamp())), events)
        if t < WARMUP or up[t] == down[t] or unit[t] <= 0 or bar.high <= bar.low:
            continue
        side = TOP if up[t] else BOTTOM
        setup = _setup(t, bar, side, unit[t], pivots, momentum)
        setups[t, side] = setup
        weak = setup.ratio is not None and setup.ratio < 1
        if (setup.spread >= 1.5 * setup.unit and setup.wick >= 0.25) or (
            weak and setup.spread >= setup.unit
        ):
            events.append(setup.event("watch", t, bar))
    _add_momentum(events, momentum, rows, chart)
    return events


def _add_momentum(events, momentum, rows, chart):
    positions = {time: i for i, time in enumerate(momentum.times)}
    for event in events:
        i = positions[event["time"]]
        reading = momentum.reading(i, event["side"] == TOP)
        event["momentum"] = reading
        grade = event["stage"]
        if grade == "local" and event["comparison"] and event["comparison"]["divergence"]:
            grade = "strong"
        elif grade != "trend" and reading["turn"]:
            grade = "turn"
        event["grade"] = grade
    if chart is not None:
        chart["oscillators"].extend(momentum.series(WARMUP))
        chart["macd"].extend(momentum.macd_series())
        if "breaches" not in chart:
            return
        # Retrospective status is separate from immutable events and never used to filter them.
        for origin, event in {s["pivot_time"]: s for s in events}.items():
            top = event["side"] == TOP
            for j in range(positions[origin] + 1, len(rows)):
                value = rows[j].high if top else rows[j].low
                if (top and value > event["extreme"]) or (not top and value < event["extreme"]):
                    chart["breaches"][str(origin)] = {
                        "time": momentum.times[j],
                        "price": float(value),
                    }
                    break


def chan_events(
    candles: pd.DataFrame, timeframe: str, *, as_of: pd.Timestamp, lower_means: dict | None = None
) -> list:
    """Return immutable closed observations. Reset everything at missing or empty candles.

    lower_means maps each opening epoch (seconds) to the mean of its verified sub-bar closes.
    An absent reading disables trend confirmation on that candle.
    """
    return _evaluate(candles, timeframe, as_of, lower_means, None)


def chan_chart(candles, timeframe, *, as_of, lower_means=None, breaches: bool = True):
    """Return closed observations and indicators, optionally including retrospective research."""
    chart = {"oscillators": [], "macd": []}
    if breaches:
        chart["breaches"] = {}
    chart["structure"] = _evaluate(candles, timeframe, as_of, lower_means, chart)
    return chart


def _evaluate(candles, timeframe, as_of, lower_means, chart):
    if timeframe not in LOWER:
        raise ValueError("Unsupported structure timeframe")
    interval = pd.Timedelta(seconds=SECONDS[timeframe])
    bars = validated_bars(candles, last_open=as_of - interval, interval=interval)
    if "volume" in bars:
        bars = bars.loc[bars.volume.gt(0) & np.isfinite(bars.volume)]
    groups = bars.date.diff().ne(interval).cumsum()
    events = []
    for _, group in bars.groupby(groups, sort=False):
        if len(group) > WARMUP:
            events.extend(_segment(group, lower_means or {}, chart))
    for event in events:
        event["closed_at"] = event["time"] + SECONDS[timeframe]
    rank = {"watch": 0, "local": 1, "trend": 2}
    return sorted(events, key=lambda e: (e["time"], rank[e["stage"]]))
