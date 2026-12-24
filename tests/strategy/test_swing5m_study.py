"""Five-minute portfolio chronology, exit paths, cost tiers and OOS publication."""

import json
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np
import pandas as pd

from freqtrade.strategy.swing_5m import Rules
from scripts import batch_swing_5m_study as batch
from scripts.analyze_swing_attribution import analyze, load_trades
from scripts.swing_study import five_minute as replay
from scripts.swing_study.five_minute import COSTS, Signal, eligible, limit_outcome, portfolio
from scripts.swing_study.history import Market
from tests.strategy.test_swing_batch import series


T0 = 86400
PAIR = "BTC/USDT:USDT"


def fixture():
    return replay.Path(
        np.full(100, 100.0),
        np.full(100, 100.1),
        np.full(100, 99.9),
        np.full(100, 100.0),
        np.ones(100),
        np.zeros(100, dtype=bool),
        np.zeros(100, dtype=bool),
        np.array([T0 - 1, T0, T0 + 600, T0 + 15000]),
        np.array([0.0, 1.0, 1.1, 1.3, 1000.0]),
    )


def event(**kwargs):
    return replace(Signal(PAIR, 1, T0, False, "turn", 0.5, "medium", 0.01), **kwargs)


class FiveMinuteStudyTests(TestCase):
    def test_window_excludes_equal_label_and_rejects_fewer_than_six_folds(self):
        begin = pd.Timestamp(T0, unit="s", tz="UTC")
        end = begin + pd.Timedelta(days=15)
        boundary = int(end.timestamp()) - 48 * 300
        before = event(entry_time=boundary - 300)
        self.assertEqual(
            eligible(
                [
                    event(entry_time=T0 - 300),
                    event(),
                    before,
                    event(entry_time=boundary),
                    event(entry_time=boundary + 300),
                ],
                begin,
                end,
            ),
            [event(), before],
        )
        short = SimpleNamespace(candles=series("2025-01-01", 288 * 134, "5min"))
        with self.assertRaisesRegex(ValueError, "6 complete"):
            batch.study({"BTC": short})

    def test_one_bar_limit_costs_funding_and_four_hour_timeout(self):
        path = fixture()
        path.low[1] = 100
        path.low[2] = 90
        self.assertIsNone(limit_outcome(path, event(), COSTS["mixed"]))
        self.assertEqual(
            portfolio([event()], {PAIR: path}, COSTS["mixed"], Rules()), ([], {"unfilled": 1})
        )
        for short in (True, False):
            path = fixture()
            for name, (fee, slip) in COSTS.items():
                row = limit_outcome(path, event(short=short), COSTS[name])
                self.assertEqual(row["exit_reason"], "time_4h")
                self.assertEqual(row["exit_time"], T0 + 48 * 300)
                self.assertAlmostEqual(row["funding"], 0.45 if short else -0.45)
                self.assertAlmostEqual(row["fees"], 300 * fee)
                self.assertAlmostEqual(row["slippage"], 300 * slip)
                self.assertAlmostEqual(row["net"], row["funding"] - 300 * (fee + slip))

    def test_stop_before_target_gaps_reverse_and_delayed_breakeven(self):
        path = fixture()
        path.high[2], path.low[2] = 103, 98
        for short in (False, True):
            row = limit_outcome(path, event(short=short), COSTS["mixed"])
            self.assertEqual(row["exit_reason"], "stop")
            self.assertAlmostEqual(row["exit_price"], 100.9 if short else 99.1)
        path.opening[2] = 98
        self.assertEqual(limit_outcome(path, event(), COSTS["mixed"])["exit_price"], 98)
        path = fixture()
        path.high[2] = 101.2
        path.low[2] = 99.8
        path.opening[3] = 100.6
        path.high[3] = 101
        row = limit_outcome(path, event(), COSTS["mixed"])
        self.assertEqual(row["exit_reason"], "breakeven")
        self.assertEqual(row["exit_time"], T0 + 899)
        self.assertAlmostEqual(row["gross"], row["fees"])
        path = fixture()
        path.high[1] = 104  # Favorable extreme may have preceded the limit fill.
        path.exit_long[2] = True
        path.opening[3] = 100.2
        row = limit_outcome(path, event(), COSTS["mixed"])
        self.assertEqual(
            (row["exit_time"], row["exit_reason"], row["exit_price"]),
            (T0 + 600, "opposite_deep", 100.2),
        )
        path.high[4:] = 999
        path.low[4:] = 1
        self.assertEqual(limit_outcome(path, event(), COSTS["mixed"]), row)
        path = fixture()  # An independent short path must not hit the prior long's high.
        path.low[2] = 97
        self.assertEqual(
            limit_outcome(path, event(short=True), COSTS["mixed"])["exit_reason"], "target"
        )

    def test_future_loss_cannot_block_concurrent_entry_and_latch_blocks_later(self):
        signals = [
            event(),
            event(pair="ETH", entry_time=T0 + 300),
            event(pair="BNB", entry_time=T0 + 600),
            event(pair="SOL", entry_time=T0 + 1200),
        ]

        def fill(path, s, cost):
            return dict(
                exit_time=s.entry_time + 900,
                net=-31 if s.pair == PAIR else 10,
                exit_reason="stop",
                pair=s.pair,
            )

        with patch("freqtrade.strategy.swing_5m_core.limit_outcome", side_effect=fill):
            trades, skips = portfolio(
                signals, {s.pair: None for s in signals}, COSTS["mixed"], Rules()
            )
        self.assertEqual([r["pair"] for r in trades], [PAIR, "ETH"])
        self.assertEqual(skips, {"same_side": 1, "daily_limit": 1})

    def test_promotion_is_conjunctive_and_requires_the_standard_universe(self):
        by_pair = {batch.contract(c): {"net": 1} for c in batch.COINS}
        info = {"n": 120, "net_drawdown": 1.5, "payoff": 1.5}
        tiers = {"mixed": {"oos": info, "by_pair": by_pair}, "taker": {"oos": {"net": 0.01}}}
        self.assertTrue(batch.promotion(tiers)["passed"])
        for key, value in (("n", 119), ("payoff", 1.499), ("net_drawdown", None)):
            with patch.dict(info, {key: value}):
                self.assertFalse(batch.promotion(tiers)["passed"])
        tiers["taker"]["oos"]["net"] = 0
        self.assertFalse(batch.promotion(tiers)["passed"])
        tiers["taker"]["oos"]["net"] = 1
        by_pair.pop(batch.contract("BTC"))
        self.assertFalse(batch.promotion(tiers)["passed"])

    def test_changing_future_prices_does_not_change_any_prior_signal(self):
        bars = series("2025-01-01", 288 * 14, "5min")
        # Provide genuine downside room inside the preceding 12-hour range.
        bars.loc[bars.index % 12 == 0, "low"] = 95
        bars.loc[3200, ["open", "high", "low", "close"]] = [101, 104, 99, 100]
        bars.loc[3201, ["open", "high", "low", "close"]] = [100, 100, 97, 98]
        market = Market(bars, pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC")))
        boundary = bars.date.iloc[3300]
        signals = replay.prepare_5m(market, "BTC", Rules())[1]
        self.assertTrue(eligible(signals, bars.date.iloc[0], boundary))
        bars.loc[3300:, ["high", "low", "close"]] = [600, 1, 500]
        updated = replay.prepare_5m(market, "BTC", Rules())[1]
        self.assertEqual(
            eligible(signals, bars.date.iloc[0], boundary),
            eligible(updated, bars.date.iloc[0], boundary),
        )

    def test_six_nonoverlapping_folds_reports_and_attribution(self):
        first = pd.Timestamp("2025-01-01", tz="UTC")
        source = SimpleNamespace(candles=series(first, 288 * 135, "5min"))
        signals = [
            event(entry_time=int((first + pd.Timedelta(days=45 + 15 * i)).timestamp()))
            for i in range(6)
        ]
        with patch.object(batch, "prepare_5m", return_value=(fixture(), signals)):
            report = batch.study({"BTC": source})
        self.assertEqual(report["parameters"]["folds"], 6)
        self.assertFalse(report["promotion"]["passed"])
        with TemporaryDirectory() as tmp:
            output = batch.save(report, Path(tmp))
            summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
            for tier in COSTS:
                rows = load_trades(output / f"{tier}.json")
                results = summary["tiers"][tier]
                self.assertEqual(len(rows), 6)
                self.assertEqual(results["positive_folds"], 0)
                self.assertAlmostEqual(results["cost_breakdown"]["net"], results["oos"]["net"])
                self.assertEqual([r["fold"] for r in rows], list(range(1, 7)))
                self.assertEqual(len({r["entry_time"] for r in rows}), 6)
                self.assertTrue(all(row["exit_time"] <= row["label_at"] for row in rows))
                self.assertAlmostEqual(
                    analyze(rows)["overall"]["net_return"], results["oos"]["net"]
                )
                self.assertTrue((output / f"{tier}_attribution.md").exists())
                self.assertTrue((output / f"{tier}_attribution.json").exists())
                folds = results["folds"]
                self.assertTrue(all(a["test_until"] == b["test_from"] for a, b in pairwise(folds)))
