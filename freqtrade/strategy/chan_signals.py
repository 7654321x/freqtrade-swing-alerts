"""Causal Chan observations. The price engine alone decides where each leg ends."""

from math import isfinite

from freqtrade.strategy.chan_price import price_structure
from freqtrade.strategy.swing_factors import closed_atr_series


DIVERGENCE_AREA_RATIO_MAX = 0.85
# Explicit notification whitelist: independent chart observations are not trade alerts.
KINDS = frozenset(f"{n}{side}" for n in range(1, 4) for side in "SB")


def stroke_macd_area(leg, macd, seconds):
    """Inclusive endpoints. No partial sums across warm-up, holes or unclosed candles."""
    start, end = leg["start"], leg["end"]
    if start >= end or end + seconds > leg["confirmed_at"]:
        return None, None
    up = leg["to_price"] > leg["from_price"]
    area = 0.0
    difs = []
    for t in range(start, end + 1, seconds):
        if t not in macd:
            return None, None
        dif, _, hist = macd[t]
        area += max(0.0, hist if up else -hist)
        difs.append(dif)
    return area, (max if up else min)(difs)


def _ratio(current, reference):
    area = reference.get("macd_area")
    return current["macd_area"] / area if area and current["macd_area"] is not None else None


def classify(leg, locked, zone, retrace_extreme):
    """Use the zone known at this close, never the last zone of a finished chart."""
    if len(locked) < 2:
        return None
    same, prev = locked[-2:]
    up = leg["to_price"] > leg["from_price"]
    sign = 1 if up else -1
    suffix = "S" if up else "B"
    price = leg["to_price"]
    if zone and zone["confirmed_at"] <= leg["confirmed_at"]:
        line = zone["zd" if up else "zg"]
        if (
            sign * (prev["from_price"] - line) >= 0
            and sign * (prev["to_price"] - line) < 0
            and sign * (retrace_extreme - line) < 0
        ):
            return "3" + suffix, line
        edge = zone["gg" if up else "dd"]
        boundary = zone["zg" if up else "zd"]
        if sign * (price - edge) > 0 and sign * (leg["from_price"] - boundary) <= 0:
            # Reference the inbound leg, not a later swing inside the range.
            entry = next(
                (
                    s
                    for s in reversed(locked)
                    if s["end"] <= zone["start"]
                    and sign * (s["to_price"] - s["from_price"]) > 0
                    and min(s["from_price"], s["to_price"]) < zone["zg"]
                    and max(s["from_price"], s["to_price"]) > zone["zd"]
                ),
                None,
            )
            if entry:
                ratio = _ratio(leg, entry)
                dif = leg["dif_extreme"]
                ref = entry["dif_extreme"]
                if (ratio is not None and ratio <= DIVERGENCE_AREA_RATIO_MAX) or (
                    dif is not None and ref is not None and sign * (dif - ref) < 0
                ):
                    leg["area_ratio"] = ratio
                    leg["reference_end"] = entry["end"]
                    return "1" + suffix, price
    broke_origin = sign * (prev["to_price"] - same["from_price"]) < 0
    if (same.get("kind") == "1" + suffix or broke_origin) and sign * (price - same["to_price"]) < 0:
        return "2" + suffix, same["to_price"]
    return None


def _weaker_second_peak(values, mid, after):
    """Find two observed, same-sign local peaks, counting a plateau as one peak."""
    first, second = max(values[:mid]), max(values[mid:])
    if not 0 < second <= DIVERGENCE_AREA_RATIO_MAX * first:
        return False
    samples = [(i, v) for i, v in enumerate(values) if not i or v != values[i - 1]]
    if after is not None and isfinite(after) and after != values[-1]:
        samples.append((len(values), after))  # confirms an endpoint peak; never a candidate itself
    peaks = [
        (i, v)
        for (_, a), (i, v), (_, b) in zip(samples, samples[1:], samples[2:], strict=False)
        if a < v > b
    ]
    return any(i < mid and v == first for i, v in peaks) and any(
        i >= mid and v == second for i, v in peaks
    )


