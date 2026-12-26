import os
from unittest import TestCase
from unittest.mock import MagicMock, patch

import ccxt
import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient

from freqtrade.enums import CandleType, RunMode
from freqtrade.rpc.api_server import ApiServer
from freqtrade.rpc.api_server.deps import get_api_config, get_rpc_optional
from freqtrade.rpc.api_server.swing_alerts import public_klines
from freqtrade.rpc.swing_annotations import swing_annotations
from freqtrade.rpc.swing_market_data import PublicKlines, PublicWindow, _public_exchange
from freqtrade.strategy.chan_structure import LOWER, SECONDS
from freqtrade.strategy.price_action import BAR, WARMUP
from swing_viewer import app, create_app
from tests.strategy.test_swing4h_paper import BOTTOM, DOWN, FLAT, TOP, candles
from tests.strategy.test_swing_top_short import BREAK, FOLLOW, RISING, TURN
from user_data.strategies.Swing4hPaper import Swing4hTopShortPaper


SCOPE = "freqtrade.rpc.api_server.swing_alerts"
URL = "/api/v1/swing-alerts"
CONTEXT_URL = URL + "/market-context"
CONTEXT_PERIODS = ("1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d")


def sample():
    start = pd.Timestamp("2026-01-01", tz="UTC")
    prices = [[100, 105, 95, 100]] * 22 + [[104, 110, 99, 101], [96, 101, 90, 99]]
    rows = [[int((start + i * BAR).timestamp()) * 1000, *p, 150] for i, p in enumerate(prices)]
    return rows, start + 23 * BAR + pd.Timedelta("1min")


def context_windows(now):
    windows = {}
    for frame in CONTEXT_PERIODS:
        step = pd.Timedelta(seconds=SECONDS[frame])
        start = now.floor(step) - 79 * step
        rows = [
            [int(t.timestamp()) * 1000, 100 + i, 103 + i, 99 + i, 102 + i, 10 + i]
            for i, t in enumerate(pd.date_range(start, periods=80, freq=step))
        ]
        windows[frame] = PublicWindow(rows, int(now.timestamp()) - 1)
    return windows


