from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from freqtrade.rpc.alert_notifier import chan_events
from freqtrade.strategy.chan_focus import select_focus_signals


class FocusTests(TestCase):
    def test_extreme_per_known_wave_and_direction_without_mutation(self):
        geometry = {"strokes": [dict(start=1, known_at=2), dict(start=4, known_at=10)]}
        nested = [
            dict(kind="nested_top_short", confirmed_at=i + 3, extreme=p)
            for i, p in enumerate([101, 103, 107, 105, 106])
        ]
        nested += [
            dict(kind="nested_bottom_long", confirmed_at=i + 6, extreme=p)
            for i, p in enumerate([99, 95])
        ]
        nested.append(dict(nested[0], confirmed_at=10))
        signals = [
            dict(kind=k, area_ratio=r)
            for k, r in [("1S", 0.86), ("1B", None), ("1S", 0.85), ("2B", None), ("3S", 1.1)]
        ]
        original = deepcopy((geometry, signals, nested))
        result = select_focus_signals(geometry, signals, nested)
        self.assertEqual([e["extreme"] for e in result["nested"]], [107, 95, 101])
        self.assertEqual([s["tier"] for s in result["signals"]], list("BBAAA"))
        self.assertEqual(original, (geometry, signals, nested))

    @patch("freqtrade.rpc.alert_notifier.chan_snapshot")
    def test_notification_mode_keeps_existing_opt_in(self, snapshot):
        now = pd.Timestamp("2026-01-01", tz="UTC")
        bars = pd.DataFrame({"date": [now]})
        snapshot.return_value = {
            "chan_signals": [
                dict(
                    kind="1S",
                    area_ratio=0.9,
                    confirmed_at=int(now.timestamp()),
                    confirm_price=90,
                    extreme=100,
                    invalidation_price=100,
                )
            ]
        }
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(chan_events("BTCUSDT", "5m", bars, now, {"1S"}), [])
        with patch.dict("os.environ", ALERT_CHAN_MODE="all"):
            self.assertEqual(len(chan_events("BTCUSDT", "5m", bars, now, {"1S"})), 1)
            self.assertEqual(chan_events("BTCUSDT", "5m", bars, now, set()), [])
