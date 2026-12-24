"""Breakout causality and viewer wiring, independent of the strategy's profitability."""

from unittest import TestCase
from unittest.mock import patch

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from freqtrade.rpc.api_server import swing_alerts
from freqtrade.strategy.trend_breakout import _complete_bars, trend_frame
from swing_viewer import create_app


def tape(n=1580, tf="15m", short=False, spike=1400):
    direction = -1 if short else 1
    base = 100 * np.exp(direction * np.arange(n) * 0.0012)
    frame = pd.DataFrame(
        dict(
            date=pd.date_range(
                "2025-01-01", periods=n, freq="15min" if tf == "15m" else "h", tz="UTC"
            ),
            open=base,
            close=base * (1 + direction * 0.0003),
            high=base * 1.0011,
            low=base * 0.9989,
            volume=100.0,
        )
    )
    if spike < n:
        b = float(base[spike])
        frame.loc[spike, ["close", "high" if not short else "low"]] = [
            b * (1 + direction * 0.02),
            b * (1 + direction * 0.024),
        ]
        frame.loc[spike, "volume"] = 180.0
    return frame


class TrendSignals(TestCase):
    def test_breakout_uses_prior_channel_and_actual_relative_volume(self):
        for short in (False, True):
            bars = tape(short=short)
            side = "short" if short else "long"
            frame = trend_frame(bars, "15m", source_tf="15m")
            self.assertTrue(frame.trend_ready.iat[1400])
            self.assertTrue(frame[f"enter_{side}"].iat[1400])
            self.assertFalse(frame[f"enter_{'long' if short else 'short'}"].iat[1400])
            prior = bars.iloc[1380:1400]
            self.assertAlmostEqual(
                frame.expected_move_pct.iat[1400],
                (prior.high.max() - prior.low.min()) / bars.close.iat[1400],
            )
            bars.loc[1400, "volume"] = 150
            self.assertFalse(trend_frame(bars, "15m", source_tf="15m")[f"enter_{side}"].iat[1400])

    def test_4h_uses_last_completed_bucket_no_future_or_partial_tail(self):
        bars = tape()
        # 1401 is inside a partially formed four-hour bucket, not its last candle.
        stop = 1401
        prefix = trend_frame(bars.iloc[:stop], "15m", source_tf="15m")
        bars.loc[stop:, ["open", "high", "low", "close"]] *= 0.20
        future_changed = trend_frame(bars, "15m", source_tf="15m")
        cols = ["enter_long", "enter_short", "exit_long", "exit_short", "entry_atr", "trend_ready"]
        pd.testing.assert_frame_equal(prefix[cols], future_changed.iloc[:stop][cols])
        partial = _complete_bars(bars.iloc[2:35], "15m", "4h")
        self.assertEqual(partial.date.tolist(), [bars.date.iat[16]])

    def test_hour_requires_daily_trend_history_and_excludes_future_calendar_day(self):
        bars = tape(n=1800, tf="1h", spike=1600)
        frame = trend_frame(bars, "1h", source_tf="1h")
        self.assertFalse(frame.trend_ready.iloc[: 50 * 24].any())
        self.assertTrue(frame.enter_long.iat[1600])
        nprefix = 1601
        prefix = trend_frame(bars.iloc[:nprefix], "1h", source_tf="1h")
        self.assertTrue(prefix.enter_long.iat[-1])
        daily = _complete_bars(bars, "1h", "1d")
        daily.loc[daily.date >= bars.date.iat[1600].normalize(), "close"] *= 0.10
        perturbed = trend_frame(bars, "1h", source_tf="1h", daily=daily)
        self.assertEqual(perturbed.enter_long.iloc[:nprefix].tolist(), prefix.enter_long.tolist())

    def test_mapped_window_matches_research_features_for_the_same_closed_input(self):
        bars = tape(n=1568)
        hours = _complete_bars(bars, "15m", "1h")
        full = trend_frame(bars, "15m", source_tf="15m")
        window = trend_frame(bars.iloc[-499:], "15m", source_tf="15m", hourly=hours)
        cols = ["enter_long", "enter_short", "trend_ready", "expected_move_pct"]
        pd.testing.assert_frame_equal(
            window[cols].iloc[60:].reset_index(drop=True),
            full[cols].iloc[-439:].reset_index(drop=True),
        )

    def test_actual_http_route_emits_causal_fills_and_independent_drawer(self):
        data = tape()
        now = data.date.iat[-1]
        hours = _complete_bars(data, "15m", "1h")
        # Include the observed in-progress hour required by transport freshness validation.
        h = now.floor("h")
        if hours.date.iloc[-1] < h:
            partial = data.loc[data.date >= h]
            hours.loc[len(hours)] = [
                h,
                partial.open.iat[0],
                partial.high.max(),
                partial.low.min(),
                partial.close.iat[-1],
                partial.volume.sum(),
            ]
        calls = []

        def public(symbol, limit=499, *, timeframe="4h", closed_only=False):
            calls.append(timeframe)
            frame = {"15m": data, "1h": hours}[timeframe].iloc[-limit:]
            return [
                [int(b.date.timestamp()) * 1000, b.open, b.high, b.low, b.close, b.volume]
                for b in frame.itertuples()
            ]

        with (
            TestClient(create_app(), base_url="http://localhost") as client,
            patch.object(swing_alerts, "public_klines", side_effect=public),
            patch.object(swing_alerts, "dt_now", return_value=now),
            patch("freqtrade.rpc.chan_market._lower_bars", return_value={}),
        ):
            r = client.get("/api/v1/swing-alerts", params={"strategy": "trend_breakout"})
        self.assertEqual(r.status_code, 200, r.text[:220])
        overlay = r.json()["strategy"]
        self.assertEqual(overlay["supported_timeframes"], ["15m", "1h"])
        self.assertEqual(calls, ["15m", "1h"])
        trades = overlay["drawer"]["trades"]
        self.assertTrue(trades, overlay["drawer"])
        self.assertEqual(trades[0]["entry_time"], int(data.date.iat[1401].timestamp()))
        self.assertEqual({m["kind"] for m in overlay["markers"]}, {"entry", "exit"})
        self.assertEqual(overlay["drawer"]["summary"]["trades"], len(trades))

    def test_partial_and_final_exit_mark_actual_prices_on_containing_candle(self):
        from freqtrade.rpc.trend_replay import _chart_result
        from freqtrade.strategy.swing_5m_core import CandidateParams

        step = 900
        result = {
            "trades": [
                {
                    "side": "long",
                    "entry_time": step,
                    "entry_price": 100.0,
                    "initial_stop": 95.0,
                    "partial_time": step * 2 + 899,
                    "partial_price": 109.0,
                    "exit_time": step * 3 + 899,
                    "exit_price": 106.0,
                    "last_exit_price": 103.0,
                    "exit_reason": "trail",
                    "net": 55.0,
                    "notional": 1000.0,
                }
            ],
            "equity": pd.Series([1000.0, 950.0, 1090.0, 1055.0]),
        }
        overlay = _chart_result(
            result, CandidateParams(), "15m", "", entry_limits={(step, "long"): 101.25}
        )
        by_id = {m["id"].split(":")[-1]: m for m in overlay["markers"]}
        self.assertEqual((by_id["partial"]["time"], by_id["partial"]["price"]), (1800, 109.0))
        self.assertEqual(by_id["entry"]["price"], 100)
        self.assertEqual(by_id["entry"]["limit_price"], 101.25)
        self.assertEqual(by_id["entry"]["order_side"], "buy")
        self.assertEqual(by_id["partial"]["order_side"], "sell")
        self.assertEqual(by_id["partial"]["limit_price"], 109.0)
        self.assertEqual(by_id["exit"]["order_type"], "market")
        self.assertEqual(by_id["exit"]["order_side"], "sell")
        self.assertNotIn("limit_price", by_id["exit"])
        self.assertEqual((by_id["exit"]["time"], by_id["exit"]["price"]), (2700, 103.0))
        self.assertEqual(overlay["drawer"]["trades"][0]["exit_price"], 106.0)
        self.assertEqual(overlay["drawer"]["trades"][0]["exit_time"], 3599)
        self.assertAlmostEqual(overlay["drawer"]["summary"]["max_drawdown_pct"], 5.0)
