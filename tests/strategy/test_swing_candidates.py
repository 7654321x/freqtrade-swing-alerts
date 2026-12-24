"""No network or account credentials: chronological tests of opt-in portfolio execution."""

import unittest
from types import SimpleNamespace

import numpy as np
import pandas as pd

from freqtrade.strategy.swing_5m_core import risk_notional
from freqtrade.strategy.swing_candidates import (
    CandidateParams,
    prepare_from_frame,
    prepare_reversal,
    replay_candidates,
)


def tape(
    pair="TEST",
    *,
    length=30,
    direction=1,
    horizon=3,
    edits=None,
    funding=None,
    signal_bars=(0,),
    engine="reversal",
    space=0.03,
):
    dates = pd.date_range("2025-01-01", periods=length, freq="5min", tz="UTC")
    frame = pd.DataFrame(
        {
            "date": dates,
            "open": 100.0,
            "high": 100.4,
            "low": 99.6,
            "close": 100.0,
            "volume": 10.0,
            "entry_atr": 1.0,
            "expected_move_pct": space,
            "enter_long": False,
            "enter_short": False,
            "exit_long": False,
            "exit_short": False,
            "enter_tag": "fixture",
        }
    )
    for i, values in (edits or {}).items():
        for field, value in values.items():
            frame.loc[i, field] = value
    for i in signal_bars:
        frame.loc[i, "enter_long" if direction == 1 else "enter_short"] = True
    f = pd.Series(
        [val for _, val in funding or []],
        index=pd.DatetimeIndex([dates[i] for i, _ in funding or []], tz="UTC"),
        dtype=float,
    )
    market = SimpleNamespace(
        candles=frame[["date", "open", "high", "low", "close", "volume"]], funding=f
    )
    return prepare_from_frame(market, pair, "5m", engine, frame, horizon / 12, 2.2)


def run(tapes, **kw):
    source = tapes[0]
    return replay_candidates(
        tapes, int(source.dates[0]), int(source.dates[-1] + 300), kw.pop("tier", "mixed"), **kw
    )


