"""Contracts for the read-only strategy registry, causal chart replays and API dispatch."""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from freqtrade.enums import RunMode
from freqtrade.rpc.api_server import swing_alerts
from freqtrade.rpc.quant_overlay import build_quant_5m_overlay
from freqtrade.rpc.strategy_registry import REGISTRY, OverlayContext
from freqtrade.rpc.strategy_replay import _closed_replay, trade_overlay, transaction_fields
from freqtrade.strategy.price_action import BAR, price_action_snapshot
from swing_viewer import create_app
from tests.rpc.test_quant_overlay import setup as five_minute_fixture
from tests.strategy.test_swing4h_paper import BOTTOM, DOWN, FLAT, TOP, UP, candles
from user_data.strategies.RuleBacktestStrategy import RuleBacktestStrategy
from user_data.strategies.Swing4hPaper import Swing4hPaper


URL = "/api/v1/swing-alerts"


def api_rows(frame):
    return [
        [int(b.date.timestamp()) * 1000, b.open, b.high, b.low, b.close, b.volume]
        for b in frame.itertuples()
    ]


def context(bars, *, tf="4h", hourly=lambda: None, snap=None, rules=None):
    now = bars.date.iloc[-1]
    events, _ = price_action_snapshot(bars, as_of=now, interval=pd.Timedelta(tf))
    return OverlayContext(
        "ETHUSDT", tf, bars, now, snap or {}, events, hourly, rule_request=lambda: rules
    )


