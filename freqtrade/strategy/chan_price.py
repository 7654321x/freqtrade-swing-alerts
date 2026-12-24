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
    return _bounds([p.price for p in pivots[-4:]])


def _bounds(prices):
    legs = list(pairwise(prices))
    lower, upper = max(map(min, legs)), min(map(max, legs))
    return (lower, upper) if lower < upper else None


class _Endpoint(NamedTuple):
    index: int  # Time in merged candles, not the raw row number.
    pivot: Pivot


@dataclass
class _StrokeRun:
    ends: list[_Endpoint] = field(default_factory=list)
    skipped: float | None = None

    def add(self, point: _Endpoint, mode: str) -> bool:
        """Return False if a fast reversal breaks the origin before a legal next leg."""
        if not self.ends:
            self.ends.append(point)
            return True
        last, pivot = self.ends[-1], point.pivot
        direction = 1 if pivot.side == TOP else -1
        if direction * (pivot.price - last.pivot.price) <= 0:
            return True
        if pivot.side == last.pivot.side:
            self.ends[-1] = point
            self.skipped = None
        elif self.skipped is not None and direction * (pivot.price - self.skipped) < 0:
            # A later, weaker fractal must not draw a leg through an earlier extreme.
            return True
        elif point.index - last.index >= 4:
            # Leave one free merged candle between the two three-candle fractals.
            self.ends.append(point)
            self.skipped = None
        elif len(self.ends) > 1 and direction * (pivot.price - self.ends[-2].pivot.price) > 0:
            if mode == "classic":
                return False
            self.ends.append(point)
            self.skipped = None
        else:
            self.skipped = pivot.price
        return True


def _extend_zone(locked, zones, start):
    """Only a newly locked leg can grow a zone. Never rewrite its initial intersection."""
    leg = locked[-1]
    low, high = sorted((leg["from_price"], leg["to_price"]))
    if zones and zones[-1]["end"] == leg["start"]:
        z = zones[-1]
        if low < z["zg"] and high > z["zd"]:
            z["end"] = leg["end"]
            for key, value in (("gg", high), ("dd", low)):
                if (key == "gg" and value > z[key]) or (key == "dd" and value < z[key]):
                    z[key] = value
                    z[key + "_at"] = leg["locked_at"]
            return start
        z["status"] = "broken_up" if low >= z["zg"] else "broken_down"
        start = len(locked) - 1
    if len(locked) - start >= 3:
        legs = locked[-3:]
        prices = [legs[0]["from_price"], *(s["to_price"] for s in legs)]
        bounds = _bounds(prices)
        if bounds:
            zd, zg = bounds
            known = leg["locked_at"]
            zones.append(
                dict(
                    start=legs[0]["start"],
                    end=leg["end"],
                    low=zd,
                    high=zg,
                    zd=zd,
                    zg=zg,
                    gg=max(prices),
                    dd=min(prices),
                    status="active",
                    confirmed_at=known,
                    gg_at=known,
                    dd_at=known,
                )
            )
    return start


def build_key_levels(zones, locked):
    levels = []
    if zones:
        z = zones[-1]
        for key in ("zg", "zd", "gg", "dd"):
            levels.append(
                dict(
                    kind=key,
                    label=key.upper(),
                    price=z[key],
                    since=z.get(key + "_at", z["confirmed_at"]),
                )
            )
    for leg in locked[-2:]:
        up = leg["to_price"] > leg["from_price"]
        levels.append(
            dict(
                kind="last_top" if up else "last_bottom",
                label="鍓嶉珮" if up else "鍓嶄綆",
                price=leg["to_price"],
                since=leg["locked_at"],
            )
        )
    return levels


