"""Causal segment centres and their observations, separate from pen-level signals."""

from dataclasses import dataclass, field

from freqtrade.strategy.chan_segments import segment_runs
from freqtrade.strategy.chan_signals import DIVERGENCE_AREA_RATIO_MAX, stroke_macd_area


def _intersection(units):
    low = max(unit["low"] for unit in units)
    high = min(unit["high"] for unit in units)
    return (low, high) if low < high else None


def _intersects(zone, segment):
    return segment["high"] >= zone["zd"] and segment["low"] <= zone["zg"]


def _outside(zone, segment):
    if segment["direction"] == "up" and segment["to_price"] > zone["zg"]:
        return 1
    if segment["direction"] == "down" and segment["to_price"] < zone["zd"]:
        return -1
    return 0


def _range_members(box):
    return {"low": box["dd"], "high": box["gg"]}


@dataclass
class _Centres:
    units: list
    areas: list
    close_prices: dict
    zones: list = field(default_factory=list)
    higher: list = field(default_factory=list)
    signals: list = field(default_factory=list)
    active: dict | None = None
    previous: dict | None = None
    last_member: int = -1
    start_search: int = 0
    departure: tuple | None = None
    next_second: tuple | None = None
    extensions: list = field(default_factory=list)

    def _emit(self, number, buy, pivot, at, zone, reason, source=None):
        segment = self.units[pivot]
        known = self.units[at]["confirmed_at"]
        signal = {
            "kind": f"{number}{'B' if buy else 'S'}",
            "side": "long" if buy else "short",
            "pivot_time": segment["end"],
            "extreme": segment["to_price"],
            "confirmed_at": known,
            "confirm_price": self.close_prices.get(known),
            "invalidation_price": segment["low" if buy else "high"],
            "reason": reason,
            "zone_start": zone["start"],
        }
        if source is not None:
            signal["reference_end"] = self.units[source]["end"]
            signal["area_ratio"] = self._area_ratio(pivot, source)
        self.signals.append(signal)

    def _area_ratio(self, current, reference):
        a, b = self.areas[current], self.areas[reference]
        return a / b if a is not None and b else None

    def _first_reference(self, i, direction):
        zone, prior = self.active, self.previous
        current = self.units[i]
        if direction > 0:
            qualified = prior and zone["zd"] > prior["zg"] and current["to_price"] > zone["gg"]
        else:
            qualified = prior and zone["zg"] < prior["zd"] and current["to_price"] < zone["dd"]
        if not qualified:
            return None
        anchor = zone["start"]
        for j in range(i - 1, -1, -1):
            unit = self.units[j]
            if unit["end"] > anchor or unit["direction"] != current["direction"]:
                continue
            if not _intersects(zone, unit):
                continue
            ratio = self._area_ratio(i, j)
            return j if ratio is not None and ratio <= DIVERGENCE_AREA_RATIO_MAX else None
        return None

    def _second(self, i):
        if self.next_second is None:
            return
        first, buy, zone = self.next_second
        if i < first + 2:
            return
        self.next_second = None
        current, original = self.units[i], self.units[first]
        if current["direction"] != original["direction"]:
            return
        limited = current["low"] >= original["low"] if buy else current["high"] <= original["high"]
        if limited:
            self._emit(2, buy, i, i, zone, "holds_first_extreme")
        else:
            ratio = self._area_ratio(i, first)
            if ratio is not None and ratio <= DIVERGENCE_AREA_RATIO_MAX:
                self._emit(2, buy, i, i, zone, "weaker_retest", source=first)

    def _open(self, i):
        if i - self.start_search < 2:
            return
        members = self.units[i - 2 : i + 1]
        bounds = _intersection(members)
        if bounds is None:
            return
        low, high = bounds
        first, last = members[0], members[-1]
        zone = {
            "start": first["start"],
            "end": last["end"],
            "formed_end": last["end"],
            "zd": low,
            "zg": high,
            "dd": min(member["low"] for member in members),
            "gg": max(member["high"] for member in members),
            "confirmed_at": last["confirmed_at"],
            "segment_count": 3,
            "status": "active",
            "closed_at": None,
        }
        if self.zones:
            self.previous = self.zones[-1]
            self._expand(self.previous, zone, i - 2)
        self.active = zone
        self.zones.append(zone)
        self.last_member = i
        self.extensions = []

    def _expand(self, previous, new, start):
        if previous["zg"] > new["zd"] and new["zg"] > previous["zd"]:
            return
        # The preceding centre, one connecting segment, and the new centre.
        if start < 1:
            return
        connector = self.units[start - 1]
        if connector["start"] != previous["end"] or connector["end"] != new["start"]:
            return
        bounds = _intersection([_range_members(previous), connector, _range_members(new)])
        if bounds:
            low, high = bounds
            self.higher.append(
                {
                    "kind": "expansion",
                    "level": 2,
                    "start": previous["start"],
                    "end": new["formed_end"],
                    "zd": low,
                    "zg": high,
                    "confirmed_at": new["confirmed_at"],
                    "source_centres": [previous["start"], new["start"]],
                    "status": "formed",
                }
            )

    def _extend(self, i):
        zone = self.active
        known = self.units[i]["confirmed_at"]
        for j in range(self.last_member + 1, i + 1):
            item = self.units[j]
            zone["end"] = item["end"]
            zone["gg"] = max(zone["gg"], item["high"])
            zone["dd"] = min(zone["dd"], item["low"])
            zone["segment_count"] += 1
            if zone["segment_count"] == 9 * 3 ** len(self.extensions):
                upgrade = {
                    "kind": "extension",
                    "level": len(self.extensions) + 2,
                    "start": zone["start"],
                    "end": item["end"],
                    "zd": zone["zd"],
                    "zg": zone["zg"],
                    "confirmed_at": known,
                    "segment_count": zone["segment_count"],
                    "source_centres": [zone["start"]],
                    "status": "active",
                }
                self.higher.append(upgrade)
                self.extensions.append(upgrade)
        self.last_member = i
        for item in self.extensions:
            item.update(end=zone["end"], segment_count=zone["segment_count"])

    def _close(self, i, side):
        known = self.units[i]["confirmed_at"]
        status = "broken_up" if side > 0 else "broken_down"
        self.active.update(status=status, closed_at=known)
        for item in self.extensions:
            item.update(status=status, closed_at=known)
        self.active = None
        self.start_search = i

    def advance(self, i):
        self._second(i)
        unit, zone = self.units[i], self.active
        if zone is None:
            self._open(i)
            return
        if self.departure:
            depart, side, reference = self.departure
            self.departure = None
            if _intersects(zone, unit):
                if reference is not None:
                    buy = side < 0
                    self._emit(1, buy, depart, i, zone, "divergence_and_return", reference)
                    self.next_second = (depart, buy, zone)
                self._extend(i)
            else:
                self._emit(3, side > 0, i, i, zone, "pullback_outside_centre")
                self._close(i, side)
            return
        if not _intersects(zone, unit):
            self._close(i, 1 if unit["low"] > zone["zg"] else -1)
        elif side := _outside(zone, unit):
            self.departure = (i, side, self._first_reference(i, side))
        else:
            self._extend(i)


