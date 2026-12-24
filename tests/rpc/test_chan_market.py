from unittest import TestCase
from unittest.mock import patch

import ccxt
import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from freqtrade.enums import CandleType
from freqtrade.rpc.api_server.swing_alerts import snapshot
from freqtrade.rpc.chan_market import (
    _aligned_means,
    _lower_bars,
    live_macd_preview,
    structure_snapshot,
)
from freqtrade.rpc.swing_annotations import swing_annotations
from freqtrade.rpc.swing_market_data import PublicWindow
from freqtrade.strategy.chan_structure import LOWER, SECONDS, chan_macd
from freqtrade.strategy.price_action import WARMUP
from swing_viewer import app
from tests.strategy.test_chan_signals import sample
from tests.strategy.test_chan_structure import path


def microbars(bars, tf):
    step = SECONDS[LOWER[tf]]
    data = {}
    for b in bars.itertuples():
        t = int(b.date.timestamp())
        for offset in range(0, SECONDS[tf], step):
            c = b.close if offset + step == SECONDS[tf] else b.open
            data[t + offset] = (b.open, b.high, b.low, c)
    return data


def market_frame(tf, count=80):
    # Deterministic nonconstant closes reveal incorrect seeding as well as stale previews.
    step = pd.Timedelta(seconds=SECONDS[tf])
    close = 1560 + 0.11 * np.arange(count) + 5 * np.sin(np.arange(count) / 5)
    return pd.DataFrame(
        dict(
            date=pd.date_range("2026-12-01", periods=count, freq=step, tz="UTC"),
            open=close.copy(),
            high=close + 2,
            low=close - 2,
            close=close,
            volume=1.0,
        )
    )


def api_rows(frame):
    return [
        [int(b.date.timestamp()) * 1000, b.open, b.high, b.low, b.close, b.volume]
        for b in frame.itertuples(index=False)
    ]


def independent_macd(close):
    # Direct scalar EWM recurrence rather than importing the implementation under test.
    fast = slow = float(close.iloc[0])
    dea = 0.0
    for c in close:
        fast += (c - fast) * 2 / 13
        slow += (c - slow) * 2 / 27
        dif = fast - slow
        dea += (dif - dea) * 2 / 10
    return [round(v, 8) for v in (dif, dea, dif - dea)]


