"""Timestamp, execution-cost, cross-section and portfolio safeguards for offline rotation."""

from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase

import numpy as np
import pandas as pd

from freqtrade.strategy.cs_momentum import (
    DEFAULT_PARAMS,
    VARIANTS,
    MomentumPanel,
    _targets,
    prepare_momentum,
    replay_momentum,
)


H = 3600
START = 1672531200
COINS = ("ADA", "BTC", "ETH", "SOL", "XRP")


def sample_panel(days=4, regime="bull"):
    n = 24 * days
    idx = pd.date_range("2023-01-01", periods=n, freq="h", tz="UTC")
    shape = (n, len(COINS))
    op = np.full(shape, 100.0)
    features = {
        START + d * 86400: {j: (10 - j, 1.0, 0.0, 2.0, regime) for j in range(len(COINS))}
        for d in range(days)
    }
    return MomentumPanel(
        COINS,
        idx,
        DEFAULT_PARAMS.windows,
        op,
        op.copy(),
        op.copy(),
        op.copy(),
        np.ones(shape),
        np.zeros(shape),
        np.zeros(shape),
        features,
    )


def actual_market(c, days=60):
    n = days * 24
    idx = pd.date_range("2023-01-01", periods=n, freq="h", tz="UTC")
    close = 100 * np.exp(np.arange(n) * 0.0002 * c + 0.02 * np.sin(np.arange(n) * 0.017 + c * 0.14))
    op = np.r_[close[:1], close[:-1]]
    f = pd.DataFrame(
        dict(
            date=idx,
            open=op,
            high=np.maximum(op, close) + 0.1,
            low=np.minimum(op, close) - 0.1,
            close=close,
            volume=100.0,
        )
    )
    rates = pd.Series(0.0001, index=idx[::8])
    return SimpleNamespace(candles=f, funding_rates=rates, funding=rates * 100.0)


def run_b(tape, **kwargs):
    return replay_momentum(
        tape,
        START,
        START + len(tape.index) * H,
        kwargs.pop("tier", "mixed"),
        keep_events=True,
        **kwargs,
    )