def _chain(index, start, count):
    members = []
    for _ in range(count):
        item = index.get(start)
        if item is None:
            break
        members.append(item)
        start = item["end"]
    return members


def _audit_segment(segment, fixed, as_of):
    issues = []
    count = segment["stroke_count"]
    known = segment["confirmed_at"]
    if not (
        segment["start"] < segment["end"]
        and count >= 3
        and count % 2 == 1
        and segment["low"] <= min(segment["from_price"], segment["to_price"])
        and segment["high"] >= max(segment["from_price"], segment["to_price"])
    ):
        issues.append("segment_geometry")
    if known is not None and not segment["end"] < known <= as_of:
        issues.append("segment_time")
    members = _chain(fixed, segment["start"], count)
    if (
        len(members) != count
        or len(members) < 3
        or members[-1]["end"] != segment["end"]
        or members[-1]["locked_at"] > (known if known is not None else as_of)
    ):
        return [*issues, "segment_stroke_members"]
    first_three = [
        {"low": min(s["from_price"], s["to_price"]), "high": max(s["from_price"], s["to_price"])}
        for s in members[:3]
    ]
    if _intersection(first_three) is None:
        issues.append("segment_opening_overlap")
    return issues


def _audit_centres(base, higher, completed, as_of):
    violations = []
    for zone in base.values():
        if not zone["zd"] < zone["zg"] or not zone["start"] < zone["confirmed_at"] <= as_of:
            violations.append("centre_geometry_or_time")
        opening = _chain(completed, zone["start"], 3)
        if len(opening) != 3 or (
            _intersection(opening) != (zone["zd"], zone["zg"])
            or opening[-1]["end"] != zone["formed_end"]
            or opening[-1]["confirmed_at"] != zone["confirmed_at"]
        ):
            violations.append("centre_opening_overlap")
    for zone in higher:
        origins = [base.get(start) for start in zone["source_centres"]]
        if not (
            zone["zd"] < zone["zg"]
            and zone["start"] < zone["confirmed_at"] <= as_of
            and all(origin and origin["confirmed_at"] <= zone["confirmed_at"] for origin in origins)
        ):
            violations.append("higher_centre_geometry_or_time")
    return violations