class LiveMacdTests(TestCase):
    def test_all_timeframes_preview_uses_same_ema_seed_and_current_timestamp(self):
        for tf in LOWER:
            for n in (34, 80, 506):
                with self.subTest(tf=tf, bars=n):
                    frame = market_frame(tf, n)
                    current = frame.date.iat[-1]
                    now = current + pd.Timedelta(seconds=SECONDS[tf] - 1)
                    got = live_macd_preview(frame, tf, now)
                    self.assertEqual(
                        got,
                        [int(current.timestamp()), *independent_macd(frame.close.tail(501))],
                    )
                    # Confirmed values remain strictly previous-bar data, not the preview.
                    closed = frame.iloc[:-1].tail(500)
                    confirmed = chan_macd(closed, tf, now)
                    self.assertTrue(all(p[0] < got[0] for p in confirmed))

    def test_preview_resets_at_gap_or_empty_candle_and_requires_34_valid(self):
        frame = market_frame("5m", 80)
        now = frame.date.iat[-1]
        self.assertIsNone(live_macd_preview(frame.tail(33), "5m", now))
        self.assertIsNone(live_macd_preview(frame.iloc[:-1], "5m", now))
        self.assertIsNone(live_macd_preview(frame, "5m", now - pd.Timedelta(seconds=1)))
        self.assertIsNone(live_macd_preview(frame, "5m", now + pd.Timedelta(minutes=5)))
        for broken in (
            frame.drop(index=46),  # only 33 closes after the break
            frame.assign(volume=frame.volume.mask(frame.index == 46, 0)),
            frame.assign(volume=frame.volume.mask(frame.index == 79, 0)),
            frame.assign(close=frame.close.mask(frame.index == 79, np.nan)),
        ):
            self.assertIsNone(live_macd_preview(broken, "5m", now))
        for with_gap in (
            frame.drop(index=45),  # exactly 34 valid closes including the preview
            frame.assign(volume=frame.volume.mask(frame.index == 45, 0)),
        ):
            self.assertEqual(
                live_macd_preview(with_gap, "5m", now),
                [int(now.timestamp()), *independent_macd(frame.close.tail(34))],
            )

    def test_new_live_price_never_modifies_confirmed_history_and_promotes_only_next_open(self):
        frame = market_frame("5m", 82)
        now = frame.date.iat[-2] + pd.Timedelta(seconds=123)
        old = frame.iloc[:-1].copy()
        with patch("freqtrade.rpc.chan_market._lower_bars", return_value={}):
            a = snapshot("ETHUSDT", api_rows(old), now, "5m", True)
            old.loc[old.index[-1], ["close", "high"]] = [1600, 1601]
            b = snapshot("ETHUSDT", api_rows(old), now, "5m", True)
            self.assertEqual(a["macd_preview"][0], a["closed_through"])
            self.assertEqual(a["macd_preview"][0], b["macd_preview"][0])
            self.assertNotEqual(a["macd_preview"][1:], b["macd_preview"][1:])
            for k in ("macd", "oscillators", "structure", "chan_signals", "chan_price"):
                self.assertEqual(a[k], b[k], k)
            self.assertEqual(b["macd_preview"][1:], independent_macd(old.close))
            actual = pd.concat([old, frame.iloc[-1:]], ignore_index=True)
            c = snapshot("ETHUSDT", api_rows(actual), frame.date.iat[-1], "5m", True)
            self.assertEqual(c["macd"][:-1], b["macd"])
            self.assertEqual(c["macd"][-1], b["macd_preview"])
            self.assertEqual(c["macd_preview"][0], c["closed_through"])

    def test_public_window_observed_time_and_invalid_source_fail_closed(self):
        frame = market_frame("5m")
        current = frame.date.iat[-1]
        observed = int(current.timestamp()) + 2
        scope = "freqtrade.rpc.api_server.swing_alerts"
        with (
            TestClient(app, base_url="http://localhost") as client,
            patch(
                f"{scope}.public_klines", return_value=PublicWindow(api_rows(frame), observed)
            ) as read,
            patch(f"{scope}.dt_now", return_value=current + pd.Timedelta(seconds=42)),
            patch("freqtrade.rpc.chan_market._lower_bars", return_value={}),
        ):
            query = dict(timeframe="5m", strategy="chan")
            response = client.get("/api/v1/swing-alerts", params=query)
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual(data["as_of"], observed)
            self.assertEqual(data["macd_preview"][0], data["closed_through"])
            read.assert_called_once()
            short = client.get("/api/v1/swing-alerts", params={**query, "short_only": True}).json()
            self.assertNotIn("macd_preview", short)
            for bad in (
                frame.drop(index=75),
                frame.assign(close=frame.close.mask(frame.index == 79, np.nan)),
            ):
                read.return_value = api_rows(bad)
                self.assertEqual(client.get("/api/v1/swing-alerts", params=query).status_code, 503)
            read.return_value = api_rows(
                frame.assign(volume=frame.volume.mask(frame.index == 79, 0))
            )
            response = client.get("/api/v1/swing-alerts", params=query)
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(response.json()["macd_preview"])