class SelectionTests(TestCase):
    def test_basket_balanced_inverse_vol_and_deadband(self):
        data = {j: (9 - j, j + 1.0, 0.0, 1.0, "bull") for j in range(6)}
        w, t, _ = _targets(data, {2: 1, 3: -1}, DEFAULT_PARAMS, VARIANTS[0], 1)
        self.assertFalse(t)
        self.assertEqual(set(w), {0, 2, 3, 5})
        self.assertAlmostEqual(w[0] / w[2], 3)
        self.assertAlmostEqual(w[3] / w[5], 1.5)
        self.assertAlmostEqual(sum(w.values()), 0)
        self.assertAlmostEqual(sum(abs(x) for x in w.values()), 1.0)

    def test_rate_cutoffs_are_directional_inclusive_and_skip_unsettled(self):
        data = {
            j: (9 - j, 1.0, f, 1.0, "bull")
            for j, f in enumerate([0.00101, 0.001, 0.0, 0.0, -0.0005, -0.00051])
        }
        w, _, _ = _targets(data, {}, DEFAULT_PARAMS, VARIANTS[0], 1)
        self.assertEqual(set(w), {1, 2, 3, 4})
        data[4] = (*data[4][:2], np.nan, *data[4][3:])
        w, _, _ = _targets(data, {}, DEFAULT_PARAMS, VARIANTS[0], 1)
        self.assertNotIn(4, w)

    def test_regime_variants_use_btc_only_and_transition_exposure(self):
        d = {j: (10 - j, 1.0, 0.0, 1.0, "bear") for j in range(6)}
        d[1] = (9, 1.0, 0.0, 1.0, "bull")
        self.assertEqual(set(_targets(d, {}, DEFAULT_PARAMS, VARIANTS[1], 1)[0]), {0, 1, 2})
        d[1] = (9, 1.0, 0.0, 1.0, "bear")
        self.assertEqual(set(_targets(d, {}, DEFAULT_PARAMS, VARIANTS[1], 1)[0]), {3, 4, 5})
        d[1] = (9, 1.0, 0.0, 1.0, "transition")
        w, t, _ = _targets(d, {}, DEFAULT_PARAMS, VARIANTS[1], 1)
        self.assertFalse(t)
        self.assertAlmostEqual(sum(abs(v) for v in w.values()), 0.5)
        self.assertEqual(_targets(d, {}, DEFAULT_PARAMS, VARIANTS[2], 1)[0], {})
        self.assertEqual(_targets({1: d[1]}, {}, DEFAULT_PARAMS, VARIANTS[0], 1)[0], {})

    def test_daily_close_shift_actual_formula_and_no_future_candle(self):
        market = actual_market(2)
        p = prepare_momentum({"BTC": market})
        ts = START + 53 * 86400
        row = p.daily[ts][0]
        series = market.candles.close.iloc[23 : 53 * 24 : 24]
        vol = series.pct_change().iloc[-14:].std()
        expected = (
            (series.iloc[-1] / series.iloc[-8] - 1 + series.iloc[-1] / series.iloc[-22] - 1)
            * 0.5
            / vol
        )
        self.assertAlmostEqual(expected, row[0], places=9)
        self.assertAlmostEqual(vol, row[1], places=9)
        self.assertEqual(row[4], "bull")
        market.candles.loc[53 * 24 :, ["open", "high", "low", "close"]] *= 0.7
        p2 = prepare_momentum({"BTC": market})
        self.assertEqual(p2.daily[ts][0], row)

    def test_funding_ms_does_not_enter_earlier_decision(self):
        m = actual_market(1)
        ts = pd.Timestamp("2023-02-01", tz="UTC")
        rates = m.funding_rates.copy()
        rates.loc[ts] = 0.005
        rates.index = pd.DatetimeIndex(
            [i + pd.Timedelta(milliseconds=7) if i == ts else i for i in rates.index]
        )
        m.funding_rates = rates
        m.funding = rates * 100
        p = prepare_momentum({"BTC": m})
        self.assertEqual(p.daily[int(ts.timestamp())][0][2], 0.0001)
        k = p.index.get_loc(ts)
        self.assertEqual(p.opening_credit[k, 0], 0.0)
        self.assertEqual(p.intrabar_credit[k, 0], 0.5)

    def test_late_listing_is_not_prefilled_and_needs_lookback(self):
        markets = {c: actual_market(i + 1) for i, c in enumerate(COINS)}
        markets["XRP"].candles = markets["XRP"].candles.iloc[18 * 24 + 6 :]
        p = prepare_momentum(markets)
        self.assertTrue(np.isnan(p.close[: 18 * 24 + 6, -1]).all())
        self.assertNotIn(4, p.daily[START + 19 * 86400])
        self.assertTrue(np.isnan(p.daily[START + 30 * 86400][4][0]))
        self.assertTrue(np.isfinite(p.daily[START + 42 * 86400][4][0]))

    def test_internal_missing_hour_rejected(self):
        m = actual_market(1)
        m.candles = m.candles.drop(index=288)
        with self.assertRaisesRegex(ValueError, "Missing hourly"):
            prepare_momentum({"BTC": m})