def _body_engulfing(leg, prices, sign, seconds):
    """The immediate confirmation bar must engulf the actual extreme candle's body."""
    pivot_time = leg["end"]
    if leg["confirmed_at"] != pivot_time + 2 * seconds:
        return False
    _, _, old_o, old_c = prices[pivot_time]
    _, _, new_o, new_c = prices[pivot_time + seconds]
    # Reflect bearish and bullish engulfing around zero. A shared edge is valid
    # only when the other edge expands the real body; dojis never qualify.
    old_o, old_c, new_o, new_c = (sign * x for x in (old_o, old_c, new_o, new_c))
    return old_o < old_c and new_o >= old_c and new_c <= old_o and (new_o > old_c or new_c < old_o)


def _extreme_evidence(leg, atr, macd, extremes, seconds):
    """The pivot confirmation close, not the later lock close, must support the reversal."""
    if not atr or not isfinite(atr) or atr <= 0:
        return None
    span = leg["to_price"] - leg["from_price"]
    if abs(span) < 3.0 * atr:
        return None
    sign = 1 if span > 0 else -1
    if sign * (leg["to_price"] - leg["confirm_price"]) >= 1.2 * atr:
        return "atr_reversal"
    pivot, right = leg["end"], leg["end"] + seconds
    if pivot in extremes and right in extremes and _body_engulfing(leg, extremes, sign, seconds):
        return "body_engulfing"
    times = range(leg["start"], leg["end"] + 1, seconds)
    mid = len(times) // 2
    if mid < 2 or not all(t in macd for t in times):
        return None
    prices = [sign * extremes[t][0 if sign == 1 else 1] for t in times]
    if max(prices[mid:]) <= max(prices[:mid]):
        return None
    next_t = leg["end"] + seconds
    next_row = macd.get(next_t) if next_t + seconds <= leg["confirmed_at"] else None
    for col, why in ((2, "hist_divergence"), (0, "dif_divergence")):
        values = [sign * macd[t][col] for t in times]
        if not all(isfinite(v) for v in values):
            continue
        if _weaker_second_peak(values, mid, sign * next_row[col] if next_row else None):
            return why
    return None


def compute_chase_and_pullback(side, extreme, confirm_price, closed_atr):
    if extreme == 0:
        raise ValueError("extreme must be nonzero")
    delta = extreme - confirm_price
    pct = abs(delta) / extreme
    ratio = (
        abs(delta) / closed_atr if closed_atr and isfinite(closed_atr) and closed_atr > 0 else None
    )
    return dict(
        drift_pct=pct,
        drift_atr=ratio,
        chase_risk=bool(pct >= 0.015 or (ratio is not None and ratio >= 1)),
        pullback_382=round(confirm_price + delta * 0.382, 8),
        pullback_500=round(confirm_price + delta * 0.5, 8),
    )


def _locked_extreme_event(leg, prior_gg, prior_dd, close, atr, macd, extremes, seconds):
    up = leg["to_price"] > leg["from_price"]
    if leg.get("kind") or (leg["to_price"] <= prior_gg if up else leg["to_price"] >= prior_dd):
        return None
    why = _extreme_evidence(leg, atr.get(leg["confirmed_at"]), macd, extremes, seconds)
    if why is None:
        return None
    known = leg["locked_at"]
    side = "short" if up else "long"
    return dict(
        **compute_chase_and_pullback(side, leg["to_price"], close, atr.get(known)),
        kind="XS" if up else "XB",
        side=side,
        pivot_time=leg["end"],
        extreme=leg["to_price"],
        pivot_confirmed_at=leg["confirmed_at"],
        confirmed_at=known,
        confirm_price=close,
        invalidation_price=leg["to_price"],
        extreme_reason=why,
        area_ratio=None,
        reference_end=None,
    )


