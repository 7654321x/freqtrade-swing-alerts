"""Frozen weekly rules and actual five-minute execution evidence."""

from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase

import numpy as np
import pandas as pd

from freqtrade.strategy.cs_momentum import DEFAULT_WEEKLY_PARAMS, prepare_weekly, replay_weekly
from freqtrade.strategy.cs_weekly import DAILY_CONTROL, DAILY_PARAMS, STEP, WeeklyPanel


DAY = 86400
START = 1672617600  # Monday 2023-01-02 00 UTC
COINS = ("ADA", "BTC", "ETH", "SOL", "XRP")


def synthetic(days=8, *, side=1):
    n = int(days * DAY / STEP) + 1
    begin = START - STEP
    index = pd.date_range(pd.Timestamp(begin, unit="s", tz="UTC"), periods=n, freq="5min")
    bars = np.full((n, len(COINS), 5), 100.0)
    bars[:, :, 4] = 1
    daily = {
        START + i * DAY: {j: (10 - j, 1.0, 0.0, 2.0, side) for j in range(len(COINS))}
        for i in range(int(days) + 1)
    }
    cache = {DEFAULT_WEEKLY_PARAMS.windows: daily, DAILY_PARAMS.windows: daily}
    return WeeklyPanel(COINS, begin, index, bars, (), (), {}, {}, cache)


def replay(panel, *, tier="taker", **kwargs):
    end = panel.begin + len(panel.bars) * STEP
    return replay_weekly(panel, START, end, tier, keep_events=True, **kwargs)


def trades_of(result, coin):
    return [t for t in result["trades"] if t["pair"] == coin]


def event(result, coin, reason):
    return next(e for e in result["events"] if e["pair"] == coin and e["reason"] == reason)


class WeeklyRules(TestCase):
    def test_top_four_deadband_and_no_daily_top_up(self):
        p = synthetic(8)
        d = p.daily(DEFAULT_WEEKLY_PARAMS)
        d[START + DAY][0] = (0, 1.0, 0.0, 2.0, 1)
        d[START + 7 * DAY][0] = (7.5, 1.0, 0.0, 2.0, 1)
        d[START + 7 * DAY][1] = (7, 1.0, 0.0, 2.0, 1)
        d[START + 7 * DAY][2] = (6, 1.0, 0.0, 2.0, 1)
        d[START + 7 * DAY][3] = (10, 1.0, 0.0, 2.0, 1)
        d[START + 7 * DAY][4] = (9, 1.0, 0.0, 2.0, 1)
        a = replay(p)
        # ADA & BTC still in top four, ETH displaced. SOL fills only on Monday.
        self.assertEqual(trades_of(a, "ADA")[0]["exit_reason"], "end_of_study")
        self.assertEqual(trades_of(a, "ETH")[0]["exit_reason"], "rebalance_exit")
        self.assertEqual(trades_of(a, "ETH")[0]["exit_time"], START + 7 * DAY)
        self.assertEqual(trades_of(a, "SOL")[0]["entry_time"], START + 7 * DAY)
        self.assertEqual(len(trades_of(a, "ADA")), 1)
        self.assertFalse(any(e["reason"] == "rebalance_resize" for e in a["events"]))

    def test_midweek_regime_protects_and_does_not_reopen(self):
        p = synthetic(8)
        d = p.daily(DEFAULT_WEEKLY_PARAMS)
        d[START + DAY][1] = (9, 1.0, 0.0, 2.0, 0)
        a = replay(p)
        entries = [e for e in a["events"] if e["reason"] == "entry_market"]
        self.assertEqual({e["time"] for e in entries}, {START, START + 7 * DAY})
        self.assertEqual(trades_of(a, "ADA")[0]["exit_reason"], "regime_exit")
        self.assertEqual(trades_of(a, "ADA")[0]["exit_time"], START + DAY)
        self.assertEqual(
            a["equity_5m"].loc[pd.Timestamp(START + 2 * DAY, unit="s", tz="UTC")],
            a["equity_5m"].loc[pd.Timestamp(START + 3 * DAY, unit="s", tz="UTC")],
        )

    def test_funding_guard_and_inverse_vol(self):
        p = synthetic(1)
        d = p.daily(DEFAULT_WEEKLY_PARAMS)[START]
        d[0] = (10, 1.0, 0.00101, 2.0, 1)
        d[1] = (9, 2.0, 0.001, 2.0, 1)
        d[2] = (8, 1.0, 0.0, 2.0, 1)
        d[3] = (7, 4.0, 0.0, 2.0, 1)
        a = replay(p)
        qty = {e["pair"]: e["qty_delta"] for e in a["events"] if e["reason"] == "entry_market"}
        self.assertEqual(set(qty), {"BTC", "ETH", "SOL"})
        self.assertAlmostEqual(qty["ETH"] / qty["BTC"], 2.0)
        self.assertAlmostEqual(qty["BTC"] / qty["SOL"], 2.0)

    def test_short_rank_and_negative_rate_skip(self):
        p = synthetic(1, side=-1)
        d = p.daily(DEFAULT_WEEKLY_PARAMS)[START]
        d[4] = (6, 1.0, -0.00051, 2.0, -1)
        d[3] = (7, 1.0, -0.0005, 2.0, -1)
        a = replay(p)
        self.assertEqual({t["pair"] for t in a["trades"]}, {"BTC", "ETH", "SOL"})
        self.assertTrue(all(t["side"] == "short" for t in a["trades"]))

    def test_no_midweek_reentry_after_stop(self):
        p = synthetic(8)
        p.bars[2, 0, 2] = 94.0
        a = replay(p)
        t = trades_of(a, "ADA")
        self.assertEqual(len(t), 2)
        self.assertEqual(t[0]["exit_reason"], "initial_stop")
        self.assertEqual(t[1]["entry_time"], START + 7 * DAY)


