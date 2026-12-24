"""Synthetic paths with an inbound leg, a locked zone and a failed retest."""

from itertools import pairwise
from unittest import TestCase
from unittest.mock import patch

import numpy as np
import pandas as pd

from freqtrade.strategy.chan_focus import tier
from freqtrade.strategy.chan_signals import (
    KINDS,
    _body_engulfing,
    _extreme_evidence,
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


def extreme_bars(sign=1, pivot_close=101):
    # No preceding zone. Start with enough genuine closed ranges for a 14-bar ATR.
    path = [*np.linspace(94, 68, 18), 67, 70, 74, 80, 85, 92, 97, 101, 105, 108.24]
    path += [pivot_close, 96, 93, 89, 86, 89, 91]
    p = 100 + sign * (np.array(path) - 100)
    interval = pd.Timedelta(hours=4)
    dates = pd.date_range("2026-04-01", periods=len(p), freq=interval, tz="UTC")
    return pd.DataFrame(dict(date=dates, open=p, high=p, low=p, close=p, volume=1)), interval


class LockedExtremeTests(TestCase):
    def test_sndk_top_and_mirror_bottom_only_when_locked(self):
        for sign, kind in ((1, "XS"), (-1, "XB")):
            bars, step = extreme_bars(sign)
            full = chan_analysis(bars, step, bars.date.iloc[-1] + step, [])
            self.assertEqual(full["chan_price"]["zones"], [])
            self.assertEqual([s["kind"] for s in full["chan_signals"]], [kind])
            event = full["chan_signals"][0]
            self.assertEqual(tier(event), "B")
            self.assertNotIn(kind, KINDS)
            self.assertAlmostEqual(event["extreme"], 100 + sign * 8.24)
            self.assertEqual(event["pivot_time"], bars.date.iloc[27].timestamp())
            self.assertEqual(event["pivot_confirmed_at"], bars.date.iloc[29].timestamp())
            self.assertEqual(event["confirmed_at"], bars.date.iloc[34].timestamp())
            self.assertEqual(event["confirm_price"], bars.close.iloc[33])
            self.assertEqual(event["extreme_reason"], "atr_reversal")
            for i in range(27, len(bars)):
                cutoff = bars.date.iloc[i]
                expected = [event] if i >= 34 else []
                self.assertEqual(chan_analysis(bars, step, cutoff, [])["chan_signals"], expected)
                self.assertEqual(
                    chan_analysis(bars.iloc[:i], step, cutoff, [])["chan_signals"], expected
                )

    def test_large_later_drop_is_not_pivot_confirmation_and_no_double_classification(self):
        bars, step = extreme_bars(pivot_close=108)
        end = bars.date.iloc[-1] + step
        self.assertEqual(chan_analysis(bars, step, end, [])["chan_signals"], [])
        bars, _ = extreme_bars()
        with patch("freqtrade.strategy.chan_signals.classify", return_value=("1S", 108.24)):
            events = chan_analysis(bars, step, end, [])["chan_signals"]
        self.assertNotIn("XS", [s["kind"] for s in events])

    def test_genuine_macd_divergence_on_4h_geometry_without_strong_reversal(self):
        for sign, col, reason in ((1, 3, "hist_divergence"), (-1, 1, "dif_divergence")):
            bars, step = extreme_bars(sign, pivot_close=108)
            rows = [[int(d.timestamp()), 0.0, 0.0, 0.0] for d in bars.date]
            wave = [0, 5, 10, 6, 2, 1, 3, 8.5, 5, 2]
            for i, value in enumerate(wave, start=18):
                rows[i][col] = sign * value
            end = bars.date.iloc[-1] + step
            events = chan_analysis(bars, step, end, rows)["chan_signals"]
            self.assertEqual([e["extreme_reason"] for e in events], [reason])
            self.assertEqual(events[0]["kind"], "XS" if sign == 1 else "XB")
            self.assertEqual(
                chan_analysis(bars, step, bars.date.iloc[33], rows)["chan_signals"], []
            )
            rows[25][col] = sign * 8.6
            self.assertEqual(chan_analysis(bars, step, end, rows)["chan_signals"], [])

    def test_engulfing_below_atr_threshold_is_symmetric_and_only_on_lock(self):
        for sign in (1, -1):
            bars, step = extreme_bars(sign, pivot_close=104.1)
            for i, raw in (
                (27, (105.99, 108.24, 105.76, 107.56)),
                (28, (107.56, 107.97, 103.19, 104.10)),
            ):
                o, h, lo, c = [100 + sign * (p - 100) for p in raw]
                bars.loc[i, ["open", "high", "low", "close"]] = [o, max(h, lo), min(h, lo), c]
            end = bars.date.iloc[-1] + step
            signals = chan_analysis(bars, step, end, [])["chan_signals"]
            self.assertEqual([e["extreme_reason"] for e in signals], ["body_engulfing"])
            self.assertEqual(signals[0]["kind"], "XS" if sign == 1 else "XB")
            self.assertEqual(chan_analysis(bars, step, bars.date.iloc[33], [])["chan_signals"], [])
            # Keeping the same reversal close but failing to engulf the open side is insufficient.
            bars.loc[28, "open"] = 100 + sign * 7.50
            self.assertEqual(chan_analysis(bars, step, end, [])["chan_signals"], [])
            # Even valid engulfing cannot override a strict signal on the leg.
            bars.loc[28, "open"] = 100 + sign * 7.56
            with patch(
                "freqtrade.strategy.chan_signals.classify",
                return_value=("2S" if sign == 1 else "2B", 100 + sign * 8.24),
            ):
                self.assertFalse(
                    any(
                        e["kind"] in ("XS", "XB")
                        for e in chan_analysis(bars, step, end, [])["chan_signals"]
                    )
                )

    def test_engulfing_rejects_doji_equal_body_and_delayed_confirmation(self):
        # High and low play no role; old rising body 100 to 102 at t=1.
        leg = dict(end=1, confirmed_at=3)

        def check(old, new, sign=1, known=3):
            prices = {1: (105, 95, *old), 2: (105, 95, *new)}
            return _body_engulfing(dict(leg, confirmed_at=known), prices, sign, 1)

        self.assertTrue(check((100, 102), (102, 99)))
        self.assertTrue(check((100, 102), (103, 100)))
        self.assertTrue(check((102, 100), (100, 103), sign=-1))
        self.assertFalse(check((100, 100), (102, 99)))
        self.assertFalse(check((100, 102), (102, 100)))
        self.assertFalse(check((100, 102), (101.9, 99)))
        self.assertFalse(check((100, 102), (103, 100), known=4))

    def test_existing_zone_requires_new_historical_extreme_and_levels_survive_gap(self):
        for sign, kind in ((1, "XS"), (-1, "XB")):
            hist, step, _ = sample(sign, seconds=14400)
            bars, _ = extreme_bars(sign)
            before = chan_analysis(hist, step, hist.date.iloc[-1] + step, [])["chan_price"]
            self.assertTrue(before["zones"])
            tail = pd.concat([hist, bars.iloc[:2]], ignore_index=True)
            early = chan_analysis(tail, step, tail.date.iloc[-1] + step, [])
            self.assertEqual(early["chan_price"]["key_levels"], before["key_levels"])
            # Rank the new leg below an earlier GG (above DD for a bottom).
            for shift, expect in ((25 if sign < 0 else 0, False), (50 * sign, True)):
                new = bars.copy()
                new[["open", "high", "low", "close"]] += shift
                joined = pd.concat([hist, new], ignore_index=True)
                events = chan_analysis(joined, step, joined.date.iloc[-1] + step, [])[
                    "chan_signals"
                ]
                later = [
                    s["kind"] for s in events if s["pivot_time"] >= new.date.iloc[0].timestamp()
                ]
                self.assertEqual(kind in later, expect)

    def test_internal_double_peak_requires_direction_valley_ratio_and_new_price_extreme(self):
        for sign in (1, -1):
            n = 8
            leg = dict(
                start=0,
                end=n - 1,
                confirmed_at=n + 1,
                from_price=100,
                to_price=100 + sign * 8,
                confirm_price=100 + sign * 7.9,
            )
            extremes = {i: (100 + sign * i,) * 4 for i in range(n)}

            def reason(values, col, prices=extremes, atr=1, sign=sign, leg=leg):
                rows = {}
                for i, value in enumerate(values):
                    rows[i] = [0] * 3
                    rows[i][col] = sign * value
                return _extreme_evidence(leg, atr, rows, prices, 1)

            for col, why in ((2, "hist_divergence"), (0, "dif_divergence")):
                peaks = [1, 10, 6, 2, 1, 8.5, 5, 2]
                self.assertEqual(reason(peaks, col), why)
                self.assertIsNone(reason([1, 10, 6, 2, 1, 8.51, 5, 2], col))
                self.assertIsNone(reason([1, 10, 9, 8, 7, 6, 5, 4], col))
                self.assertIsNone(reason([10, 9, 6, 2, 1, 8.5, 5, 2], col))
                self.assertIsNone(reason([1, 10, 6, 2, 1, 2, 3, 8.5], col))
                self.assertEqual(reason([1, 10, 6, 2, 1, 2, 3, 8.5, 5], col), why)
                self.assertIsNone(reason([-p for p in peaks], col))
                self.assertIsNone(reason(peaks[:-1], col))
                self.assertIsNone(reason(peaks, col, {i: (1, 1, 1, 1) for i in range(n)}))
                self.assertIsNone(reason(peaks, col, atr=3))
                self.assertIsNone(reason(peaks, col, atr=float("nan")))

    def test_signed_atr_boundaries_and_zero_extreme(self):
        for sign in (1, -1):
            leg = dict(
                start=0,
                end=6,
                from_price=100,
                to_price=100 + sign * 30,
                confirm_price=100 + sign * 18,
            )
            self.assertEqual(_extreme_evidence(leg, 10, {}, {}, 1), "atr_reversal")
            self.assertIsNone(_extreme_evidence(leg, 10.01, {}, {}, 1))
            leg["to_price"] = 100 + sign * 40
            leg["confirm_price"] = 100 + sign * 28.01
            self.assertIsNone(_extreme_evidence(leg, 10, {}, {}, 1))
        with self.assertRaisesRegex(ValueError, "extreme"):
            compute_chase_and_pullback("short", 0, 1, 1)

    def test_strict_first_point_area_095_rejected_085_accepted(self):
        for sign, kind in ((1, "1B"), (-1, "1S")):
            bars, step, macd = sample(sign)
            for scale, expected in ((0.95, False), (0.85, True)):
                rows = [
                    [t, -sign, 0, -sign * (scale if 29 <= i <= 33 else 1)]
                    for i, (t, *_) in enumerate(macd)
                ]
                signals = chan_analysis(bars, step, bars.date.iloc[-1] + step, rows)["chan_signals"]
                pt = next(
                    (s for s in signals if s["kind"] == kind and s["pivot_time"] == macd[33][0]),
                    None,
                )
                self.assertEqual(pt is not None, expected)
                if pt:
                    self.assertEqual(tier(pt), "A")
