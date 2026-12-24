"""v1.23 final cadence study evidence; no network or historical outcome rerun."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from freqtrade.strategy.cs_weekly import WeeklyParams
from scripts.run_v1_22_comparative_study import digest, read
from scripts.run_v1_23_b2_weekly_study import lock_protocol
from scripts.swing_study.v123_weekly_eval import (
    FIELDS,
    Case,
    cases,
    frequency_verified,
    gate,
    parameterize,
    sliced_metrics,
    turnover_goal,
)


class WeeklyValidationTest(unittest.TestCase):
    def test_fixed_cohort_and_oat_rounding(self):
        runs = list(cases())
        self.assertEqual(len(runs), 44)
        self.assertEqual(len({c.name for c in runs}), 44)
        self.assertEqual(sum(c.stress == "base" for c in runs), 12)
        p = WeeklyParams()
        for c in runs:
            q = parameterize(p, c)
            if c.field:
                self.assertNotEqual(q, p)
                self.assertEqual(q, replace(p, **{c.field: getattr(q, c.field)}))
                self.assertEqual(c.tier, "mixed")
                self.assertEqual(c.strategy, "weekly")
        self.assertEqual(
            parameterize(p, Case("weekly", 1.0, "mixed", "ema_slow", 1.15)).ema_slow, 58
        )
        self.assertEqual(
            parameterize(p, Case("weekly", 1.0, "mixed", "ema_slow", 0.85)).ema_slow, 43
        )

    def test_gate_requires_every_segment_and_cap(self):
        result = dict(
            net_return=0.1,
            calmar=1.5,
            profit_factor=1.35,
            max_drawdown=0.25,
            carried_peak_drawdown=0.25,
            dense_drawdown=0.25,
            dense_carried_drawdown=0.25,
            by_regime={
                "bull": {"days": 50, "return": 0.2},
                "bear": {"days": 40, "return": 0.01},
                "range": {"days": 30, "return": 0.0},
            },
        )
        base = {s: {"mixed": dict(result), "taker": dict(result)} for s in ("Fresh", "Sealed")}
        stress = {
            s: {
                f"{field}*{scale:g}": {"net_return": 0.01, "calmar": 0.75}
                for field in FIELDS
                for scale in (0.85, 1.15)
            }
            for s in base
        }
        caps = {c.name: True for c in cases() if c.strategy == "weekly" and c.leverage == 1}
        self.assertTrue(gate(base, stress, caps)["passed"])
        base["Fresh"]["mixed"]["by_regime"] = dict(
            result["by_regime"],
            range={"days": 30, "return": 0.1},
            bear={"days": 40, "return": -0.1},
        )
        self.assertFalse(gate(base, stress, caps)["passed"])
        base["Fresh"]["mixed"]["by_regime"] = result["by_regime"]
        base["Sealed"]["taker"]["net_return"] = 0.0
        self.assertFalse(gate(base, stress, caps)["passed"])
        base["Sealed"]["taker"]["net_return"] = 0.001
        base["Fresh"]["mixed"]["dense_carried_drawdown"] = 0.251
        self.assertFalse(gate(base, stress, caps)["passed"])
        base["Fresh"]["mixed"]["dense_carried_drawdown"] = 0.25
        first = next(iter(stress["Sealed"]))
        stress["Sealed"][first]["calmar"] = 0.749
        self.assertFalse(gate(base, stress, caps)["passed"])
        stress["Sealed"][first]["calmar"] = 0.75
        self.assertFalse(gate(base, stress, {k: True for k in list(caps)[:-1]})["passed"])
        caps[next(iter(caps))] = False
        self.assertFalse(gate(base, stress, caps)["passed"])

    def test_intrahour_drawdown_and_inherited_peak(self):
        ix = pd.date_range("2022", periods=49, freq="h", tz="UTC")
        dense_ix = pd.date_range(ix[0], ix[-1], freq="5min")
        a = np.ones(len(dense_ix)) * 1000.0
        a[5] = 1500
        a[290] = 700
        dense = pd.Series(a, index=dense_ix)
        run = {"equity": dense.loc[ix], "equity_5m": dense, "trades": []}
        reg = pd.Series("range", index=ix.normalize().unique())
        result = sliced_metrics(run, ix[24], ix[48], reg, detail=False)
        self.assertEqual(result["max_drawdown"], 0.0)
        self.assertAlmostEqual(result["dense_drawdown"], 0.3)
        self.assertAlmostEqual(result["dense_carried_drawdown"], 1 - 700 / 1500)
        self.assertEqual(result["calmar"], 0.0)
        self.assertIsNone(result["hourly_calmar"])

    def test_frequency_is_not_silently_accepted(self):
        info = turnover_goal({"trades": 70, "trades_year": 70}, {"trades": 280}, {"trades": 220})
        self.assertFalse(info["annual_30_60"])
        self.assertTrue(info["reduction_ge_75pct_5m"])
        self.assertFalse(info["reduction_ge_75pct_archive"])
        good = turnover_goal({"trades": 50, "trades_year": 50}, {"trades": 240}, {"trades": 240})
        goals = {s: {"mixed": good, "taker": good} for s in ("Dev", "Fresh", "Sealed")}
        self.assertTrue(frequency_verified(goals))
        goals["Sealed"]["taker"] = info
        self.assertFalse(frequency_verified(goals))

    def test_lock_isolated_and_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            plan = {"test": "fixture", "count": 44}
            ident = digest(plan)
            lock = lock_protocol(folder, ident, plan)
            self.assertEqual(lock_protocol(folder, ident, plan), lock)
            with self.assertRaises(ValueError):
                lock_protocol(folder, digest({"changed": True}), {"changed": True})
            self.assertEqual(read(folder / "protocol_lock.json"), lock)

    def test_missing_dense_boundary_cannot_validate(self):
        ix = pd.date_range("2022", periods=25, freq="h", tz="UTC")
        base = pd.Series(1000.0, index=ix)
        with self.assertRaises(ValueError):
            sliced_metrics(
                {"equity": base, "equity_5m": base.iloc[1:], "trades": []},
                ix[0],
                ix[-1],
                None,
                detail=False,
            )
