from datetime import timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from freqtrade.enums import RunMode
from freqtrade.exceptions import OperationalException
from freqtrade.strategy.price_action import BAR, WARMUP
from user_data.strategies.Swing4hPaper import Swing4hPaper


FLAT = (100, 105, 95, 100)
BOTTOM = (96, 101, 88, 100)
TOP = (104, 112, 99, 100)
UP = (100, 104, 99, 103)
DOWN = (100, 101, 96, 97)


def candles(*tail):
    data = pd.DataFrame([FLAT] * WARMUP + list(tail), columns=["open", "high", "low", "close"])
    data["date"] = pd.date_range("2026-01-01", periods=len(data), tz="UTC", freq=BAR)
    data["volume"] = 10
    return data


class SwingPaperTests(TestCase):
    def setUp(self):
        self.strategy = Swing4hPaper({"dry_run": True, "runmode": RunMode.DRY_RUN})
        self.strategy.bot_start()

    def analyze(self, bars, now=None):
        now = now if now is not None else bars.date.iloc[-1] + BAR
        with patch("user_data.strategies.Swing4hPaper.dt_now", return_value=now):
            return self.strategy.analyze_ticker(bars.copy(), {"pair": "ETH/USDT:USDT"})

    def test_refuses_live_trading_and_other_intervals(self):
        for config in [
            {"dry_run": False},
            {"dry_run": True, "runmode": RunMode.LIVE},
            {"dry_run": True, "timeframe": "5m"},
            {},
        ]:
            with self.assertRaises(OperationalException):
                Swing4hPaper(config).bot_start()

    def test_first_confirmed_close_only_in_either_direction(self):
        for alert, follow, side, opposite in (
            (BOTTOM, UP, "long", "short"),
            (TOP, DOWN, "short", "long"),
        ):
            for delay in range(3):
                bars = candles(alert, *([FLAT] * delay), follow, follow, follow)
                result = self.analyze(bars)
                i = WARMUP + delay + 1
                self.assertEqual(result.index[result[f"enter_{side}"] == 1].tolist(), [i])
                self.assertEqual(result.loc[i, "enter_tag"], f"deep_{side}_follow")
                self.assertEqual(result.loc[WARMUP, f"exit_{opposite}"], 1)
                self.assertEqual(result[f"enter_{opposite}"].sum(), 0)
                self.assertEqual(result.loc[i, f"exit_{side}"], 0)
                before_close = self.analyze(bars, bars.date.iloc[i] + BAR - pd.Timedelta("1ms"))
                self.assertEqual(before_close[f"enter_{side}"].sum(), 0)

    def test_gaps_weak_expired_invalid_and_replaced_alerts_do_not_enter(self):
        for data in (
            candles(BOTTOM, FLAT, FLAT, FLAT, UP),
            candles((96, 101, 90, 99), UP),
            candles(BOTTOM, (100, 101, 84, 86), UP),
            candles(BOTTOM, FLAT, UP).drop(index=WARMUP + 1),
            candles(BOTTOM, TOP, UP),
            candles(BOTTOM, UP).assign(volume=0),
        ):
            self.assertEqual(self.analyze(data).enter_long.sum(), 0)

    def test_confirmed_results_match_replay_and_an_open_turn_cannot_exit(self):
        # The last sweep must exceed the earlier top (112), not just retest it.
        bars = candles(TOP, FLAT, DOWN, BOTTOM, UP, FLAT, (110, 116, 98, 100))
        fields = ["enter_long", "enter_short", "exit_long", "exit_short"]
        result = self.analyze(bars)
        for i in range(WARMUP, len(bars)):
            prefix = self.analyze(bars.iloc[: i + 1])
            pd.testing.assert_frame_equal(prefix[fields], result[fields].iloc[: i + 1])
        partial = self.analyze(bars, bars.date.iloc[-1] + pd.Timedelta("10min"))
        self.assertFalse(partial.iloc[-1].exit_long)
        self.assertEqual(result.iloc[-1].exit_long, 1)

    def test_time_exit_and_stale_entry_guard(self):
        start = pd.Timestamp("2026-12-01", tz="UTC").to_pydatetime()
        trade = SimpleNamespace(open_date_utc=start)
        for minutes, expected in [(1439, None), (1440, "time_24h")]:
            self.assertEqual(
                self.strategy.custom_exit(
                    "ETH/USDT:USDT", trade, start + timedelta(minutes=minutes), 100, 0
                ),
                expected,
            )
        for seconds, expired in [(300, False), (301, True)]:
            now = start + timedelta(hours=4, seconds=seconds)
            self.assertEqual(self.strategy.ignore_expired_candle(start, now, 14400, True), expired)
