"""Five-minute strategy, hour-close boundaries, order limits and durable risk exits."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from freqtrade.configuration.config_validation import validate_config_consistency
from freqtrade.enums import RunMode
from freqtrade.exceptions import OperationalException
from freqtrade.persistence import LocalTrade, Trade
from freqtrade.strategy.swing_5m import HOUR, STEP, RiskBook, Rules, entries, indicators, levels
from tests.strategy.test_swing_batch import series
from user_data.strategies.Swing5mPaper import Swing5mPaper


PAIR = "ETH/USDT:USDT"


def example():
    return json.loads(
        (
            Path(__file__).resolve().parents[2] / "user_data/config-swing5m-dryrun.example.json"
        ).read_text(encoding="utf-8")
    )


def setup():
    hourly = series("2025-01-01", 260, "1h")
    hourly["high"] = 105
    hourly["low"] = 95
    bars = series(hourly.date.iloc[230], 30, "5min")
    bars.loc[20, ["open", "high", "low", "close"]] = [101, 104, 99, 100]
    bars.loc[21, ["open", "high", "low", "close"]] = [100, 100, 97, 98]
    return bars, hourly


class FiveMinutePaperTests(TestCase):
    def setUp(self):
        self.config = example()
        self.config["runmode"] = RunMode.DRY_RUN
        self.bot = Swing5mPaper(self.config)
        self.bot.dp = Mock()
        self.bot.bot_start()
        self.now = pd.Timestamp("2026-03-02 00:20", tz="UTC")
        self.frame = pd.DataFrame(
            [
                dict(
                    date=self.now - STEP,
                    close=100,
                    entry_atr=0.5,
                    support_1h=95,
                    resistance_1h=105,
                    enter_long=1,
                    enter_short=1,
                )
            ]
        )
        self.bot.dp.get_analyzed_dataframe.return_value = (self.frame, None)

    def test_dry_only_template_orders_and_validation(self):
        validate_config_consistency(self.config, preliminary=True)
        self.assertEqual(
            self.config["exchange"]["pair_whitelist"],
            [c + "/USDT:USDT" for c in ("BTC", "ETH", "SOL", "BNB")],
        )
        self.assertEqual(self.config["unfilledtimeout"]["entry"], 5)
        self.assertEqual(self.config["order_types"]["stoploss"], "market")
        self.bot.dp.current_whitelist.return_value = [PAIR]
        self.assertEqual(self.bot.informative_pairs(), [(PAIR, "1h")])
        for invalid in (
            {"dry_run": False},
            {"dry_run": 1},
            {"runmode": RunMode.LIVE},
            {"timeframe": "4h"},
            {"swing_cooldown_bars": False},
            {"swing_daily_loss_limit_pct": float("nan")},
            {"swing_max_same_side_trades": 0},
            {"unfilledtimeout": {"entry": 10}},
            {"order_types": {"entry": "market"}},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(OperationalException):
                Swing5mPaper({**self.config, **invalid}).bot_start()
        self.bot.dp.runmode = RunMode.LIVE
        with self.assertRaises(OperationalException):
            self.bot.bot_start()

    def test_unfinished_hour_and_future_five_minute_mutations_do_not_change_order(self):
        bars, hours = setup()
        decision = bars.date.iloc[21] + STEP

        def analyze():
            self.bot.dp.get_pair_dataframe.return_value = hours
            with patch("user_data.strategies.Swing5mPaper.dt_now", return_value=decision):
                return self.bot.analyze_ticker(bars.copy(), {"pair": PAIR})

        first = analyze()
        self.assertEqual(first.enter_short.iloc[21], 1)
        self.assertEqual(first.enter_tag.iloc[21], "sweep_short")
        self.assertEqual(first.date_1h.iloc[21], decision.floor("h") - HOUR)
        self.assertEqual(first.date_1h.iloc[11], bars.date.iloc[0])
        self.assertEqual(first.date_1h.iloc[10], bars.date.iloc[0] - HOUR)
        hours.loc[hours.date + HOUR > decision, ["high", "low", "close"]] = [2000, 1, 500]
        bars.loc[bars.date >= decision, ["high", "low", "close"]] = [4000, 1, 45]
        second = analyze()
        pd.testing.assert_frame_equal(first.iloc[:22], second.iloc[:22])
        self.assertFalse(second.enter_short.iloc[22:].any())
        # Supplying the complete backtest at once must produce the same historic decision.
        complete = entries(indicators(bars, hours, bars.date.iloc[-1] + STEP), Rules())
        self.assertEqual(complete.enter_short.iloc[21], 1)
        self.assertEqual(complete.vol_pct_1h.iloc[21], first.vol_pct_1h.iloc[21])

    def test_environment_space_and_direction_veto(self):
        bars, hours = setup()
        df = indicators(bars, hours, bars.date.iloc[-1] + STEP)
        for key, value in (
            ("short_space", 0.00599),
            ("slope_1h", 0.26),
            ("environment_ready", False),
        ):
            frame = df.copy()
            frame.loc[21, key] = value
            self.assertEqual(entries(frame, Rules()).enter_short.iloc[21], 0)
        df.loc[21, "short_space"] = 0.006
        self.assertEqual(entries(df, Rules()).enter_short.iloc[21], 1)
        for data in (hours.head(100), hours.iloc[:0], hours.drop(index=230)):
            self.assertFalse(
                entries(
                    indicators(bars, data, bars.date.iloc[-1] + STEP), Rules()
                ).enter_short.any()
            )
        hours.loc[230, "high"] = 999
        self.assertFalse(
            entries(indicators(bars, hours, bars.date.iloc[-1] + STEP), Rules()).enter_short.iloc[
                21
            ]
        )
        # Reflect the short setup to prove the long-side veto.
        bars["high"], bars["low"] = 200 - bars.low, 200 - bars.high
        bars["open"], bars["close"] = 200 - bars.open, 200 - bars.close
        hours.loc[230, "high"] = 105
        reflected = indicators(bars, hours, bars.date.iloc[-1] + STEP)
        self.assertEqual(entries(reflected, Rules()).enter_long.iloc[21], 1)
        reflected.loc[21, "slope_1h"] = -0.26
        self.assertEqual(entries(reflected, Rules()).enter_long.iloc[21], 0)

    def test_historical_indicator_cutoff_does_not_read_wall_clock(self):
        bars, hourly = setup()
        self.bot.dp.get_pair_dataframe.return_value = hourly
        for mode in (RunMode.BACKTEST, RunMode.HYPEROPT):
            self.config["runmode"] = mode
            with patch("user_data.strategies.Swing5mPaper.dt_now", side_effect=AssertionError):
                early = self.bot.populate_indicators(bars[:-4], {"pair": PAIR})
                full = self.bot.populate_indicators(bars, {"pair": PAIR})
            self.assertFalse(full.swing_closed.iat[-1])
            pd.testing.assert_frame_equal(early.iloc[:-1], full.iloc[: len(early) - 1])

    def enter(self, closed=(), active=(), side="long", price=100):
        with (
            patch.object(Trade, "use_db", False),
            patch.object(LocalTrade, "bt_trades", closed),
            patch.object(LocalTrade, "bt_trades_open", active),
        ):
            return self.bot.confirm_trade_entry(
                PAIR, "limit", 1, price, "GTC", self.now, "sweep_" + side, side
            )

    def trade(self, minutes, pnl, reason="roi", pair=PAIR):
        return SimpleNamespace(
            id=minutes,
            pair=pair,
            close_date_utc=self.now - pd.Timedelta(minutes=minutes),
            close_profit_abs=pnl,
            exit_reason=reason,
        )

    def test_cooldown_crosses_midnight_and_daily_trip_remains_latched(self):
        self.assertTrue(self.enter())
        self.assertFalse(self.enter([self.trade(59, -2, "stop_loss")]))
        self.assertTrue(self.enter([self.trade(60, -2, "stop_loss")]))
        self.assertFalse(self.enter([self.trade(40, -2, "trailing_stop_loss")]))
        self.assertTrue(self.enter([self.trade(30, -32, "stop_loss", "BTC")]))
        self.assertFalse(self.enter([self.trade(20, -30), self.trade(5, 40)]))
        self.assertFalse(self.enter([self.trade(60, -100), self.trade(10, -27)]))
        self.assertTrue(self.enter([self.trade(10, -29), self.trade(-5, -50)]))
        self.assertTrue(self.enter(active=[SimpleNamespace(is_short=True)] * 2))
        self.assertFalse(self.enter(active=[SimpleNamespace(is_short=False)] * 2))
        self.assertFalse(self.enter(price=104.9))
        with self.assertLogs(level="WARNING"):
            self.assertFalse(self.enter([self.trade(1, float("nan"))]))

    def test_incremental_database_history_and_backdated_low_id_closures(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Trade.metadata.create_all(engine)
        at = self.now.to_pydatetime().replace(tzinfo=None)

        def closed(i, when, pnl):
            return dict(
                id=i,
                exchange="offline",
                pair=PAIR,
                open_rate=100,
                amount=1,
                stake_amount=100,
                is_open=False,
                close_date=when,
                close_profit_abs=pnl,
                exit_reason="roi",
            )

        with Session(engine) as session, patch.object(Trade, "session", session, create=True):
            session.execute(
                Trade.__table__.insert(),
                [
                    closed(i, at - pd.Timedelta(seconds=501 - i), 30 if i == 501 else 0)
                    for i in range(2, 502)
                ],
            )
            session.commit()
            with patch.object(
                RiskBook, "settle", autospec=True, side_effect=RiskBook.settle
            ) as step:
                self.assertTrue(
                    self.bot.confirm_trade_entry(
                        PAIR, "limit", 1, 100, "GTC", self.now, None, "long"
                    )
                )
                self.assertEqual(step.call_count, 500)
                self.assertTrue(
                    self.bot.confirm_trade_entry(
                        PAIR, "limit", 1, 100, "GTC", self.now, None, "long"
                    )
                )
                self.assertEqual(step.call_count, 500)
                session.execute(Trade.__table__.insert(), [closed(1, at, -31)])
                session.commit()
                # Lower ID, same closing time: the loss latches before the gain.
                self.assertFalse(
                    self.bot.confirm_trade_entry(
                        PAIR, "limit", 1, 100, "GTC", self.now, None, "long"
                    )
                )
                self.assertEqual(self.bot._risk_book.equity, 999)
                self.assertTrue(self.bot._risk_book.halted)
                session.execute(Trade.__table__.insert(), [closed(502, at + STEP, 5)])
                session.commit()
                calls = step.call_count
                self.assertEqual(self.bot._entry_risk(self.now, False)[0].equity, 999)
                self.assertEqual(self.bot._entry_risk(self.now + STEP, False)[0].equity, 1004)
                self.assertEqual(step.call_count, calls + 1)
                session.execute(Trade.__table__.delete().where(Trade.id == 1))
                session.execute(Trade.__table__.insert(), [closed(503, at, -31)])
                session.commit()
                # Same count and total P&L, but the loss now comes after the gain.
                book, _ = self.bot._entry_risk(self.now + STEP, False)
                self.assertEqual(book.equity, 1004)
                self.assertFalse(book.halted)
                long = {**closed(504, None, 0), "is_open": True, "is_short": False}
                session.execute(Trade.__table__.insert(), [long, {**long, "id": 505}])
                session.commit()
                self.assertEqual(self.bot._entry_risk(self.now + STEP, False)[1], 2)
                self.assertEqual(self.bot._entry_risk(self.now + STEP, True)[1], 0)

    def test_simulation_reset_and_out_of_order_close_preserve_risk(self):
        pnl = [self.trade(4, 5), self.trade(1, 30)]
        self.assertTrue(self.enter(pnl))
        pnl.append(self.trade(2, -41))
        self.assertFalse(self.enter(pnl))
        self.assertEqual(self.bot._risk_book.equity, 994)
        pnl.clear()
        self.assertTrue(self.enter(pnl))
        self.assertEqual(self.bot._risk_book.equity, 1000)

    def test_delayed_prior_day_settlement_matches_full_ordered_replay(self):
        records = [self.trade(35, -29)]
        self.assertTrue(self.enter(records))
        self.assertEqual(
            self.bot._risk_book.day, int(records[0].close_date_utc.timestamp()) // 86400
        )
        # Callback time is 00:20. The late settlement occurred yesterday at 23:55.
        records.extend([self.trade(25, -15), self.trade(10, -29)])
        expected = RiskBook(self.bot.initial_equity, self.bot.rules)
        for row in records:
            expected.settle(
                int(row.close_date_utc.timestamp()), row.pair, row.close_profit_abs, row.exit_reason
            )
        self.assertEqual(
            self.enter(records), expected.block(int(self.now.timestamp()), PAIR, 0) is None
        )
        self.assertEqual(self.bot._risk_book.equity, expected.equity)
        self.assertEqual(self.bot._risk_book.day_open, expected.day_open)
        self.assertEqual(self.bot._risk_book.halted, expected.halted)

    def test_missing_roi_levels_leave_protective_exits_unchanged(self):
        trade = SimpleNamespace(open_date_utc=self.now)
        with patch.object(self.bot, "_levels", side_effect=ValueError("Missing ATR")):
            with self.assertLogs(level="WARNING"):
                self.assertIsNone(self.bot.custom_roi(PAIR, trade, self.now, 0, None, "long"))
                self.assertIsNone(self.bot.custom_stoploss(PAIR, trade, self.now, 100, 0))
        self.assertEqual(self.bot.stoploss, -0.02)
        self.assertEqual(self.bot.custom_exit(PAIR, trade, self.now + 48 * STEP, 100, 0), "time_4h")

    def test_entry_risk_and_order_price_locked_to_last_closed_bar(self):
        for side in ("long", "short"):
            short = side == "short"
            direction = -1 if short else 1
            self.assertEqual(
                self.bot.custom_entry_price(PAIR, None, self.now, 100 + direction, None, side), 100
            )
            state = {}
            trade = SimpleNamespace(
                open_date_utc=self.now,
                open_rate=100,
                is_short=short,
                fee_open=0.0004,
                fee_close=0.0005,
                leverage=1,
                get_custom_data=state.get,
                set_custom_data=state.__setitem__,
                calc_profit_ratio=lambda price: price,
            )

            def stop(rate, trade=trade, direction=direction):
                ratio = self.bot.custom_stoploss(PAIR, trade, self.now, rate, 0)
                return rate * (1 - direction * ratio)

            self.frame.loc[0, "entry_atr"] = 0.5
            self.assertAlmostEqual(stop(100), 100 - direction * 0.9)
            self.frame.loc[0, "entry_atr"] = 500
            self.assertAlmostEqual(
                self.bot.custom_roi(PAIR, trade, self.now, 0, None, side), 100 + direction * 1.98
            )
            neutral = 100 * (1 + direction * 0.0004) / (1 - direction * 0.0005)
            self.assertAlmostEqual(stop(100 + direction * 1.1), neutral)
            self.assertAlmostEqual(stop(100 + direction * 0.7), neutral)
            self.assertIsNone(self.bot.custom_exit(PAIR, trade, self.now + 47 * STEP, 100, 0))
            self.assertEqual(
                self.bot.custom_exit(PAIR, trade, self.now + 48 * STEP, 100, 0), "time_4h"
            )
            self.assertAlmostEqual(levels(100, 0.01, short, 0, 0)[0], 100 - direction * 0.8)
            self.assertAlmostEqual(levels(100, 40, short, 0, 0)[0], 100 - direction * 2)
