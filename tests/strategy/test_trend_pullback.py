"""Unit tests for the causal 4H-aligned pullback strategy and replay."""

from unittest import TestCase

import numpy as np
import pandas as pd

from freqtrade.enums import RunMode
from freqtrade.exceptions import OperationalException
from freqtrade.strategy.trend_pullback import (
    PullbackParams,
    pullback_signals,
    replay_pullback,
    replay_pullback_limit,
    resample_complete,
)
from user_data.strategies.TrendPullback4hPaper import TrendPullback4hPaper


def _trend_bars(hours: int = 400, sign: int = 1) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=hours, freq="h", tz="UTC")
    # Smooth trend with periodic shallow pullbacks across EMA20 while holding EMA50.
    t = np.arange(hours, dtype=float)
    base = 100.0 * np.exp(sign * 0.0012 * t)
    wave = 1.0 + 0.018 * np.sin(t * 0.25)
    close = base * wave
    op = np.r_[close[:1], close[:-1]]
    high = np.maximum(op, close) * 1.003
    low = np.minimum(op, close) * 0.997
    return pd.DataFrame(
        {"date": idx, "open": op, "high": high, "low": low, "close": close, "volume": 100.0}
    )


class PullbackTests(TestCase):
    def test_signals_are_strictly_causal(self):
        bars = _trend_bars(320, sign=1)
        params = PullbackParams(require_4h_trend=True, require_active_vol=False)
        full = pullback_signals(bars, "1h", params=params)
        cut = 260
        short_bars = bars.iloc[:cut].copy()
        prefix = pullback_signals(short_bars, "1h", params=params)
        pd.testing.assert_series_equal(
            full["trend_4h"].iloc[:cut].reset_index(drop=True),
            prefix["trend_4h"].reset_index(drop=True),
        )
        pd.testing.assert_series_equal(
            full["enter_long"].iloc[:cut].reset_index(drop=True),
            prefix["enter_long"].reset_index(drop=True),
        )
        # Mutating future bars must not affect past signals.
        corrupted = bars.copy()
        corrupted.loc[cut:, ["open", "high", "low", "close"]] *= 0.2
        after = pullback_signals(corrupted, "1h", params=params)
        pd.testing.assert_series_equal(
            full["enter_long"].iloc[:cut].reset_index(drop=True),
            after["enter_long"].iloc[:cut].reset_index(drop=True),
        )

    def test_long_and_short_signals_occur_in_matching_regimes(self):
        params = PullbackParams(require_4h_trend=True, require_active_vol=False)
        bull = pullback_signals(_trend_bars(400, sign=1), "1h", params=params)
        bear = pullback_signals(_trend_bars(400, sign=-1), "1h", params=params)
        self.assertGreater(int(bull["enter_long"].sum()), 0)
        self.assertEqual(int(bull["enter_short"].sum()), 0)
        self.assertGreater(int(bear["enter_short"].sum()), 0)
        self.assertEqual(int(bear["enter_long"].sum()), 0)

    def test_stop_beats_target_on_intrabar_tie_and_ledger_reconciles(self):
        idx = pd.date_range("2024-01-01", periods=6, freq="h", tz="UTC")
        sig = pd.DataFrame(
            {
                "date": idx,
                "open": [100.0, 100.0, 100.0, 100.0, 100.0, 100.0],
                "high": [100.5, 100.5, 110.0, 100.5, 100.5, 100.5],
                "low": [99.5, 99.5, 90.0, 99.5, 99.5, 99.5],
                "close": [100.0] * 6,
                "volume": [10.0] * 6,
                "atr_fast": [1.0] * 6,
                "enter_long": [True, False, False, False, False, False],
                "enter_short": [False] * 6,
            }
        )
        empty = pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
        run = replay_pullback(
            {"BTC": (sig, empty, empty)},
            "1h",
            int(idx[0].timestamp()),
            int((idx[-1] + pd.Timedelta(hours=1)).timestamp()),
            "taker",
            params=PullbackParams(stop_pct=0.015, tp_pct=0.048, exit_mode="fixed"),
        )
        self.assertEqual(len(run["trades"]), 1)
        self.assertEqual(run["trades"][0]["exit_reason"], "stop")
        self.assertAlmostEqual(
            float(run["equity"].iloc[-1]), 1000.0 + run["trades"][0]["net"], places=8
        )

    def test_trail_activates_next_bar_and_never_loosens(self):
        idx = pd.date_range("2024-01-01", periods=6, freq="h", tz="UTC")
        sig = pd.DataFrame(
            {
                "date": idx,
                "open": [100.0, 100.0, 100.5, 106.0, 105.0, 104.0],
                "high": [100.2, 101.0, 106.5, 107.0, 106.0, 104.5],
                "low": [99.8, 99.9, 100.0, 105.0, 104.0, 103.5],
                "close": [100.0, 100.5, 106.0, 105.5, 104.0, 104.0],
                "volume": [10.0] * 6,
                "atr_fast": [0.5] * 6,
                "enter_long": [True, False, False, False, False, False],
                "enter_short": [False] * 6,
            }
        )
        empty = pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
        run = replay_pullback(
            {"BTC": (sig, empty, empty)},
            "1h",
            int(idx[0].timestamp()),
            int((idx[-1] + pd.Timedelta(hours=1)).timestamp()),
            "mixed",
            params=PullbackParams(stop_pct=0.015, tp_pct=0.048, exit_mode="trail", trail_atr_mult=4.0),
        )
        self.assertEqual(len(run["trades"]), 1)
        self.assertEqual(run["trades"][0]["exit_reason"], "trail")
        # Locked above entry * (1 + 0.048 * 0.95) = 104.56.
        self.assertGreaterEqual(run["trades"][0]["exit_price"], 104.56 - 1e-9)

    def test_wrapper_refuses_live_trading(self):
        strat = TrendPullback4hPaper({"dry_run": False, "runmode": RunMode.LIVE, "timeframe": "15m"})
        with self.assertRaises(OperationalException):
            strat.bot_start()

    def test_resample_complete_drops_partial_edges(self):
        idx = pd.date_range("2024-01-01 01:00:00", periods=10, freq="h", tz="UTC")
        bars = pd.DataFrame(
            {"date": idx, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 10.0}
        )
        out = resample_complete(bars, "1h", "4h")
        self.assertEqual(len(out), 1)
        self.assertEqual(out["date"].iloc[0], pd.Timestamp("2024-01-01 04:00:00", tz="UTC"))

    def test_limit_requires_strict_trade_through_and_charges_mixed_costs(self):
        idx = pd.date_range("2024-01-01", periods=5, freq="h", tz="UTC")
        empty = pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
        # Touch-only (low == prev_close == 100.0) must expire unfilled.
        touch_sig = pd.DataFrame(
            {
                "date": idx,
                "open": [100.0, 100.5, 100.5, 100.5, 100.5],
                "high": [100.5, 102.0, 106.0, 102.0, 102.0],
                "low": [99.5, 100.0, 100.0, 100.0, 100.0],
                "close": [100.0, 101.0, 105.5, 101.0, 101.0],
                "volume": [10.0] * 5,
                "atr_fast": [1.0] * 5,
                "enter_long": [True, False, False, False, False],
                "enter_short": [False] * 5,
            }
        )
        unfilled = replay_pullback_limit(
            {"BTC": (touch_sig, empty, empty)},
            "1h",
            int(idx[0].timestamp()),
            int((idx[-1] + pd.Timedelta(hours=1)).timestamp()),
            "mixed",
            params=PullbackParams(stop_pct=0.015, tp_pct=0.048, exit_mode="fixed"),
        )
        self.assertEqual(unfilled["limit_filled"], 0)
        self.assertEqual(unfilled["limit_expired"], 1)

        # Strict trade-through fills entry at 100.0 and TP at 104.8 (bar 2 high=106 > 104.8).
        fill_sig = touch_sig.copy()
        fill_sig.loc[1, "low"] = 99.9
        filled = replay_pullback_limit(
            {"BTC": (fill_sig, empty, empty)},
            "1h",
            int(idx[0].timestamp()),
            int((idx[-1] + pd.Timedelta(hours=1)).timestamp()),
            "mixed",
            params=PullbackParams(stop_pct=0.015, tp_pct=0.048, exit_mode="fixed"),
        )
        self.assertEqual(filled["limit_filled"], 1)
        trade = filled["trades"][0]
        self.assertEqual(trade["exit_reason"], "target")
        # Mixed passive entry/TP uses 0.02% fee and 0.03% slip on both legs.
        expected_fee = (150.0 + 150.0 * 1.048) * 0.0002
        expected_slip = (150.0 + 150.0 * 1.048) * 0.0003
        self.assertAlmostEqual(trade["fees"], expected_fee, places=8)
        self.assertAlmostEqual(trade["slippage"], expected_slip, places=8)
        self.assertAlmostEqual(float(filled["equity"].iloc[-1]), 1000.0 + trade["net"], places=8)

    def test_limit_stop_beats_target_and_uses_taker_exit_fee(self):
        idx = pd.date_range("2024-01-01", periods=4, freq="h", tz="UTC")
        empty = pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
        sig = pd.DataFrame(
            {
                "date": idx,
                "open": [100.0, 100.0, 100.0, 100.0],
                "high": [100.5, 110.0, 100.0, 100.0],
                "low": [99.5, 95.0, 100.0, 100.0],
                "close": [100.0] * 4,
                "volume": [10.0] * 4,
                "atr_fast": [1.0] * 4,
                "enter_long": [True, False, False, False],
                "enter_short": [False] * 4,
            }
        )
        run = replay_pullback_limit(
            {"BTC": (sig, empty, empty)},
            "1h",
            int(idx[0].timestamp()),
            int((idx[-1] + pd.Timedelta(hours=1)).timestamp()),
            "mixed",
            params=PullbackParams(stop_pct=0.015, tp_pct=0.048, exit_mode="fixed"),
        )
        trade = run["trades"][0]
        self.assertEqual(trade["exit_reason"], "stop")
        # Passive entry (0.02% / 0.03%) + market stop (0.05% / 0.06%).
        expected_fee = 150.0 * 0.0002 + (150.0 * 0.985) * 0.0005
        expected_slip = 150.0 * 0.0003 + (150.0 * 0.985) * 0.0006
        self.assertAlmostEqual(trade["fees"], expected_fee, places=8)
        self.assertAlmostEqual(trade["slippage"], expected_slip, places=8)
