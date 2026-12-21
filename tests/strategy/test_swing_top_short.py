"""Regression tests for the closed-bar short filter and offline comparison."""

from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from freqtrade.enums import RunMode
from freqtrade.exceptions import OperationalException
from freqtrade.strategy.price_action import BAR, WARMUP
from scripts.check_swing_top_short import (
    PAIRS,
    metrics,
    overlapping_shorts,
    paper_config,
    verify_costs,
)
from tests.strategy.test_swing4h_paper import BOTTOM, DOWN, FLAT, TOP, UP, candles
from user_data.strategies.Swing4hPaper import Swing4hPaper, Swing4hTopShortPaper


RISING = ((99, 101, 95, 100), (100, 103, 96, 102), (102, 105, 97, 103))
BREAK = (104, 112, 100, 111)
TURN = (110, 112, 97, 98)
FOLLOW = (99, 100, 95, 96)


class SwingTopShortTests(TestCase):
    def setUp(self):
        self.original = Swing4hPaper({"dry_run": True, "runmode": RunMode.DRY_RUN})
        self.filtered = Swing4hTopShortPaper({"dry_run": True, "runmode": RunMode.DRY_RUN})
        self.filtered.bot_start()

    def analyze(self, bars, *, original=False, now=None):
        strategy = self.original if original else self.filtered
        if now is None:
            now = bars.date.iloc[-1] + BAR
        with patch("user_data.strategies.Swing4hPaper.dt_now", return_value=now):
            return strategy.analyze_ticker(bars.copy(), {"pair": "ETH/USDT:USDT"})

    def test_rising_context_blocks_only_the_first_follow_and_keeps_the_exit(self):
        for delay in range(3):
            with self.subTest(delay=delay):
                bars = candles(*RISING, TOP, *([FLAT] * delay), DOWN, DOWN, DOWN)
                old, new = self.analyze(bars, original=True), self.analyze(bars)
                i = WARMUP + 4 + delay
                self.assertEqual(old.index[old.enter_short.eq(1)].tolist(), [i])
                self.assertEqual(new.enter_short.sum(), 0)
                self.assertEqual(new.at[i, "enter_tag"], "")
                self.assertEqual(new.index[new.short_skip_reason.ne("")].tolist(), [i])
                self.assertEqual(new.at[i, "short_skip_reason"], "rising_highs_lows")
                self.assertEqual(new.at[WARMUP + 3, "exit_long"], 1)

    def test_turn_uses_context_before_peak_even_on_equal_high_retest(self):
        # The breakout's low breaks the rising sequence. Using confirmation time
        # instead of the peak to anchor the three bars would admit this short.
        up = (*RISING[:2], (102, 105, 101, 103))
        for high in (111, 112):
            turn = (TURN[0], high, *TURN[2:])
            bars = candles(*up, BREAK, turn, FOLLOW)
            old = self.analyze(bars, original=True)
            new = self.analyze(bars)
            self.assertTrue(new.swing_turn.iloc[-2])
            self.assertEqual(old.enter_short.iloc[-1], 1)
            self.assertEqual(new.short_skip_reason.iloc[-1], "rising_highs_lows")
            self.assertEqual(new.enter_short.iloc[-1], 0)

    def test_either_equal_high_or_equal_low_allows_a_real_break(self):
        for final in ((102, 103, 97, 102), (102, 105, 96, 103)):
            for setup in ((TOP, DOWN), (BREAK, TURN, FOLLOW)):
                actual = self.analyze(candles(*RISING[:2], final, *setup))
                self.assertEqual(actual.enter_short.iloc[-1], 1)
                self.assertEqual(actual.enter_tag.iloc[-1], "top_short_follow")
                self.assertEqual(actual.short_skip_reason.iloc[-1], "")

    def test_missing_history_zero_volume_gaps_and_partial_follow(self):
        bars = candles(TOP, DOWN)
        missing = bars.copy()
        missing.loc[WARMUP - 2, "volume"] = 0
        result = self.analyze(missing)
        self.assertEqual(result.short_skip_reason.iloc[-1], "missing_volume")
        self.assertEqual(result.enter_short.sum(), 0)
        for cut in (
            bars.iloc[1:],
            bars.drop(index=5),
            candles(TOP, FLAT, DOWN).drop(index=WARMUP + 1),
        ):
            self.assertEqual(self.analyze(cut).enter_short.sum(), 0)
        partial = self.analyze(bars, now=bars.date.iloc[-1] + BAR - pd.Timedelta("1ms"))
        self.assertEqual(partial.enter_short.sum(), 0)
        self.assertEqual(partial.short_skip_reason.iloc[-1], "")
        self.assertEqual(self.analyze(bars).enter_short.sum(), 1)

    def test_replacement_and_new_setup_do_not_reuse_a_rejected_break(self):
        bars = candles(*RISING, TOP, DOWN, DOWN, DOWN, (111, 117, 99, 100), DOWN)
        actual = self.analyze(bars)
        self.assertEqual(actual.index[actual.enter_short.eq(1)].tolist(), [len(bars) - 1])
        self.assertEqual(actual.short_skip_reason.ne("").sum(), 1)
        replaced = self.analyze(candles(*RISING, TOP, BOTTOM, DOWN, UP))
        self.assertEqual(replaced.enter_short.sum(), 0)
        self.assertEqual(replaced.enter_long.sum(), 1)
        self.assertEqual(replaced.enter_tag.iloc[-1], "deep_long_follow")

    def test_closed_prefix_replay_and_original_long_and_exit_signals(self):
        bars = candles(*RISING, TOP, FLAT, DOWN, BOTTOM, UP, FLAT, (111, 117, 99, 100), DOWN)
        old, actual = self.analyze(bars, original=True), self.analyze(bars)
        same = ["swing_top", "swing_bottom", "enter_long", "exit_long", "exit_short", "exit_tag"]
        pd.testing.assert_frame_equal(old[same], actual[same])
        fields = [*same, "enter_short", "short_skip_reason"]
        for end in range(WARMUP + 1, len(bars) + 1):
            prefix = self.analyze(bars.iloc[:end])
            pd.testing.assert_frame_equal(prefix[fields], actual[fields].iloc[:end])

    def test_paper_guards_and_risk_limits(self):
        for config in (
            {"dry_run": False},
            {"dry_run": True, "runmode": RunMode.LIVE},
            {"dry_run": True, "timeframe": "5m"},
            {},
        ):
            with self.assertRaises(OperationalException):
                Swing4hTopShortPaper(config).bot_start()
        self.assertFalse(self.filtered.position_adjustment_enable)
        self.assertEqual(self.filtered.stoploss, -0.03)
        self.assertEqual(self.filtered.minimal_roi, {"0": 0.06})
        self.assertIs(Swing4hTopShortPaper.custom_exit, Swing4hPaper.custom_exit)
        config = paper_config("local")
        self.assertIs(config["dry_run"], True)
        self.assertEqual(config["runmode"], RunMode.BACKTEST)
        self.assertEqual(config["max_open_trades"], 2)
        self.assertNotIn("key", config["exchange"])


