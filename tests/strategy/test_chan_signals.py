"""Synthetic paths with an inbound leg, a locked zone and a failed retest."""

from itertools import pairwise
from unittest import TestCase

import numpy as np
import pandas as pd

from freqtrade.strategy.chan_signals import chan_analysis, stroke_macd_area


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
