"""Research tests use synthetic prices. No web, credentials or bot configuration."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

import numpy as np
import pandas as pd

from freqtrade.enums import RunMode
from freqtrade.exceptions import OperationalException
from freqtrade.strategy.chan_momentum import Momentum
from freqtrade.strategy.price_action import BAR, price_action_4h
from freqtrade.strategy.swing_entries import top_short_events
from freqtrade.strategy.swing_factors import FEATURES, WINDOW, probabilities, short_factors
from scripts.check_swing_study import approved, check_splits
from scripts.swing_study.history import Market, resample, validate_market
from scripts.swing_study.native import Swing4hTrendStudy
from scripts.swing_study.replay import BASE, accepted, exit_path, performance, prepare, settle
from scripts.swing_study.selection import RULES, evaluate, fit, rule_mask, scan
from tests.strategy.test_swing4h_paper import DOWN, FLAT, TOP, candles


def history():
    bars = candles(*([FLAT] * WINDOW), TOP, DOWN, *([FLAT] * 8))
    now = bars.date.iloc[-1] + BAR
    events = top_short_events(bars, price_action_4h(bars, as_of=now), as_of=now, interval=BAR)
    return bars, events


def market():
    bars, _ = history()
    bars.date = pd.date_range("2026-01-01", periods=len(bars), tz="UTC", freq="5min")
    return Market(bars, pd.Series([0.01], index=pd.DatetimeIndex(bars.date[:1])))


class ShortStudyTests(TestCase):
    def test_fixed_window_matches_chart_and_is_independent_of_the_future(self):
        bars, events = history()
        row = short_factors(bars, events, 14400)
        self.assertEqual(len(row), 1)
        end = len(bars) - 8
        cut = bars.iloc[end - WINDOW : end]
        got = short_factors(cut, events, 14400)
        pd.testing.assert_frame_equal(row, got)
        reference = Momentum(cut)
        self.assertAlmostEqual(row.iloc[0].peak_rsi, reference.rsi[-2])
        self.assertAlmostEqual(row.iloc[0].peak_k, reference.k[-2])
        self.assertEqual(
            row.iloc[0].macd_change < 0, reference.histogram[-1] < reference.histogram[-2]
        )
        self.assertTrue(short_factors(cut.iloc[1:], events, 14400).empty)
        bars.loc[end:, "high"] = 2000
        pd.testing.assert_frame_equal(row, short_factors(bars, events, 14400))
        bars.loc[end - 10, "volume"] = 0
        self.assertTrue(short_factors(bars, events, 14400).empty)
        self.assertTrue(short_factors(bars.drop(index=end - 10), events, 14400).empty)

    def test_market_alignment_rejects_gaps_and_incomplete_settlements(self):
        bars = market().candles
        marks = bars.iloc[:1].copy()
        rates = marks[["date"]].assign(funding_rate=0.001)
        good = validate_market(bars, rates, marks, "BTC")
        self.assertAlmostEqual(good.funding.iloc[0], 0.1)
        for invalid in [bars.drop(index=10), bars.assign(volume=-1), bars.iloc[::-1]]:
            with self.assertRaises(ValueError):
                validate_market(invalid, rates, marks, "BTC")
        with self.assertRaises(ValueError):
            validate_market(bars, rates, marks.assign(open=np.nan), "BTC")
        self.assertEqual(len(resample(bars.iloc[1:-1], "1h")), 6)

    def test_exit_order_gaps_and_ambiguous_range(self):
        opening = np.array([[100.0, 100.0], [100.0, 107.0], [100.0, 92.0], [100.0, 100.0]])
        high = np.array([[104.0, 108.0], [101.0, 109.0], [101.0, 105.0], [101.0, 101.0]])
        low = np.array([[93.0, 98.0], [99.0, 95.0], [99.0, 92.0], [99.0, 95.0]])
        idx, price, reason = exit_path(opening, high, low, np.full(4, 99.0), *BASE)
        np.testing.assert_array_equal(idx, [0, 1, 1, 1])
        np.testing.assert_allclose(price, [103.0, 107.0, 94.0, 99.0])
        self.assertEqual(reason.tolist(), ["stop", "stop", "target", "timeout"])

    def test_costs_and_signed_funding_use_held_period_only(self):
        rates = pd.Series(
            [-0.01, 0.05, 0.04], index=pd.to_datetime([0, 60, 120], unit="s", utc=True)
        )
        replay = Market(pd.DataFrame(), rates)
        row = settle(replay, np.array([0]), np.array([60]), np.array([100]), np.array([98])).iloc[0]
        self.assertAlmostEqual(row.funding, 0.06)
        self.assertAlmostEqual(row.gross, 3)
        self.assertAlmostEqual(row.fees, 0.1485)
        self.assertAlmostEqual(row.slippage, 0.0594)

    def test_entry_at_next_open_and_never_use_incomplete_label(self):
        m = market()
        run = prepare(m, "BTC", "5m", "test", exits=[BASE])
        self.assertEqual(run.counts["eligible"], 1)
        self.assertEqual(run.events.price.iloc[0], DOWN[-1])
        self.assertEqual(run.events.entry_price.iloc[0], FLAT[0])
        self.assertEqual(run.events.label_at.iloc[0] - run.events.closed_at.iloc[0], 1800)
        short = prepare(replace(m, candles=m.candles.iloc[:-3]), "BTC", "5m", "test")
        self.assertEqual(short.counts["immature"], 1)
        self.assertTrue(short.events.empty)
        m.candles.loc[len(m.candles) - 5, "volume"] = 0
        self.assertEqual(prepare(m, "BTC", "5m", "test").counts["no_volume"], 1)

    def test_position_is_reconsidered_after_an_entry_veto(self):
        opens, free = np.array([1, 2, 4]), np.array([4, 5, 8])
        np.testing.assert_array_equal(accepted(opens, free, [True, True, True]), [0, 2])
        np.testing.assert_array_equal(accepted(opens, free, [False, True, True]), [1])
        trades = pd.DataFrame(
            {"net": [-3, 1, 4, -1], "exit_time": [1, 1, 2, 3], "slippage": [0.1] * 4}
        )
        stats = performance(trades)
        self.assertAlmostEqual(stats["drawdown"], 2.0)
        self.assertAlmostEqual(stats["net_double_slip"], 0.6)
        self.assertFalse(approved(stats, {"net": -10.0}))

    def test_sparse_grid_has_no_winner_and_rising_rules_are_not_selected(self):
        runs = {sym: prepare(market(), sym, "5m", "train") for sym in ("BTC", "ETH")}
        grid, candidate = scan(runs)
        self.assertEqual(len(grid), 576)
        self.assertIsNone(candidate)
        frame = runs["BTC"].events.assign(
            peak_k=98, peak_rsi=90, k_drop=20, j_change=-2, macd_cross=1
        )
        for rule in RULES:
            self.assertFalse(rule_mask(frame.assign(regime="up"), rule)[0])
        self.assertTrue(rule_mask(frame.assign(regime="range"), RULES[0])[0])

    def test_empty_market_cannot_be_omitted_to_choose_a_grid_winner(self):
        run = prepare(market(), "BTC", "5m", "train")
        empty = replace(run, events=pd.DataFrame(), outcomes={})
        with patch("scripts.swing_study.selection.MIN_TRAIN_TRADES", 1):
            run.events = run.events.assign(
                peak_k=98, peak_rsi=90, k_drop=20, j_change=-2, regime="range"
            )
            grid, winner = scan({"BTC": run, "ETH": empty})
        self.assertTrue(grid.BTC_n.gt(0).any())
        self.assertTrue(grid.ETH_n.eq(0).all())
        self.assertTrue(grid.score.isna().all())
        self.assertIsNone(winner)

    def test_cross_market_split_overlap_is_rejected_before_fitting(self):
        audit = [
            {"fold": fold, "from_utc": i, "to_utc": i + 1}
            for i, fold in enumerate(("train", "validation", "test", "forward"))
        ]
        check_splits(audit)
        # A second coin extends into a validation period already used by the first.
        with self.assertRaisesRegex(ValueError, "train and validation"):
            check_splits([*audit, {"fold": "train", "from_utc": 0, "to_utc": 2}])

    def test_model_uses_training_scale_and_must_beat_frozen_constant(self):
        x = pd.DataFrame(
            np.random.default_rng(238).normal(size=(600, len(FEATURES))), columns=FEATURES
        )
        x["down"] = (x.peak_rsi > 0).astype(int)
        self.assertIsNone(fit(x.iloc[:20]))
        train, check = x.iloc[:400], x.iloc[400:]
        model = fit(train)
        frozen = probabilities(check, model)
        np.testing.assert_allclose(model["mean"], train[list(FEATURES)].mean())
        flipped = check.assign(down=1 - check.down)
        np.testing.assert_allclose(frozen, probabilities(flipped, model))
        self.assertFalse(evaluate(flipped, model)["passes"])
        self.assertGreater(evaluate(check, model)["skill"], 0)
        self.assertFalse(evaluate(check.iloc[:12], model)["passes"])

    def test_native_candidate_is_backtest_only(self):
        for mode in (RunMode.DRY_RUN, RunMode.LIVE):
            with self.assertRaises(OperationalException):
                Swing4hTrendStudy({"dry_run": True, "runmode": mode}).bot_start()
        subject = Swing4hTrendStudy({"dry_run": True, "runmode": RunMode.BACKTEST})
        subject.bot_start()
        bars, _ = history()
        with patch(
            "user_data.strategies.Swing4hPaper.dt_now", return_value=bars.date.iloc[-1] + BAR
        ):
            frame = subject.analyze_ticker(bars.copy(), {"pair": "ETH/USDT:USDT"})
        self.assertEqual(frame.enter_short.sum(), 1)