class ExecutionTests(TestCase):
    def test_stop_distance_cap_actual_fill_and_taker_cost(self):
        p = synthetic(1)
        p.daily(DEFAULT_WEEKLY_PARAMS)[START][0] = (10, 1.0, 0.0, 10.0, 1)
        p.bars[1, 0, :4] = 105
        a = replay(p)
        t = trades_of(a, "ADA")[0]
        self.assertEqual(t["first_entry_price"], 105)
        self.assertAlmostEqual(t["initial_stop_price"], 94.5)
        self.assertAlmostEqual(t["initial_tp_price"], 131.25)
        self.assertEqual(t["events"][0]["stop_price"], 94.5)
        self.assertEqual(a["diagnostics"]["maker_fills"], 0)
        self.assertEqual(a["diagnostics"]["fills"], a["diagnostics"]["taker_fills"])

    def test_stop_wins_same_bar_and_entry_candle_tp_not_invented(self):
        p = synthetic(1)
        p.bars[1, 0, 1] = 114  # TP 112.5, cannot award in entry candle.
        p.bars[2, 0, 1] = 114
        p.bars[2, 0, 2] = 94  # Initial stop 95. Ambiguous tie -> full stop.
        a = replay(p)
        t = trades_of(a, "ADA")[0]
        self.assertEqual(t["last_exit_price"], 95)
        self.assertEqual(t["exit_reason"], "initial_stop")
        self.assertIsNone(t["partial_time"])

    def test_tp_strict_cross_and_cost_inclusive_be_after_partial(self):
        p = synthetic(1)
        p.bars[2, 0, 1] = 112.5  # touch only
        p.bars[3, 0, 1] = 113.0  # strict cross
        p.bars[4, 0, :4] = (102.0, 104.0, 100.1, 101.0)
        a = replay(p)
        t = trades_of(a, "ADA")[0]
        tp = event(a, "ADA", "partial_tp")
        be = event(a, "ADA", "breakeven_update")
        self.assertEqual(tp["time"], START + 3 * STEP - 1)
        self.assertEqual(tp["price"], 112.5)
        self.assertAlmostEqual(tp["qty_delta"], -t["qty"] * 0.5)
        self.assertAlmostEqual(be["stop_price"], 100 * 1.0011 / 0.9989)
        self.assertEqual(t["last_stop_price"], be["stop_price"])
        self.assertEqual(t["exit_reason"], "trail")
        self.assertAlmostEqual(t["last_exit_price"], be["stop_price"])
        self.assertIsNone(be["price"])
        self.assertEqual(be["qty_delta"], 0)

    def test_mixed_limit_vs_timeout_true_5m_and_funding(self):
        p = synthetic(1)
        # Strict long trade-through for ADA. BTC touch and ETH no touch -> timeout.
        p.bars[1, 0, 2] = 99.0
        p.bars[1, 2, :4] = 101.0
        p.bars[2, 1:3, :4] = 102.0
        p.exact_funding[1] = {0: 1.0, 1: 1.0, 2: 1.0}
        p.inner_funding[1] = {0: 1.0, 1: 1.0, 2: 1.0}
        p.exact_funding[2] = {0: 0.2, 1: 0.2, 2: 0.2}
        a = replay(p, tier="mixed")
        e0 = event(a, "ADA", "entry_limit")
        e1 = event(a, "BTC", "entry_timeout")
        self.assertEqual(
            (e0["time"], e0["price"], e0["liquidity"]), (START + STEP - 1, 100.0, "maker")
        )
        self.assertEqual((e1["time"], e1["price"], e1["liquidity"]), (START + STEP, 102.0, "taker"))
        self.assertAlmostEqual(e0["fee"], e0["qty_delta"] * 100 * 0.0002)
        self.assertAlmostEqual(e1["fee"], e1["qty_delta"] * 102 * 0.0005)
        self.assertAlmostEqual(
            trades_of(a, "ADA")[0]["funding"], -0.2 * trades_of(a, "ADA")[0]["qty"]
        )
        self.assertEqual(trades_of(a, "BTC")[0]["funding"], 0.0)
        self.assertEqual(a["diagnostics"]["entry_timeout_count"], 2)
        self.assertEqual(a["diagnostics"]["entry_limit_count"], 1)

    def test_passive_entry_qty_is_fixed_before_order_bar_close(self):
        p = synthetic(1)
        p.bars[1, :3, 2] = 99.99
        # Known-after-entry bar rally cannot resize the previously placed limit.
        p.bars[1, :3, 1] = 110.0
        p.bars[1, :3, 3] = 110.0
        a = replay(p, tier="mixed")
        qty = [e["qty_delta"] for e in a["events"] if e["reason"] == "entry_limit"]
        self.assertEqual(len(qty), 3)
        self.assertAlmostEqual(qty[0], qty[1])
        self.assertAlmostEqual(qty[1], qty[2])

    def test_short_funding_gap_stop_and_throttle_uses_marked_data(self):
        p = synthetic(1, side=-1)
        p.exact_funding[1] = {4: 10.0}
        p.inner_funding[1] = {4: 0.25}
        p.exact_funding[2] = {4: 0.25}
        p.bars[2, 4, :4] = 108.0
        a = replay(p)
        t = trades_of(a, "XRP")[0]
        self.assertEqual(t["exit_reason"], "gap_stop")
        self.assertEqual(t["last_exit_price"], 108.0)
        self.assertAlmostEqual(t["funding"], 0.5 * t["qty"])

    def test_actual_ledger_event_timestamps_and_both_clocks_reconcile(self):
        p = synthetic(1)
        p.bars[3, 0, 1] = 113
        p.bars[4, 0, 1] = 117
        p.bars[4, 0, 2] = 111
        p.bars[4, 0, 3] = 116
        a = replay(p)
        self.assertEqual(len(a["equity_5m"]), 289)
        self.assertEqual(len(a["equity"]), 25)
        self.assertAlmostEqual(a["equity"].iat[-1] - 1000, sum(t["net"] for t in a["trades"]))
        for t in a["trades"]:
            ev = t["events"]
            self.assertEqual(ev[0]["time"], t["entry_time"])
            self.assertEqual(ev[-1]["time"], t["exit_time"])
            self.assertEqual([e["time"] for e in ev], sorted(e["time"] for e in ev))
            self.assertAlmostEqual(sum(e["qty_delta"] for e in ev), 0.0)
            self.assertAlmostEqual(sum(e["fee"] for e in ev), t["fees"])
            self.assertAlmostEqual(sum(e["slippage"] for e in ev), t["slippage"])
        self.assertEqual(sum(e["qty_delta"] != 0 for e in a["events"]), a["diagnostics"]["fills"])
        self.assertTrue(a["diagnostics"]["observed_leverage_cap_ok"])

    def test_daily_matched_control_does_not_use_weekly_take_profit(self):
        p = synthetic(2)
        p.bars[2, 0, 1] = 114.0
        a = replay(p, variant=DAILY_CONTROL)
        self.assertFalse(any(e["reason"] == "partial_tp" for e in a["events"]))
        self.assertEqual(trades_of(a, "ADA")[0]["initial_stop_price"], 94.0)
        self.assertIsNone(trades_of(a, "ADA")[0]["initial_tp_price"])
        self.assertEqual(a["diagnostics"]["execution_step_seconds"], 300)
        # Daily comparator does rotate as soon as the daily ranks change.
        p.bars[2, 0, 1] = 100.0
        p.daily(DAILY_PARAMS)[START + DAY][0] = (0, 1.0, 0.0, 2.0, 1)
        b = replay(p, variant=DAILY_CONTROL)
        self.assertEqual(trades_of(b, "ADA")[0]["exit_time"], START + DAY)

    def test_passive_gap_initial_stop_and_mixed_tp_costs(self):
        p = synthetic(1)
        p.bars[1, 0, :4] = (88, 101, 87, 99)
        p.bars[1, 1, 2] = 99
        p.bars[2, 1, 1] = 113
        a = replay(p, tier="mixed")
        t = trades_of(a, "ADA")[0]
        self.assertEqual(t["first_entry_price"], 100)
        self.assertEqual(t["last_exit_price"], 88)
        self.assertEqual(t["entry_time"], t["exit_time"])
        self.assertEqual(t["exit_reason"], "gap_stop")
        self.assertEqual(t["events"][-1]["liquidity"], "taker")
        tp = event(a, "BTC", "partial_tp")
        self.assertEqual(tp["liquidity"], "maker")
        self.assertAlmostEqual(tp["fee"], -tp["qty_delta"] * tp["price"] * 0.0002)

    def test_gap_open_latches_and_reduces_excess_immediately(self):
        p = synthetic(2, side=-1)
        # Known adverse opening price knocks out a short leg and breaches
        # 12%; remaining exposure is cut NOW, not after this 5m bar closes.
        p.bars[2, 4, :4] = 125
        p.bars[2, 2:4, :4] = (100, 104, 100, 104)
        p.bars[3:, 2:4, :4] = 104
        a = replay(p, leverage=1.5)
        self.assertGreater(a["diagnostics"]["throttled_5m_bars"], 0)
        self.assertEqual(trades_of(a, "XRP")[0]["exit_reason"], "gap_stop")
        risk = [e for e in a["events"] if e["reason"] == "risk_resize"]
        self.assertTrue(risk)
        self.assertEqual(risk[0]["time"], START + STEP)
        self.assertTrue(a["diagnostics"]["observed_leverage_cap_ok"])

    def test_settled_open_funding_halves_new_weekly_allocation_before_order(self):
        p = synthetic(8)
        d = p.daily(DEFAULT_WEEKLY_PARAMS)
        for j, feat in d[START + 7 * DAY].items():
            d[START + 7 * DAY][j] = (*feat[:4], -1)
        # The previous 5m close is flat, but exactly at the following
        # Monday open the old long pays a large, now-known funding debit.
        k = 1 + 7 * DAY // STEP
        p.exact_funding[k] = {0: 40.0}
        a = replay(p, leverage=1.5)
        shorts = [t for t in a["trades"] if t["side"] == "short"]
        self.assertEqual(len(shorts), 3)
        first_equity = max(t["entry_equity"] for t in shorts)
        notional = sum(t["notional"] for t in shorts)
        self.assertAlmostEqual(notional / (first_equity - notional * 0.0011), 0.75)
        self.assertGreater(a["diagnostics"]["throttled_5m_bars"], 0)
        self.assertTrue(all(t["entry_time"] == START + 7 * DAY for t in shorts))

    def test_close_mark_throttle_is_applied_next_feasible_open(self):
        p = synthetic(1, side=-1)
        for j, feat in p.daily(DEFAULT_WEEKLY_PARAMS)[START].items():
            p.daily(DEFAULT_WEEKLY_PARAMS)[START][j] = (*feat[:3], 10.0, -1)
        # +8% on shorts occurs inside the first bar. 10% capped stops
        # survive, but 1.5x marked portfolio DD breaches 12% with fees.
        p.bars[1, 2:, 1] = 108.1
        p.bars[1, 2:, 3] = 108.1
        p.bars[2:, 2:, :4] = 108.1
        a = replay(p, leverage=1.5)
        risk = [e for e in a["events"] if e["reason"] == "risk_resize"]
        self.assertTrue(risk)
        self.assertEqual(risk[0]["time"], START + STEP)

    def test_invalid_leverage_and_missing_boundaries(self):
        p = synthetic(1)
        with self.assertRaisesRegex(ValueError, "Invalid v1.23"):
            replay(p, leverage=2.0)
        with self.assertRaisesRegex(ValueError, "lacks replay"):
            replay_weekly(p, START, START + 2 * DAY, "taker")


