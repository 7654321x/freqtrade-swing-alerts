from unittest import TestCase

import pandas as pd

from freqtrade.strategy.market_indicators import market_indicator_rows


STEP = pd.Timedelta("1h")


def sample():
    # Tight closes with steady wicks, then a sharp selloff and a close back inside.
    closes = [100 + 0.05 * (i % 3) for i in range(58)] + [80, 98, 97]
    frame = pd.DataFrame(
        {
            "date": pd.date_range("2026-01-01", periods=len(closes), freq=STEP, tz="UTC"),
            "close": closes,
            "open": [100] + closes[:-1],
            "volume": [10] * 58 + [30, 10, 10],
        }
    )
    frame["high"] = frame[["open", "close"]].max(axis=1) + 1
    frame["low"] = frame[["open", "close"]].min(axis=1) - 1
    return frame


class MarketIndicatorTests(TestCase):
    def test_compression_release_and_lower_band_return_require_closed_candles(self):
        bars = sample()
        now = bars.date.iat[-1]
        rows = market_indicator_rows(bars, STEP, as_of=now)
        before, selloff, reclaim = rows[-3:]
        self.assertEqual(before["squeeze_state"], "compressed")
        self.assertEqual(selloff["squeeze_state"], "released")
        self.assertEqual(selloff["lower_band_state"], "below")
        self.assertLess(selloff["bollinger_percent_b"], 0)
        self.assertTrue(selloff["selloff_volume_spike"])
        self.assertEqual(selloff["relative_volume_20"], 3)
        self.assertEqual(reclaim["lower_band_state"], "reclaimed")
        self.assertGreaterEqual(reclaim["bollinger_percent_b"], 0)
        self.assertFalse(reclaim["selloff_volume_spike"])
        self.assertLess(reclaim["time"], int(now.timestamp()))
        self.assertIn("squeeze_momentum", reclaim)
        self.assertIn("adx", reclaim)

        revised = bars.copy()
        revised.loc[60, ["open", "high", "low", "close", "volume"]] = [100, 200, 10, 180, 500]
        self.assertEqual(market_indicator_rows(revised, STEP, as_of=now), rows)
        self.assertEqual(market_indicator_rows(bars, STEP, as_of=now - STEP), rows[:-1])

    def test_missing_volume_resets_state_and_requires_a_new_warmup(self):
        bars = sample()
        now = bars.date.iat[-1]
        bars.loc[58, "volume"] = 0
        rows = market_indicator_rows(bars, STEP, as_of=now)
        self.assertEqual(rows[-1]["time"], int(bars.date.iat[57].timestamp()))
        self.assertEqual(rows[-1]["squeeze_state"], "compressed")
