"""Check loss attribution against a fixed ledger and real replay timestamps."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from scripts import analyze_swing_attribution as attribution
from scripts.batch_swing_study import trade_details
from scripts.swing_study.history import read_market
from scripts.swing_study.replay import BASE, entry_volatility, prepare, trades
from tests.strategy.test_swing_batch import series


class AttributionTests(TestCase):
    def setUp(self):
        self.rows = [
            dict(
                net_return=pnl,
                exit_reason=reason,
                pattern=pattern,
                side=side,
                pair=coin,
                vol_bucket=vol,
                timeframe="4h",
            )
            for pnl, reason, pattern, side, coin, vol in [
                (-6, "stop", "sweep", "short", "ETH", "high"),
                (-2, "stop", "turn", "short", "BTC", "low"),
                (-1, "timeout", "sweep", "long", "BTC", "high"),
                (-1, "opposite_deep", "turn", "long", "ETH", "medium"),
                (4, "timeout", "sweep", "short", "ETH", "high"),
                (0, "timeout", "turn", "long", "BTC", "medium"),
            ]
        ]

    def test_four_dimensions_have_independent_denominators(self):
        report = attribution.analyze([*self.rows, {"sample": "train", "net": -1000}])
        self.assertEqual(report["overall"]["net_return"], -6)
        self.assertEqual(report["overall"]["count"], 6)
        self.assertEqual(report["overall"]["mean_net"], -1)
        self.assertEqual(report["overall"]["profit_factor"], 0.4)
        self.assertEqual(len(report["top_3"]), 3)
        self.assertEqual(report["top_3"][0]["key"], "4h · stop · sweep/short · ETH · high")
        for dim, key, loss in [
            ("exit_reason", "stop", 8),
            ("pattern_side", "sweep/short", 6),
            ("pair", "ETH", 7),
            ("vol_bucket", "high", 7),
        ]:
            rows = report["sections"][dim]
            self.assertAlmostEqual(sum(r["loss_share_pct"] for r in rows), 100)
            self.assertEqual(rows[0]["key"], key)
            self.assertEqual(rows[0]["gross_loss"], loss)
            self.assertEqual(rows[0]["loss_share_pct"], loss * 10)
        both = report["sections"]["pattern_side"][0]
        self.assertEqual(both["win_rate"], 50)
        self.assertEqual(both["mean_net"], -1)
        self.assertAlmostEqual(both["profit_factor"], 4 / 6)

    def test_zero_losses_empty_and_invalid_values(self):
        for ledger in ([], self.rows[-2:]):
            report = attribution.analyze(ledger)
            self.assertIsNone(report["overall"]["profit_factor"])
            self.assertFalse(report["top_3"])
            self.assertEqual(report["overall"]["loss_share_pct"], 0)
            json.dumps(report, allow_nan=False)
        for row in ({"net": float("nan")}, {"net": True}, {"n": 3, "net": -1}, {}):
            with self.assertRaises(ValueError):
                attribution.analyze([row])

    def test_cli_reads_ledgers_and_rejects_summary_only(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            src = folder / "study.json"
            src.write_text('{"results":[]}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Rerun"):
                attribution.load_trades(src)
            src.write_text(json.dumps({"oos_trades": self.rows}), encoding="utf-8")
            self.assertEqual(attribution.main(["--input", str(src), "--timeframe", "4h"]), 0)
            md = (folder / "study_4h_attribution.md").read_text(encoding="utf-8")
            self.assertLess(md.index("三个场景"), md.index("## 出场原因"))
            csv = folder / "ledger.csv"
            csv.write_text(
                "sample,profit_abs,is_short,pattern\noos,-5,true,turn\ntrain,-8,false,turn\n",
                encoding="utf-8",
            )
            self.assertEqual(
                attribution.main(["--input", str(csv), "--output-dir", str(folder / "out")]), 0
            )
            result = json.loads(
                (folder / "out/ledger_attribution.json").read_text(encoding="utf-8")
            )
            self.assertEqual(result["overall"]["net_return"], -5)
            self.assertEqual(result["sections"]["pattern_side"][0]["key"], "turn/short")

    def test_utc_cutoff_and_rolling_volatility_are_past_only(self):
        bars = series("2025-01-01", 576, "5min")
        marks = series("2025-01-01", 48, "1h")
        rates = marks.iloc[::8].assign(funding_rate=0.0001)
        cutoff = bars.date.iloc[288]
        bars.loc[300, "high"] = float("nan")
        with patch("scripts.swing_study.history.pd.read_feather", side_effect=[bars, rates, marks]):
            market = read_market("test", "BTC", complete_days=True, until=cutoff)
        self.assertEqual(len(market.candles), 288)
        self.assertTrue((market.funding.index < cutoff).all())
        bars = market.candles
        bars.loc[80, "high"] = 114
        features = entry_volatility(bars, 300)
        self.assertEqual(features.vol_bucket.iloc[73], "unknown")
        self.assertEqual(features.vol_bucket.iloc[74], "medium")
        self.assertEqual(features.vol_bucket.iloc[80], "high")
        bars.loc[81:, "high"] = 2000
        pd.testing.assert_frame_equal(features.head(81), entry_volatility(bars, 300).head(81))
        t = int(bars.date.iloc[80].timestamp())
        event = dict(
            time=t,
            closed_at=t + 300,
            pivot_time=t - 300,
            price=100,
            side="top",
            level=99,
            delay_bars=1,
            pattern="sweep",
        )
        with patch("scripts.swing_study.replay.top_short_events", return_value=[event]):
            replay = prepare(market, "BTC", "5m", "test", exits=[BASE])
        records = trades(replay, [True])
        (detail,) = trade_details(records, 1, "base")
        self.assertEqual(detail["entry_time"], t + 300)
        self.assertEqual(detail["pair"], "BTC/USDT:USDT")
        self.assertEqual(detail["side"], "short")
        self.assertAlmostEqual(detail["entry_atr"], 2 + 13 / 14)
        self.assertEqual(detail["vol_bucket"], "high")
        self.assertEqual(detail["exit_reason"], "stop")
        self.assertEqual(
            attribution.analyze([detail])["overall"]["net_return"], records.net.iloc[0]
        )
