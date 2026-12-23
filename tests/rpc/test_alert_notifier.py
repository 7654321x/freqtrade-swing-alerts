import io
import os
from contextlib import closing, redirect_stderr
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import pandas as pd
import requests

from freqtrade.rpc import alert_notifier as alerts
from freqtrade.strategy.chan_structure import LOWER, SECONDS
from freqtrade.strategy.price_action import WARMUP


EVENT = alerts.AlertEvent("BTCUSDT", "4h", "confirmed_top", "2026-01-01T00:00:00Z", 100, "顶确认")


class AlertTests(TestCase):
    @patch.object(alerts, "chan_snapshot")
    def test_chan_opt_in_exact_close_ttl_and_delivery(self, snapshot):
        self.assertEqual(alerts.chan_kinds(""), frozenset())
        with self.assertRaises(ValueError):
            alerts.chan_kinds("3S,4B")
        enabled = alerts.chan_kinds("1s, 3S")
        now = pd.Timestamp("2026-01-01", tz="UTC")
        bars = pd.DataFrame({"date": [now]})
        self.assertEqual(alerts.chan_events("BTCUSDT", "5m", bars, now, set()), [])
        snapshot.assert_not_called()
        sender = Mock()
        with closing(alerts.AlertDedupStore(self.path)) as store:
            for tf, step in SECONDS.items():
                t = int(now.timestamp())
                row = dict(
                    kind="3S",
                    confirmed_at=t,
                    confirm_price=85,
                    extreme=87,
                    area_ratio=0.58,
                    chase_risk=True,
                    drift_pct=0.023,
                    pullback_500=86,
                    invalidation_price=90,
                )
                snapshot.return_value = {
                    "chan_signals": [
                        row,
                        dict(row, kind="1B"),
                        dict(row, confirmed_at=t - step),
                        dict(row, confirmed_at=t + step),
                    ]
                }
                events = alerts.chan_events("BTCUSDT", tf, bars, now, enabled)
                (event,) = events
                self.assertEqual(
                    (event.event_type, event.bar_time, event.price),
                    ("chan_3S", alerts.iso_time(t - step), 85),
                )
                self.assertIn("0.58", event.text)
                self.assertIn("偏离 2.30%", event.text)
                self.assertIn("50%位 86", event.text)
                self.assertIn("参考失效位 90", event.text)
                self.assertEqual(
                    alerts.dispatch_events(events * 2, store, {"webhook": sender}), (1, 0)
                )
                self.assertFalse(
                    alerts.chan_events(
                        "BTCUSDT", tf, bars, now + pd.Timedelta(seconds=181), enabled
                    )
                )
        self.assertEqual(sender.call_count, len(SECONDS))

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "nested" / "alerts.sqlite"

    def test_first_delivery_duplicate_and_restart(self):
        sender = Mock()
        with closing(alerts.AlertDedupStore(self.path)) as store:
            self.assertEqual(alerts.dispatch_events([EVENT], store, {"webhook": sender}), (1, 0))
            self.assertEqual(
                alerts.dispatch_events([replace(EVENT, price=110)], store, {"webhook": sender}),
                (0, 0),
            )
        with closing(alerts.AlertDedupStore(self.path)) as store:
            self.assertEqual(alerts.dispatch_events([EVENT], store, {"webhook": sender}), (0, 0))
            sender.assert_called_once_with(EVENT)
            changes = [
                replace(EVENT, **{key: value})
                for key, value in (
                    ("symbol", "ETHUSDT"),
                    ("timeframe", "5m"),
                    ("event_type", "confirmed_bottom"),
                    ("event_type", "intraday_band_top"),
                    ("bar_time", "2026-01-01T04:00:00Z"),
                )
            ]
            self.assertEqual(alerts.dispatch_events(changes, store, {"webhook": sender}), (5, 0))

    def test_wal_send_is_unlocked_and_only_success_creates_a_receipt(self):
        with (
            closing(alerts.AlertDedupStore(self.path)) as store,
            closing(alerts.AlertDedupStore(self.path)) as other,
        ):
            self.assertEqual(store.conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            other.conn.execute("PRAGMA busy_timeout=100")

            def send(event):
                self.assertFalse(store.conn.in_transaction)
                self.assertEqual(
                    other.conn.execute("SELECT COUNT(*) FROM delivered").fetchone()[0], 0
                )
                self.assertFalse(other.deliver(event, "webhook", self.fail))
                self.assertTrue(other.deliver(event, "telegram", Mock()))

            self.assertTrue(store.deliver(EVENT, "webhook", send))
            self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM delivered").fetchone()[0], 2)
            self.assertFalse(other.deliver(EVENT, "webhook", self.fail))
            self.assertFalse(store.conn.in_transaction)

    def test_abandoned_claim_expires_and_failed_sender_leaves_no_receipt(self):
        with closing(alerts.AlertDedupStore(self.path)) as store:
            with store.conn:
                store.conn.execute(
                    "INSERT INTO sending VALUES (?,?,?,?,?,?)",
                    (EVENT.symbol, EVENT.timeframe, EVENT.event_type, EVENT.bar_time, "webhook", 1),
                )
            with self.assertRaises(RuntimeError):
                store.deliver(EVENT, "webhook", Mock(side_effect=RuntimeError()))
            for table in ("sending", "delivered"):
                self.assertEqual(
                    store.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0
                )
            self.assertTrue(store.deliver(EVENT, "webhook", Mock()))

    def test_retry_only_unacknowledged_channel_and_hide_error_text(self):
        first, second = Mock(), Mock(side_effect=[RuntimeError("sensitive-url"), None])
        channels = {"webhook": first, "telegram": second}
        with closing(alerts.AlertDedupStore(self.path)) as store:
            with self.assertLogs(alerts.logger, "ERROR") as logs:
                self.assertEqual(alerts.dispatch_events([EVENT], store, channels), (1, 1))
            self.assertNotIn("sensitive-url", str(logs.output))
        with closing(alerts.AlertDedupStore(self.path)) as store:
            self.assertEqual(alerts.dispatch_events([EVENT], store, channels), (1, 0))
        first.assert_called_once_with(EVENT)
        self.assertEqual(second.call_count, 2)

    @patch.object(alerts.requests, "post")
    def test_formats_timeout_no_redirect_and_telegram(self, post):
        post.return_value.status_code = 200
        for host, success, field in (
            ("open.feishu.cn", {"code": 0}, "msg_type"),
            ("oapi.dingtalk.com", {"errcode": 0}, "msgtype"),
            ("example.org", {}, "symbol"),
        ):
            post.return_value.json.return_value = success
            channel = alerts.configured_channels({"ALERT_WEBHOOK_URL": f"https://{host}/hook"})
            channel["webhook"](EVENT)
            self.assertIn(field, post.call_args.kwargs["json"])
            self.assertEqual(post.call_args.kwargs["timeout"], 8)
            self.assertFalse(post.call_args.kwargs["allow_redirects"])
        post.return_value.json.return_value = {"ok": True}
        channel = alerts.configured_channels(
            {"TELEGRAM_BOT_TOKEN": "demo", "TELEGRAM_CHAT_ID": "1"}
        )
        channel["telegram"](EVENT)
        self.assertEqual(post.call_args.kwargs["json"], {"chat_id": "1", "text": EVENT.text})
        for env in ({"TELEGRAM_CHAT_ID": "1"}, {"ALERT_WEBHOOK_URL": "http://example.org/"}):
            with self.assertRaises(ValueError):
                alerts.configured_channels(env)

    @patch.object(alerts.time, "sleep")
    @patch.object(alerts.requests, "post")
    def test_three_retries_timeout_http_error_and_robot_rejection(self, post, sleep):
        rejected = Mock(status_code=200)
        rejected.json.return_value = {"code": 42}
        post.side_effect = [requests.Timeout("private"), Mock(status_code=502), rejected, rejected]
        with self.assertRaisesRegex(RuntimeError, "three retries"):
            alerts.post_message("https://example.org", "feishu", EVENT)
        self.assertEqual(post.call_count, 4)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 2, 4])

    @patch.object(alerts, "dt_now")
    @patch.object(alerts, "public_klines")
    def test_real_chart_module_intrabar_next_close_and_age_limit(self, klines, now):
        for tf in LOWER:
            step = SECONDS[tf]
            start = int(pd.Timestamp("2026-01-01", tz="UTC").timestamp())
            n = WARMUP + 30
            rows = [
                [(start + i * step) * 1000, 100, 101, 99, 100.5 if i % 2 else 99.5, 1]
                for i in range(n)
            ]
            t = start + n * step
            rows.append([t * 1000, 100, 100, 94, 95, 5])
            klines.return_value = rows
            now.return_value = pd.Timestamp(t + 1, unit="s", tz="UTC")
            (risk,) = alerts.market_events("BTCUSDT", tf)
            self.assertEqual((risk.event_type, risk.price), ("intraday_band_bottom", 95))
            self.assertIn("预警位 99", risk.summary)
            rows.extend(
                [
                    [(t + step) * 1000, 95, 99.5, 94.5, 99, 4],
                    [(t + 2 * step) * 1000, 99, 100, 99, 99, 1],
                ]
            )
            now.return_value = pd.Timestamp(t + 2 * step + 1, unit="s", tz="UTC")
            (turn,) = alerts.market_events("BTCUSDT", tf)
            self.assertEqual(
                (turn.event_type, turn.bar_time, turn.price),
                ("confirmed_bottom", alerts.iso_time(t + step), 99),
            )
            now.return_value += pd.Timedelta(seconds=alerts.CONFIRM_TTL)
            self.assertEqual(alerts.market_events("BTCUSDT", tf), [])

    @patch.object(alerts.requests, "post")
    @patch.object(alerts, "market_events")
    def test_preview_ignores_secrets_and_a_failed_market_does_not_stop_the_rest(self, scan, post):
        scan.side_effect = [ValueError("bad bars")] + [[EVENT]] * 9
        with (
            patch.dict(
                os.environ,
                {"ALERT_WEBHOOK_URL": "https://example.org", "ALERT_SYMBOLS": "BTCUSDT,ETHUSDT"},
            ),
            self.assertLogs(alerts.logger),
        ):
            self.assertEqual(alerts.main(["--once", "--dry-run", "--db", str(self.path)]), 1)
        self.assertEqual(scan.call_count, 10)
        self.assertFalse(self.path.exists())
        post.assert_not_called()
        with (
            patch.dict(os.environ, {}, clear=True),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            alerts.main(["--once"])
        post.assert_not_called()
