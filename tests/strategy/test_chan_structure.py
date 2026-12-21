"""The same price path must be evaluated at each interval's own close."""

from unittest import TestCase

import numpy as np
import pandas as pd

from freqtrade.strategy.chan_structure import (
    BOTTOM,
    LOWER,
    SECONDS,
    TOP,
    Pivot,
    _area_ratio,
    chan_chart,
    chan_events,
    fractals,
)


SWINGS = [
    (100, 105, 99, 103),
    (103, 104, 96, 97),
    (98, 106, 98, 104),
    (103, 103, 95, 99),
    (100, 107, 97, 103),
    (103, 104, 96, 98),
    (98, 105, 98, 103),
]
REVERSAL = [(102, 103, 84, 91), (91, 105, 88, 99), (100, 110, 99, 109), (109, 112, 104, 111)]


def path(tf="4h", tail=REVERSAL):
    rows = [(100, 103, 97, 100)] * 16 + SWINGS + tail
    bars = pd.DataFrame(rows, columns=["open", "high", "low", "close"])
    bars["date"] = pd.date_range(
        "2026-01-01", periods=len(bars), tz="UTC", freq=pd.Timedelta(seconds=SECONDS[tf])
    )
    bars["volume"] = 100.0
    return bars


def evaluate(bars, tf="4h", mean=108, now=None):
    end = bars.date.iloc[-1] + pd.Timedelta(seconds=SECONDS[tf])
    lower = {int(date.timestamp()): mean for date in bars.date} if mean else {}
    return chan_events(bars, tf, as_of=now if now is not None else end, lower_means=lower)


