"""Unit tests for the rebalance deadband and carry-adjusted momentum extensions."""

from types import SimpleNamespace
from unittest import TestCase

import numpy as np
import pandas as pd

from freqtrade.strategy.cs_momentum import (
    DEFAULT_PARAMS,
    MomentumPanel,
    prepare_momentum,
    replay_momentum,
)
from freqtrade.strategy.cs_momentum_deadband import (
    DeadbandParams,
    _apply_weights_deadband,
    apply_regime_hysteresis,
    prepare_carry_momentum,
    replay_momentum_deadband,
)


H = 3600
START = 1672531200
COINS = ("ADA", "BTC", "ETH", "SOL", "XRP")


def _synthetic_market(seed: int, days: int = 60, rate: float = 0.0001):
    n = days * 24
    idx = pd.date_range("2023-01-01", periods=n, freq="h", tz="UTC")
    close = 100.0 * np.exp(
        np.arange(n) * 0.0002 * seed + 0.02 * np.sin(np.arange(n) * 0.017 + seed * 0.14)
    )
    op = np.r_[close[:1], close[:-1]]
    frame = pd.DataFrame(
        {
            "date": idx,
            "open": op,
            "high": np.maximum(op, close) + 0.1,
            "low": np.minimum(op, close) - 0.1,
            "close": close,
            "volume": 100.0,
        }
    )
    rates = pd.Series(rate, index=idx[::8])
    return SimpleNamespace(candles=frame, funding_rates=rates, funding=rates * 100.0)