class ReplayTests(TestCase):
    def test_closed_daily_bull_to_bear_reversal_settles_old_then_new_side(self):
        panel = sample_panel(3)
        # Day 2 changes only the BTC regime; ADA is long, ETH flips long -> short.
        for j in range(5):
            feat = panel.daily[START + 86400][j]
            panel.daily[START + 86400][j] = (*feat[:4], "bear")
        panel.opening_credit[24, 2] = 0.25
        panel.intrabar_credit[24, 2] = 0.07
        a = run_b(panel, variant=VARIANTS[2])
        legs = [t for t in a["trades"] if t["pair"] == "ETH"]
        self.assertEqual([t["side"] for t in legs], ["long", "short", "long"])
        self.assertEqual(legs[0]["exit_time"], START + 86400)
        self.assertEqual(legs[1]["entry_time"], START + 86400)
        self.assertAlmostEqual(legs[0]["funding"], -0.25 * legs[0]["qty"])
        self.assertAlmostEqual(legs[1]["funding"], 0.07 * legs[1]["qty"])

    def test_rotation_reduces_and_closes_all_legs_before_increasing_exposure(self):
        p = sample_panel(2)
        for j in range(len(COINS)):
            p.daily[START][j] = (j, 1.0, 0.0, 2.0, "bull")
            p.daily[START + 86400][j] = (10 - j, 4.0 if j == 2 else 1.0, 0.0, 2.0, "bull")
        a = run_b(p, variant=VARIANTS[2], leverage=2.0)
        roll = [e for e in a["events"] if e["time"] == START + 86400]
        self.assertEqual(
            [(row["pair"], row["qty_delta"] < 0) for row in roll],
            [("ETH", True), ("SOL", True), ("XRP", True), ("ADA", False), ("BTC", False)],
        )
        self.assertTrue(all(e["post_fill_gross_leverage"] <= 2.5 for e in roll))
        self.assertTrue(a["diagnostics"]["observed_leverage_cap_ok"])
        self.assertLessEqual(a["diagnostics"]["max_rebalance_interfill_leverage"], 2.5)

    def test_midnight_tightens_with_newly_closed_day_atr_before_next_open(self):
        p = sample_panel(2)
        p.daily[START][0] = (10, 1.0, 0.0, 5.0, "bull")
        p.daily[START + 86400][0] = (10, 1.0, 0.0, 1.0, "bull")
        p.high[23, 0] = 120
        p.close[23, 0] = 110
        p.opening[24, 0] = 110
        p.high[24, 0] = 110
        a = run_b(p, variant=VARIANTS[2])
        first = next(t for t in a["trades"] if t["pair"] == "ADA")
        self.assertEqual(first["exit_time"], START + 86400)
        self.assertEqual(first["exit_reason"], "gap_stop")
        self.assertEqual(first["last_exit_price"], 110)

    def test_marked_drift_over_cap_is_disclosed_and_cut_at_next_execution(self):
        p = sample_panel(2)
        # Short leg gaps adversely against carried-in positions.
        p.close[8:, 3:] = 200.0
        p.opening[9:, 3:] = 200.0
        p.high[8:, 3:] = 201.0
        p.low[9:, 3:] = 199.0
        a = run_b(p, leverage=1.5)
        d = a["diagnostics"]
        self.assertFalse(d["observed_leverage_cap_ok"])
        self.assertGreater(d["max_close_mark_leverage"], 2.5)
        self.assertGreater(d["max_pre_trade_leverage"], 2.5)
        self.assertLessEqual(d["max_post_trade_leverage"], 2.5 + 1e-8)
        self.assertEqual(d["first_close_mark_cap_breach_utc"], START + 9 * H)
        resizes = [e for e in a["events"] if e["reason"] == "risk_resize"]
        self.assertEqual(resizes[0]["time"], START + 9 * H)

    def test_all_rotation_fills_cost_taker_and_round_ledger(self):
        p = sample_panel()
        a = run_b(p, tier="maker")
        b = run_b(p, tier="taker")
        pd.testing.assert_series_equal(a["equity"], b["equity"])
        rows = a["trades"]
        turnover = sum(e["price"] * abs(e["qty_delta"]) for e in a["events"])
        self.assertAlmostEqual(sum(t["fees"] for t in rows), turnover * 0.0005, places=9)
        self.assertAlmostEqual(sum(t["slippage"] for t in rows), turnover * 0.0006, places=9)
        self.assertAlmostEqual(a["equity"].iat[-1] - 1000, sum(t["net"] for t in rows))
        self.assertEqual(len(rows), 4)
        self.assertLessEqual(a["diagnostics"]["max_post_trade_leverage"], 1.5 + 1e-9)
        self.assertEqual(len(a["equity"]), 97)
        self.assertLess(max(t["exit_time"] for t in rows), START + 96 * H)

    def test_funding_pre_open_vs_after_open_and_signed_credit(self):
        p = sample_panel(1)
        p.opening_credit[0, 0] = 999.0  # No open position carried in at t=0.
        p.intrabar_credit[0, 0] = 0.5
        p.opening_credit[8, 0] = 0.3
        p.intrabar_credit[9, 4] = 0.1
        a = run_b(p)
        r = {t["pair"]: t for t in a["trades"]}
        self.assertAlmostEqual(r["ADA"]["funding"], -0.8 * r["ADA"]["qty"])
        self.assertAlmostEqual(r["XRP"]["funding"], 0.1 * r["XRP"]["qty"])

    def test_trailing_guard_uses_only_previously_completed_four_hour_blocks(self):
        p = sample_panel(1)
        p.high[1:4, 0] = 120.0
        p.low[1:4, 0] = 95.0  # Initial 94 stop stands; 120 cannot tighten this same bar.
        p.opening[4, 0] = 116.0
        p.high[4, 0] = 118.0
        p.low[4, 0] = 112.0
        a = run_b(p, variant=VARIANTS[2])
        row = next(t for t in a["trades"] if t["pair"] == "ADA")
        self.assertEqual(row["exit_reason"], "trail")
        self.assertEqual(row["last_exit_price"], 114.0)
        self.assertEqual(row["exit_time"], START + 5 * H - 1)
        p.opening[4, 0] = 90.0
        row = next(t for t in run_b(p, variant=VARIANTS[2])["trades"] if t["pair"] == "ADA")
        self.assertEqual(row["exit_reason"], "gap_stop")
        self.assertEqual(row["exit_time"], START + 4 * H)
        self.assertEqual(row["last_exit_price"], 90.0)

    def test_throttle_and_external_schedule_stop_future_risk(self):
        p = sample_panel(1)
        external = pd.Series(True, index=p.index)
        full = run_b(p, leverage=2)
        half = run_b(p, leverage=2, external_throttle=external)
        self.assertAlmostEqual(half["diagnostics"]["max_post_trade_leverage"], 1.0)
        exposure = half["exposure_marks"]
        self.assertTrue(exposure.index.equals(p.index))
        self.assertEqual(exposure["pre_gross"].iat[0], 0)
        self.assertAlmostEqual(exposure["pre_nav"].iat[0], 1000.0)
        self.assertAlmostEqual(exposure["post_gross"].iat[0], exposure["post_nav"].iat[0])
        self.assertGreater(exposure["close_gross"].iat[-1], 0)
        self.assertGreater(exposure["close_nav"].iat[-1], half["equity"].iat[-1])
        self.assertAlmostEqual(full["diagnostics"]["max_post_trade_leverage"], 2.0)
        self.assertEqual(half["diagnostics"]["throttled_hours"], 24)
        with self.assertRaisesRegex(ValueError, "Missing external"):
            run_b(p, external_throttle=external.iloc[1:])
        with self.assertRaisesRegex(ValueError, "Invalid replay"):
            run_b(p, leverage=2.51)

    def test_manual_drawdown_guard_persists_past_partial_recovery(self):
        p = sample_panel(3)
        p.opening[12:, 0:2] = 80.0
        p.close[11:, 0:2] = 80.0
        p.low[11:, 0:2] = 80.0
        a = run_b(p, leverage=2.0)
        self.assertEqual(a["diagnostics"]["throttled_hours"], 72 - 12)
        day2 = [e for e in a["events"] if e["reason"] == "risk_resize"]
        self.assertTrue(day2)
        self.assertEqual(day2[0]["time"], START + 12 * H)
        self.assertLessEqual(a["diagnostics"]["max_post_trade_leverage"], 2.5 + 1e-8)

    def test_no_fill_on_zero_volume_and_cost_cohort_independence(self):
        p = sample_panel(1)
        p.volume[0, 0] = 0.0
        a = run_b(p)
        self.assertEqual(a["trades"], [])
        self.assertEqual(a["skipped"]["rebalance_no_print"], 1)
        with self.assertRaisesRegex(ValueError, "Invalid replay"):
            run_b(p, params=replace(DEFAULT_PARAMS, fast_days=6))

    def test_cost_conservation_when_resizing_reversing_and_stopping(self):
        p = sample_panel(5)
        for j in range(len(COINS)):
            for i in range(5):
                key = START + i * 86400
                p.daily[key][j] = (
                    ((2 * i + j) % 5),
                    1 + j / 10.0,
                    0.0001,
                    2.0,
                    "bull" if i % 2 else "bear",
                )
        p.opening[24:] = 104.0
        p.close[23:] = 104.0
        p.high[23:] = 105.0
        p.low[24:] = 100.0
        a = run_b(p, variant=VARIANTS[2], leverage=2.0)
        self.assertGreater(a["diagnostics"]["fills"], len(a["trades"]))
        for t in a["trades"]:
            self.assertAlmostEqual(t["net"], t["gross"] + t["funding"] - t["slippage"] - t["fees"])
        self.assertAlmostEqual(sum(t["net"] for t in a["trades"]), a["equity"].iat[-1] - 1000)
