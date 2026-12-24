from datetime import timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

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

    def test_historical_cutoff_does_not_use_wall_clock_or_future_confirmation(self):
        bars = candles(BOTTOM, UP, DOWN, FLAT, TOP, DOWN, UP)
        for mode in (RunMode.BACKTEST, RunMode.HYPEROPT):
            self.strategy.config["runmode"] = mode
            with patch("user_data.strategies.Swing4hPaper.dt_now", side_effect=AssertionError):
                early = self.strategy.analyze_ticker(bars.iloc[:-3].copy(), {"pair": "BTC/USDT"})
                full = self.strategy.analyze_ticker(bars.copy(), {"pair": "BTC/USDT"})
            self.assertFalse(full.swing_closed.iat[-1])
            pd.testing.assert_frame_equal(early.iloc[:-1], full.iloc[: len(early) - 1])

    def stake(self, bars, now, **updates):
        self.strategy.dp = Mock()
        self.strategy.dp.get_analyzed_dataframe.return_value = (bars, now)
        params = dict(
            pair="ETH/USDT:USDT",
            current_time=now,
            current_rate=100,
            proposed_stake=150,
            min_stake=10,
            max_stake=1000,
            leverage=1,
            side="long",
            entry_tag=None,
        )
        return self.strategy.custom_stake_amount(**{**params, **updates})

    def test_atr_off_is_identical_and_invalid_switches_are_rejected(self):
        self.assertEqual(self.stake(None, None, proposed_stake=123.45), 123.45)
        self.strategy.dp.get_analyzed_dataframe.assert_not_called()
        for config in (
            {"swing_atr_sizing": "true"},
            {"swing_atr_sizing": True, "swing_atr_risk_usdt": 0},
            {"swing_atr_sizing": True, "swing_atr_risk_usdt": float("nan")},
        ):
            with self.assertRaises(OperationalException):
                Swing4hPaper({"dry_run": True, **config}).bot_start()

    def test_only_last_fourteen_closed_ranges_affect_stake(self):
        bars = candles(FLAT, FLAT, FLAT)
        now = bars.date.iloc[-1]
        self.strategy.config.update(swing_atr_sizing=True, swing_atr_risk_usdt=4.5)
        self.assertAlmostEqual(self.stake(bars, now), 22.5)
        bars.loc[bars.index[-1], "high"] = 500
        bars.loc[bars.index[0], "low"] = 1
        self.assertAlmostEqual(self.stake(bars, now + BAR - pd.Timedelta("1ms")), 22.5)
        self.assertLess(self.stake(bars, now + BAR, min_stake=None), 22.5)
        self.assertAlmostEqual(self.stake(bars, now, leverage=2, side="short"), 11.25)
        self.assertEqual(self.stake(bars, now, min_stake=23), 0)
        self.assertEqual(self.stake(bars, now, max_stake=20), 20)
        self.assertEqual(self.stake(bars, now, proposed_stake=15), 15)
        quiet = bars.assign(high=100.5, low=99.5)
        self.assertEqual(self.stake(quiet, now), 150)
        self.strategy.config["swing_atr_risk_usdt"] = 3
        self.assertEqual(self.stake(quiet, now), 100)

    def test_atr_rejects_missing_stale_invalid_or_zero_range_data(self):
        bars = candles(FLAT, FLAT)
        now = bars.date.iloc[-1]
        self.strategy.config["swing_atr_sizing"] = True
        with self.assertLogs(level="WARNING"):
            for bad in (
                bars.iloc[:0],
                bars.tail(14),
                bars.iloc[:-2],
                bars.drop(index=7),
                bars.assign(high=100, low=100),
                bars.assign(volume=0),
                bars.assign(low=float("nan")),
                None,
            ):
                self.assertEqual(self.stake(bad, now), 0)
        self.assertEqual(self.stake(bars, now, current_rate=0), 0)
        self.assertEqual(self.stake(bars, now, max_stake=float("nan")), 0)

    def test_sizing_logs_only_controlled_skip_reasons(self):
        self.strategy.config["swing_atr_sizing"] = True
        bars = candles(FLAT)
        now = bars.date.iloc[-1]
        with self.assertLogs(level="WARNING") as logs:
            self.assertEqual(self.stake(bars, now, min_stake=50), 0)
            self.assertEqual(self.stake(bars.head(2), now), 0)
            self.assertEqual(self.stake(bars, now, current_rate=0), 0)
            with patch(
                "user_data.strategies.Swing4hPaper.closed_atr",
                side_effect=RuntimeError("private-info"),
            ):
                self.assertEqual(self.stake(bars, now), 0)
        for reason in (
            "below_min_stake",
            "missing_closed_atr",
            "invalid_stake_inputs",
            "RuntimeError",
        ):
            self.assertIn(reason, str(logs.output))
        self.assertNotIn("private-info", str(logs.output))

    def test_exit_config_defaults_and_type_checks(self):
        self.assertFalse(self.strategy.use_custom_stoploss)
        self.assertEqual(self.strategy.stoploss, -0.03)
        self.assertIsNone(self.strategy.custom_stoploss("BTC", None, None, 100, 0))
        for key, values in {
            "swing_atr_exit": ("true", 1, None),
            "swing_atr_stop_mult": (False, 0, "1.5", float("nan"), float("inf")),
            "swing_atr_breakeven_r": (True, -1, float("inf"), None),
            "swing_max_same_side_trades": (False, 0, -1, 2.0, "2", None),
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(OperationalException):
                    Swing4hPaper({"dry_run": True, key: value}).bot_start()

    def test_same_side_limit_counts_open_trades_only_and_fails_closed(self):
        def enter(side):
            return self.strategy.confirm_trade_entry(
                "BTC", "market", 1, 100, "GTC", None, None, side
            )

        positions = [SimpleNamespace(is_short=x) for x in (True, True, False)]
        with patch(
            "user_data.strategies.Swing4hPaper.Trade.get_trades_proxy", return_value=positions
        ) as get:
            self.assertTrue(enter("short"))
            get.assert_not_called()
            self.strategy.config["swing_max_same_side_trades"] = 2
            self.strategy.bot_start()
            self.assertFalse(enter("short"))
            get.assert_called_once_with(is_open=True)
            self.assertTrue(enter("long"))
            positions.append(SimpleNamespace(is_short=False))
            self.assertFalse(enter("long"))
            get.side_effect = RuntimeError("private-info")
            with self.assertLogs(level="WARNING") as logs:
                self.assertFalse(enter("short"))
            self.assertNotIn("private-info", str(logs.output))

    def paper_stop(self, bars, short, *, leverage=1):
        self.strategy.config["swing_atr_exit"] = True
        self.strategy.bot_start()
        self.assertTrue(self.strategy.use_custom_stoploss)
        self.strategy.dp = Mock()
        self.strategy.dp.get_analyzed_dataframe.return_value = (bars, None)
        state = {}
        opened = bars.date.iloc[-3]
        trade = SimpleNamespace(
            open_date_utc=opened,
            open_rate=100,
            fee_open=0.0005,
            fee_close=0.0007,
            is_short=short,
            leverage=leverage,
            get_custom_data=state.get,
            set_custom_data=state.__setitem__,
        )

        def price(rate, after_fill=False):
            now = opened if after_fill else opened + 2 * BAR
            distance = self.strategy.custom_stoploss("ETH", trade, now, rate, 0, after_fill)
            if distance is None:
                return None
            return rate * (1 + (1 if short else -1) * distance / leverage)

        return price, state

    def test_locked_atr_future_bars_fees_and_breakeven_latch(self):
        for short in (True, False):
            bars = candles(FLAT, FLAT, FLAT).assign(high=100.5, low=99.5)
            direction = -1 if short else 1
            stop, state = self.paper_stop(bars, short)
            self.assertAlmostEqual(stop(100, True), 100 - direction * 1.5)
            self.assertEqual(state["swing_entry_atr"], 1)
            bars.loc[bars.index[-3:], "high"] = 999
            self.assertAlmostEqual(stop(100 + direction * 1.49), 100 - direction * 1.5)
            neutral = 100 * (1 + direction * 0.0005) / (1 - direction * 0.0007)
            self.assertAlmostEqual(stop(100 + direction * 1.5), neutral)
            self.assertAlmostEqual(stop(100 + direction), neutral)
            self.strategy.dp.get_analyzed_dataframe.assert_called_once()
            # Even without saved state a later callback must use the original entry cutoff.
            recovered, _ = self.paper_stop(bars, short)
            self.assertAlmostEqual(recovered(100), 100 - direction * 1.5)

    def test_atr_cap_and_missing_entry_history_keep_fallback(self):
        bars = candles(FLAT, FLAT, FLAT)
        stop, _ = self.paper_stop(bars, True, leverage=2)
        self.assertAlmostEqual(stop(100, True), 101.5)
        stop, _ = self.paper_stop(bars, False)
        self.assertAlmostEqual(stop(100, True), 97)
        stop, state = self.paper_stop(bars.tail(15), False)
        with self.assertLogs(level="WARNING"):
            self.assertIsNone(stop(100, True))
        self.assertFalse(state)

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
