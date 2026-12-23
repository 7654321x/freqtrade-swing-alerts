"""Synthetic paths with an inbound leg, a locked zone and a failed retest."""

from itertools import pairwise
from unittest import TestCase
from unittest.mock import patch

import numpy as np
import pandas as pd

from freqtrade.strategy.chan_signals import (
    chan_analysis,
    classify,
    compute_chase_and_pullback,
    stroke_macd_area,
)


def sample(sign=1, seconds=300):
    # 118 -> 75 enters the second zone; 88 -> 65 leaves it on weaker momentum.
    pivots = [100, 120, 105, 118, 75, 90, 70, 88, 65, 74, 68, 84, 73]
    path = [103]
    for a, b in pairwise(pivots):
        path.extend(np.linspace(a, b, 4, endpoint=False))
    path.extend([73, 76])
    price = 120 + sign * (np.array(path) - 100)
    step = pd.Timedelta(seconds=seconds)
    bars = pd.DataFrame(
        dict(
            date=pd.date_range("2026-01-01", periods=len(price), tz="UTC", freq=step),
            open=price,
            high=price + 0.1,
            low=price - 0.1,
            close=price,
            volume=1,
        )
    )
    macd = []
    for i, date in enumerate(bars.date):
        v = sign * (-4 if 13 <= i <= 17 else -1)
        macd.append([int(date.timestamp()), v, 0, v])
    return bars, step, macd


