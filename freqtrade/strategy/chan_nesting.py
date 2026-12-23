"""Match closed child fractals to the parent levels known at the pivot open."""

from math import isfinite

import pandas as pd

from freqtrade.strategy.chan_price import price_structure
from freqtrade.strategy.chan_structure import LOWER, SECONDS
from freqtrade.strategy.swing_factors import closed_atr_series


def parent_watch_zones(parent_zones, parent_strokes, parent_atr):
    a = parent_atr
    if not a or not isfinite(a) or a <= 0:
        return []
    bands = []

    def add(side, kind, low, high):
        bands.append((side, kind, low, high, high if side == "top" else low))

    if parent_zones:
        z = parent_zones[-1]
        zg, zd = z["zg"], z["zd"]
        if z["status"] == "broken_down":
            add("top", "3S_zone", zd - 0.8 * a, zd)
        if z["status"] == "broken_up":
            add("bottom", "3B_zone", zg, zg + 0.8 * a)
        for ref in (zg, z["gg"]):
            add("top", "top_zone", ref - 0.5 * a, ref + 0.8 * a)
        for ref in (zd, z["dd"]):
            add("bottom", "bottom_zone", ref - 0.8 * a, ref + 0.5 * a)
    for leg in [s for s in parent_strokes if s["locked_at"] is not None][-2:]:
        ref = leg["to_price"]
        if ref > leg["from_price"]:
            add("top", "top_zone", ref - 0.5 * a, ref + 0.8 * a)
        else:
            add("bottom", "bottom_zone", ref - 0.8 * a, ref + 0.5 * a)
    return bands


def parent_timeline(bars, interval, changes):
    """Use immutable copies at each lock, never a final zone's later extrema."""
    result = {}
    state = ([], [])
    step = int(interval.total_seconds())
    atr = closed_atr_series(bars, interval)
    for bar, value in zip(bars.itertuples(), atr, strict=True):
        end = int(bar.date.timestamp()) + step
        if end - step not in result:
            state = ([], [])
        state = changes.get(end, state)
        result[end] = parent_watch_zones(*state, value)
    return result


def nested_early_signals(parent_snapshot, lower_bars, lower_interval, as_of):
    tf = parent_snapshot["timeframe"]
    width = SECONDS[tf]
    if lower_bars.empty or lower_interval != pd.Timedelta(seconds=SECONDS[LOWER[tf]]):
        return []
    closed = lower_bars.loc[lower_bars.date + lower_interval <= as_of]
    if "volume" in closed:
        closed = closed.loc[closed.volume.gt(0)]
    if closed.empty:
        return []
    mids = {int(b.date.timestamp()): (b.high + b.low) / 2 for b in closed.itertuples()}
    events = []
    seen = set()
    last = {}
    for f in price_structure(closed, interval=lower_interval, as_of=as_of)["fractals"]:
        pivot = f["pivot_time"]
        top = f["side"] == "top"
        if (f["price"] - mids[pivot]) * (1 if top else -1) >= 0:
            continue
        parent = pivot // width * width
        for side, kind, low, high, stop in parent_snapshot["bands"].get(parent, ()):
            if f["side"] == side and low <= f["extreme"] <= high:
                # The first matching band owns the pivot, even during cooldown.
                if (parent, side) in seen:
                    break
                previous = last.get((side, kind))
                if previous and f["closed_at"] - previous["closed_at"] < width:
                    stronger = (f["extreme"] - previous["extreme"]) * (1 if top else -1) > 0
                    if not stronger:
                        break
                seen.add((parent, side))
                last[side, kind] = f
                events.append(
                    dict(
                        kind="nested_top_short" if top else "nested_bottom_long",
                        parent_zone_kind=kind,
                        lower_timeframe=LOWER[tf],
                        pivot_time=pivot,
                        extreme=f["extreme"],
                        confirmed_at=f["closed_at"],
                        confirm_price=f["price"],
                        invalidation_price=stop,
                    )
                )
                break
    return events