def _audit(result, strokes, as_of):
    violations = []
    fixed = {
        stroke["start"]: stroke
        for stroke in strokes
        if stroke["locked_at"] is not None and stroke["locked_at"] <= as_of
    }
    completed = {}
    endpoints = {}
    for seg in result["segments"]:
        violations.extend(_audit_segment(seg, fixed, as_of))
        if seg["confirmed_at"] is not None:
            completed[seg["start"]] = seg
            endpoints[seg["end"]] = seg
    base = {zone["start"]: zone for zone in result["segment_zones"]}
    violations.extend(_audit_centres(base, result["higher_zones"], completed, as_of))
    for signal in result["signals"]:
        segment = endpoints.get(signal["pivot_time"])
        zone = base.get(signal["zone_start"])
        if (
            not segment
            or not zone
            or max(segment["confirmed_at"], zone["confirmed_at"]) > signal["confirmed_at"]
        ):
            violations.append("signal_source")
        if not signal["pivot_time"] < signal["confirmed_at"] <= as_of:
            violations.append("signal_time")
    return {"ok": not violations, "violations": violations}


def chan_hierarchy(strokes, bars, interval, as_of, macd_rows):
    """Only fixed strokes and closed indicators can confirm the segment-level layer."""
    through = int(as_of.timestamp())
    seconds = int(interval.total_seconds())
    close_prices = {
        int((row.date + interval).timestamp()): row.close
        for row in bars.loc[bars.date + interval <= as_of].itertuples(index=False)
    }
    macd = {t: values for t, *values in macd_rows if t + seconds <= through}
    result = {"segments": [], "segment_zones": [], "higher_zones": [], "signals": []}
    for run in segment_runs(strokes, through):
        completed = [unit for unit in run if unit["confirmed_at"] is not None]
        for unit in completed:
            unit["confirm_price"] = close_prices.get(unit["confirmed_at"])
        areas = [stroke_macd_area(unit, macd, seconds)[0] for unit in completed]
        engine = _Centres(completed, areas, close_prices)
        for i in range(len(completed)):
            engine.advance(i)
        result["segments"].extend(run)
        result["segment_zones"].extend(engine.zones)
        result["higher_zones"].extend(engine.higher)
        result["signals"].extend(engine.signals)
    result["audit"] = _audit(result, strokes, through)
    return result
