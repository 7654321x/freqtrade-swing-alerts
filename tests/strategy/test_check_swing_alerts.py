"""Check replay denominators and public history pagination without accessing Binance."""

from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from scripts.check_swing_alerts import public_bars, summarize


class SwingReplayTests(TestCase):
    def test_only_completed_signals_count_and_equal_close_is_not_a_hit(self):
        bars = pd.DataFrame(
            {"high": [110, 113] + [110] * 8, "low": 90, "close": [100] * 6 + [99, 101, 100, 200]}
        )
        signals = pd.DataFrame(
            {"side": ["top", "bottom", "top", "bottom"], "extreme": [112, 88, 112, 88], "unit": 10}
        )
        result = summarize(bars.iloc[:9], signals)
        self.assertEqual(result["events"], 3)
        self.assertEqual(result["12h_intact"], 2)
        self.assertEqual(result["24h_expected"], 2)
        self.assertEqual(result["intact_and_expected"], 1)
        self.assertEqual(result["both_same_bar"], 3)
        self.assertIsNone(summarize(bars.iloc[:6], signals)["24h_pct"])

    @patch("ccxt.binanceusdm")
    def test_public_pages_are_contiguous_and_missing_candles_are_rejected(self, factory):
        def candles(params):
            return [
                [time, "100", "110", "90", "101"]
                for time in range(params["startTime"], params["endTime"] + 1, 14_400_000)
            ]

        read = factory.return_value.fapiPublicGetKlines
        read.side_effect = candles
        bars = public_bars("ETH", "2024-01-01", "2024-06-01")
        self.assertEqual(read.call_count, 2)
        self.assertEqual(len(bars), 152 * 6)
        self.assertEqual(bars.date.iloc[-1], pd.Timestamp("2024-05-31 20:00", tz="UTC"))
        self.assertEqual(read.call_args.args[0]["symbol"], "ETHUSDT")
        read.side_effect = lambda params: candles(params)[1:]
        with self.assertRaisesRegex(ValueError, "incomplete"):
            public_bars("ETH", "2024-01-01", "2024-01-02")
