from copy import deepcopy
from itertools import pairwise
from unittest import TestCase

import pandas as pd

from freqtrade.strategy.chan_hierarchy import _audit, _Centres, chan_hierarchy
from freqtrade.strategy.chan_segments import segment_runs


def strokes(prices):
    return [
        {
            "start": i * 60,
            "end": (i + 1) * 60,
            "from_price": a,
            "to_price": b,
            "locked_at": (i + 3) * 60,
        }
        for i, (a, b) in enumerate(pairwise(prices))
    ]


def segments(prices):
    return [
        {
            **s,
            "direction": "up" if s["to_price"] > s["from_price"] else "down",
            "low": min(s["from_price"], s["to_price"]),
            "high": max(s["from_price"], s["to_price"]),
            "confirmed_at": s["locked_at"],
        }
        for s in strokes(prices)
    ]


def geometry(runs):
    return [s for run in runs for s in run]


class ChanHierarchyTests(TestCase):
    def test_feature_turn_uses_later_fixed_stroke_and_stays_in_prefix(self):
        pens = strokes([100, 111, 105, 125, 109, 119, 101, 113, 92, 108, 98, 116, 105, 120, 103])
        done = geometry(segment_runs(pens, pens[-1]["locked_at"]))
        first = done[0]
        self.assertEqual((first["start"], first["end"], first["stroke_count"]), (0, 180, 3))
        self.assertEqual(first["confirmed_at"], pens[5]["locked_at"])
        self.assertEqual(first["rule"], "feature_fractal")
        self.assertEqual(done[1]["start"], first["end"])
        for pen in pens:
            cutoff = pen["locked_at"]
            actual = [s for s in geometry(segment_runs(pens, cutoff)) if s["confirmed_at"]]
            self.assertEqual(
                actual, [s for s in done if s["confirmed_at"] and s["confirmed_at"] <= cutoff]
            )
        self.assertIsNone(geometry(segment_runs(pens, pens[4]["locked_at"]))[-1]["confirmed_at"])

    def test_gapped_turn_waits_for_reverse_fractal_and_can_be_invalidated(self):
        prices = [100, 111, 105, 125, 114, 119, 112, 115, 99, 111, 102, 121]
        pens = strokes(prices)
        earlier = geometry(segment_runs(pens, pens[-2]["locked_at"]))
        self.assertTrue(all(s["confirmed_at"] is None for s in earlier))
        found = geometry(segment_runs(pens, pens[-1]["locked_at"]))
        self.assertEqual(found[0]["confirmed_at"], pens[-1]["locked_at"])
        self.assertEqual(found[0]["rule"], "gap_reversal")
        broken = strokes([*prices[:-1], 128, 110, 123])
        self.assertFalse(
            any(s["end"] == 180 and s["confirmed_at"] for s in geometry(segment_runs(broken, 9999)))
        )

    def test_unlocked_strokes_and_gaps_cannot_create_cross_gap_segments(self):
        pens = strokes([100, 111, 105, 125, 109, 119, 101])
        pens[2]["locked_at"] = None
        found = geometry(segment_runs(pens, 9999))
        self.assertTrue(found)
        self.assertTrue(all(s["start"] >= 180 and s["confirmed_at"] is None for s in found))

    def test_segment_centre_expansion_and_three_classes_are_symmetric(self):
        prices = [95, 112, 101, 105, 102, 114, 111, 119, 113, 125, 113.5, 122]
        for mirror in (False, True):
            with self.subTest(mirror=mirror):
                series = [220 - p for p in prices] if mirror else prices
                units = segments(series)
                areas = [10] * len(units)
                areas[8] = 3
                state = _Centres(units, areas, {units[9]["confirmed_at"]: 123})
                for i in range(len(units)):
                    state.advance(i)
                    if i == 8:
                        self.assertEqual(len(state.signals), 1)
                self.assertEqual(
                    [s["kind"] for s in state.signals],
                    ["3S", "1B", "2B"] if mirror else ["3B", "1S", "2S"],
                )
                third, first, second = state.signals
                self.assertEqual(third["confirmed_at"], units[5]["confirmed_at"])
                self.assertEqual(first["pivot_time"], units[8]["end"])
                self.assertEqual(first["confirmed_at"], units[9]["confirmed_at"])
                self.assertEqual(first["confirm_price"], 123)
                self.assertEqual(second["confirmed_at"], units[10]["confirmed_at"])
                self.assertEqual(state.zones[0]["segment_count"], 4)
                self.assertEqual(state.zones[0]["status"], "broken_down" if mirror else "broken_up")
                expansion = state.higher[0]
                self.assertEqual(expansion["kind"], "expansion")
                self.assertEqual(expansion["confirmed_at"], units[7]["confirmed_at"])
                self.assertEqual(
                    (expansion["zd"], expansion["zg"]), (108, 109) if mirror else (111, 112)
                )

    def test_upgrades_at_nine_and_twenty_seven_preserve_initial_edges(self):
        units = segments([100, 114, 105, 112] + [108, 110] * 13)
        state = _Centres(units, [None] * len(units), {})
        for i in range(8):
            state.advance(i)
        self.assertFalse(state.higher)
        for i in range(8, len(units)):
            state.advance(i)
        self.assertEqual([z["level"] for z in state.higher], [2, 3])
        self.assertEqual(
            [z["confirmed_at"] for z in state.higher], [units[i]["confirmed_at"] for i in (8, 26)]
        )
        self.assertEqual([(z["zd"], z["zg"]) for z in state.higher], [(105, 112), (105, 112)])

    def test_audit_rejects_forged_stroke_count_and_confirmation(self):
        pens = strokes([100, 111, 105, 125, 109, 119, 101, 113])
        as_of = pd.Timestamp(999, unit="s", tz="UTC")
        step = pd.Timedelta(seconds=60)
        bars = pd.DataFrame({"date": pd.to_datetime([0], unit="s", utc=True), "close": [100]})
        data = chan_hierarchy(pens, bars, step, as_of, [])
        self.assertTrue(data["audit"]["ok"])
        mutated = deepcopy(data)
        mutated["segments"][0].update(stroke_count=4, confirmed_at=1000)
        self.assertEqual(
            set(_audit(mutated, pens, 999)["violations"]),
            {"segment_geometry", "segment_time", "segment_stroke_members"},
        )