class FeatureTests(TestCase):
    def test_real_daily_formula_and_funding_leakage(self):
        idx = pd.date_range("2022-01-01", periods=65 * 288, freq="5min", tz="UTC")
        c = 100 * np.exp(np.arange(len(idx)) * 0.00004 + 0.04 * np.sin(np.arange(len(idx)) * 0.011))
        f = pd.DataFrame(dict(date=idx, open=c, high=c + 0.01, low=c - 0.01, close=c, volume=1.0))
        h = (
            f.set_index("date")
            .resample("1h")
            .agg(dict(open="first", high="max", low="min", close="last", volume="sum"))
            .reset_index()
        )
        r = pd.Series(0.0001, index=idx[::96])
        stamp = idx[63 * 288]
        r.index = pd.DatetimeIndex(
            [x + pd.Timedelta(milliseconds=4) if x == stamp else x for x in r.index]
        )
        r.loc[stamp + pd.Timedelta(milliseconds=4)] = 0.003
        m = SimpleNamespace(candles=h, funding_rates=r, funding=r * 100)
        p = prepare_weekly({"BTC": m}, {"BTC": f})
        s = p.daily(DEFAULT_WEEKLY_PARAMS)[int(stamp.timestamp())][0]
        closes = h.close.iloc[23 : 63 * 24 : 24]
        vol = closes.pct_change().iloc[-30:].std()
        score = (
            (closes.iloc[-1] / closes.iloc[-22] - 1 + closes.iloc[-1] / closes.iloc[-61] - 1)
            * 0.5
            / vol
        )
        self.assertAlmostEqual(s[0], score)
        self.assertAlmostEqual(s[1], vol)
        self.assertEqual(s[2], 0.0001)
        self.assertEqual(s[4], 1)
        h.loc[63 * 24 :, ["open", "high", "low", "close"]] *= 0.5
        f.loc[63 * 288 :, ["open", "high", "low", "close"]] *= 0.5
        p2 = prepare_weekly({"BTC": m}, {"BTC": f})
        self.assertEqual(p2.daily(DEFAULT_WEEKLY_PARAMS)[int(stamp.timestamp())][0], s)
        self.assertNotEqual(
            p.daily(replace(DEFAULT_WEEKLY_PARAMS, vol_days=25))[int(stamp.timestamp())][0][0], s[0]
        )
        with self.assertRaisesRegex(ValueError, "Incomplete 5m"):
            prepare_weekly({"BTC": m}, {"BTC": f.drop(index=100)})
