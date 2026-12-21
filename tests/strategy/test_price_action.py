"""Run directly with unittest or with the project's pytest suite."""

from unittest import TestCase

import numpy as np
import pandas as pd

from freqtrade.strategy.price_action import BAR, WARMUP, price_action_4h, price_action_snapshot


FLAT = (100, 105, 95, 100)
PEAK = (104, 110, 99, 101)
VALLEY = (96, 101, 90, 99)


def candles(*tail):
    frame = pd.DataFrame([FLAT] * WARMUP + list(tail), columns=["open", "high", "low", "close"])
    frame["date"] = pd.date_range("2026-01-01", periods=len(frame), freq=BAR, tz="UTC")
    return frame


def evaluate(frame):
    return price_action_4h(frame, as_of=frame.date.iloc[-1] + BAR)


class PriceActionTests(TestCase):
    def test_mutable_preview_never_changes_the_closed_history(self):
        frame = candles(PEAK, VALLEY, FLAT)
        now = frame.date.iloc[-2] + pd.Timedelta("1h")
        history = price_action_4h(frame, as_of=now)
        closed, pending = price_action_snapshot(frame, as_of=now)
        pd.testing.assert_frame_equal(closed, history)
        self.assertEqual(pending.side.tolist(), ["bottom"])
        confirmed, current = price_action_snapshot(frame, as_of=frame.date.iloc[-1])
        self.assertTrue(current.empty)
        pd.testing.assert_frame_equal(confirmed, pd.concat([closed, pending]))
        frame.loc[WARMUP + 1, "close"] = 91
        closed, pending = price_action_snapshot(frame, as_of=now)
        self.assertTrue(pending.empty)
        pd.testing.assert_frame_equal(closed, history)

    def test_deep_rejection_uses_previous_ranges_and_includes_equality(self):
        for bar, expected in [
            (PEAK, False),
            (VALLEY, False),
            ((104, 110, 99, 100), True),
            ((96, 101, 90, 100), True),
            ((104, 115, 99, 100), True),
            ((96, 101, 85, 100), True),
        ]:
            with self.subTest(bar=bar):
                signal = evaluate(candles(bar)).iloc[0]
                self.assertEqual(signal.unit, 10)
                self.assertEqual(signal.deep, expected)
        # Classification is downstream of the original cooldown. A weak sweep
        # must not disappear and allow a second same-side sweep through.
        signals = evaluate(candles(PEAK, (105, 115, 99, 100)))
        self.assertEqual(signals.deep.tolist(), [False])

    def test_sweeps_are_mirrored_and_only_emitted_at_close(self):
        for bar, side, level, extreme in [(PEAK, "top", 105, 110), (VALLEY, "bottom", 95, 90)]:
            frame = candles(bar)
            end = frame.date.iloc[-1] + BAR
            before = price_action_4h(frame, as_of=end - pd.Timedelta("1ms"))
            self.assertTrue(before.empty)
            signal = price_action_4h(frame, as_of=end).iloc[0]
            self.assertEqual((signal.side, signal.pattern), (side, "sweep"))
            self.assertEqual((signal.reference, signal.extreme), (level, extreme))
            self.assertEqual((signal.price, signal.closed_at), (bar[-1], end))

    def test_turn_is_not_backdated(self):
        for first, second, side in [
            ((102, 112, 101, 110), (109, 111, 98, 99), "top"),
            ((98, 99, 88, 90), (91, 102, 89, 101), "bottom"),
        ]:
            frame = candles(first, second)
            self.assertTrue(evaluate(frame.iloc[:-1]).empty)
            result = evaluate(frame)
            self.assertEqual(result.index.tolist(), [WARMUP + 1])
            self.assertEqual(result.side.item(), side)
            self.assertEqual(result.pattern.item(), "turn")
            self.assertEqual(result.extreme.item(), first[1] if side == "top" else first[2])
            self.assertEqual(result.price.item(), second[-1])
            self.assertTrue(result.deep.item())

    def test_no_direction_on_ambiguous_outside_bar_tie_small_or_clean_breakout(self):
        for bar in [
            (101, 111, 88, 90),
            (101, 105, 96, 97),
            (105, 106, 102, 103),
            (104, 113, 101, 112),
            (100, 100, 100, 100),
        ]:
            self.assertTrue(evaluate(candles(bar)).empty)
        self.assertTrue(evaluate(candles(PEAK).iloc[1:]).empty)

    def test_cooldown_uses_prior_raw_events_and_allows_opposite_side(self):
        frame = candles(PEAK, (105, 112, 99, 100), VALLEY, FLAT, FLAT, (105, 115, 99, 101))
        signals = evaluate(frame)
        self.assertEqual(signals.index.tolist(), [WARMUP, WARMUP + 2, WARMUP + 5])
        self.assertEqual(signals.side.tolist(), ["top", "bottom", "top"])

    def test_bad_data_and_gaps(self):
        frame = candles(FLAT, PEAK)
        self.assertTrue(evaluate(frame.drop(index=5)).empty)
        for invalid in [
            frame.assign(date=frame.date.dt.tz_localize(None)),
            frame.assign(date=frame.date + pd.Timedelta("1h")),
            frame.assign(high=np.nan),
            frame.assign(low=123),
            pd.concat([frame, frame.tail(1)]),
        ]:
            with self.assertRaises(ValueError):
                evaluate(invalid)

    def test_streaming_prefix_and_rolling_window_match_full_replay(self):
        rng = np.random.default_rng(42)
        closes = 100 + rng.normal(0, 1, 90).cumsum()
        opens = np.r_[100, closes[:-1]]
        highs = np.maximum(opens, closes) + rng.uniform(0, 3, len(closes))
        lows = np.minimum(opens, closes) - rng.uniform(0, 3, len(closes))
        frame = candles(*zip(opens, highs, lows, closes, strict=True))
        full = evaluate(frame)
        self.assertGreater(len(full), 2)
        for stop in range(WARMUP, len(frame)):
            prefix = evaluate(frame.iloc[: stop + 1])
            pd.testing.assert_frame_equal(prefix, full.loc[:stop])
            rolling = evaluate(frame.iloc[stop - WARMUP : stop + 1])
            pd.testing.assert_frame_equal(rolling, full.loc[full.index == stop])