class ChanSignalTests(TestCase):
    def test_chase_boundaries_and_limit_prices(self):
        for side, sign in [("short", -1), ("long", 1)]:
            p = compute_chase_and_pullback(side, 100, 100 + sign * 1.5, None)
            self.assertTrue(p["chase_risk"])
            self.assertIsNone(p["drift_atr"])
            self.assertAlmostEqual(p["pullback_382"], 100 + sign * 0.927)
            self.assertAlmostEqual(p["pullback_500"], 100 + sign * 0.75)
            self.assertTrue(compute_chase_and_pullback(side, 100, 100 + sign, 1)["chase_risk"])
            self.assertFalse(compute_chase_and_pullback(side, 100, 100 + sign, 1.01)["chase_risk"])

    def test_latest_pullback_tracks_extension_without_rewriting_first_signal(self):
        bars, step, macd = sample()
        bars.loc[35:36, ["open", "high", "low", "close"]] = [[83] * 4, [85] * 4]
        first = chan_analysis(bars, step, bars.date.iloc[35], macd)
        after = chan_analysis(bars, step, bars.date.iloc[37], macd)
        self.assertEqual(first["chan_signals"], after["chan_signals"])
        self.assertEqual(first["chan_signals"][-1]["pivot_time"], macd[33][0])
        for result, index in [(first, 33), (after, 35)]:
            p = result["latest_pullback"]
            self.assertEqual(p["pivot_time"], macd[index][0])
            self.assertEqual(p["confirmed_at"], macd[index + 2][0])
            self.assertEqual(p["extreme"], bars.low.iloc[index])
            self.assertEqual(p["confirm_price"], bars.close.iloc[index + 1])
            self.assertAlmostEqual(p["pullback_500"], (p["extreme"] + p["confirm_price"]) / 2)
        example = compute_chase_and_pullback("long", 1445.10, 1481.82, None)
        self.assertEqual(example["pullback_500"], 1463.46)
        self.assertAlmostEqual(example["pullback_382"], 1481.82 - 36.72 * 0.382)

    def test_all_six_events_and_entry_reference(self):
        for sign, kinds in [(1, ["1B", "3S", "2B"]), (-1, ["1S", "3B", "2S"])]:
            bars, step, macd = sample(sign)
            result = chan_analysis(bars, step, bars.date.iloc[-1] + step, macd)
            events = result["chan_signals"]
            by_kind = {
                e["kind"]: e for e in events if macd[33][0] <= e["pivot_time"] <= macd[41][0]
            }
            for kind, i in zip(kinds, [33, 37, 41], strict=True):
                e = by_kind[kind]
                self.assertEqual(e["pivot_time"], macd[i][0])
                self.assertEqual(e["confirmed_at"], macd[i + 2][0])
                self.assertEqual(e["confirm_price"], bars.close.iloc[i + 1])
                self.assertEqual(e["side"], "long" if kind.endswith("B") else "short")
            first, third, second = [by_kind[k] for k in kinds]
            self.assertEqual(first["reference_end"], macd[17][0])
            self.assertAlmostEqual(first["area_ratio"], 0.25)
            self.assertEqual(second["invalidation_price"], first["extreme"])
            self.assertAlmostEqual(third["invalidation_price"], 120 - sign * 25.1)
            self.assertEqual(first["invalidation_price"], first["extreme"])

    def test_confirmed_prefix_including_extensions_and_future_macd(self):
        for sign in [1, -1]:
            bars, step, macd = sample(sign)
            # A short same-side extension revises the drawing after the first decision.
            bars.loc[35:36, ["open", "high", "low", "close"]] = [
                [120 - sign * 37] * 4,
                [120 - sign * 35] * 4,
            ]
            end = bars.date.iloc[-1] + step
            full = chan_analysis(bars, step, end, macd)["chan_signals"]
            self.assertTrue(any(e["pivot_time"] == macd[33][0] for e in full))
            for i in range(1, len(bars)):
                cutoff = bars.date.iloc[i]
                expected = [e for e in full if e["confirmed_at"] <= cutoff.timestamp()]
                self.assertEqual(
                    chan_analysis(bars.iloc[:i], step, cutoff, macd[:i])["chan_signals"], expected
                )
                self.assertEqual(chan_analysis(bars, step, cutoff, macd)["chan_signals"], expected)

    def test_extended_tail_keeps_first_kind_for_next_second_point(self):
        # Force competing decisions only on the extending leg. The subsequent
        # second point must pass the real classifier without a broken origin.
        for sign, suffix in [(1, "S"), (-1, "B")]:
            bars, step, _ = sample()
            prices = [12, 10, 12, 15, 18, 20, 18, 16, 14, 12, 16, 20, 24]
            prices += [30, 28, 32, 30, 28, 25, 22, 23, 25, 26, 28, 26]
            bars = bars.iloc[: len(prices)].copy()
            for col in ["open", "high", "low", "close"]:
                bars[col] = 50 + sign * np.array(prices)
            times = [int(t.timestamp()) for t in bars.date]
            for later in ("3", "1", None):

                def decide(leg, locked, zone, extreme, times=times, suffix=suffix, later=later):
                    if leg["end"] == times[13]:
                        return "1" + suffix, leg["to_price"]
                    if leg["end"] == times[15]:
                        return (later + suffix, leg["to_price"]) if later else None
                    return classify(leg, locked, zone, extreme)

                with patch("freqtrade.strategy.chan_signals.classify", side_effect=decide):
                    result = chan_analysis(bars, step, bars.date.iloc[-1] + step, [])
                    before = chan_analysis(bars, step, bars.date.iloc[15], [])
                leg = next(x for x in result["chan_price"]["strokes"] if x["end"] == times[15])
                self.assertEqual(leg["kind"], "1" + suffix)
                events = result["chan_signals"]
                self.assertEqual(events[:1], before["chan_signals"])
                opposite = "B" if suffix == "S" else "S"
                expected = ["1" + suffix]
                if later == "3":
                    expected.append("3" + suffix)
                expected.extend(["3" + opposite, "2" + suffix])
                self.assertEqual([x["kind"] for x in events], expected)

    def test_inclusive_signed_area_gap_and_open_bar(self):
        values = {0: (-2, 0, -1), 60: (1, 0, 3), 120: (-3, 0, -2)}
        leg = dict(start=0, end=120, confirmed_at=180, from_price=2, to_price=1)
        self.assertEqual(stroke_macd_area(leg, values, 60), (3, -3))
        leg.update(to_price=3)
        self.assertEqual(stroke_macd_area(leg, values, 60), (3, 1))
        self.assertEqual(stroke_macd_area(dict(leg, confirmed_at=179), values, 60), (None, None))
        del values[60]
        self.assertEqual(stroke_macd_area(leg, values, 60), (None, None))

    def test_no_divergence_on_equal_strength_or_missing_reference(self):
        bars, step, macd = sample()
        for points in ([], [[t, -1, 0, -1] for t, *_ in macd]):
            result = chan_analysis(bars, step, bars.date.iloc[-1] + step, points)
            self.assertFalse(any(s["kind"] == "1B" for s in result["chan_signals"]))
        # A wick inside the boundary before confirmation cancels the third sell.
        bars.loc[37, "high"] = bars.low.iloc[17]
        events = chan_analysis(bars, step, bars.date.iloc[-1] + step, macd)["chan_signals"]
        self.assertFalse(any(s["kind"] == "3S" and s["pivot_time"] == macd[37][0] for s in events))
