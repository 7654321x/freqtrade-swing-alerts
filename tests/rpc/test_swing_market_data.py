"""Public market-cache concurrency, expiry and summary parity via the actual dashboard API."""

from concurrent.futures import Future, ThreadPoolExecutor
from threading import Barrier, Event
from unittest import TestCase
from unittest.mock import patch

import ccxt
import pandas as pd
from fastapi.testclient import TestClient

from freqtrade.rpc import swing_market_data as market
from freqtrade.rpc.api_server import swing_alerts as api
from freqtrade.rpc.chan_market import _lower_bars
from freqtrade.strategy.chan_structure import SECONDS, chan_chart, chan_macd
from swing_viewer import app
from tests.rpc.test_swing_alerts import URL, sample


class PublicMarketTests(TestCase):
    def setUp(self):
        self.cache = market.PublicKlines(capacity=3)
        self.now = 1_800_000_000
        self.elapsed = 0.0
        self.enterContext(patch.object(market, "time", side_effect=lambda: self.now))
        self.enterContext(patch.object(market, "monotonic", side_effect=lambda: self.elapsed))
        self.enterContext(patch.object(api, "live_klines", self.cache))

    def rows(self, params):
        step = SECONDS[params["interval"]]
        end = self.now // step * step
        start = end - (params["limit"] - 1) * step
        if "startTime" in params:
            start = params["startTime"] // 1000
        return [[(start + i * step) * 1000, 100, 101, 98, 99, 2] for i in range(params["limit"])]

    def test_bucket_ttl_lru_and_retry_after_rejected_data(self):
        with patch.object(market, "public_page", side_effect=self.rows) as fetch:
            for key in [("BTCUSDT", 25, "5m"), ("ETHUSDT", 25, "5m"), ("ETHUSDT", 2, "1h")]:
                self.assertEqual(self.cache.latest(*key), self.cache.latest(*key))
            self.assertEqual(fetch.call_count, 3)
            self.cache.latest("ETHUSDT", 26, "5m")
            self.cache.latest("BTCUSDT", 25, "5m")
            self.assertEqual(fetch.call_count, 5)
            self.elapsed += 15
            self.cache.latest("BTCUSDT", 25, "5m")
            self.assertEqual(fetch.call_count, 6)
            # Even though the TTL is still warm, entering a new candle forces a fetch.
            self.now += 300
            self.cache.latest("BTCUSDT", 25, "5m")
            self.assertEqual(fetch.call_count, 7)
            self.elapsed += 15
            fetch.side_effect = ccxt.RequestTimeout()
            with self.assertRaises(ccxt.RequestTimeout):
                self.cache.latest("BTCUSDT", 25, "5m")
            good = self.rows(fetch.call_args.args[0])
            malformed = [*good[:-2], [good[-2][0], 10, 9, 11, 0, 2], good[-1]]
            fetch.side_effect = [malformed, good[:-1], good[-1:], good, AssertionError("miss")]
            for expected in (malformed, good[:-1], good[-1:], good, good):
                self.assertEqual(self.cache.latest("BTCUSDT", 25, "5m"), expected)

    def test_simultaneous_requests_share_success_or_failure(self):
        for error in (False, True):
            with self.subTest(error=error):
                self._exercise_flight(error)

    def _exercise_flight(self, error):
        cache = market.PublicKlines()
        entered, release = Event(), Event()
        waiting = Barrier(4)

        class Flight(Future):
            def result(self, timeout=None):
                waiting.wait(timeout=5)
                return super().result(timeout=5)

        def fetch(params):
            entered.set()
            if not release.wait(timeout=5):
                raise AssertionError("coalescing stalled")
            if error:
                raise ccxt.RequestTimeout()
            return self.rows(params)

        with (
            patch.object(market, "Future", Flight),
            patch.object(market, "public_page", side_effect=fetch) as request,
            ThreadPoolExecutor(4) as pool,
        ):

            def start():
                return pool.submit(cache.latest, "BTCUSDT", 25, "5m")

            futures = [start()]
            self.assertTrue(entered.wait(timeout=5))
            futures.extend(start() for _ in range(3))
            try:
                waiting.wait(timeout=5)
            finally:
                release.set()
            for task in futures:
                if error:
                    with self.assertRaises(ccxt.RequestTimeout):
                        task.result()
                else:
                    self.assertEqual(len(task.result()), 25)
            self.assertEqual(request.call_count, 1)
            if error:
                request.side_effect = self.rows
                self.assertEqual(len(cache.latest("BTCUSDT", 25, "5m")), 25)
                self.assertEqual(request.call_count, 2)

    def test_quant_route_reuses_public_client_and_makes_no_warm_network_call(self):
        market._public_exchange.cache_clear()
        _lower_bars.cache_clear()
        self.addCleanup(market._public_exchange.cache_clear)
        self.addCleanup(_lower_bars.cache_clear)
        with (
            TestClient(app, base_url="http://127.0.0.1") as client,
            patch.object(
                api, "dt_now", side_effect=lambda: pd.Timestamp(self.now, unit="s", tz="UTC")
            ),
            patch.object(market.ccxt, "binanceusdm") as factory,
        ):
            read = factory.return_value.fapiPublicGetKlines
            read.side_effect = self.rows
            query = {"timeframe": "5m", "quant": True, "cost_tier": "invalid"}
            self.assertEqual(client.get(URL, params=query).status_code, 422)
            read.assert_not_called()
            query["cost_tier"] = "maker"
            first = client.get(URL, params=query)
            self.assertEqual(first.status_code, 200, first.text[:200])
            calls = read.call_count
            self.assertGreaterEqual(calls, 3)
            self.assertEqual(
                {c.args[0]["interval"] for c in read.call_args_list}, {"1m", "5m", "1h"}
            )
            self.assertEqual(first.json()["as_of"], self.now)
            self.now += 5
            again = client.get(URL, params=query)
            self.assertEqual(again.json(), first.json())
            self.assertEqual(read.call_count, calls)
            factory.assert_called_once_with({"timeout": 10000})

    def test_compact_macd_matches_full_chart_across_volume_gap(self):
        rows = self.rows(dict(interval="5m", limit=250))
        for i, row in enumerate(rows):
            row[1:5] = [100 + i % 11, 123, 90, 100 + i % 17]
        rows[100][5] = 0
        start = pd.Timestamp(self.now, unit="s", tz="UTC")
        bars = api.validated_market_bars("ETHUSDT", rows, start, "5m")
        self.assertEqual(chan_macd(bars, "5m", start), chan_chart(bars, "5m", as_of=start)["macd"])

    def test_closed_tile_cache_ignores_open_ohlc_but_not_closed_corrections(self):
        rows, now = sample()
        api._closed_tile.cache_clear()
        self.addCleanup(api._closed_tile.cache_clear)
        with (
            patch("freqtrade.rpc.chan_market.chan_chart", side_effect=AssertionError("full chart")),
            patch(
                "freqtrade.rpc.chan_market.select_focus_signals",
                side_effect=AssertionError("focus"),
            ),
            patch.object(api, "price_action_snapshot", wraps=api.price_action_snapshot) as action,
        ):
            first = api.snapshot("BTCUSDT", rows, now, "4h", True, short_only=True)
            rows[-1][4] = 100
            second = api.snapshot("BTCUSDT", rows, now, "4h", True, short_only=True)
            self.assertEqual(first, second)
            self.assertEqual(action.call_count, 1)
            rows[-2][4] += 1
            api.snapshot("BTCUSDT", rows, now, "4h", True, short_only=True)
            self.assertEqual(action.call_count, 2)

    def test_closed_summaries_may_reuse_60s_but_live_alerts_within_15s_and_rollover(self):
        with patch.object(market, "public_page", side_effect=self.rows) as fetch:
            for tf in ("5m", "15m", "1h", "4h", "1d"):
                with self.subTest(timeframe=tf):
                    self.cache = market.PublicKlines()
                    step = SECONDS[tf]
                    self.now = (1_800_000_000 // step) * step
                    self.elapsed = 0
                    fetch.reset_mock()
                    first = self.cache.latest("ETHUSDT", 25, tf, closed_only=True)
                    self.now += 16
                    self.elapsed += 16
                    cached = self.cache.latest("ETHUSDT", 25, tf, closed_only=True)
                    self.assertEqual(cached is first, tf in {"1h", "4h", "1d"})
                    live = self.cache.latest("ETHUSDT", 25, tf)
                    self.assertEqual(live.fetched_at, self.now)
                    self.assertEqual(fetch.call_count, 2)
                    self.now += 60
                    self.elapsed += 60
                    self.cache.latest("ETHUSDT", 25, tf, closed_only=True)
                    self.assertEqual(fetch.call_count, 3)
                    self.now += step  # crosses a boundary even though wall-clock TTL is warm
                    self.cache.latest("ETHUSDT", 25, tf, closed_only=True)
                    self.assertEqual(fetch.call_count, 4)


class PublicWatchlistTests(TestCase):
    symbols = "ETHUSDT,BTCUSDT,SOLUSDT,BNBUSDT,SKHYNIXUSDT,MUUSDT,SNDKUSDT,NVDAUSDT,ANTUSDT"
    url = URL + "/watchlist"

    def setUp(self):
        self.client = self.enterContext(TestClient(app, base_url="http://127.0.0.1"))
        self.cache = market.PublicTickers()
        self.enterContext(patch.object(api, "public_tickers", self.cache))
        self.elapsed = 0
        self.enterContext(patch.object(market, "monotonic", side_effect=lambda: self.elapsed))
        self.enterContext(patch.object(market, "time", side_effect=lambda: 1000 + self.elapsed))
        self.exchange = self.enterContext(patch.object(market, "_public_exchange")).return_value
        self.fetch = self.exchange.fapiPublicGetTicker24hr
        self.rows = [
            {
                "symbol": symbol,
                "lastPrice": "1.5",
                "priceChange": "-0.25",
                "priceChangePercent": "-1.75",
                "volume": "4",
                "quoteVolume": "0",
            }
            for symbol in self.symbols.split(",")
        ]
        self.fetch.return_value = self.rows

    def query(self, symbols):
        return self.client.get(self.url, params={"symbols": symbols})

    def test_nine_defaults_one_upstream_global_cache_order_and_observation_time(self):
        response = self.query(self.symbols)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        data = response.json()
        self.assertEqual(data["updated_at"], 1000)
        self.assertEqual([row["symbol"] for row in data["items"]], self.symbols.split(","))
        self.assertEqual(
            data["items"][0],
            {
                "symbol": "ETHUSDT",
                "last": 1.5,
                "change": -0.25,
                "change_pct": -1.75,
                "quote_volume": 0.0,
            },
        )
        self.elapsed = 4.9
        self.assertEqual(self.query(self.symbols).json(), data)
        permuted = self.query(" btcusdt ,ETHUSDT,BTCUSDT")
        self.assertEqual(
            permuted.json(), {"updated_at": 1000, "items": [data["items"][1], data["items"][0]]}
        )
        self.fetch.assert_called_once_with({})
        self.exchange.fetch_ohlcv.assert_not_called()
        self.exchange.load_markets.assert_not_called()
        self.elapsed = 5
        self.assertEqual(self.query("BTCUSDT").json()["updated_at"], 1005)
        self.assertEqual(self.fetch.call_count, 2)

    def test_bad_input_missing_fields_and_unavailable_are_distinct(self):
        for value in ("", "  , ", "ETH/BTC, invalid"):
            with self.subTest(value=value):
                self.assertEqual(self.query(value).status_code, 400)
        self.assertEqual(self.client.get(self.url).status_code, 400)
        self.fetch.assert_not_called()
        self.rows[0].update(lastPrice=None, priceChangePercent="NaN", quoteVolume="garbage")
        del self.rows[0]["priceChange"]
        response = self.query("GHOSTUSDT,not/a/symbol,ETHUSDT")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["items"],
            [
                dict.fromkeys(("last", "change", "change_pct", "quote_volume")) | {"symbol": sym}
                for sym in ("GHOSTUSDT", "ETHUSDT")
            ],
        )
        self.assertEqual(self.query("GHOSTUSDT").status_code, 400)
        self.elapsed = 6
        self.fetch.side_effect = [ccxt.RequestTimeout(), [], {"unexpected": "shape"}, self.rows]
        for _ in range(3):
            self.assertEqual(self.query("ETHUSDT").status_code, 502)
        self.assertEqual(self.query("ETHUSDT").status_code, 200)
        self.assertEqual(self.fetch.call_count, 5)

    def test_concurrent_cold_groups_share_one_success_or_failure(self):
        for failed in (False, True):
            with self.subTest(failed=failed):
                self._assert_ticker_flight(failed)

    def _assert_ticker_flight(self, failed):
        cache = market.PublicTickers()
        gate, ready = Event(), Event()
        joined = Barrier(3)

        class Flight(Future):
            def result(self, timeout=None):
                joined.wait(timeout=5)
                return super().result(timeout=5)

        def load():
            ready.set()
            if not gate.wait(timeout=5):
                raise AssertionError("stalled")
            if failed:
                raise ccxt.RequestTimeout()
            return self.rows

        with (
            patch.object(market, "Future", Flight),
            patch.object(market, "_public_tickers", side_effect=load) as fetch,
            ThreadPoolExecutor(3) as pool,
        ):
            jobs = [pool.submit(cache.latest)]
            self.assertTrue(ready.wait(timeout=5))
            jobs += [pool.submit(cache.latest) for _ in range(2)]
            try:
                joined.wait(timeout=5)
            finally:
                gate.set()
            for job in jobs:
                if failed:
                    with self.assertRaises(ccxt.RequestTimeout):
                        job.result()
                else:
                    self.assertEqual(job.result()[0], 1000)
            self.assertEqual(fetch.call_count, 1)
