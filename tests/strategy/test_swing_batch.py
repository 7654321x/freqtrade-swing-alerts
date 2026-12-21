"""Walk-forward boundaries, rule selection, data alignment and reproducible exports."""

import csv
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np
import pandas as pd

from scripts import batch_swing_study as batch
from scripts.swing_study.history import read_market
from scripts.swing_study.replay import BASE, Replay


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
        with (
            patch(
                "scripts.swing_study.history.pd.read_feather",
                side_effect=[bars.drop(index=100), rates, marks],
            ),
            self.assertRaises(ValueError),
        ):
            read_market("demo", "BTC", complete_days=True)
