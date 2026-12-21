"""Walk-forward boundaries, rule selection, data alignment and reproducible exports."""

import csv
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np
import pandas as pd

from freqtrade.strategy.swing_factors import (
    FACTOR_V2,
    funding_extreme_skip,
    funding_snapshot,
    volatility_regime_filter,
)
from scripts import batch_swing_study as batch
from scripts.swing_study.history import read_market
from scripts.swing_study.replay import BASE, Replay, exit_path


def series(first, n, step):
    return pd.DataFrame(
        {
            "date": pd.date_range(first, periods=n, freq=step, tz="UTC"),
            "open": 100,
            "high": 101,
            "low": 99,
            "close": 100,
            "volume": 1,
        }
    )


def fake_replay(test_net=11):
    # Day 1 has 60 eligible entries plus two whose labels reach or cross the split.
    split = 86400
    times = [i * 600 for i in range(60)] + [split - 400, split - 100, split, split + 600]
    events = pd.DataFrame({"closed_at": times, "regime": ["range", "up"] * 32})
    events["label_at"] = events.closed_at + 400
    results = pd.DataFrame(
        {
            "exit_time": events.label_at,
            "free_at": events.label_at,
            "net": [2, -4] * 30 + [500, 500, test_net, 200],
            "slippage": 0.1,
        }
    )
    return Replay(events, {BASE: results}, {})