class StrategyRegistryTests(TestCase):
    def setUp(self):
        self.client = TestClient(create_app(), base_url="http://localhost")
        self.addCleanup(self.client.close)

    def test_catalog_defaults_invalid_requests_do_not_touch_market(self):
        with patch.object(swing_alerts, "public_klines", side_effect=AssertionError):
            listing = self.client.get(URL + "/strategies").json()["strategies"]
            self.assertEqual(
                [x["id"] for x in listing],
                [
                    "chan",
                    "swing_5m",
                    "swing_4h",
                    "rule_backtest",
                    "trend_breakout",
                    "funding_reversal",
                    "cs_momentum",
                    "cs_regime_weekly",
                ],
            )
            self.assertEqual(len({x["group"] for x in listing}), 2)
            five = next(x for x in listing if x["id"] == "swing_5m")
            self.assertFalse(next(c for c in five["controls"] if c["id"] == "vetoed")["default"])
            for x in listing:
                self.assertIn(x["default_timeframe"], x["supported_timeframes"])
                self.assertTrue(all(c["id"] and c["label"] for c in x["controls"]))
            self.assertEqual(self.client.get(URL, params={"strategy": "unknown"}).status_code, 400)
            self.assertEqual(
                self.client.get(
                    URL, params={"strategy": "swing_5m", "timeframe": "1d"}
                ).status_code,
                422,
            )

    def test_extra_adapter_dispatches_and_declares_its_custom_layers_without_route_edits(self):
        registry = deepcopy(REGISTRY)

        @registry.register(
            "example",
            "测试",
            "量化策略",
            "4h",
            ["4h"],
            [{"id": "own", "label": "例", "default": True}],
        )
        def example(ctx):
            return {
                "markers": [
                    dict(
                        id="new",
                        time=int(ctx.as_of.timestamp()),
                        price=1,
                        label="例",
                        kind="signal",
                        side="long",
                        control="own",
                    )
                ]
            }

        bars = candles(*[FLAT] * 12)
        with (
            patch.object(swing_alerts, "REGISTRY", registry),
            patch.object(swing_alerts, "public_klines", return_value=api_rows(bars)),
            patch.object(swing_alerts, "dt_now", return_value=bars.date.iat[-1]),
        ):
            self.assertEqual(
                len(self.client.get(URL + "/strategies").json()["strategies"]),
                len(REGISTRY.catalog()) + 1,
            )
            overlay = self.client.get(URL, params={"strategy": "example"}).json()["strategy"]
        self.assertEqual(overlay["id"], "example")
        self.assertEqual(overlay["markers"][0]["control"], overlay["controls"][0]["id"])
        self.assertEqual((overlay["lines"], overlay["zones"]), ([], []))
        self.assertNotIn("drawer", overlay)

    def test_default_chan_and_three_quant_adapters_through_actual_route(self):
        frame5, hours = five_minute_fixture()
        frame4 = candles(*[FLAT] * 6, TOP, DOWN, UP, FLAT)
        for strategy_id, data, tf in (
            ("chan", frame4, "4h"),
            ("swing_4h", frame4, "4h"),
            ("swing_5m", frame5, "5m"),
            ("rule_backtest", frame5, "5m"),
        ):

            def rows(symbol, limit=499, *, timeframe="4h", closed_only=False, data=data, tf=tf):
                if timeframe == "1h":
                    return api_rows(hours.loc[hours.date <= data.date.iat[-1]])
                self.assertEqual(timeframe, tf)
                return api_rows(data)

            with (
                self.subTest(id=strategy_id),
                patch.object(swing_alerts, "public_klines", side_effect=rows),
                patch.object(swing_alerts, "dt_now", return_value=data.date.iat[-1]),
                patch("freqtrade.rpc.chan_market._lower_bars", return_value={}),
            ):
                result = self.client.get(
                    URL, params={} if strategy_id == "chan" else {"strategy": strategy_id}
                )
                self.assertEqual(result.status_code, 200, result.text[:120])
                item = result.json()["strategy"]
                self.assertEqual(item["id"], strategy_id)
                self.assertEqual(result.json()["timeframe"], tf)
                self.assertEqual(
                    set(("markers", "lines", "zones", "controls")) - item.keys(), set()
                )
                self.assertEqual("drawer" in item, strategy_id != "chan")
                if strategy_id == "rule_backtest":
                    self.assertIsNone(item["drawer"]["summary"]["trades"])
                    self.assertEqual(item["drawer"]["trades"], [])
                    self.assertIn("rule_request", item["drawer"]["message"])

    def test_five_minute_overlay_matches_shared_portfolio_fills_and_cost(self):
        bars, hours = five_minute_fixture()
        bars.loc[23, "high"] = 105
        source = build_quant_5m_overlay(bars, hours, bars.date.iat[24])
        ctx = context(bars.iloc[:25], tf="5m", hourly=lambda: hours)
        overlay = REGISTRY.render("swing_5m", ctx)
        self.assertEqual(overlay["drawer"]["trades"], source["trades"])
        self.assertGreater(len(source["trades"]), 0)
        self.assertAlmostEqual(overlay["drawer"]["summary"]["net_pct"], source["stats"]["net_pct"])
        for m in overlay["markers"]:
            if m["kind"] in ("entry", "exit"):
                trade = next(t for t in source["trades"] if t["id"] == m["trade_id"])
                self.assertEqual(m["price"], trade[m["kind"] + "_price"])
                self.assertEqual(m["order_status"], "filled")
                self.assertEqual(m["order_side"], "sell" if m["kind"] == "entry" else "buy")
                if m["kind"] == "entry":
                    self.assertEqual(m["order_type"], "limit")
                    self.assertEqual(m["limit_price"], max(bars.open.iat[22], bars.close.iat[21]))
                else:
                    self.assertEqual(m["order_type"], "market")
                    self.assertNotIn("limit_price", m)

    def test_four_hour_signals_equal_paper_without_using_live_bar_or_account(self):
        bars = candles(*[FLAT] * 5, TOP, DOWN, FLAT, *[FLAT] * 7, BOTTOM, UP, FLAT, FLAT)
        paper = Swing4hPaper(dict(runmode=RunMode.BACKTEST, dry_run=True))
        native = paper.analyze_ticker(bars.copy(), {"pair": "ETH/USDT:USDT"})
        overlay = REGISTRY.render("swing_4h", context(bars))
        trades = overlay["drawer"]["trades"]
        self.assertEqual({t["side"] for t in trades}, {"long", "short"})
        for m in overlay["markers"]:
            expected = "buy" if (m["side"] == "long") == (m["kind"] == "entry") else "sell"
            self.assertEqual(m["order_side"], expected)
            self.assertEqual(m["order_status"], "filled")
            self.assertNotIn("limit_price", m)
        expected = {
            (side, int((r.date + BAR).timestamp()))
            for side in ("long", "short")
            for r in native.loc[native["enter_" + side].eq(1)].itertuples()
        }
        self.assertEqual({(t["side"], t["entry_time"]) for t in trades}, expected)
        initial = deepcopy(overlay)
        bars.loc[bars.index[-1], ["high", "low"]] = [300, 1]
        self.assertEqual(REGISTRY.render("swing_4h", context(bars)), initial)

    def test_existing_rule_request_uses_actual_strategy_and_respects_scope(self):
        count = 420
        close = 100.0 + 3 * np.sin(np.arange(count) / 3)
        bars = pd.DataFrame(
            dict(
                date=pd.date_range("2026-01-01", periods=count, tz="UTC", freq="5min"),
                open=close,
                high=close + 0.3,
                low=close - 0.3,
                close=close,
                volume=10,
            )
        )
        spec = dict(indicator="sma", params=[2, 4], event="cross_up")
        request = dict(
            pair="ETH/USDT:USDT",
            timeframe="5m",
            start="2026-01-01",
            end="2026-01-03",
            entry=[spec],
            exit=[{**spec, "event": "cross_down"}],
            side="both",
            stop_pct=10,
            target_pct=0,
        )
        ctx = context(bars, tf="5m", rules=request)
        report = REGISTRY.render("rule_backtest", ctx)["drawer"]
        self.assertGreater(report["summary"]["trades"], 2)
        native = RuleBacktestStrategy(dict(trading_mode="futures", rule_request=request))
        frame = native.analyze_ticker(bars.copy(), {"pair": request["pair"]})
        for t in report["trades"]:
            date = pd.Timestamp(t["entry_time"], unit="s", tz="UTC") - pd.Timedelta("5min")
            self.assertTrue(frame.loc[frame.date == date, "enter_" + t["side"]].eq(1).item())
        for modified in (
            {**request, "entry": []},
            {**request, "pair": "BTC/USDT:USDT"},
            {**request, "start": "2025-01-01", "end": "2025-01-31"},
        ):
            drawer = REGISTRY.render("rule_backtest", context(bars, tf="5m", rules=modified))[
                "drawer"
            ]
            self.assertTrue(drawer["message"])
            self.assertIsNone(drawer["summary"]["net_pct"])

    def test_marker_metadata_is_action_based_and_unknown_order_details_are_absent(self):
        for side, entry, exit_ in (("long", "buy", "sell"), ("short", "sell", "buy")):
            self.assertEqual(transaction_fields(side, "entry")["order_side"], entry)
            self.assertEqual(transaction_fields(side, "exit")["order_side"], exit_)
            self.assertEqual(
                transaction_fields(side, "veto"),
                dict(order_side=entry, order_status="vetoed"),
            )
        self.assertNotIn("order_type", transaction_fields("short", "exit", order_type="unknown"))
        for invalid in (None, "123", [], True, float("nan"), -1, 0):
            self.assertNotIn(
                "limit_price",
                transaction_fields("long", "entry", order_type="limit", limit_price=invalid),
            )
        self.assertEqual(
            transaction_fields("long", "entry", order_type="limit", limit_price=1.23456789),
            dict(
                order_side="buy", order_status="filled", order_type="limit", limit_price=1.23456789
            ),
        )
        self.assertNotIn(
            "limit_price", transaction_fields("long", "exit", order_type="market", limit_price=1)
        )
        # Pretrade filters cannot become a pending order or fake a limit price.
        vetoed = [
            dict(time=1, price=2, side="long", label="pretrade"),
            dict(
                time=2, price=3, side="short", label="unfilled", order_type="limit", limit_price=4
            ),
        ]
        markers = trade_overlay([], vetoed, title="", assumptions="")["markers"]
        self.assertEqual([m["order_side"] for m in markers], ["buy", "sell"])
        self.assertNotIn("order_type", markers[0])
        self.assertEqual(markers[1]["limit_price"], 4)
        self.assertEqual(markers[1]["price"], 3)
        self.assertTrue(all(m["order_status"] == "vetoed" for m in markers))

    def test_ambiguous_intrabar_loss_first_and_closed_equity_drawdown(self):
        dates = pd.date_range("2026-01-01", periods=3, tz="UTC", freq="4h")
        frame = pd.DataFrame(
            dict(
                date=dates,
                open=100,
                high=[101, 115, 101],
                low=[99, 85, 99],
                volume=1,
                enter_long=[1, 0, 0],
            )
        )
        trades, interruption = _closed_replay(
            frame,
            wallet=1000,
            stake=100,
            stop=0.1,
            roi=0.1,
            fee=0,
            slippage=0,
            first=1,
            interval=14400,
        )
        self.assertFalse(interruption)
        self.assertEqual([t["exit_price"] for t in trades], [90.0])
        summary = trade_overlay(trades, title="test", assumptions="test")["drawer"]["summary"]
        self.assertEqual(summary, dict(trades=1, win_pct=0.0, net_pct=-1.0, max_drawdown_pct=1.0))

    def test_no_entry_from_stale_or_zero_volume_signal(self):
        dates = pd.date_range("2026-01-01", periods=7, tz="UTC", freq="4h")
        for discontinuity in ("gap", "zero_signal", "zero_fill"):
            frame = pd.DataFrame(
                dict(
                    date=dates,
                    open=100,
                    high=115,
                    low=99,
                    volume=1,
                    enter_long=[1, 0, 0, 0, 1, 0, 0],
                )
            )
            if discontinuity == "gap":
                frame.loc[1:, "date"] += BAR
            elif discontinuity == "zero_signal":
                frame.loc[0, "volume"] = 0
            else:
                frame.loc[1, "volume"] = 0
            trades, interruption = _closed_replay(
                frame,
                wallet=1000,
                stake=100,
                stop=0.1,
                roi=0.1,
                fee=0,
                slippage=0,
                first=1,
                interval=14400,
            )
            self.assertFalse(interruption)
            # The first signal cannot fill; a fresh valid signal later can.
            self.assertEqual(
                [t["entry_time"] for t in trades], [int(frame.date.iat[5].timestamp())]
            )

    def test_open_position_interrupted_by_unobservable_candle(self):
        dates = pd.date_range("2026-01-01", periods=9, tz="UTC", freq="4h")
        for discontinuity in ("gap", "zero_volume"):
            frame = pd.DataFrame(
                dict(
                    date=dates,
                    open=100,
                    high=101,
                    low=99,
                    volume=1,
                    enter_long=[1, 0, 1, 0, 0, 0, 1, 0, 0],
                )
            )
            frame.loc[[1, 5, 7], "high"] = 115  # one confirmed close, two unknowable later closes
            if discontinuity == "gap":
                frame.loc[4:, "date"] += BAR
            else:
                frame.loc[4, "volume"] = 0
            trades, interruption = _closed_replay(
                frame,
                wallet=1000,
                stake=100,
                stop=0.1,
                roi=0.1,
                fee=0,
                slippage=0,
                first=1,
                interval=14400,
            )
            self.assertIn("无法确认退出", interruption)
            self.assertEqual(
                [t["entry_time"] for t in trades], [int(frame.date.iat[1].timestamp())]
            )
            drawer = trade_overlay(
                trades,
                title="test",
                assumptions="test",
                available=not interruption,
                message=interruption,
            )["drawer"]
            self.assertEqual(set(drawer["summary"].values()), {None})
            self.assertEqual(len(drawer["trades"]), 1)

    def test_route_rejects_noncontiguous_history_and_reports_unknown_position(self):
        # Real 4H strategy signals a short at the follow candle, enters next open.
        bars = candles(*[FLAT] * 5, TOP, DOWN, FLAT, *[FLAT] * 7, BOTTOM, UP, FLAT, FLAT)
        bars.loc[23, ["open", "high", "low", "close"]] = [100, 101, 99, 100]
        bars.loc[24, "volume"] = 0
        with (
            patch.object(swing_alerts, "public_klines", return_value=api_rows(bars)) as fetch,
            patch.object(swing_alerts, "dt_now", return_value=bars.date.iat[-1]),
        ):
            response = self.client.get(URL, params={"strategy": "swing_4h"})
            self.assertEqual(response.status_code, 200)
            drawer = response.json()["strategy"]["drawer"]
            self.assertIn("无法确认退出", drawer["message"])
            self.assertIsNone(drawer["summary"]["net_pct"])
            self.assertEqual(drawer["trades"], [])
            fetch.return_value = api_rows(bars.drop(index=24))
            self.assertEqual(self.client.get(URL, params={"strategy": "swing_4h"}).status_code, 503)
