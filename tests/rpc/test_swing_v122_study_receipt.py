"""Read-only locked-ledger adapters. All fixtures are synthetic, local and isolated."""

import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from freqtrade.rpc import study_receipt
from freqtrade.rpc.api_server.swing_alerts import chart_candles
from freqtrade.rpc.strategy_registry import REGISTRY, OverlayContext
from freqtrade.rpc.study_receipt import FILENAME, KEYS, VIEWS, emit_chart_receipt
from freqtrade.strategy.price_action import WARMUP


START = int(pd.Timestamp("2022-01-01T00:00Z").timestamp())
LOCK = "d" * 64


def row(**extra):
    return dict(
        {
            "pair": "ETH/USDT:USDT",
            "side": "short",
            "entry_time": START + 3600,
            "exit_time": START + 2 * 86400 + 759,
            "entry_price": 50,
            "first_entry_price": 49.5,
            "last_exit_price": 48.0,
            "exit_price": 48.5,
            "partial_time": START + 86400 + 120,
            "partial_price": 49.0,
            "exit_reason": "trail",
            "initial_stop": 53,
            "net": 2,
            "notional": 50,
            "private_field": "not for client",
        },
        **extra,
    )


class StudyReceiptTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(study_receipt, "REPORTS", self.root))
        self.cfg = self.root / "v1_22"
        self.cfg.mkdir()
        (self.cfg / "protocol_lock.json").write_text(json.dumps({"lock_id": LOCK}))
        (self.cfg / "sealed_result.json").write_text(
            json.dumps({"lock_id": LOCK, "status": "COMPLETE"})
        )
        self.ledgers = {key: [row()] for key in KEYS}
        self.path = self.root / FILENAME
        self.until = START + 4 * 86400

    def emit(self):
        emit_chart_receipt(
            self.path, lock_id=LOCK, start=START, end=self.until, ledgers=self.ledgers
        )

    def ctx(self, tf="1h", right=None, symbol="ETHUSDT", cost="mixed"):
        now = pd.Timestamp(self.until if right is None else right, unit="s", tz="UTC")
        bars = pd.DataFrame({"date": [pd.Timestamp(START, unit="s", tz="UTC"), now]})
        return OverlayContext(
            symbol=symbol,
            timeframe=tf,
            cost_tier=cost,
            bars=bars,
            as_of=now,
            snapshot={"candles": [[int(t.timestamp())] for t in bars.date]},
            signals=pd.DataFrame(),
            hourly=lambda: None,
        )

    def test_atomic_export_strips_private_fields_and_binds_all_four_real_views(self):
        self.emit()
        self.assertNotIn("private_field", self.path.read_text())
        for strategy, tf in VIEWS:
            with self.subTest(strategy=strategy, tf=tf):
                out = REGISTRY.render(strategy, self.ctx(tf))
                self.assertEqual(out["drawer"]["trades"][0]["pnl_pct"], 4)
                self.assertEqual(out["drawer"]["trades"][0]["exit_price"], 48.5)
                self.assertEqual([m["price"] for m in out["markers"]], [49.5, 48, 49])
                entry, exit_, partial = out["markers"]
                self.assertEqual([m["order_side"] for m in out["markers"]], ["sell", "buy", "buy"])
                self.assertEqual(exit_["order_type"], "market")
                # The receipt never stored the originally posted entry limit.
                self.assertNotIn("limit_price", entry)
                if strategy == "funding_reversal":
                    self.assertEqual(entry["order_type"], "limit")
                    self.assertEqual((partial["order_type"], partial["limit_price"]), ("limit", 49))
                else:
                    self.assertEqual(entry["order_type"], "market")
                    self.assertNotIn("order_type", partial)
                self.assertTrue(
                    all(m["time"] % study_receipt.SECONDS[tf] == 0 for m in out["markers"])
                )
                self.assertIsNone(out["drawer"]["summary"]["net_pct"])
                self.assertIsNone(out["drawer"]["summary"]["max_drawdown_pct"])

    def test_absent_malformed_old_or_incomplete_is_unknown_not_zero(self):
        def unknown():
            out = REGISTRY.render("cs_momentum", self.ctx("1d"))
            self.assertTrue(out["drawer"]["message"])
            self.assertFalse(out["markers"])
            self.assertIsNone(out["drawer"]["summary"]["trades"])

        unknown()
        self.path.write_text("bad json")
        unknown()
        self.emit()
        (self.cfg / "sealed_result.json").write_text(
            json.dumps({"status": "PARTIAL", "lock_id": LOCK})
        )
        unknown()
        (self.cfg / "sealed_result.json").write_text(
            json.dumps({"status": "COMPLETE", "lock_id": "a" * 64})
        )
        unknown()

    def test_receipt_digest_before_render_and_atomic_refresh_after_cache(self):
        self.emit()
        self.assertEqual(len(REGISTRY.render("funding_reversal", self.ctx())["markers"]), 3)
        d = json.loads(self.path.read_text())
        d["payload"]["ledgers"]["funding_reversal_1h"][0]["net"] = 100000
        self.path.write_text(json.dumps(d))
        self.assertIsNone(
            REGISTRY.render("funding_reversal", self.ctx())["drawer"]["summary"]["trades"]
        )
        self.ledgers["funding_reversal_1h"] = []
        self.emit()
        self.assertEqual(
            REGISTRY.render("funding_reversal", self.ctx())["drawer"]["summary"]["trades"], 0
        )

    def test_pending_unclosed_candle_and_nonmember_cost_window_fail_closed(self):
        self.emit()
        partial = REGISTRY.render("funding_reversal", self.ctx(right=START + 86400))
        self.assertEqual(partial["markers"], [])
        for ctx in (
            self.ctx(cost="taker"),
            self.ctx(symbol="OTHERUSDT"),
            self.ctx(right=START - 3600),
        ):
            self.assertIsNone(
                REGISTRY.render("funding_reversal", ctx)["drawer"]["summary"]["trades"]
            )
        # Specific symbol without fills; this is a verified empty in-range slice.
        out = REGISTRY.render("funding_reversal", self.ctx(symbol="BTCUSDT"))
        self.assertEqual(out["drawer"]["summary"]["trades"], 0)

    def test_complete_trade_must_fit_visible_chart_not_hidden_warmup(self):
        for (strategy, tf), (key, _) in VIEWS.items():
            with self.subTest(strategy=strategy, tf=tf):
                step = study_receipt.SECONDS[tf]
                bars = pd.DataFrame(
                    {
                        "date": pd.date_range(
                            pd.Timestamp(START, unit="s", tz="UTC"),
                            periods=WARMUP + 8,
                            freq=pd.Timedelta(seconds=step),
                        ),
                        "open": 50.0,
                        "high": 52.0,
                        "low": 48.0,
                        "close": 51.0,
                        "volume": 1.0,
                    }
                )
                visible = chart_candles(bars)
                left = visible[0][0]
                right = visible[-1][0]
                self.until = right
                self.ledgers = {k: [] for k in KEYS}
                self.ledgers[key] = [
                    row(
                        entry_time=left - step,
                        exit_time=left + step,
                        partial_time=None,
                        partial_price=None,
                    ),
                    row(
                        entry_time=left,
                        exit_time=left + 2 * step,
                        partial_time=left + step,
                        partial_price=49.0,
                    ),
                    row(
                        entry_time=left + 3 * step,
                        exit_time=right,
                        exit_reason="terminal",
                        partial_time=None,
                        partial_price=None,
                    ),
                ]
                self.emit()
                ctx = OverlayContext(
                    symbol="ETHUSDT",
                    timeframe=tf,
                    bars=bars,
                    as_of=bars.date.iat[-1],
                    snapshot={"candles": visible},
                    signals=pd.DataFrame(),
                    hourly=lambda: None,
                )
                out = REGISTRY.render(strategy, ctx)
                trades = out["drawer"]["trades"]
                self.assertEqual([t["id"] for t in trades], [f"{key}:1", f"{key}:2"])
                self.assertEqual(out["drawer"]["summary"]["trades"], 2)
                self.assertEqual(len(out["markers"]), 5)
                self.assertTrue(all(m["time"] in {c[0] for c in visible} for m in out["markers"]))
                self.assertTrue(
                    all(
                        line["start_time"] >= left and line["end_time"] < right
                        for line in out["lines"]
                    )
                )
                self.assertEqual(len(ctx.bars), WARMUP + 8)

    def test_bad_trade_or_missing_cohort_does_not_replace_good_receipt(self):
        self.emit()
        before = self.path.read_bytes()
        for change in (
            dict(entry_price=0),
            dict(exit_time=self.until + 1),
            dict(exit_time=self.until),
            dict(partial_time=START),
            dict(pair="../etc"),
            dict(net=float("nan")),
        ):
            self.ledgers["funding_reversal_4h"] = [row(**change)]
            with self.assertRaises(ValueError):
                self.emit()
            self.assertEqual(self.path.read_bytes(), before)
        del self.ledgers["funding_reversal_4h"]
        with self.assertRaises(ValueError):
            self.emit()

    def test_exact_boundary_terminal_is_last_closed_chart_bar(self):
        self.ledgers["cs_neutral_1d"] = [row(exit_time=self.until, exit_reason="terminal")]
        self.emit()
        out = REGISTRY.render("cs_momentum", self.ctx("1d"))
        exit_mark = next(m for m in out["markers"] if m["id"].endswith(":exit"))
        self.assertEqual(exit_mark["time"], self.until - 86400)
        self.assertEqual(out["drawer"]["trades"][0]["exit_time"], self.until)
