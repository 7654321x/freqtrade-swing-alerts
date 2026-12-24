"""v1.22 gates, time boundaries, risk synchronization, staged receipts. No network."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from scripts.run_v1_22_comparative_study import (
    bump,
    digest,
    exclusive_worker,
    keyfile,
    read,
    scenarios,
    setup_lock,
    write,
)
from scripts.swing_study.regime_eval import (
    END,
    FRESH,
    SEALED,
    Model,
    first_cost_matrix,
    funding_contrast,
    gate,
    joint_throttle,
    models,
    period_metrics,
    regime_series,
    replay_joint,
    rolling_oos,
    stress_name,
    stresses,
)


def iso(d):
    return pd.Timestamp(d, tz="UTC")


def simple_run(index, wealth, rows=()):
    return {"equity": pd.Series(wealth, index=index), "trades": list(rows)}


class StudyEvidenceTest(unittest.TestCase):
    def test_protocol_period_identity_and_scenarios(self):
        self.assertEqual((END - SEALED).days, 495)
        self.assertEqual((SEALED - FRESH).days, 408)
        ms = list(models())
        self.assertEqual(sum(m.eligible for m in ms), 17)
        self.assertEqual(len(ms), 24)
        keys = [keyfile(m, t, s) for m in ms for t, s in scenarios(m)]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(all(t == "mixed" for m in ms for t, s in scenarios(m) if s))

    def test_regime_date_uses_prior_day(self):
        from types import SimpleNamespace

        idx = pd.date_range("2022-01-01", periods=24 * 62, freq="h", tz="UTC")
        x = np.arange(len(idx), dtype=float) + 100.0
        bars = pd.DataFrame({"date": idx, "close": x})
        label = regime_series(SimpleNamespace(candles=bars))
        bars.iloc[-24:, 1] = 0.1
        changed = regime_series(SimpleNamespace(candles=bars))
        pd.testing.assert_series_equal(label.iloc[:-1], changed.iloc[:-1])
        self.assertEqual(label.iloc[-1], "bull")
        self.assertNotEqual(label.iloc[-1], changed.iloc[-1])

    def test_risk_latch_strict_threshold_and_new_high(self):
        idx = pd.date_range("2022", periods=7, freq="h", tz="UTC")
        nav = pd.Series([100, 88, 87, 89, 100, 100.01, 99], index=idx)
        self.assertEqual(
            joint_throttle(nav).tolist(), [False, False, True, True, True, False, False]
        )

    def test_shared_risk_prefix_matches_true_forward_simulation(self):
        idx = pd.date_range("2022", periods=8, freq="h", tz="UTC")
        increments_a, increments_b = (
            [-60, -20, 50, 80, -90, -65, 20],
            [-75, 30, 20, 90, -70, -50, 20],
        )

        def make(increments):
            def replay(ext):
                wealth = [500]
                for j, step in enumerate(increments):
                    wealth.append(wealth[-1] + (0.5 if ext.iat[j] else 1) * step)
                return dict(simple_run(idx, wealth), diagnostics={"max_post_trade_leverage": 1.5})

            return replay

        combined = replay_joint(idx, make(increments_a), make(increments_b))
        wealth = [1000]
        peak, slow = 1000, False
        for a, b in zip(increments_a, increments_b, strict=True):
            wealth.append(wealth[-1] + (a + b) * (0.5 if slow else 1))
            value = wealth[-1]
            if value > peak:
                peak, slow = value, False
            elif value < 0.88 * peak:
                slow = True
        self.assertEqual(combined["equity"].tolist(), wealth)
        self.assertTrue(combined["diagnostics"]["joint_throttle_verified"])

    def test_boundaries_marked_not_exit_return_and_regime_warmup(self):
        ix = pd.date_range("2022", periods=5, freq="D", tz="UTC")
        row = dict(
            entry_time=int(ix[0].timestamp()),
            exit_time=int(ix[3].timestamp()),
            pair="BTC",
            notional=1000.0,
            gross=52.0,
            fees=2.0,
            slippage=1.0,
            funding=1.0,
            net=50.0,
        )
        run = simple_run(ix, [1000, 1040, 1010, 1050, 1050], [row])
        reg = pd.Series(["bull", "bear", "range"], index=ix[1:4])
        m = period_metrics(run, ix[0], ix[2], reg)
        self.assertEqual(m["trades"], 0)
        self.assertEqual(m["boundary_mtm_residual"], 10.0)
        self.assertEqual(m["by_regime"]["warmup"]["mtm_pnl"], 40.0)
        m = period_metrics(run, ix[2], ix[4], reg)
        self.assertEqual(m["trades"], 1)
        self.assertEqual(m["boundary_mtm_residual"], -10.0)
        self.assertAlmostEqual(m["gross_expectancy_pct"], 0.052)

    def test_one_segment_gate_cannot_mask_other_failure(self):
        m = Model("A", "1h", 0.0075, True)
        ok = dict(
            net_return=0.2,
            calmar=1.5,
            profit_factor=1.35,
            max_drawdown=0.25,
            carried_peak_drawdown=0.25,
            by_regime={
                k: {"days": 1, "return": v}
                for k, v in (("bull", 0.03), ("bear", 0.05), ("range", -0.02))
            },
        )
        center = {k: {"mixed": dict(ok), "taker": dict(ok)} for k in ("Fresh", "Sealed")}
        stress = {
            k: {stress_name(s): {"net_return": 0.01, "calmar": 0.75} for s in stresses(m)}
            for k in center
        }
        self.assertTrue(gate(m, center, stress)["passed"])
        center["Sealed"]["taker"]["net_return"] = 0.0
        self.assertFalse(gate(m, center, stress)["passed"])
        center["Sealed"]["taker"]["net_return"] = 0.001
        key = next(iter(stress["Fresh"]))
        stress["Fresh"].pop(key)
        self.assertFalse(gate(m, center, stress)["passed"])
        stress["Fresh"][key] = {"net_return": 0.01, "calmar": 0.749}
        self.assertFalse(gate(m, center, stress)["passed"])

    def test_peak_and_notional_turnover_carry_boundaries(self):
        ix = pd.date_range("2023", periods=5, freq="D", tz="UTC")
        run = simple_run(ix, [1000, 2000, 1400, 1500, 1600])
        run["events"] = [
            {"time": int(ix[1].timestamp()), "qty_delta": 2.0, "price": 50.0},
            {"time": int(ix[3].timestamp()), "qty_delta": -1.0, "price": 60.0},
        ]
        result = period_metrics(run, ix[2], ix[-1], pd.Series("bull", index=ix))
        self.assertEqual(result["max_drawdown"], 0)
        self.assertAlmostEqual(result["carried_peak_drawdown"], 0.3)
        self.assertEqual(result["turnover_usdt"], 60.0)
        self.assertEqual(result["fill_count"], 1)

    def test_joint_notional_real_coincident_marks(self):
        from scripts.swing_study.regime_eval import joint_exposure

        ix = pd.date_range("2023", periods=4, freq="h", tz="UTC")
        marks = pd.DataFrame(
            {
                f"{s}_{k}": [v] * 3
                for s in ("pre", "post", "close")
                for k, v in (("nav", 500), ("gross", 1000))
            },
            index=ix[:-1],
        )
        other = marks.copy()
        other.iloc[1, other.columns.get_loc("close_gross")] = 1501
        info = joint_exposure({"exposure_marks": marks}, {"exposure_marks": other}, ix)
        self.assertFalse(info["observed_leverage_cap_ok"])
        self.assertAlmostEqual(info["joint_max_close_leverage"], 2.501)
        self.assertFalse(joint_exposure({}, {}, ix)["observed_leverage_cap_ok"])

    def test_comparison_and_correlations(self):
        c = dict(
            trades=4,
            gross_expectancy_pct=0.01,
            friction_expectancy_pct=0.002,
            funding_expectancy_pct=0.0,
            net_return=0.04,
        )
        f = dict(c, trades=1, gross_expectancy_pct=0.018, net_return=0.02)
        res = funding_contrast(c, f)
        self.assertEqual(res["trade_reduction"], 0.75)
        self.assertAlmostEqual(res["gross_expectancy_pct_delta"], 0.008)
        ix = pd.date_range("2022", periods=20, freq="D", tz="UTC")
        s = pd.Series(1000 * np.cumprod(1 + np.sin(np.arange(20)) * 0.01), index=ix)
        self.assertAlmostEqual(
            first_cost_matrix({"a": s, "b": 2 * s}, ix[0], ix[-1])["a"]["b"], 1.0
        )
        parts = rolling_oos(simple_run(ix, s), ix[0], ix[-1])
        self.assertEqual(len(parts), 2)
        self.assertAlmostEqual(np.prod([1 + p["return"] for p in parts]), s.iat[-1] / s.iat[0])

    def test_exact_atomic_receipt_and_process_lock(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "note.json"
            write(p, {"v": 1}, exclusive=True)
            with self.assertRaises(FileExistsError):
                write(p, {"v": 2}, exclusive=True)
            self.assertEqual(read(p), {"v": 1})
            self.assertNotEqual(digest(read(p)), digest({"v": 2}))
            with exclusive_worker(Path(d)), self.assertRaises(OSError), exclusive_worker(Path(d)):
                pass

    def test_lock_is_content_addressed_and_immutable(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            mock = "scripts.run_v1_22_comparative_study.protocol"
            with patch(mock, return_value={"settings": [("a", 1)]}):
                saved = setup_lock(path, path)
                self.assertEqual(setup_lock(path, path)["lock_id"], saved["lock_id"])
            with patch(mock, return_value={"settings": [("a", 2)]}), self.assertRaises(ValueError):
                setup_lock(path, path)
            self.assertEqual(read(path / "protocol_lock.json")["lock_id"], saved["lock_id"])

    def test_oat_only_requested_parameter(self):
        from freqtrade.strategy.cs_momentum import MomentumParams
        from freqtrade.strategy.funding_reversal import FundingParams

        a = FundingParams()
        b = MomentumParams()
        s = ("A", "short_rate", 0.85)
        self.assertEqual(bump(a, s, "A"), replace(a, short_rate=a.short_rate * 0.85))
        self.assertEqual(bump(b, s, "B"), b)
        self.assertEqual(bump(b, ("B", "slow_days", 0.85), "B").slow_days, 18)