class DeadbandTests(TestCase):
    def test_zero_deadband_matches_archived_engine(self):
        markets = {c: _synthetic_market(i - 1) for i, c in enumerate(COINS)}
        panel = prepare_momentum(markets, params=DEFAULT_PARAMS)
        end = START + len(panel.index) * H
        for variant in ("cs_neutral_1d", "cs_regime_4h_1d_flat", "cs_regime_4h_1d_neutral"):
            ref = replay_momentum(panel, START, end, "taker", variant=variant, leverage=1.0)
            got = replay_momentum_deadband(
                panel, START, end, "taker", variant=variant, leverage=1.0, deadband=DeadbandParams()
            )
            self.assertAlmostEqual(
                float(got["equity"].iloc[-1]), float(ref["equity"].iloc[-1]), places=8
            )
            self.assertEqual(got["diagnostics"]["fills"], ref["diagnostics"]["fills"])
            self.assertAlmostEqual(
                got["diagnostics"]["turnover_usdt"], ref["diagnostics"]["turnover_usdt"], places=6
            )

    def test_deadband_skips_small_same_side_resizes_and_still_exits(self):
        days = 4
        n = 24 * days
        idx = pd.date_range("2023-01-01", periods=n, freq="h", tz="UTC")
        shape = (n, len(COINS))
        op = np.full(shape, 100.0)
        # Day 1 drifts slightly so weights deviate ~5%; Day 2 flips to transition (flat).
        op[24:, 0] = 105.0
        op[24:, 1] = 100.0
        op[24:, 2] = 100.0
        features = {
            START: {j: (10 - j, 1.0, 0.0, 2.0, "bull") for j in range(len(COINS))},
            START + 86400: {j: (10 - j, 1.0, 0.0, 2.0, "bull") for j in range(len(COINS))},
            START + 2 * 86400: {j: (10 - j, 1.0, 0.0, 2.0, "transition") for j in range(len(COINS))},
            START + 3 * 86400: {j: (10 - j, 1.0, 0.0, 2.0, "transition") for j in range(len(COINS))},
        }
        panel = MomentumPanel(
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
        base = replay_momentum_deadband(
            panel, START, START + n * H, "taker", variant="cs_regime_4h_1d_flat", leverage=1.0
        )
        banded = replay_momentum_deadband(
            panel,
            START,
            START + n * H,
            "taker",
            variant="cs_regime_4h_1d_flat",
            leverage=1.0,
            deadband=DeadbandParams(rebalance_band=0.20),
        )
        self.assertGreater(base["diagnostics"]["fill_breakdown"].get("rebalance_resize", 0), 0)
        self.assertEqual(banded["diagnostics"]["fill_breakdown"].get("rebalance_resize", 0), 0)
        self.assertGreater(
            banded["diagnostics"]["fill_breakdown"].get("rebalance_skipped_in_band", 0), 0
        )
        # Transition day still liquidates all 3 holdings.
        self.assertEqual(banded["diagnostics"]["fill_breakdown"].get("rebalance_exit", 0), 3)

    def test_carry_adjustment_is_causal_and_penalizes_expensive_longs(self):
        markets = {
            "BTC": _synthetic_market(1, days=65, rate=0.0001),
            "ETH": _synthetic_market(1, days=65, rate=0.0020),
            "SOL": _synthetic_market(1, days=65, rate=-0.0002),
        }
        panel = prepare_carry_momentum(markets, params=DEFAULT_PARAMS, carry_days=7, carry_weight=1.0)
        ts = START + 55 * 86400
        # Identical price series: higher positive funding lowers score strictly.
        self.assertLess(panel.daily[ts][1][0], panel.daily[ts][0][0])
        self.assertGreater(panel.daily[ts][2][0], panel.daily[ts][0][0])

        # Mutating future funding rates must not change past scores.
        mutated = {k: SimpleNamespace(candles=v.candles, funding_rates=v.funding_rates.copy(), funding=v.funding.copy()) for k, v in markets.items()}
        cutoff = pd.Timestamp(ts, unit="s", tz="UTC")
        mutated["ETH"].funding_rates.loc[mutated["ETH"].funding_rates.index >= cutoff] = -0.05
        panel_after = prepare_carry_momentum(
            mutated, params=DEFAULT_PARAMS, carry_days=7, carry_weight=1.0
        )
        self.assertAlmostEqual(panel.daily[ts][1][0], panel_after.daily[ts][1][0], places=12)

    def test_funding_sum_handles_mixed_datetime_resolutions(self):
        from freqtrade.strategy.cs_momentum_deadband import _funding_sum_before

        days = pd.date_range("2023-01-01", periods=10, freq="D", tz="UTC").as_unit("ns")
        rates_idx = pd.date_range("2023-01-01", periods=30, freq="8h", tz="UTC").as_unit("ms")
        rates = pd.Series(0.001, index=rates_idx)
        out = _funding_sum_before(rates, days, carry_days=3)
        self.assertTrue(np.isnan(out.iloc[0]))
        self.assertAlmostEqual(float(out.iloc[3]), 0.009, places=12)

    def test_invalid_deadband_params_rejected(self):
        with self.assertRaises(ValueError):
            DeadbandParams(rebalance_band=1.0)
        with self.assertRaises(ValueError):
            DeadbandParams(carry_weight=1.0, carry_days=0)
        with self.assertRaises(ValueError):
            DeadbandParams(carry_weight=-0.1, carry_days=7)

    def test_pinned_incumbents_release_when_exceeding_leverage_budget(self):
        from collections import Counter

        from freqtrade.strategy.cs_momentum import _Book
        from freqtrade.strategy.swing_candidate_replay import COST_PROFILES

        book = _Book(1000.0, COINS[:2], "cs_regime_4h_1d_flat", COST_PROFILES["taker"], False)
        book.fill(0, 1, 6.0, 100.0, START, "rebalance_entry", 1000.0)
        book.fill(1, 1, 6.0, 100.0, START, "rebalance_entry", 1000.0)
        counts = Counter()
        # Total current notional is 1200 (1.2x); budget lev=1.0 must release pins and trim.
        _apply_weights_deadband(
            book, {0: 0.5, 1: 0.5}, np.array([100.0, 100.0]), 1.0, START + H, "rebalance", 1000.0, 0.25, counts
        )
        total = sum(p.qty * 100.0 for p in book.positions.values())
        self.assertLessEqual(total, 1000.0 + 1e-6)

    def test_regime_hysteresis_reduces_whipsaw_and_is_causal(self):
        # Construct BTC daily prices oscillating around EMA50 after warmup.
        days = 110
        n = days * 24
        idx = pd.date_range("2023-01-01", periods=n, freq="h", tz="UTC")
        d_px = np.array([100.0] * 60 + [100.0 + (0.8 if d % 2 == 0 else -0.8) for d in range(50)])
        close = np.repeat(d_px, 24)
        op = np.r_[close[:1], close[:-1]]
        frame = pd.DataFrame(
            {
                "date": idx,
                "open": op,
                "high": np.maximum(op, close) + 0.1,
                "low": np.minimum(op, close) - 0.1,
                "close": close,
                "volume": 100.0,
            }
        )
        rates = pd.Series(0.0, index=idx[::8])
        btc = SimpleNamespace(candles=frame, funding_rates=rates, funding=rates)
        base_panel = prepare_momentum({"BTC": btc}, params=DEFAULT_PARAMS)
        _, raw_sw = apply_regime_hysteresis(btc, base_panel, confirm_days=1, buffer_pct=0.0)
        conf_panel, conf_sw = apply_regime_hysteresis(btc, base_panel, confirm_days=3, buffer_pct=0.0)
        buf_panel, buf_sw = apply_regime_hysteresis(btc, base_panel, confirm_days=1, buffer_pct=0.02)
        self.assertGreater(raw_sw, 5)
        self.assertLess(conf_sw, raw_sw)
        self.assertLess(buf_sw, raw_sw)

        # Mutating future BTC bars must not change earlier smoothed regimes.
        cut_day = 85
        mut_frame = frame.copy()
        mut_frame.loc[cut_day * 24 :, ["open", "high", "low", "close"]] *= 2.0
        mut_btc = SimpleNamespace(candles=mut_frame, funding_rates=rates, funding=rates)
        mut_panel, _ = apply_regime_hysteresis(mut_btc, base_panel, confirm_days=3, buffer_pct=0.02)
        cur_panel, _ = apply_regime_hysteresis(btc, base_panel, confirm_days=3, buffer_pct=0.02)
        cut_epoch = START + cut_day * 86400
        for ep in sorted(cur_panel.daily):
            if ep <= cut_epoch:
                self.assertEqual(cur_panel.daily[ep][0][4], mut_panel.daily[ep][0][4])
        # Keep references used cleanly.
        self.assertIsNotNone(conf_panel)
        self.assertIsNotNone(buf_panel)