class ChanTests(TestCase):
    def test_macd_matches_first_close_ema_and_excludes_open_bar_on_all_intervals(self):
        for tf in LOWER:
            with self.subTest(timeframe=tf):
                bars = path(tf, REVERSAL * 6)
                last = bars.date.iloc[-1]
                result = chan_chart(bars, tf, as_of=last, breaches=False)
                points = result["macd"]
                self.assertEqual(len(points), len(bars) - 1 - 33)
                self.assertEqual(points[0][0], int(bars.date.iloc[33].timestamp()))
                self.assertEqual(points[-1][0], int(last.timestamp()) - SECONDS[tf])
                fast = slow = float(bars.close.iloc[0])
                signal = 0.0
                for i, close in enumerate(bars.close.iloc[:-1]):
                    fast += (close - fast) * 2 / 13
                    slow += (close - slow) * 2 / 27
                    dif = fast - slow
                    signal += (dif - signal) * 2 / 10
                    if i >= 33:
                        np.testing.assert_allclose(
                            points[i - 33][1:], [dif, signal, dif - signal], atol=1e-8, rtol=0
                        )
                self.assertEqual(chan_chart(bars, tf, as_of=bars.date.iloc[33])["macd"], [])
                bars.loc[bars.index[-1], ["close", "high"]] = [250, 260]
                self.assertEqual(chan_chart(bars, tf, as_of=last, breaches=False), result)

    def test_macd_restarts_on_gaps_and_empty_volume(self):
        bars = path("15m", REVERSAL * 5 + [(80, 82, 78, 80)] * 35)
        end = bars.date.iloc[-1] + pd.Timedelta("15min")
        split = len(bars) - 36
        for gap in (
            bars.drop(index=split),
            bars.assign(volume=bars.volume.mask(bars.index == split, 0)),
        ):
            points = chan_chart(gap, "15m", as_of=end)["macd"]
            recent = [row for row in points if row[0] >= bars.date.iloc[split].timestamp()]
            self.assertEqual(recent, [[int(t.timestamp()), 0, 0, 0] for t in bars.date.tail(2)])

    def test_divergence_at_extremes_and_momentum_at_signal_close_are_distinct(self):
        for tf in LOWER:
            bars = path(tf, [(102, 103, 84, 102), (101, 108, 86, 107)])
            for side in (BOTTOM, TOP):
                if side == TOP:
                    bars[["open", "high", "low", "close"]] = (
                        200 - bars[["open", "low", "high", "close"]].to_numpy()
                    )
                events = [e for e in evaluate(bars, tf) if e["side"] == side]
                watch, local = events[-2:]
                self.assertEqual((watch["stage"], watch["grade"]), ("watch", "turn"))
                self.assertTrue(watch["momentum"]["turn"])
                self.assertFalse(watch["momentum"]["rsi_agrees"])
                self.assertEqual((local["stage"], local["grade"]), ("local", "strong"))
                self.assertFalse(local["momentum"]["turn"])
                self.assertEqual(watch["comparison"], local["comparison"])
                ref = local["comparison"]
                self.assertTrue(ref["divergence"])
                self.assertEqual(ref["pivot_k"], watch["momentum"]["now"][0])
                self.assertLess(ref["time"], watch["time"])
                sign = 1 if side == BOTTOM else -1
                self.assertGreater(sign * (ref["pivot_k"] - ref["previous_k"]), 0)
                self.assertGreater(sign * (ref["price"] - local["extreme"]), 0)
                self.assertEqual(evaluate(bars.iloc[:-1], tf)[-1], watch)

    def test_breach_is_separate_first_closed_wick_only_and_never_crosses_gaps(self):
        bars = path("15m", REVERSAL + [(100, 107, 84, 100), (100, 104, 83, 102), (99, 100, 75, 98)])
        pivot = str(int(bars.date.iloc[23].timestamp()))
        stamp = bars.date.iloc[-2]
        before = chan_chart(bars, "15m", as_of=stamp)
        after = chan_chart(bars, "15m", as_of=stamp + pd.Timedelta("30min"))
        self.assertNotIn(pivot, before["breaches"])
        self.assertEqual(after["breaches"][pivot], {"time": int(stamp.timestamp()), "price": 83})
        self.assertEqual(
            before["structure"],
            [s for s in after["structure"] if s["closed_at"] <= stamp.timestamp()],
        )
        self.assertEqual(before["oscillators"], after["oscillators"][:-2])
        self.assertTrue(all(row[0] < stamp.timestamp() for row in before["oscillators"]))
        bars.loc[bars.index[-3], "volume"] = 0
        gap = chan_chart(bars, "15m", as_of=stamp + pd.Timedelta("30min"))
        self.assertNotIn(pivot, gap["breaches"])
        self.assertLess(gap["oscillators"][-1][0], int(bars.date.iloc[-3].timestamp()))

    def test_flat_range_and_kdj_formula(self):
        bars = path("1h")
        bars.loc[:15, ["open", "high", "low", "close"]] = 100
        data = chan_chart(bars, "1h", as_of=bars.date.iloc[-1] + pd.Timedelta("1h"))
        _, k, d, j, rsi = data["oscillators"][0]
        self.assertAlmostEqual(k, (2 * 50 + 100 * (103 - 99) / (105 - 99)) / 3, places=4)
        self.assertAlmostEqual(d, (2 * 50 + k) / 3, places=4)
        self.assertAlmostEqual(j, 3 * k - 2 * d, places=3)
        self.assertEqual(rsi, 100)

    def test_contains_ties_extreme_source_and_first_known_time(self):
        self.assertEqual(
            list(fractals([10, 8, 7, 9, 9], [6, 4, 5, 6, 6])), [(3, Pivot(1, BOTTOM, 4))]
        )
        self.assertEqual(list(fractals([10, 8, 9, 10], [6, 4, 3, 5])), [(3, Pivot(2, BOTTOM, 3))])
        self.assertEqual(list(fractals([10, 8, 8], [6, 4, 4])), [])

    def test_confirmation_order_mirror_and_prefixes(self):
        for tf in LOWER:
            for invert in (False, True):
                bars = path(tf)
                if invert:
                    bars[["open", "high", "low", "close"]] = (
                        200 - bars[["open", "low", "high", "close"]].to_numpy()
                    )
                mean = 92 if invert else 108
                original = bars.copy()
                events = evaluate(bars, tf, mean)
                pd.testing.assert_frame_equal(bars, original)
                rows = [s for s in events if s["side"] == (TOP if invert else BOTTOM)]
                self.assertEqual([s["stage"] for s in rows], ["watch", "local", "trend"])
                self.assertEqual([s["delay_bars"] for s in rows], [0, 1, 3])
                self.assertEqual(rows[-1]["zone"], (95, 104) if invert else (96, 105))
                self.assertEqual(rows[-1]["break_time"] + SECONDS[tf], rows[-1]["time"])
                for event in rows:
                    self.assertEqual(event["closed_at"] - event["time"], SECONDS[tf])
                for n in range(18, len(bars) + 1):
                    end = bars.date.iloc[n - 1] + pd.Timedelta(seconds=SECONDS[tf])
                    expected = [e for e in events if e["closed_at"] <= end.timestamp()]
                    self.assertEqual(evaluate(bars.iloc[:n], tf, mean), expected)
                    self.assertEqual(evaluate(bars, tf, mean, end), expected)

    def test_no_trend_without_retest_subbars_or_valid_recovery(self):
        for bars, mean in [
            (path().iloc[:-1], 108),
            (path(), None),
            (path(), 111),
            (path(), 112),
            (path(tail=REVERSAL[:3] + [(104, 108, 98, 100), REVERSAL[-1]]), 108),
            (path(tail=REVERSAL[:2] + [(91, 95, 83, 85)] + REVERSAL[2:]), 108),
            (path(tail=REVERSAL[:2] + [(99, 100, 95, 98)] * 12 + REVERSAL[2:]), 108),
        ]:
            self.assertFalse(any(e["stage"] == "trend" for e in evaluate(bars, mean=mean)))

    def test_gaps_and_empty_candles_reset_structure(self):
        bars = path()
        for invalid in (
            bars.drop(index=22),
            bars.assign(volume=np.where(bars.index == 22, 0, 100)),
        ):
            self.assertFalse(any(e["side"] == BOTTOM for e in evaluate(invalid)))
        with self.assertRaises(ValueError):
            chan_events(bars, "1d", as_of=bars.date.iloc[-1])
        with self.assertRaises(ValueError):
            evaluate(bars.assign(date=bars.date + pd.Timedelta(minutes=1)))

    def test_momentum_compares_same_sign_area_without_future_bars(self):
        hist = np.zeros(50)
        hist[35:38] = [-1, -2, 1]
        hist[41:44] = [1, -1, -0.5]
        hist[44:] = -1000
        turns = [Pivot(34, TOP, 110), Pivot(37, BOTTOM, 99), Pivot(40, TOP, 108)]
        self.assertEqual(_area_ratio(turns, Pivot(43, BOTTOM, 98), hist), 0.5)
        self.assertIsNone(_area_ratio(turns, Pivot(43, BOTTOM, 99), hist))

    def test_eth_v_bottom_on_december_6(self):
        lead = [(1400, 1440, 1360, 1400)] * 16
        data = lead + [
            (1409.10, 1424.31, 1360.07, 1378.12),
            (1378.12, 1378.23, 1242.66, 1287.32),
            (1287.32, 1379.98, 1271.82, 1312.05),
        ]
        bars = pd.DataFrame(data, columns=["open", "high", "low", "close"])
        bars["date"] = pd.date_range(end="2026-12-05 16:00", periods=len(bars), freq="4h", tz="UTC")
        events = evaluate(bars)
        self.assertEqual(
            [(s["stage"], s["price"]) for s in events], [("watch", 1287.32), ("local", 1312.05)]
        )
        self.assertEqual(events[-1]["extreme"], 1242.66)
        self.assertEqual(len(evaluate(bars, now=bars.date.iloc[-1] + pd.Timedelta("3h59min"))), 1)