class CandidateReplayTests(unittest.TestCase):
    def test_risk_formula_caps_and_half_sleeves(self):
        self.assertEqual(risk_notional(1000, 0.0075, 0.01, 0), 750)
        self.assertEqual(risk_notional(1000, 0.0075, 0.01, 0, throttled=True), 375)
        self.assertEqual(risk_notional(1000, 0.0075, 0.01, 0, weight=0.5), 375)
        self.assertEqual(risk_notional(1000, 0.10, 0.0001, 0), 1500)
        self.assertEqual(risk_notional(1000, 0.10, 0.01, 2900), 100)
        self.assertEqual(risk_notional(1000, 0.005, 0.01, 3100), 0)

    def test_fill_only_after_confirmed_bar_with_strict_cross(self):
        prepared = tape(edits={0: {"high": 110, "low": 90}, 1: {"low": 100.0}})
        self.assertEqual(prepared.signals[0][0], prepared.dates[1])
        self.assertFalse(run([prepared])["trades"])
        self.assertEqual(run([prepared])["skipped"]["unfilled"], 1)
        no_volume = tape(edits={1: {"volume": 0.0}})
        self.assertEqual(run([no_volume])["skipped"]["unfilled"], 1)

    def test_stop_wins_and_entry_candle_cannot_take_profit(self):
        both = tape(edits={1: {"high": 125.0}, 2: {"low": 96.0, "high": 105.0}})
        tr = run([both])["trades"][0]
        self.assertEqual(tr["exit_reason"], "stop")
        self.assertIsNone(tr["partial_time"])
        self.assertAlmostEqual(tr["exit_price"], 98.2)
        short = tape(direction=-1, edits={1: {"low": 80.0}, 2: {"low": 94.0, "high": 105.0}})
        rr = run([short])["trades"][0]
        self.assertIsNone(rr["partial_time"])
        self.assertAlmostEqual(rr["exit_price"], 101.8)

    def test_half_exit_trail_next_bar_and_funding_weight(self):
        t = tape(
            edits={
                2: {"high": 104.0, "close": 103.5},
                3: {"open": 101.0, "high": 101.2, "low": 100.8, "close": 101.0},
            },
            funding=[(1, 99.0), (2, 0.1), (3, 0.2)],
        )
        out = run([t])
        tr = out["trades"][0]
        self.assertEqual(tr["exit_reason"], "trail")
        self.assertEqual(tr["exit_time"], t.dates[3])
        self.assertAlmostEqual(tr["partial_price"], 103.24)
        self.assertAlmostEqual(tr["exit_price"], 102.12)
        qty = tr["qty"]
        self.assertAlmostEqual(tr["funding"], -0.2 * qty)
        self.assertAlmostEqual(
            tr["fees"], qty * (100 * 0.0002 + 0.5 * 103.24 * 0.0002 + 0.5 * 101 * 0.0005)
        )
        self.assertAlmostEqual(
            tr["slippage"], qty * (100 * 0.0003 + 0.5 * 103.24 * 0.0003 + 0.5 * 101 * 0.0006)
        )
        self.assertAlmostEqual(tr["net"], tr["gross"] + tr["funding"] - tr["fees"] - tr["slippage"])
        self.assertAlmostEqual(out["equity"].iat[-1], 1000 + tr["net"])
        self.assertAlmostEqual(out["equity"].iat[2], 1000 - qty * 100 * 0.0005)
        self.assertGreater(out["equity"].iat[3], out["equity"].iat[-1])

    def test_opposite_exit_only_next_tradable_open(self):
        t = tape(
            horizon=10,
            edits={1: {"exit_long": True}, 2: {"volume": 0.0}, 3: {"open": 101.0, "high": 101.2}},
        )
        tr = run([t])["trades"][0]
        self.assertEqual(
            (tr["exit_time"], tr["last_exit_price"], tr["exit_reason"]),
            (t.dates[3], 101.0, "opposite"),
        )
        self.assertEqual(len(run([t])["equity"]), len(t.dates) + 1)

    def test_space_floor_depends_on_cost_and_reservations_enforce_limits(self):
        t = tape(space=0.013)
        self.assertEqual(len(run([t])["trades"]), 1)
        self.assertEqual(run([t], tier="taker")["skipped"]["insufficient_space"], 1)
        fixtures = [
            tape("A"),
            tape("A", engine="trend"),
            tape("B"),
            tape("C"),
            tape("D"),
            tape("E", direction=-1),
            tape("F", direction=-1),
        ]
        out = run(fixtures)
        self.assertEqual(len(out["trades"]), 4)
        self.assertEqual(out["skipped"]["pair_busy"], 1)
        self.assertEqual(out["skipped"]["position_limit"], 2)
        first = next(t for t in out["trades"] if t["pair"] == "A")
        self.assertAlmostEqual(first["notional"], 1000 * 0.0075 * 0.5 / 0.018)

    def test_series_size_uses_observed_drawdown_and_carries_across_signals(self):
        # Separate settled losses lower the next entry's equity (never reset each trade).
        choices = (0, 4, 8, 12)
        t = tape(
            length=26, signal_bars=choices, horizon=3, edits={j + 2: {"low": 90.0} for j in choices}
        )
        out = run([t], risk_pct=0.1)
        self.assertEqual(len(out["trades"]), 4)
        for prev, following in zip(out["trades"], out["trades"][1:], strict=False):
            self.assertLess(following["entry_equity"], prev["entry_equity"])
        # Lever cap is 1.5x; choose larger ATR to test the >12% latch below.
        t = tape(
            length=55,
            signal_bars=tuple(range(0, 41, 4)),
            horizon=3,
            edits={j + 2: {"low": 90.0} for j in range(0, 41, 4)},
        )
        self.assertTrue(any(r["throttled"] for r in run([t], risk_pct=0.02)["trades"]))

    def test_causal_right_edge_and_no_future_exit_credit(self):
        t = tape(
            length=16, signal_bars=(0, 12), horizon=3, edits={4: {"open": 101.0, "high": 101.2}}
        )
        r = run([t])
        self.assertEqual(len(r["trades"]), 1)
        self.assertEqual(r["skipped"]["right_edge"], 1)
        self.assertEqual(r["trades"][0]["exit_time"], t.dates[4])
        self.assertEqual(r["equity"].iat[1], 1000)
        self.assertLess(r["equity"].iat[2], 1000)

    def test_uncertain_timeline_or_unobservable_exit_is_not_a_pass(self):
        t = tape(
            length=15, signal_bars=(4,), horizon=3, edits={j: {"volume": 0.0} for j in range(6, 15)}
        )
        with self.assertRaisesRegex(ValueError, "Unresolved position"):
            run([t])
        with self.assertRaises(ValueError):
            run([tape()], engine_weights={"reversal": 0.5})

    def test_cached_and_uncached_runs_keep_independent_trade_sizes(self):
        t = tape(edits={2: {"high": 105.0, "low": 96.0}})
        cache = {}
        for risk in (0.005, 0.0075, 0.01):
            fresh = run([t], risk_pct=risk)
            cached = run([t], risk_pct=risk, unit_cache=cache)
            self.assertEqual(fresh["trades"], cached["trades"])
            pd.testing.assert_series_equal(fresh["equity"], cached["equity"])
        self.assertEqual(len(cache), 1)
        self.assertRaises(ValueError, CandidateParams, stop_mult=float("nan"))

    def test_higher_timeframe_reversal_is_prefix_invariant(self):
        # Append 16 days of unseen prices: no prior entry, exit, or ATR may change.
        n, kept = 90 * 288, 74 * 288
        rng = np.random.default_rng(20261224)
        closing = 100 * np.exp(np.cumsum(rng.normal(0.0, 0.0025, n)))
        opening = np.r_[100.0, closing[:-1]]
        dates = pd.date_range("2025-01-01", periods=n, freq="5min", tz="UTC")
        data = pd.DataFrame(
            {
                "date": dates,
                "open": opening,
                "close": closing,
                "high": np.maximum(opening, closing) * (1 + rng.uniform(0, 0.003, n)),
                "low": np.minimum(opening, closing) * (1 - rng.uniform(0, 0.003, n)),
                "volume": 10.0,
            }
        )
        funding = pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
        for tf in ("5m", "15m", "1h"):
            with self.subTest(tf=tf):
                past = prepare_reversal(
                    SimpleNamespace(candles=data.iloc[:kept], funding=funding), "SIM", tf
                )
                whole = prepare_reversal(SimpleNamespace(candles=data, funding=funding), "SIM", tf)
                self.assertEqual(past.signals, [s for s in whole.signals if s[0] <= past.dates[-1]])
                np.testing.assert_equal(past.atr_at_open, whole.atr_at_open[:kept])
                np.testing.assert_equal(past.exit_long, whole.exit_long[:kept])
                np.testing.assert_equal(past.exit_short, whole.exit_short[:kept])
                self.assertGreater(len(past.signals), 0)