class BatchStudyTests(TestCase):
    def test_full_common_windows_disjoint_held_out_ranges(self):
        start = pd.Timestamp("2025-01-01", tz="UTC")
        end = start + pd.Timedelta(days=365)
        windows = batch.windows(start, end, 180, 30)
        self.assertEqual(len(windows), 6)
        self.assertEqual(windows[-1][-1], end)
        self.assertEqual(windows[0][0], start + pd.Timedelta(days=5))
        for i, (left, split, right) in enumerate(windows):
            self.assertEqual(split - left, pd.Timedelta(days=180))
            self.assertEqual(right - split, pd.Timedelta(days=30))
            if i:
                self.assertEqual(windows[i - 1][-1], split)
        with self.assertRaises(ValueError):
            batch.windows(start, end, 350, 30)

    def test_future_mutation_cannot_change_training_or_selection(self):
        periods = batch.windows(
            pd.Timestamp(0, unit="s", tz="UTC"), pd.Timestamp(172800, unit="s", tz="UTC"), 1, 1
        )
        a = batch.evaluate({"BTC": fake_replay()}, periods, "5m")
        b = batch.evaluate({"BTC": fake_replay(-1000)}, periods, "5m")
        self.assertEqual(a[:2], b[:2])
        self.assertEqual([r["n"] for r in a[:2]], [60, 30])
        self.assertEqual([r["net"] for r in a[:2]], [-60, 60])
        self.assertEqual(a[2]["rule"], b[2]["rule"])
        self.assertEqual(a[2]["rule"], "trend")
        self.assertEqual(a[-1]["net"], 11)
        self.assertEqual(b[-1]["net"], -1000)
        self.assertEqual(a[-2]["net"], 211)
        self.assertTrue(a[-1]["under_30"])
        self.assertEqual(batch.choose({"base": {"net": 0}, "trend": {"n": 29, "net": 100}}), "base")

    def test_volatility_uses_only_closed_bars_and_respects_thresholds(self):
        bars = series("2025-01-01", 230, "1h")
        bars.loc[210, "high"] = 200
        as_of = bars.date.iloc[211]
        result = volatility_regime_filter(bars, as_of, interval="1h")
        self.assertEqual(len(result), 211)
        self.assertFalse(result.vol_ready.iloc[192])
        self.assertTrue(result.vol_ready.iloc[193])
        self.assertFalse(result.is_high_vol.iloc[209])
        self.assertAlmostEqual(result.natr.iloc[-1], (2 + 99 / 14) / 100)
        self.assertAlmostEqual(result.vol_ratio.iloc[-1], result.natr.iloc[-1] / 0.02)
        self.assertEqual(result.vol_pct.iloc[-1], 1)
        self.assertTrue(result.is_high_vol.iloc[-1])
        bars.loc[211:, ["high", "low", "close"]] = [9000, 1, 5]
        changed = volatility_regime_filter(bars, as_of)
        pd.testing.assert_frame_equal(result, changed)
        by_close = volatility_regime_filter(
            bars.assign(closed_at=bars.date + pd.Timedelta(hours=1)), as_of
        )
        pd.testing.assert_frame_equal(result, by_close.drop(columns="closed_at"))
        with self.assertRaises(ValueError):
            volatility_regime_filter(bars, as_of, pct_cap=0)
        gap = volatility_regime_filter(bars.drop(index=180), as_of, interval="1h")
        self.assertFalse(gap.vol_ready.iloc[-1])

    def test_rolling_funding_excludes_current_settlement_and_future(self):
        times = pd.date_range("2025-01-01", periods=273, freq="8h", tz="UTC")
        rates = pd.Series(np.linspace(-0.0002, 0.0002, len(times)), index=times)
        rates.iloc[270] = -0.00019
        snap = funding_snapshot(rates, times[269:271], mode="rolling")
        self.assertEqual(snap.funding_reason.iat[0], "funding_warmup")
        self.assertAlmostEqual(snap.funding_threshold.iat[1], rates.iloc[:270].quantile(0.10))
        self.assertTrue(snap.funding_skip.iat[1])
        self.assertTrue(funding_extreme_skip(rates, times[270])[0])
        self.assertFalse(funding_extreme_skip(rates, times[270], mode="fixed")[0])
        rates.iloc[271:] = 100
        pd.testing.assert_frame_equal(snap, funding_snapshot(rates, times[269:271], mode="rolling"))
        with self.assertRaises(ValueError):
            batch.StudyOptions(funding_mode="rolling")

    def test_skip_high_vol_compares_with_unfiltered_v1_and_retains_signal_time(self):
        bars = series("2025-01-01", 576, "5min")
        bars.loc[300, "high"] = 200
        ts = int(bars.date.iloc[300].timestamp())
        event = pd.DataFrame(
            {
                "time": [ts],
                "closed_at": [ts + 300],
                "label_at": [ts + 2100],
                "timeframe": ["5m"],
                "regime": ["range"],
            }
        )
        run = Replay(
            event,
            {
                BASE: pd.DataFrame(
                    {
                        "free_at": [ts + 600],
                        "exit_time": [ts + 300],
                        "net": [-1.5],
                        "slippage": [0.01],
                    }
                )
            },
            {},
        )
        with patch.object(batch, "prepare", return_value=run), redirect_stdout(io.StringIO()):
            report = batch.study(
                {"BTC": SimpleNamespace(candles=bars)},
                ["5m"],
                1,
                1,
                batch.StudyOptions(skip_high_vol=True),
            )
        summary = report["comparison"]["5m"]
        self.assertEqual((summary["v1_n"], summary["n"], summary["filter_blocked"]), (1, 0, 1))
        self.assertEqual(
            (summary["v1_drawdown"], summary["drawdown"], summary["net_delta"]), (1.5, 0, 1.5)
        )

    def test_latest_settled_raw_funding_only_and_missing_reasons(self):
        t = pd.Timestamp("2025-01-01 08:00", tz="UTC")
        hour = pd.Timedelta(hours=1)
        rates = pd.Series([-0.0005, 0.001], index=[t, t + 8 * hour])
        self.assertEqual(funding_extreme_skip(rates, t), (True, "extreme_negative_funding"))
        self.assertEqual(funding_extreme_skip(rates, t - hour), (False, "missing_funding"))
        self.assertEqual(funding_extreme_skip(rates, t + 8 * hour), (False, None))
        self.assertEqual(
            funding_extreme_skip(rates, t + 8 * hour, side="long"),
            (True, "extreme_positive_funding"),
        )
        self.assertEqual(funding_extreme_skip(rates, t + 17 * hour), (False, "stale_funding"))
        self.assertEqual(funding_extreme_skip(None, t), (False, "missing_funding"))
        rates.iloc[1] = float("nan")
        self.assertEqual(funding_extreme_skip(rates, t + 8 * hour), (False, "missing_funding"))
        rates.iloc[1] = -100
        frame = rates.rename_axis("date").reset_index(name="open").iloc[::-1]
        self.assertEqual(funding_extreme_skip(frame, t + hour), (True, "extreme_negative_funding"))
        for column in ("funding_rate", "open"):
            row = pd.DataFrame({"date": [t], column: [-0.0001]})
            self.assertEqual(funding_extreme_skip(row, t + 8 * hour), (False, None))
        with self.assertRaises(ValueError):
            funding_extreme_skip(rates, t.tz_localize(None))

    def test_funding_filter_precedes_position_allocation_and_ignores_future(self):
        start = pd.Timestamp(86400, unit="s", tz="UTC")
        end = start + pd.Timedelta(days=1)
        rates = pd.Series(
            [-0.001, 0.0001, -0.002, 0.0],
            index=pd.to_datetime([86400, 86700, 87000, 87300], unit="s", utc=True),
        )
        market = SimpleNamespace(funding_rates=rates)
        events = pd.DataFrame({"closed_at": [86400, 86700, 87000, 87300]})
        events["label_at"] = events.closed_at + 1000
        results = pd.DataFrame({"free_at": [87400, 87300, 87900, 88000]})
        replay = Replay(events, {BASE: results}, {})
        options = batch.StudyOptions(FACTOR_V2)
        run = batch.candidate_run(replay, market, options)
        kept, blocked = batch.window_trades(run, start, end, "base")
        self.assertEqual(kept.closed_at.tolist(), [86700, 87300])
        self.assertEqual(blocked, 1)  # 87000 was already occupied.
        rates.iloc[2:] = [0.3, -0.5]
        changed = batch.candidate_run(replay, market, options)
        pd.testing.assert_frame_equal(run.events.iloc[:2], changed.events.iloc[:2])
        self.assertNotIn("funding_skip", replay.events)
        original, blocked = batch.window_trades(replay, start, end, "base")
        self.assertEqual(original.closed_at.tolist(), [86400])
        self.assertEqual(blocked, 0)

    def test_atr_path_arms_next_bar_only_and_never_widens_stop(self):
        opens = np.array([[100, 99], [100, 99], [100, 105], [100, 99], [100, 99]], dtype=float)
        highs = np.array([[101, 100], [102, 100], [101, 106], [103, 100], [102, 102]])
        lows = np.array([[98.5, 97], [94, 97], [98, 97], [97, 96], [98, 97]])
        last = np.full(5, 98.0)
        atr = np.array([1, 1, 1, 20, np.nan])
        i, price, reason = exit_path(opens, highs, lows, last, *BASE, atr=atr, atr_exit=(1.5, 1))
        self.assertEqual(reason.tolist(), ["breakeven", "stop", "breakeven", "stop", "timeout"])
        self.assertEqual(i.tolist(), [1, 0, 1, 0, 1])
        np.testing.assert_allclose(
            price, [100 * (1 - batch.FEE) / (1 + batch.FEE), 101.5, 105, 103, 98]
        )
        # A future rally, decline or gap cannot rewrite an earlier fill.
        highs[:, 1] = 900
        lows[:, 1] = 1
        opens[:, 1] = 500
        _, changed, _ = exit_path(opens, highs, lows, last, *BASE, atr=atr, atr_exit=(1.5, 1))
        np.testing.assert_allclose(changed[[1, 3]], price[[1, 3]])

    def test_same_window_comparison_and_atr_only_control(self):
        market = SimpleNamespace(
            candles=series("1970-01-01", 576, "5min"),
            funding_rates=pd.Series(
                [0.0, -0.001, 0.0], index=pd.to_datetime([0, 86400, 87000], unit="s", utc=True)
            ),
        )
        run = fake_replay()
        run.events = run.events.assign(
            coin="BTC",
            timeframe="5m",
            entry_price=100,
            pattern="sweep",
            side="top",
            entry_atr=1,
            entry_atr_pct=1,
            vol_bucket="low",
        )
        fixed = run.outcomes[BASE].assign(
            exit_price=99, reason="timeout", gross=1, funding=0, fees=0.1
        )
        run.outcomes = {BASE: fixed, "atr": fixed.assign(net=fixed.net + 1)}
        with patch.object(batch, "prepare", return_value=run), redirect_stdout(io.StringIO()):

            def run_version(opts):
                return batch.study({"BTC": market}, ["5m"], 1, 1, opts)

            default = run_version(None)
            control = run_version(batch.StudyOptions(FACTOR_V2, no_funding_filter=True))
            v2 = run_version(batch.StudyOptions(FACTOR_V2))
            dynamic = run_version(
                batch.StudyOptions(FACTOR_V2, no_funding_filter=True, atr_exit=True)
            )
        self.assertEqual(default["factor_version"], "swing-factors-v1")
        self.assertEqual(default["results"], control["results"])
        self.assertEqual(default["oos_trades"], control["oos_trades"])
        self.assertEqual(v2["comparison"]["5m"]["filter_blocked"], 1)
        self.assertEqual(v2["comparison"]["5m"]["net_delta"], -11)
        self.assertFalse(v2["oos_trades"])
        self.assertEqual(dynamic["comparison"]["5m"]["net_delta"], 1)
        self.assertEqual(dynamic["comparison"]["5m"]["filter_blocked"], 0)
        self.assertEqual(len(dynamic["oos_trades"]), 1)
        self.assertEqual(dynamic["oos_trades"][0]["net"], 12)
        for params in (
            dict(atr_exit=True),
            dict(atr_stop_mult=0),
            dict(short_threshold=float("nan")),
            dict(factor_version=FACTOR_V2, atr_exit=True, atr_breakeven_r=float("inf")),
        ):
            with self.assertRaises(ValueError):
                batch.StudyOptions(**params)

    def test_ten_contract_export_and_empty_samples(self):
        self.assertGreaterEqual(len(set(batch.COINS)), 10)
        bars = series("2025-01-01", 288 * 3, "5min")
        marks = series("2025-01-01", 72, "1h")
        funding = marks.iloc[::8].assign(funding_rate=0.0001).reset_index(drop=True)
        with TemporaryDirectory() as folder:
            dest = Path(folder)
            with (
                patch(
                    "scripts.swing_study.history.pd.read_feather",
                    side_effect=[bars, funding, marks] * len(batch.COINS),
                ),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(
                    batch.main(
                        [
                            "--datadir",
                            folder,
                            "--output",
                            folder,
                            "--timeframes",
                            "5m",
                            "--train-days",
                            "1",
                            "--test-days",
                            "1",
                        ]
                    ),
                    0,
                )
            (path,) = dest.glob("swing_*.json")
            report = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(report["parameters"]["folds"], 2)
            self.assertEqual(len(report["parameters"]["pairs"]), len(batch.COINS))
            self.assertEqual(report["factor_version"], batch.FACTOR_VERSION)
            self.assertTrue(all(row["n"] == 0 and row["under_30"] for row in report["results"]))
            with path.with_suffix(".csv").open(encoding="utf-8-sig", newline="") as stream:
                entries = list(csv.DictReader(stream))
            self.assertEqual(len(entries), len(report["results"]))
            self.assertEqual(json.loads(entries[0]["parameters"]), report["parameters"])
            self.assertEqual(entries[0]["factor_version"], report["factor_version"])
            self.assertEqual(entries[0]["run_utc"], report["run_utc"])

    def test_trim_partial_utc_day_before_funding_validation_but_reject_gaps(self):
        bars = series("2025-01-01", 289, "5min")
        marks = series("2025-01-01", 27, "1h")
        rates = marks.iloc[::8].assign(funding_rate=0.0001)
        with patch("scripts.swing_study.history.pd.read_feather", side_effect=[bars, rates, marks]):
            market = read_market("demo", "BTC", complete_days=True)
        self.assertEqual(len(market.candles), 288)
        np.testing.assert_allclose(market.funding.to_numpy(), [0.01] * 3)
        np.testing.assert_allclose(market.funding_rates.to_numpy(), [0.0001] * 3)
        with (
            patch(
                "scripts.swing_study.history.pd.read_feather",
                side_effect=[bars.drop(index=100), rates, marks],
            ),
            self.assertRaises(ValueError),
        ):
            read_market("demo", "BTC", complete_days=True)