def chan_analysis(bars, interval, as_of, macd_rows, stroke_mode="new", *, changes=None):
    closed = bars.loc[bars.date + interval <= as_of]
    if "volume" not in closed:
        closed = closed.assign(volume=1)
    atr = {
        int((date + interval).timestamp()): value
        for date, value in zip(closed.date, closed_atr_series(closed, interval), strict=True)
    }
    seconds = int(interval.total_seconds())
    macd = {t: values for t, *values in macd_rows if t + seconds <= as_of.timestamp()}
    extremes = {
        int(b.date.timestamp()): (b.high, b.low, b.open, b.close)
        for b in bars.itertuples()
        if b.date + interval <= as_of
    }
    signals = []
    emitted = set()

    def observe(leg, locked, zone):
        # Only the provisional tail can change. Copy every emitted decision.
        if changes is not None:
            changes[leg["confirmed_at"]] = ([zone.copy()] if zone else [], locked[-2:])
        up = leg["to_price"] > leg["from_price"]
        leg["macd_area"], leg["dif_extreme"] = stroke_macd_area(leg, macd, seconds)
        leg["area_ratio"] = _ratio(leg, locked[-2]) if len(locked) >= 2 else None
        leg["reference_end"] = locked[-2]["end"] if len(locked) >= 2 else None
        prices = (
            extremes[t][0 if up else 1]
            for t in range(leg["start"] + seconds, leg["confirmed_at"], seconds)
        )
        decision = classify(leg, locked, zone, (max if up else min)(prices))
        # Extensions rebuild the tail dict. Recover its strongest confirmed kind
        # from the same per-start history used for event deduplication.
        suffix = "S" if up else "B"
        for rank in ("1", "3", "2"):
            candidate = rank + suffix
            if (leg["start"], candidate) in emitted or (decision and decision[0] == candidate):
                leg["kind"] = candidate
                break
        if not decision:
            return
        kind, invalidation = decision
        # A tail extension is not a second first-retest opportunity.
        key = leg["start"], kind
        if key in emitted:
            return
        emitted.add(key)
        signals.append(
            dict(
                **compute_chase_and_pullback(
                    "short" if up else "long",
                    leg["to_price"],
                    leg["confirm_price"],
                    atr.get(leg["confirmed_at"]),
                ),
                kind=kind,
                side="short" if up else "long",
                pivot_time=leg["end"],
                extreme=leg["to_price"],
                confirmed_at=leg["confirmed_at"],
                confirm_price=leg["confirm_price"],
                invalidation_price=invalidation,
                area_ratio=leg["area_ratio"],
                reference_end=leg["reference_end"],
            )
        )

    def observe_lock(leg, prior_gg, prior_dd, close):
        event = _locked_extreme_event(leg, prior_gg, prior_dd, close, atr, macd, extremes, seconds)
        if event:
            signals.append(event)

    geometry = price_structure(
        bars,
        interval=interval,
        as_of=as_of,
        stroke_mode=stroke_mode,
        on_stroke=observe,
        on_lock=observe_lock,
    )
    position = "none"
    if any(level["kind"] == "zg" for level in geometry["key_levels"]):
        zone = geometry["zones"][-1]
        close = bars.loc[bars.date + interval <= as_of, "close"].iloc[-1]
        position = "above" if close > zone["zg"] else "below" if close < zone["zd"] else "inside"
    # Snapshot only: even an extension with no new trade event has a fresh confirmation.
    latest = None
    if geometry["fractals"]:
        f = geometry["fractals"][-1]
        known = f["closed_at"]
        side = "short" if f["side"] == "top" else "long"
        value = atr.get(known)
        latest = dict(
            side=side,
            pivot_time=f["pivot_time"],
            confirmed_at=known,
            extreme=f["extreme"],
            confirm_price=f["price"],
            atr=value if value and isfinite(value) else None,
            **compute_chase_and_pullback(side, f["extreme"], f["price"], value),
        )
    return {
        "chan_price": geometry,
        "chan_signals": signals,
        "chan_position": position,
        "latest_pullback": latest,
    }
