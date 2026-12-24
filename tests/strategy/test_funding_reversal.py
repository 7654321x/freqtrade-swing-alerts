"""Research-only, deterministic causality and accounting tests for v1.22."""

import unittest
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd

from freqtrade.strategy.funding_reversal import (
    HOUR,
    FundingParams,
    FundingTape,
    funding_features,
    funding_rejection,
    prepare_funding_reversal,
    replay_funding_reversal,
)
from freqtrade.strategy.price_action import BAR, price_action_4h
from freqtrade.strategy.swing_candidates import PreparedEngine, _bars
from freqtrade.strategy.swing_entries import follow_offsets, mark_swings


START = 1_735_689_600


def tape(
    *,
    pair="BTC",
    n=55,
    side=1,
    signal_at=(0,),
    atr=1.0,
    timeframe="1h",
    changes=None,
    rate=-0.001,
    before=None,
    later=None,
    cap=None,
):
    op, hi, low, cl = (np.full(n, val) for val in (100.0, 100.5, 99.5, 100.0))
    for i, row in (changes or {}).items():
        op[i], hi[i], low[i], cl[i] = row
    stamps = START + np.arange(n) * HOUR
    signals = [(int(stamps[i]), i, side, 100.0, atr, 0.05, "fixture", "") for i in signal_at]

    def col(src):
        out = np.zeros(n)
        for k, v in (src or {}).items():
            out[k] = v
        return out

    b = PreparedEngine(
        pair,
        timeframe,
        "reversal",
        cap or (48 if timeframe == "1h" else 96) * HOUR,
        2.5,
        HOUR,
        stamps,
        op,
        hi,
        low,
        cl,
        np.ones(n),
        np.full(n, atr),
        np.zeros(n, bool),
        np.zeros(n, bool),
        col(before) + col(later),
        signals,
    )
    return FundingTape(b, {s[0]: (90, rate, 0.0) for s in signals}, col(before), col(later))


def run(tapes, **kwargs):
    return replay_funding_reversal(
        tapes, START, int(tapes[0].base.dates[-1]) + HOUR, kwargs.pop("tier", "mixed"), **kwargs
    )


