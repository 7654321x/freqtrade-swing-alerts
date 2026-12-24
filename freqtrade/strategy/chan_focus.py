"""Display-only selection. Never rewrite the confirmed event streams."""

from freqtrade.strategy.chan_signals import DIVERGENCE_AREA_RATIO_MAX


def tier(signal, strong_area_cap=DIVERGENCE_AREA_RATIO_MAX):
    ratio = signal.get("area_ratio")
    if signal["kind"] in ("2S", "2B", "3S", "3B") or (
        signal["kind"] in ("1S", "1B") and ratio is not None and ratio <= strong_area_cap
    ):
        return "A"
    return "B"


def select_focus_signals(
    chan_price, chan_signals, chan_nested, strong_area_cap=DIVERGENCE_AREA_RATIO_MAX
):
    best = {}
    strokes = chan_price.get("strokes", [])
    preferred = {"3S_zone", "3B_zone", "top_zone", "bottom_zone"}
    for event in chan_nested:
        at = event["confirmed_at"]
        # A later locked pivot must not assign an earlier event to a future wave.
        wave = next(
            (
                s["start"]
                for s in reversed(strokes)
                if s.get("known_at", s.get("confirmed_at", s["start"])) <= at
            ),
            0,
        )
        key = wave, event["kind"]
        sign = 1 if event["kind"] == "nested_top_short" else -1
        score = (event.get("parent_zone_kind") in preferred, sign * event["extreme"])
        if key not in best or score > best[key][0]:
            best[key] = score, event
    return {
        "signals": [dict(s, tier=tier(s, strong_area_cap)) for s in chan_signals],
        "nested": sorted((e.copy() for _, e in best.values()), key=lambda e: e["confirmed_at"]),
    }
