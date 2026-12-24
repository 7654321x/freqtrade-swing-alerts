"""Continuous OOS metrics, drawdown, execution chronology and cost gates."""

import json
from unittest import TestCase

import numpy as np
import pandas as pd

from freqtrade.strategy.swing_5m import levels
from freqtrade.strategy.swing_5m_core import COSTS, Signal
from scripts.swing_study.baseline import Entry4h, baseline_account, four_outcome
from scripts.swing_study.metrics import account_metrics, attribution, promotion_checks
from tests.strategy.test_swing5m_study import PAIR, T0, fixture


class ContinuousBaselineTests(TestCase):
    def test_account_uses_open_loss_marks_and_exact_duration_including_flat_days(self):
        t = pd.date_range("2024-01-01", periods=366, freq="D", tz="UTC")
        values = np.full(len(t), 1100.0)
        values[0:3] = [1000.0, 800.0, 1000.0]
        m = account_metrics([{"net": 150}, {"net": -50}], pd.Series(values, index=t))
        self.assertAlmostEqual(m["net_return"], 0.1)
        self.assertAlmostEqual(m["cagr"], 1.1 ** (365.25 / 365) - 1)
        self.assertAlmostEqual(m["max_drawdown"], 0.2)
        self.assertAlmostEqual(m["profit_factor"], 3)
        self.assertAlmostEqual(m["win_rate"], 0.5)
        expected = pd.Series(values).pct_change().dropna()
        self.assertAlmostEqual(m["sharpe"], expected.mean() / expected.std() * 365.25**0.5)

    def test_missing_day_and_undefined_gates(self):
        t = pd.date_range("2025-01-01", periods=4, freq="D", tz="UTC")
        curve = pd.Series(1000.0, index=t)
        m = account_metrics([], curve)
        self.assertIsNone(m["sharpe"])
        self.assertIsNone(m["calmar"])
        self.assertIsNone(m["profit_factor"])
        self.assertFalse(all(promotion_checks(dict.fromkeys(COSTS, m), []).values()))
        with self.assertRaisesRegex(ValueError, "Missing UTC"):
            account_metrics([], curve.drop(t[1]))
        with self.assertRaisesRegex(ValueError, "Invalid equity"):
            account_metrics([], curve[::-1])

    def test_right_edge_cash_and_marks_match_net_with_actual_historical_funding(self):
        # Large extra settlement precisely at opening must not boost a fresh short.
        path = fixture()
        path.settlements = np.array([T0, T0 + 600])
        path.cumulative = np.array([0.0, 100.0, 100.1])
        prepared = (
            [Signal(PAIR, 1, T0, True, "turn", 0.5, "low", 0.01)],
            {PAIR: path},
            {PAIR: T0 - 300},
        )
        start = pd.Timestamp(T0, unit="s", tz="UTC")
        end = start + pd.Timedelta(hours=5)
        rows, curve, _ = baseline_account(prepared, "5m", start, end, "mixed", "fractional")
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["funding"], 0.15)
        self.assertAlmostEqual(curve.iloc[0], 1000)
        fee_slip = sum(COSTS["mixed"])
        self.assertAlmostEqual(curve.iloc[1], 1000 - 150 * fee_slip)
        self.assertAlmostEqual(curve.iloc[2], curve.iloc[1])  # just BEFORE next open settlement
        self.assertAlmostEqual(curve.iloc[3], curve.iloc[1] + 0.15)
        self.assertAlmostEqual(curve.iloc[-1], 1000 + rows[0]["net"])
        # The trade cannot be opened at all with < its full observable horizon.
        short_end = start + pd.Timedelta(hours=4)
        empty, _, _ = baseline_account(prepared, "5m", start, short_end, "mixed", "fixed")
        self.assertEqual(empty, [])

    def test_4h_exit_stop_first_or_skip_empty_bar(self):
        path = fixture()
        e = Entry4h(PAIR, 1, T0, False, "medium")
        path.high[1], path.low[1] = 110, 90
        row = four_outcome(path, e, COSTS["taker"], 0.03, 0.06)
        self.assertEqual(row["exit_reason"], "stop")
        self.assertEqual(row["exit_price"], 97)
        self.assertEqual(row["exit_time"], T0 + 299)
        path.volume[1] = 0
        self.assertIsNone(four_outcome(path, e, COSTS["taker"], 0.03, 0.06))

    def test_perturbation_changes_risk_not_baseline_remains_under_drawdown_cap(self):
        nominal = levels(100, 0.8, False, 0.0004, 0.0004)
        alt = levels(100, 0.8, False, 0.0004, 0.0004, atr_mult=1.8 * 0.85)
        self.assertGreater(alt[0], nominal[0])
        self.assertAlmostEqual(nominal[3] - 100, 2.2 * (100 - nominal[0]))
        m = {
            "trades": 120,
            "net_return": 0.1,
            "calmar": 2.2,
            "profit_factor": 1.5,
            "max_drawdown": 0.2,
        }
        self.assertTrue(all(promotion_checks(dict.fromkeys(COSTS, m), [m]).values()))
        gate = promotion_checks(
            dict.fromkeys(COSTS, m), [m], stress_all=[{**m, "max_drawdown": 0.26}]
        )
        self.assertFalse(gate["stress_maxdd_at_most_25pct"])

    def test_json_native_scalars_and_insolvency(self):
        rows = [
            {"pair": "BTC", "net": np.float64(25), "fees": np.float64(1)},
            {"pair": "BTC", "net": np.float64(-1025)},
        ]
        self.assertEqual(json.loads(json.dumps(attribution(rows, "pair")))["BTC"]["wins"], 1)
        timeline = pd.date_range("2025-01-01", periods=3, freq="D", tz="UTC")
        metrics = account_metrics(rows, pd.Series([1000.0, -10.0, 0.0], index=timeline))
        self.assertEqual(metrics["cagr"], -1)
        self.assertAlmostEqual(metrics["max_drawdown"], 1.01)
        self.assertIsNone(metrics["sharpe"])