class ChanMarketTests(TestCase):
    def test_chan_summary_and_full_chart_agree_across_timeframes(self):
        for tf in LOWER:
            seconds = SECONDS[tf]
            bars, step, _ = sample(seconds=seconds)
            prices = [103] * WARMUP + list(bars.close)
            now = bars.date.iloc[0] + step * len(prices)
            rows = [
                [int((bars.date.iloc[0] + step * i).timestamp()) * 1000, p, p + 0.1, p - 0.1, p, 1]
                for i, p in enumerate(prices)
            ]
            rows.append([int(now.timestamp()) * 1000, 100, 900, 1, 100, 50])
            with patch("freqtrade.rpc.chan_market._lower_bars", return_value={}) as lower:
                summary = snapshot("ETHUSDT", rows, now, tf, True, short_only=True)
                lower.assert_not_called()
                full = snapshot("ETHUSDT", rows, now, tf, True)
            self.assertTrue(full["chan_signals"])
            self.assertEqual(summary["chan_signals"], full["chan_signals"][-1:])
            self.assertEqual(summary["chan_position"], full["chan_position"])
            self.assertEqual(full["chan_price"]["stroke_mode"], "new")
            self.assertNotIn("candles", summary)
            self.assertNotIn("macd_preview", summary)
            self.assertIn("chan_early_warning", full)
            self.assertEqual(full["chan_nested"], [])
            self.assertIn("pullback_500", full["chan_signals"][-1])
            self.assertTrue(all(s["confirmed_at"] <= now.timestamp() for s in full["chan_signals"]))
            self.assertTrue(all(v["price"] < 900 for v in full["chan_price"]["key_levels"]))

    def test_open_parent_loads_only_completed_children_after_cached_history(self):
        bars = path("1h")
        end = bars.date.iloc[-1]
        now = end + pd.Timedelta("37min")
        start = int(end.timestamp())
        history = microbars(bars.iloc[:-1], "1h")
        latest = {start: (100, 101, 99, 100), start + 900: (100, 102, 99, 101)}
        with patch("freqtrade.rpc.chan_market._lower_bars", side_effect=[history, latest]) as read:
            result = structure_snapshot("ETHUSDT", "1h", bars, now)
        self.assertEqual(read.call_args.args, ("ETHUSDT", "1h", start + 1800, start))
        self.assertTrue(all(s["confirmed_at"] <= start + 1800 for s in result["chan_nested"]))
        self.assertNotIn(start, history)

    def test_macd_is_separate_from_the_original_indicator_columns(self):
        bars = path("15m", [(101, 106, 98, 105)] * 15)
        now = bars.date.iloc[-1]
        rows = [
            [int(b.date.timestamp()) * 1000, b.open, b.high, b.low, b.close, b.volume]
            for b in bars.itertuples()
        ]
        scope = "freqtrade.rpc.api_server.swing_alerts"
        with (
            TestClient(app, base_url="http://127.0.0.1") as client,
            patch(f"{scope}.public_klines", return_value=rows),
            patch(f"{scope}.dt_now", return_value=now),
            patch("freqtrade.rpc.chan_market._lower_bars", return_value=microbars(bars, "15m")),
        ):
            url = "/api/v1/swing-alerts?symbol=ANTUSDT&timeframe=15m&structure=true&breaches=false"
            data = client.get(url).json()
            # Bookmarked URLs still load; an obsolete query must never select a different engine.
            self.assertEqual(client.get(url + "&stroke_mode=classic").json(), data)
        self.assertEqual(data["symbol"], "ANTUSDT")
        self.assertTrue(all(len(row) == 5 for row in data["oscillators"]))
        self.assertNotIn("breaches", data)
        self.assertEqual(len(data["macd"]), 4)
        self.assertEqual(data["macd"][-1][0], data["closed_through"] - 900)
        self.assertEqual(data["macd_preview"][0], data["closed_through"])
        for time, dif, dea, histogram in data["macd"]:
            self.assertLess(time, data["closed_through"])
            self.assertAlmostEqual(histogram, dif - dea, places=7)

    def test_missing_child_and_changed_parent_are_excluded(self):
        bars = path("5m").tail(3).astype({"high": float})
        sub = microbars(bars, "5m")
        self.assertEqual(len(_aligned_means(bars, "5m", sub)), 3)
        del sub[min(sub) + 60]
        bars.loc[bars.index[-1], "high"] += 0.01
        self.assertEqual(
            list(_aligned_means(bars, "5m", sub)), [int(bars.date.iloc[1].timestamp())]
        )

    @patch("freqtrade.rpc.chan_market._lower_bars", side_effect=ccxt.RequestTimeout())
    def test_missing_small_timeframe_leaves_observations_and_disables_trend(self, get):
        bars = path()
        result = structure_snapshot("ETHUSDT", "4h", bars, bars.date.iloc[-1] + pd.Timedelta("4h"))
        self.assertEqual(result["lower_missing"], len(bars))
        self.assertEqual(result["chan_nested"], [])
        self.assertEqual({e["stage"] for e in result["structure"]}, {"watch", "local"})
        self.assertTrue(result["chan_price"]["fractals"])
        get.assert_called_once()

    @patch("freqtrade.rpc.swing_market_data._public_exchange")
    def test_public_pages_exclude_open_bar_and_cache_closed_window(self, factory):
        _lower_bars.cache_clear()
        self.addCleanup(_lower_bars.cache_clear)
        read = factory.return_value.fapiPublicGetKlines

        def page(q):
            return [
                [ts, 100, 110, 90, 101, 5] for ts in range(q["startTime"], q["endTime"] + 1, 60000)
            ]

        read.side_effect = page
        end = 1_800_000_000
        result = _lower_bars("ETHUSDT", "5m", end)
        self.assertEqual(len(result), 2500)
        self.assertEqual(max(result), end - 60)
        self.assertIs(result, _lower_bars("ETHUSDT", "5m", end))
        self.assertEqual(read.call_count, 3)
        self.assertEqual(read.call_args.args[0]["interval"], "1m")
        read.side_effect = lambda q: page(q) + page(q)[:1]
        with self.assertRaises(ValueError):
            _lower_bars("ETHUSDT", "5m", end + 300)

    def test_panel_and_paper_chart_agree_on_all_intervals(self):
        config = {
            "exchange": {"name": "binance"},
            "candle_type_def": CandleType.FUTURES,
            "strategy": "Swing4hPaper",
            "dry_run": True,
        }
        scope = "freqtrade.rpc.api_server.swing_alerts"
        with TestClient(app, base_url="http://127.0.0.1") as client:
            self.assertEqual(client.get("/api/v1/swing-alerts?timeframe=1m").status_code, 422)
            for tf, lower in LOWER.items():
                bars = path(tf)
                now = bars.date.iloc[-1] + pd.Timedelta(seconds=SECONDS[tf])
                rows = [
                    [int(b.date.timestamp()) * 1000, b.open, b.high, b.low, b.close, b.volume]
                    for b in bars.itertuples()
                ]
                rows.append([int(now.timestamp()) * 1000, 111, 155, 10, 122, 1])
                with (
                    patch(f"{scope}.public_klines", return_value=rows),
                    patch(f"{scope}.dt_now", return_value=now),
                    patch(
                        "freqtrade.rpc.chan_market._lower_bars", return_value=microbars(bars, tf)
                    ),
                ):
                    data = client.get(
                        "/api/v1/swing-alerts", params={"timeframe": tf, "structure": True}
                    ).json()
                    self.assertEqual(data["timeframe"], tf)
                    geometry = data["chan_price"]
                    self.assertTrue(geometry["fractals"])
                    for event in geometry["fractals"]:
                        self.assertLess(event["pivot_time"], event["time"])
                        self.assertGreaterEqual(event["pivot_time"], data["candles"][0][0])
                        self.assertLessEqual(event["closed_at"], data["closed_through"])
                        self.assertEqual(event["closed_at"] - event["time"], SECONDS[tf])
                        self.assertNotIn("grade", event)
                        self.assertNotIn("comparison", event)
                    self.assertEqual(data["lower_timeframe"], lower)
                    self.assertEqual(data["lower_missing"], 0)
                    self.assertEqual(data["structure"][-1]["stage"], "trend")
                    self.assertEqual(data["structure"][-1]["closed_at"], int(now.timestamp()))
                    self.assertEqual(data["structure"][-1]["grade"], "trend")
                    self.assertEqual(
                        data["oscillators"][-1][1:], data["structure"][-1]["momentum"]["now"]
                    )
                    self.assertTrue(all(v[0] < now.timestamp() for v in data["oscillators"]))
                    self.assertTrue(
                        all(v["time"] < now.timestamp() for v in data["breaches"].values())
                    )
                    self.assertTrue(data["breaches"])
                    panel = client.get(
                        "/api/v1/swing-alerts",
                        params={"timeframe": tf, "structure": True, "breaches": False},
                    ).json()
                    self.assertEqual(panel, {k: v for k, v in data.items() if k != "breaches"})
                    self.assertTrue(any(s["grade"] == "strong" for s in data["structure"]))
                    if tf != "4h":
                        self.assertEqual(data["alerts"], [])
                        self.assertIsNone(data["preview"])
                    args = ("ETH/USDT:USDT", tf, bars)
                    native = swing_annotations(config, *args, as_of=now, interactive=True)
                    deep = swing_annotations(config, *args, as_of=now)
                    candidate = dict(config, strategy="Swing4hTopShortPaper")
                    self.assertEqual(
                        swing_annotations(candidate, *args, as_of=now, interactive=True), native
                    )
                    self.assertEqual(
                        swing_annotations(
                            dict(candidate, dry_run=False), *args, as_of=now, interactive=True
                        ),
                        deep,
                    )
                    self.assertEqual(len(native), len(deep) + len(data["structure"]))
                    self.assertEqual(
                        [int(s["x"].timestamp()) for s in native[len(deep) :]],
                        [s["time"] for s in data["structure"]],
                    )
                    self.assertEqual(native[-1]["label"], "上涨中")
                    self.assertTrue(any(point["label"] == "底 ★" for point in native))
                    self.assertFalse(any(point["color"] == "#98a5ae" for point in native))
                    for event in data["structure"]:
                        if str(event["pivot_time"]) in data["breaches"]:
                            expected = "顶" if event["side"] == "top" else "底"
                            self.assertTrue(
                                any(
                                    int(p["x"].timestamp()) == event["time"]
                                    and p["label"].startswith(expected)
                                    for p in native
                                )
                            )
                    self.assertEqual(
                        swing_annotations(
                            dict(config, dry_run=False), *args, as_of=now, interactive=True
                        ),
                        deep,
                    )