def detect_early_warning(closed_bars, live_bar, interval, now):
    """Preview only the current candle without appending it to confirmed geometry."""
    if live_bar is None or len(closed_bars) < 5:
        return None
    date = live_bar["date"]
    if date != now.floor(interval) or live_bar.get("volume", 1) <= 0:
        return None
    recent = closed_bars.tail(5)
    if (
        recent.date.iloc[-1] + interval != date
        or not recent.date.diff().iloc[1:].eq(interval).all()
    ):
        return None
    elapsed = (now - date) / interval
    price = float(live_bar["close"])
    previous = recent.close.iloc[-1]

    def warning(side, reason, extreme):
        return dict(
            side=side,
            reason=reason,
            time=int(date.timestamp()),
            live_price=price,
            pivot_extreme=float(extreme),
            elapsed_ratio=round(elapsed, 3),
        )

    top = recent.iloc[::-1].loc[lambda x: x.high == x.high.max()].iloc[0]
    bottom = recent.iloc[::-1].loc[lambda x: x.low == x.low.min()].iloc[0]
    if price < top.low <= previous:
        return warning(TOP, "structure_break", top.high)
    if price > bottom.high >= previous:
        return warning(BOTTOM, "structure_break", bottom.low)
    if elapsed >= 0.75:
        start = closed_bars.date.diff().ne(interval).to_numpy().nonzero()[0][-1]
        tail = closed_bars.iloc[start:]
        for _, t, pivot in _indexed_fractals(
            [*tail.high, live_bar["high"]], [*tail.low, live_bar["low"]]
        ):
            if t == len(tail):
                return warning(pivot.side, "late_fractal", pivot.price)
    return None


def price_structure(
    candles: pd.DataFrame,
    *,
    interval: pd.Timedelta,
    as_of: pd.Timestamp,
    stroke_mode="new",
    on_stroke=None,
    on_lock=None,
) -> dict:
    """Emit provisional tails on observation; notify locks before the leg can alter its zone."""
    if stroke_mode not in ("classic", "new"):
        raise ValueError("Unsupported stroke mode")
    bars = validated_bars(candles, last_open=as_of - interval, interval=interval)
    events, strokes, zones, levels = [], [], [], []
    seconds = int(interval.total_seconds())
    # Only confirmed zones contribute. Track extrema as each zone grows, even across gaps.
    prior_gg, prior_dd = float("-inf"), float("inf")
    for _, group in bars.groupby(bars.date.diff().ne(interval).cumsum(), sort=False):
        times = [int(date.timestamp()) for date in group.date]
        closes = group.close.to_numpy()
        run = _StrokeRun()
        locked, local_zones, start = [], [], 0
        tail = None
        for index, t, pivot in _indexed_fractals(group.high, group.low):
            known = times[t] + seconds
            event = dict(
                stage="fractal",
                side=pivot.side,
                time=times[t],
                closed_at=known,
                price=float(closes[t]),
                pivot_time=times[pivot.at],
                extreme=float(pivot.price),
                delay_bars=t - pivot.at,
            )
            events.append(event)
            point = _Endpoint(index, pivot)
            count = len(run.ends)
            continuous = run.add(point, stroke_mode)
            if tail and (not continuous or len(run.ends) > count):
                tail["locked_at"] = known
                if on_lock:
                    on_lock(tail, prior_gg, prior_dd, event["price"])
                locked.append(tail)
                start = _extend_zone(locked, local_zones, start)
                if local_zones:
                    prior_gg = max(prior_gg, local_zones[-1]["gg"])
                    prior_dd = min(prior_dd, local_zones[-1]["dd"])
                tail = None
            if not continuous:
                levels = build_key_levels(local_zones, locked) or levels
                strokes.extend(locked)
                zones.extend(local_zones)
                locked, local_zones, start = [], [], 0
                run = _StrokeRun([point])
                continue
            if len(run.ends) < 2 or run.ends[-1].pivot != pivot:
                continue
            prior = run.ends[-2]
            # Keep the first observation time even when the provisional endpoint extends.
            known_at = tail["known_at"] if tail else known
            tail = dict(
                known_at=known_at,
                start=times[prior.pivot.at],
                end=times[pivot.at],
                from_price=float(prior.pivot.price),
                to_price=float(pivot.price),
                confirmed_at=known,
                confirm_price=event["price"],
                locked_at=None,
            )
            if on_stroke:
                on_stroke(tail, locked, local_zones[-1] if local_zones else None)
        levels = build_key_levels(local_zones, locked) or levels
        strokes.extend(locked)
        if tail:
            strokes.append(tail)
        zones.extend(local_zones)
    return dict(
        fractals=events, strokes=strokes, zones=zones, key_levels=levels, stroke_mode=stroke_mode
    )