class SwingApiTests(TestCase):
    def test_viewer_defaults_and_restricted_proxy_host(self):
        with patch.dict(os.environ, {}, clear=True):
            local = create_app()
            self.assertEqual(local.state.bind, ("127.0.0.1", 8097))
            with TestClient(local, base_url="http://localhost") as client:
                self.assertEqual(client.get("/swing-alerts").status_code, 200)
                self.assertEqual(
                    client.get("/", headers={"Host": "somewhere.org"}).status_code, 400
                )
            os.environ.update(
                SWING_VIEWER_HOST="0.0.0.0",
                SWING_VIEWER_PORT="9097",
                SWING_VIEWER_ALLOWED_HOSTS=" dashboard.example.org, localhost ",
            )
            proxy = create_app()
            self.assertEqual(proxy.state.bind, ("0.0.0.0", 9097))
            with TestClient(proxy, base_url="http://dashboard.example.org:9097") as client:
                self.assertEqual(client.get("/").status_code, 200)
                self.assertEqual(client.get("/api/v1/balance").status_code, 404)
                self.assertEqual(client.get("/", headers={"Host": "127.0.0.1"}).status_code, 400)

    def test_invalid_viewer_settings_are_rejected(self):
        for name, value in (
            ("PORT", "0"),
            ("PORT", "65536"),
            ("PORT", "abc"),
            ("HOST", ""),
            ("ALLOWED_HOSTS", ""),
            ("ALLOWED_HOSTS", "*"),
            ("ALLOWED_HOSTS", "localhost:8097"),
        ):
            with (
                self.subTest(name=name, value=value),
                patch.dict(os.environ, {"SWING_VIEWER_" + name: value}, clear=True),
                self.assertRaises(ValueError),
            ):
                create_app()

    def setUp(self):
        self.client = TestClient(app, base_url="http://127.0.0.1")
        self.addCleanup(self.client.close)

    def test_market_context_uses_each_closed_period_and_keeps_preview_separate(self):
        now = pd.Timestamp("2026-01-01T13:07:12Z")
        windows = context_windows(now)

        def read(symbol, *, timeframe, closed_only):
            self.assertEqual(symbol, "BTCUSDT")
            self.assertEqual(closed_only, timeframe != "1m")
            return windows[timeframe]

        query = {"symbol": "BTCUSDT", "timeframe": "1m"}
        with (
            patch(f"{SCOPE}.public_klines", side_effect=read) as fetch,
            patch(f"{SCOPE}.dt_now", return_value=now),
            patch("freqtrade.rpc.chan_market._lower_bars") as lower,
        ):
            response = self.client.get(CONTEXT_URL, params=query)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(fetch.call_count, len(CONTEXT_PERIODS))
            body = response.json()
            self.assertEqual(body["schema"], "swing-alerts/market-context/v1")
            self.assertEqual(body["market"], "binance_usdm_perpetual")
            self.assertEqual(body["symbol"], "BTCUSDT")
            self.assertEqual(body["as_of"], int(now.timestamp()))
            self.assertEqual(tuple(body["periods"]), CONTEXT_PERIODS)
            for tf, period in body["periods"].items():
                with self.subTest(timeframe=tf):
                    expected = int(now.floor(pd.Timedelta(seconds=SECONDS[tf])).timestamp())
                    self.assertEqual(period["closed_through"], expected)
                    self.assertEqual(period["observed_at"], windows[tf].fetched_at)
                    self.assertEqual(len(period["closed_candles"]), 5)
                    self.assertEqual(period["closed_candles"][-1]["close_time"], expected)
                    self.assertEqual(period["closed_candles"][-1]["close"], 180)
                    self.assertEqual(period["trend"]["direction"], "up")
                    self.assertIn("hist", period["momentum"]["macd"])
                    self.assertGreater(period["trend_strength"]["adx14"], 25)
                    self.assertIn(period["volatility_squeeze"]["state"], {"compressed", "open"})
                    self.assertGreater(period["bottom_observation"]["bollinger_percent_b"], 0)
                    self.assertGreater(period["relative_volume_20"], 1)
                    self.assertEqual(
                        set(period["chan"]["hierarchy"]),
                        {"segments", "segment_zones", "higher_zones", "signals", "audit"},
                    )
                    self.assertTrue(period["chan"]["hierarchy"]["audit"]["ok"])
                    self.assertEqual("preview" in period, tf == "1m")

            # A drastic in-progress move can change the preview, never confirmed evidence.
            windows["1m"][-1][2] = windows["1m"][-1][4] = 999
            changed = self.client.get(CONTEXT_URL, params=query).json()["periods"]["1m"]
            original = body["periods"]["1m"]
            self.assertFalse(changed["preview"]["confirmed"])
            self.assertEqual(changed["preview"]["open_time"], changed["closed_through"])
            self.assertEqual(changed.pop("preview")["price"], 999)
            self.assertEqual(original.pop("preview")["price"], 181)
            self.assertEqual(changed, original)
            lower.assert_not_called()
            # The watchboard server publishes the same confirmed readings for its periods.
            chart_query = {"symbol": "BTCUSDT", "timeframe": "5m", "structure": True}
            with (
                patch(f"{SCOPE}.public_klines", return_value=windows["5m"]),
                patch("freqtrade.rpc.chan_market._lower_bars", return_value={}),
            ):
                chart = self.client.get(URL, params=chart_query).json()
            row = chart["technical_indicators"][-1]
            self.assertEqual(row["time"] + SECONDS["5m"], chart["closed_through"])
            self.assertEqual(row["adx"], body["periods"]["5m"]["trend_strength"]["adx14"])
            self.assertEqual(chart["chan_hierarchy"], body["periods"]["5m"]["chan"]["hierarchy"])
            self.assertEqual(
                {
                    c["id"]
                    for c in chart["strategy"]["controls"]
                    if c["id"] in {"segments", "segmentZones", "higherZones", "segmentPoints"}
                },
                {"segments", "segmentZones", "higherZones", "segmentPoints"},
            )

    def test_market_context_limits_candles_and_rejects_missing_or_stale_data(self):
        now = pd.Timestamp("2026-01-01T13:07:12Z")
        windows = context_windows(now)
        query = {"timeframe": "4h", "candles": 12}
        with (
            patch(
                f"{SCOPE}.public_klines", side_effect=lambda _, **kw: windows[kw["timeframe"]]
            ) as fetch,
            patch(f"{SCOPE}.dt_now", return_value=now),
        ):
            response = self.client.get(CONTEXT_URL, params=query)
            self.assertEqual(response.status_code, 200)
            periods = response.json()["periods"]
            self.assertEqual(tuple(periods), CONTEXT_PERIODS)
            self.assertEqual(len(periods["4h"]["closed_candles"]), 12)
            self.assertIn("preview", periods["4h"])
            self.assertEqual(fetch.call_count, len(CONTEXT_PERIODS))
            windows["1h"].fetched_at = int(now.floor("h").timestamp()) - 1
            self.assertEqual(self.client.get(CONTEXT_URL, params=query).status_code, 503)
            del windows["4h"][40]
            self.assertEqual(self.client.get(CONTEXT_URL, params=query).status_code, 503)
            self.assertEqual(self.client.get(CONTEXT_URL + "?timeframe=3d").status_code, 422)
            self.assertEqual(self.client.get(CONTEXT_URL + "?candles=101").status_code, 422)
            fetch.side_effect = ccxt.BadSymbol("test symbol")
            self.assertEqual(self.client.get(CONTEXT_URL, params=query).status_code, 404)
            fetch.side_effect = ccxt.RequestTimeout("test timeout")
            self.assertEqual(self.client.get(CONTEXT_URL, params=query).status_code, 502)

    def test_extended_chan_history_preserves_recent_chart_and_ai_fields(self):
        now = pd.Timestamp("2026-01-01T13:07:12Z")
        step = pd.Timedelta("5m")
        periods = 530
        rows = [
            [int(t.timestamp()) * 1000, 100, 103, 99, 101, 10]
            for t in pd.date_range(end=now.floor(step), periods=periods, freq=step)
        ]
        observed = int(now.timestamp()) - 1

        def read(symbol, limit=499, *, timeframe="4h", closed_only=False):
            data = rows[-limit:] if timeframe == "5m" else context_windows(now)[timeframe]
            return PublicWindow(data, observed)

        query = {"timeframe": "5m", "structure": True}
        with (
            patch(f"{SCOPE}.public_klines", side_effect=read) as fetch,
            patch(f"{SCOPE}.dt_now", return_value=now),
            patch("freqtrade.rpc.chan_market._lower_bars", return_value={}),
        ):
            small = self.client.get(URL, params=query).json()
            wide = self.client.get(URL, params={**query, "extended": True}).json()
            self.assertEqual(len(wide["candles"]), periods - WARMUP)
            self.assertEqual(wide["candles"][-len(small["candles"]) :], small["candles"])
            for field in ("chan_price", "chan_signals", "macd", "macd_preview", "top_shorts"):
                self.assertEqual(wide[field], small[field])
            fetch.assert_called_with("ETHUSDT", limit=1500, timeframe="5m")
            wide_ai = self.client.get(
                CONTEXT_URL, params={"timeframe": "5m", "extended": True}
            ).json()
            self.assertEqual(wide_ai["periods"]["5m"]["chan"]["hierarchy"], wide["chan_hierarchy"])
            self.assertEqual(
                self.client.get(
                    URL, params={**query, "short_only": True, "extended": True}
                ).status_code,
                422,
            )

    def test_short_summary_chart_and_native_markers_use_the_actual_trigger_on_all_intervals(self):
        config = {
            "dry_run": True,
            "exchange": {"name": "binance"},
            "strategy": "Swing4hPaper",
            "candle_type_def": CandleType.FUTURES,
        }
        self.assertEqual(set(LOWER), {"5m", "15m", "1h", "4h", "1d"})
        for tf in LOWER:
            with self.subTest(tf=tf):
                interval = pd.Timedelta(seconds=SECONDS[tf])
                bars = candles(TOP, DOWN, *([FLAT] * 17), BREAK, TURN, FLAT, FOLLOW, FLAT)
                bars.date = pd.date_range("2026-01-01", periods=len(bars), freq=interval, tz="UTC")
                rows = [
                    [int(b.date.timestamp()) * 1000, b.open, b.high, b.low, b.close, b.volume]
                    for b in bars.itertuples()
                ]
                now = bars.date.iloc[-1]
                query = {"timeframe": tf, "short_only": True}
                with (
                    patch(f"{SCOPE}.public_klines", return_value=rows),
                    patch(f"{SCOPE}.dt_now", return_value=now),
                    patch("freqtrade.rpc.chan_market._lower_bars", return_value={}) as lower,
                ):
                    summary = self.client.get(URL, params=query).json()
                    lower.assert_not_called()
                    self.assertNotIn("candles", summary)
                    result = self.client.get(
                        URL, params={"timeframe": tf, "structure": True}
                    ).json()
                    original = bars.copy()
                    native = swing_annotations(
                        config, "ETH/USDT:USDT", tf, bars, as_of=now, interactive=True
                    )
                    pd.testing.assert_frame_equal(bars, original)
                events = result["top_shorts"]
                self.assertEqual(len(events), 2)
                self.assertEqual(summary["top_shorts"], events[-1:])
                self.assertNotIn("research", summary)
                self.assertIn("context", result["research"])
                self.assertEqual(events[0]["delay_bars"], 1)
                self.assertEqual(events[-1]["delay_bars"], 2)
                self.assertEqual(events[-1]["pattern"], "turn")
                self.assertEqual(events[-1]["closed_at"], int(now.timestamp()))
                self.assertEqual(events[-1]["pivot_time"], int((now - 4 * interval).timestamp()))
                self.assertEqual(events[-1]["price"], FOLLOW[3])
                self.assertEqual(events[-1]["level"], TURN[2])
                self.assertEqual(
                    [int(s["x"].timestamp()) for s in native if s["label"] == "顶空"],
                    [s["time"] for s in events],
                )

    def test_short_summary_obeys_paper_filter_replacement_and_close(self):
        paper = Swing4hTopShortPaper({"dry_run": True, "runmode": RunMode.DRY_RUN})
        for tail, expected in [
            ((TOP, DOWN), True),
            ((*RISING, TOP, DOWN), False),
            ((TOP, BOTTOM, DOWN), False),
            ((TOP, FLAT, FLAT, DOWN), True),
            ((TOP, FLAT, FLAT, FLAT, DOWN), False),
            ((TOP, DOWN, DOWN), False),
        ]:
            bars = candles(*tail, FLAT)
            now = bars.date.iloc[-1]
            with patch("user_data.strategies.Swing4hPaper.dt_now", return_value=now):
                ref = paper.analyze_ticker(bars.copy(), {"pair": "ETH/USDT:USDT"})
            self.assertEqual(bool(ref.enter_short.iloc[-2]), expected)
            self.assertFalse(ref.enter_short.iloc[:WARMUP].any())
            rows = [
                [int(b.date.timestamp()) * 1000, b.open, b.high, b.low, b.close, b.volume]
                for b in bars.itertuples()
            ]
            with (
                patch(f"{SCOPE}.public_klines", return_value=rows) as get,
                patch(f"{SCOPE}.dt_now", return_value=now) as clock,
            ):
                found = self.client.get(URL).json()["top_shorts"]
                self.assertEqual(
                    [s["time"] for s in found],
                    [int(t.timestamp()) for t in bars.date[ref.enter_short.eq(1)]],
                )
                get.return_value = rows[:-1]
                clock.return_value = now - pd.Timedelta("1ms")
                self.assertEqual(
                    self.client.get(URL).json()["top_shorts"],
                    [s for s in found if s["closed_at"] < int(now.timestamp())],
                )

    def test_ui_assets_and_isolation(self):
        self.assertIn('id="strategy-select"', self.client.get("/").text)
        for path in (
            "app.js",
            "signals.js",
            "indicators.js",
            "chart.mjs",
            "style.css",
            "frequi.css",
            "frequi.js",
            "session.js",
        ):
            self.assertEqual(self.client.get(f"/swing-alerts/{path}").status_code, 200)
        for path in ("/swing-alerts/.env", "/api/v1/balance", "/api/v1/forceenter", "/docs"):
            self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.get("/", headers={"Host": "untrusted.test"}).status_code, 400)
        self.assertEqual(self.client.post(URL).status_code, 405)

    def test_live_bar_does_not_generate_an_alert(self):
        rows, now = sample()
        with (
            patch(f"{SCOPE}.public_klines", return_value=rows) as get,
            patch(f"{SCOPE}.dt_now", return_value=now),
        ):
            response = self.client.get(URL)
            get.assert_called_once_with("ETHUSDT", closed_only=False)
            self.assertEqual(response.headers["cache-control"], "no-store")
            result = response.json()
            self.assertEqual(len(result["alerts"]), 1)
            self.assertEqual(result["alerts"][0]["side"], "top")
            self.assertIs(result["alerts"][0]["deep"], False)
            self.assertEqual(result["alerts"][0]["unit"], 10)
            self.assertEqual(result["alerts"][0]["closed_at"], result["candles"][-1][0])
            self.assertEqual(result["alerts"][0]["time"], result["candles"][-2][0])
            self.assertEqual(result["preview"]["time"], result["closed_through"])
            self.assertEqual(result["preview"]["side"], "bottom")
            self.assertIs(result["preview"]["deep"], False)
            rows[-1][1:5] = [100, 200, 80, 170]
            updated = self.client.get(URL).json()
            self.assertIsNone(updated["preview"])
            self.assertEqual(updated["alerts"], result["alerts"])
            rows[-2][4] = 100
            self.assertIs(self.client.get(URL).json()["alerts"][0]["deep"], True)

    def test_only_the_next_open_promotes_a_preview(self):
        rows, now = sample()
        rows[-1][1:5] = [96, 101, 88, 100]
        with (
            patch(f"{SCOPE}.public_klines", return_value=rows),
            patch(f"{SCOPE}.dt_now", return_value=now) as clock,
        ):
            preview = self.client.get(URL).json()["preview"]
            self.assertIs(preview["deep"], True)
            clock.return_value = now + BAR
            self.assertEqual(self.client.get(URL).status_code, 503)
            rows.append([rows[-1][0] + 14400000, 100, 103, 95, 100, 10])
            result = self.client.get(URL).json()
            self.assertIsNone(result["preview"])
            self.assertEqual(len(result["alerts"]), 2)
            for key, value in preview.items():
                self.assertEqual(result["alerts"][-1][key], value)
            self.assertEqual(self.client.get(URL).json(), result)

    def test_bot_snapshot_prefers_the_cache_and_rejects_unsynchronized_closes(self):
        rows, now = sample()
        cached = pd.DataFrame(rows[:-1], columns=["date", "open", "high", "low", "close", "volume"])
        cached["date"] = pd.to_datetime(cached.date, unit="ms", utc=True)
        rpc = MagicMock()
        bot = rpc._freqtrade
        bot.config = {
            "exchange": {"name": "binance"},
            "candle_type_def": CandleType.FUTURES,
            "dry_run": True,
            "runmode": RunMode.DRY_RUN,
            "timeframe": "4h",
            "strategy": "Swing4hPaper",
        }
        bot.active_pair_whitelist = ["ETH/USDT:USDT"]
        bot.state = "running"
        provider = bot.dataprovider.get_analyzed_dataframe
        provider.return_value = (cached, now)
        app.dependency_overrides[get_rpc_optional] = lambda: rpc
        self.addCleanup(app.dependency_overrides.pop, get_rpc_optional)
        with (
            patch(f"{SCOPE}.public_klines", return_value=rows[-2:]) as get,
            patch(f"{SCOPE}.dt_now", return_value=now),
        ):
            result = self.client.get(URL).json()
            get.assert_called_once_with("ETHUSDT", limit=2)
            self.assertEqual(result["paper_bot"]["state"], "running")
            self.assertEqual(result["alerts"][0]["side"], "top")
            self.assertEqual(result["preview"]["side"], "bottom")
            provider.assert_called_once_with("ETH/USDT:USDT", "4h")
            for stale in [cached.iloc[:-1], cached.iloc[:0], cached.assign(close=100)]:
                provider.return_value = (stale, now)
                self.assertEqual(self.client.get(URL).status_code, 503)
            get.return_value = rows
            for symbol, dry in [("BTCUSDT", True), ("ETHUSDT", False)]:
                bot.config["dry_run"] = dry
                provider.reset_mock()
                result = self.client.get(URL, params={"symbol": symbol}).json()
                provider.assert_not_called()
                self.assertNotIn("paper_bot", result)
                get.assert_called_with(symbol, closed_only=False)

    def test_invalid_symbol_network_failure_stale_or_missing_bars(self):
        with patch(f"{SCOPE}.public_klines", side_effect=ccxt.RequestTimeout()) as get:
            self.assertEqual(self.client.get(URL, params={"symbol": "../"}).status_code, 422)
            get.assert_not_called()
            self.assertEqual(self.client.get(URL).status_code, 502)
        rows, now = sample()
        for values, expected in [
            (rows[:-1], 503),
            (rows[:5], 422),
            (rows[:10] + rows[11:], 503),
            (rows + rows[-1:], 503),
        ]:
            with (
                patch(f"{SCOPE}.public_klines", return_value=values),
                patch(f"{SCOPE}.dt_now", return_value=now),
            ):
                self.assertEqual(self.client.get(URL).status_code, expected)

    def test_frequi_route_keeps_its_authentication(self):
        api = FastAPI()
        server = object.__new__(ApiServer)
        server.configure_app(api, {"api_server": {}})
        api.dependency_overrides[get_api_config] = lambda: {
            "username": "test",
            "password": "x",
            "jwt_secret_key": "test-only" * 5,
        }
        rows, now = sample()
        with (
            TestClient(api) as client,
            patch(f"{SCOPE}.public_klines", return_value=rows) as get,
            patch(f"{SCOPE}.dt_now", return_value=now),
        ):
            home = client.get("/").text
            if "freqtrade install-ui" not in home:
                self.assertIn('href="/swing-alerts"', home)
                self.assertIn('href="/rule-backtest"', home)
                self.assertIn('<dialog id="ft-swing-panel"', home)
                self.assertIn('src="/swing-alerts/frequi.js"', home)
                self.assertIn('href="/swing-alerts/frequi.css"', home)
                self.assertNotIn("<iframe", home)
                self.assertIn('id="ft-swings"', client.get("/graph").text)
            self.assertEqual(client.get("/rule-backtest").status_code, 200)
            self.assertEqual(client.get("/swing-alerts").status_code, 200)
            self.assertEqual(client.get(URL).status_code, 401)
            self.assertEqual(client.get(CONTEXT_URL).status_code, 401)
            get.assert_not_called()
            self.assertEqual(client.get(URL, auth=("test", "x")).status_code, 200)
            tokens = client.post("/api/v1/token/login", auth=("test", "x")).json()
            refresh = {"Authorization": "Bearer " + tokens["refresh_token"]}
            renewed = client.post("/api/v1/token/refresh", headers=refresh).json()
            headers = {"Authorization": "Bearer " + renewed["access_token"]}
            self.assertEqual(client.get(URL, headers=headers).status_code, 200)

    def test_public_klines_contract(self):
        _public_exchange.cache_clear()
        self.addCleanup(_public_exchange.cache_clear)
        with (
            patch("freqtrade.rpc.swing_market_data.ccxt.binanceusdm") as factory,
            patch(f"{SCOPE}.live_klines", PublicKlines()),
        ):
            public_klines("BTCUSDT")
            factory.assert_called_once_with({"timeout": 10000})
            factory.return_value.fapiPublicGetKlines.assert_called_once_with(
                {"symbol": "BTCUSDT", "interval": "4h", "limit": 499}
            )