class SwingMetricsTests(TestCase):
    def test_verify_costs_rejects_missing_funding_and_wrong_leverage(self):
        trades = pd.DataFrame(
            {
                "is_short": [True, False],
                "amount": 1.0,
                "open_rate": 100,
                "close_rate": 110,
                "fee_open": 0.0005,
                "fee_close": 0.0005,
                "funding_fees": [0.2, -0.2],
                "profit_abs": [-9.905, 9.695],
                "leverage": 1.0,
            }
        )
        verify_costs(trades)
        for changed in (trades.assign(leverage=2), trades.assign(funding_fees=0)):
            with self.assertRaises(ValueError):
                verify_costs(changed)

    def test_overlap_excludes_long_positions_touching_endpoints_and_other_versions(self):
        trades = pd.DataFrame(
            {
                "period": "test",
                "strategy": ["a", "a", "a", "a", "b"],
                "pair": [PAIRS[0]] + [PAIRS[1]] * 4,
                "is_short": [True, True, True, False, True],
                "open_date": [2, 1, 5, 3, 4],
                "close_date": [5, 3, 6, 4, 6],
                "profit_abs": [-3, -1, 7, 2, 1],
            }
        )
        overlap = overlapping_shorts(trades)
        self.assertEqual(overlap.joint_net.tolist(), [-4])
        self.assertTrue(overlap.both_lost.all())

    def test_simultaneous_closes_starting_peak_and_two_sided_slippage(self):
        trades = pd.DataFrame(
            {
                "close_date": [2, 1, 2, 3],
                "profit_abs": [-6, -2, 7, -3],
                "exit_reason": ["stop_loss", "other", "roi", "other"],
                "funding_fees": 0.1,
                "open_rate": 100,
                "close_rate": 110,
                "amount": 2.0,
            }
        )
        stats = metrics(trades)
        self.assertEqual(stats["closed_drawdown"], 4)
        self.assertEqual(stats["losing_closes"], 1)
        self.assertEqual(stats["net"], -4)
        self.assertEqual(stats["win_pct"], 25)
        self.assertEqual(stats["stops"], 1)
        self.assertAlmostEqual(stats["slipped_net"], -4 - 4 * 2 * 210 * 0.0002)
        self.assertIsNone(metrics(trades.iloc[:0])["win_pct"])