class FundingReversalTests(unittest.TestCase):
    def test_asof_observes_exact_millisecond_and_window_90_not_next_rate(self):
        dt = pd.date_range("2022-01-01", periods=90, freq="8h", tz="UTC")
        delayed = dt[-1] + pd.Timedelta(milliseconds=9)
        rates = pd.Series(
            np.r_[np.zeros(89), 0.001], index=dt[:-1].append(pd.DatetimeIndex([delayed]))
        )
        ts = int(dt[-1].timestamp())
        f = funding_features(rates, [ts, ts + 1])
        self.assertEqual(f[ts][0], 89)
        self.assertEqual(f[ts + 1][0], 90)
        self.assertAlmostEqual(f[ts + 1][2], np.sqrt(89))
        future = pd.concat([rates, pd.Series([-1.0], index=[dt[-1] + pd.Timedelta(hours=8)])])
        self.assertAlmostEqual(funding_features(future, [ts + 1])[ts + 1][2], f[ts + 1][2])

    def test_threshold_equality_and_zero_variance(self):
        p = FundingParams()
        for side, x in [
            (-1, (90, 0.0, 1.5)),
            (-1, (90, 0.0003, np.nan)),
            (1, (90, 0.0, np.nan)),
            (1, (90, 0.0001, -1.0)),
        ]:
            self.assertIsNone(funding_rejection(side, x, p))
        self.assertEqual(funding_rejection(-1, (90, 0.0001, np.nan), p), "funding_not_crowded")
        self.assertEqual(funding_rejection(1, (90, 0.0001, 0.0), p), "funding_not_flushed")
        self.assertEqual(funding_rejection(1, (89, -0.0008, -4.0), p), "funding_warmup")

    def test_raw_rate_and_exact_settlement_credit_separate(self):
        f = tape(n=5, before={0: 1.0, 1: 0.01}, later={0: 0.02, 1: 0.03}, cap=2 * HOUR)
        g = run([f])
        t = g["trades"][0]
        self.assertAlmostEqual(t["funding"], -0.04 * t["qty"])
        self.assertEqual(t["exit_time"], START + 2 * HOUR)
        self.assertAlmostEqual(t["net"], t["gross"] + t["funding"] - t["fees"] - t["slippage"])

    def test_delayed_settlement_not_applied_after_scheduled_open_exit(self):
        f = tape(n=3, cap=HOUR, before={1: 0.02}, later={1: 0.1})
        t = run([f])["trades"][0]
        self.assertAlmostEqual(t["funding"], -0.02 * t["qty"])

    def test_initial_stop_has_no_percent_floor_and_is_taker_even_in_maker_tier(self):
        f = tape(n=4, atr=0.1, changes={0: (100, 100.2, 99.6, 100)})
        for tier, entry_fee in (("maker", 0.0002), ("mixed", 0.0002), ("taker", 0.0005)):
            t = run([f], tier=tier)["trades"][0]
            self.assertEqual(t["exit_reason"], "stop")
            self.assertAlmostEqual(t["initial_stop"], 99.8)
            self.assertAlmostEqual(t["fees"], t["qty"] * (100 * entry_fee + 99.8 * 0.0005))

    def test_scaleout_at_two_r_trailing_effect_next_bar_and_half_funding_only(self):
        f = tape(
            n=5,
            changes={1: (100, 104.1, 99, 104), 2: (104, 105, 103, 105), 3: (102, 103, 101, 102)},
            before={2: -0.01},
        )
        t = run([f])["trades"][0]
        self.assertEqual(t["partial_price"], 104.0)
        self.assertEqual(t["exit_reason"], "trail")
        self.assertEqual(t["last_exit_price"], 102.0)
        self.assertAlmostEqual(t["gross"], t["qty"] * 3.0)
        self.assertAlmostEqual(t["funding"], t["qty"] * 0.005)

    def test_taker_market_no_trade_through_required_and_subhour_funding(self):
        f = tape(n=4, changes={0: (101, 101.5, 100.9, 101)}, later={0: 0.02})
        self.assertFalse(run([f], tier="mixed")["trades"])
        t = run([f], tier="taker")["trades"][0]
        self.assertEqual(t["entry_price"], 101)
        self.assertAlmostEqual(t["funding"], -t["qty"] * 0.02)
        self.assertEqual(t["exit_reason"], "study_end")

    def test_stop_conservatively_wins_ohlc_tie_and_no_fill_on_limit_touch(self):
        f = tape(n=4, changes={1: (100, 105, 97, 103)})
        self.assertIsNone(run([f])["trades"][0]["partial_time"])
        f.base.low[0] = 100.0
        self.assertEqual(run([f])["skipped"]["unfilled"], 1)

    def test_time_expiry_including_4h_uses_hours_not_bar_count(self):
        for tf, h in (("1h", 48), ("4h", 96)):
            f = tape(n=h + 1, timeframe=tf)
            t = run([f])["trades"][0]
            self.assertEqual(t["exit_time"], START + h * HOUR)
            self.assertEqual(t["exit_reason"], "time_limit")

    def test_filter_audit_and_matched_unfiltered_control(self):
        f = tape(n=4, rate=0.0001)
        g = run([f])
        self.assertEqual(g["diagnostics"]["filtered"], 1)
        self.assertEqual(g["skipped"], {"funding_not_flushed": 1})
        self.assertEqual(g["audit_events"][0]["time"], START)
        u = run([f], filtered=False)
        self.assertEqual(len(u["trades"]), 1)
        f.features[START] = (90, -0.001, 0.0)
        a = run([f])
        np.testing.assert_array_equal(a["equity"], u["equity"])

    def test_cap_reserves_failed_orders_without_using_future_fill(self):
        first = tape(pair="A", n=4, atr=0.01, changes={0: (100, 101, 100, 101)})
        second = tape(pair="B", n=4, atr=0.01)
        g = run([first, second])
        self.assertEqual(g["skipped"]["unfilled"], 1)
        self.assertEqual(g["skipped"]["exposure_limit"], 1)
        self.assertEqual(len(g["trades"]), 0)
        self.assertLessEqual(g["diagnostics"]["max_post_trade_leverage"], 2.5 + 1e-12)

    def test_external_throttle_and_short_credit(self):
        f = tape(n=4, rate=0.001, side=-1, before={1: 0.01})
        full = run([f])["trades"][0]
        ix = pd.to_datetime(f.base.dates, unit="s", utc=True)
        forced = run([f], external_throttle=pd.Series(True, index=ix))["trades"][0]
        self.assertTrue(forced["throttled"])
        self.assertAlmostEqual(forced["qty"], full["qty"] / 2)
        self.assertAlmostEqual(forced["funding"], 0.01 * forced["qty"])
        with self.assertRaises(ValueError):
            run([f], external_throttle=pd.Series([True], index=ix[:1]))

    def test_ledger_and_no_future_equity_for_prefix(self):
        f = tape(n=8, changes={2: (100, 103, 99, 103), 3: (103, 104, 102, 103)}, signal_at=(0, 5))
        g = run([f])
        before = replay_funding_reversal([f], START, START + 3 * HOUR, "mixed", finalize=False)
        np.testing.assert_array_equal(before["equity"], g["equity"].iloc[:4])
        self.assertAlmostEqual(g["equity"].iat[-1], 1000 + sum(t["net"] for t in g["trades"]))

    def test_real_four_hour_core_shared_and_native_millis_settlements(self):
        gen = np.random.default_rng(94)
        n = 3600
        dates = pd.date_range("2022-01-01", periods=n, tz="UTC", freq="h")
        cl = 100 * np.exp(np.cumsum(gen.normal(0, 0.017, n)))
        op = np.r_[cl[0], cl[:-1]]
        bars = pd.DataFrame(
            dict(
                date=dates,
                open=op,
                high=np.maximum(op, cl) * 1.005,
                low=np.minimum(op, cl) * 0.996,
                close=cl,
                volume=1.0,
            )
        )
        raw = pd.Series(
            gen.normal(0, 0.0002, len(dates[::8])), index=dates[::8] + pd.Timedelta(milliseconds=5)
        )
        m = SimpleNamespace(candles=bars, funding=raw * 100, funding_rates=raw)
        a = prepare_funding_reversal(m, "BTC", "4h")
        frame = _bars(bars, 4 * HOUR)
        end = frame.date.iloc[-1] + BAR
        frame = mark_swings(frame, price_action_4h(frame, as_of=end), end)
        actual = {(s[0], s[2]) for s in a.base.signals}
        expected = {
            (int((d + BAR).timestamp()), direction)
            for side, direction in ((False, 1), (True, -1))
            for d in frame.date[follow_offsets(frame, short=side).gt(0)]
            if d + BAR < end
        }
        self.assertTrue(expected)
        self.assertEqual(actual, expected)
        self.assertEqual(a.at_open.sum(), 0)
        self.assertAlmostEqual(a.after_open.sum(), m.funding.sum())
        # Exact v1.21 1h signal path also works with hourly candles and delayed funding.
        one = prepare_funding_reversal(m, "BTC", "1h")
        self.assertEqual(one.base.step, HOUR)
        self.assertAlmostEqual(one.base.funding.sum(), m.funding.sum())

    def test_observed_leverage_drift_is_trimmed_and_reconciles(self):
        f = tape(
            n=4, atr=0.1, changes={0: (100.0, 100.02, 99.89, 99.9), 1: (99.9, 100.01, 99.82, 99.85)}
        )
        result = run([f], risk_pct=0.01)
        d = result["diagnostics"]
        self.assertGreater(d["leverage_rebalances"], 0)
        self.assertFalse(d["observed_leverage_cap_ok"])
        self.assertGreater(d["max_close_mark_leverage"], 2.5)
        self.assertEqual(d["first_close_mark_cap_breach_utc"], START + HOUR)
        self.assertGreater(d["checked_exact_fills"], 0)
        self.assertGreater(d["checked_intrabar_fills"], 0)
        self.assertLessEqual((result["gross_exposure"] / result["equity"]).max(), 2.5 + 1e-10)
        self.assertAlmostEqual(
            result["equity"].iat[-1], 1000 + sum(t["net"] for t in result["trades"])
        )

    def test_exposure_clock_and_settlement_before_or_after_orders(self):
        f = tape(n=4, before={0: 1.0, 1: 0.1}, later={0: 0.02})
        ix = pd.to_datetime(f.base.dates, unit="s", utc=True)
        for tier in ("taker", "mixed"):
            out = run([f], tier=tier, external_throttle=pd.Series(False, index=ix))
            m = out["exposure_marks"]
            t, d = out["trades"][0], out["diagnostics"]
            self.assertTrue(m.index.equals(ix))
            self.assertTrue(d["observed_leverage_cap_ok"])
            self.assertEqual(m["pre_gross"].iat[0], 0.0)
            self.assertEqual(m["pre_nav"].iat[0], 1000.0)
            self.assertAlmostEqual(m["close_gross"].iat[-1], t["notional"])
            self.assertAlmostEqual(m["pre_nav"].iat[1] - m["close_nav"].iat[0], -0.1 * t["qty"])
            if tier == "taker":
                self.assertGreater(m["post_gross"].iat[0], 0.0)
                self.assertAlmostEqual(
                    m["post_nav"].iat[0] - m["close_nav"].iat[0], 0.02 * t["qty"]
                )
                self.assertEqual(d["checked_exact_fills"], 2)
            else:
                self.assertEqual(m["post_gross"].iat[0], 0.0)
                self.assertEqual(m["post_nav"].iat[0], 1000.0)
                self.assertEqual(d["checked_exact_fills"], 1)
                self.assertEqual(d["checked_intrabar_fills"], 1)
            self.assertGreater(m["close_nav"].iat[-1], out["equity"].iat[-1])
        out = run([tape(n=4, signal_at=())], external_throttle=pd.Series(False, index=ix))
        self.assertTrue((out["exposure_marks"]["pre_nav"] == 1000).all())
        self.assertTrue((out["exposure_marks"]["close_gross"] == 0).all())

    def test_drawdown_throttle_only_resets_at_new_high(self):
        changes = {i: (100, 100.2, 97, 99) for i in range(15)}
        # All early attempts stop out. Once an open long clears the former peak,
        # the entry budget of another pair at that observed next open is restored.
        changes.update({15: (100, 201, 99.8, 200), 16: (200, 201, 199, 200)})
        first = tape(pair="A", n=18, signal_at=tuple(range(16)), changes=changes)
        second = tape(pair="B", n=18, signal_at=(16,))
        result = run([first, second], risk_pct=0.01)
        early = sorted(
            [t for t in result["trades"] if t["pair"] == "A"], key=lambda t: t["entry_time"]
        )
        self.assertFalse(early[0]["throttled"])
        self.assertTrue(early[14]["throttled"])
        self.assertTrue(early[15]["throttled"])
        following = next(t for t in result["trades"] if t["pair"] == "B")
        self.assertFalse(following["throttled"])
        self.assertGreater(following["entry_equity"], 1000)

    def test_invalid_inputs_are_rejected(self):
        with self.assertRaises(ValueError):
            replace(FundingParams(), stop_atr=0)
        with self.assertRaises(ValueError):
            funding_features(pd.Series([1.0], index=[pd.Timestamp("2022-01-01")]), [START])
        with self.assertRaises(ValueError):
            run([tape(), tape()])
