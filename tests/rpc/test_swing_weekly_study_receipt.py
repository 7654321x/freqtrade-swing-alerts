"""Weekly research chart: only validated, closed ledger events are displayed."""

import hashlib
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from freqtrade.rpc import weekly_study_receipt as receipt
from freqtrade.rpc.strategy_registry import REGISTRY


START = int(pd.Timestamp("2022-01-01T00:00Z").timestamp())
DAY = 86400
END = START + 10 * DAY


def episode(side="long", *, start=START, terminal=False, no_tp=False):
    sign = 1 if side == "long" else -1
    entry = 100.0
    initial, target = entry - sign * 10, entry + sign * 25
    breakeven, trail = entry + sign * 0.3, entry + sign * 15
    final = trail if not no_tp else initial
    exit_at = END if terminal else start + 4 * DAY + 3600
    reason = "end_of_study" if terminal else "initial_stop" if no_tp else "trail"

    def e(time, qty, price, reason, stop, tp=None):
        return dict(
            time=time,
            pair="ETHUSDT",
            side=side,
            qty_delta=qty,
            price=price,
            reason=reason,
            stop_price=stop,
            tp_price=tp,
            private_fee_data="not exposed",
        )

    events = [e(start, 1, entry, "entry_market", initial, target)]
    if not no_tp:
        events.extend(
            (
                e(start + DAY + 3600, -0.5, target, "partial_tp", initial),
                e(start + DAY + 3600, 0, None, "breakeven_update", breakeven),
                e(start + 2 * DAY + 7200, 0, None, "trail_update", trail),
            )
        )
    events.append(e(exit_at, -1.0 if no_tp else -0.5, final, reason, final))
    return dict(
        pair="ETH",
        side=side,
        entry_time=start,
        exit_time=exit_at,
        entry_price=entry,
        exit_price=final if no_tp else (target + final) / 2,
        notional=100,
        net=-10 if no_tp else 19.7,
        first_entry_price=entry,
        last_exit_price=final,
        initial_stop_price=initial,
        initial_tp_price=target,
        last_stop_price=final,
        events=events,
        exit_reason=reason,
        private_account_path="not exposed",
    )


class WeeklyStudyReceiptTests(TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(receipt, "REPORTS", self.dir))
        self.protocol = {"study": "weekly 1x", "tiers": ["mixed", "taker"], "label": "周频"}
        self.lock = receipt._digest(self.protocol)
        self.protocol_file = self.dir / "protocol_lock.json"
        self.protocol_file.write_bytes(
            receipt._encoded(dict(lock_id=self.lock, protocol=self.protocol))
        )
        self.completed = self.dir / "sealed_result.json"
        self.path = self.dir / receipt.FILENAME
        self.ledgers = {"mixed": [episode()], "taker": [episode("short", terminal=True)]}

    def emit(self):
        sha = receipt.emit_weekly_receipt(
            self.path, lock_id=self.lock, start=START, end=END, ledgers=self.ledgers
        )
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), sha)
        self.completed.write_bytes(
            receipt._encoded(dict(lock_id=self.lock, status="COMPLETE", chart_sha256=sha))
        )

    def ctx(self, tf="1d", tier="mixed", left=START, right=END + DAY, symbol="ETHUSDT"):
        step = receipt.SECONDS[tf]
        return SimpleNamespace(
            timeframe=tf,
            cost_tier=tier,
            symbol=symbol,
            as_of=pd.Timestamp(right, unit="s", tz="UTC"),
            snapshot={"candles": [[x] for x in range(left, right + step, step)]},
        )

    def test_both_tiers_and_timeframes_have_real_stop_steps_not_inferred_prices(self):
        self.emit()
        self.assertNotIn("private", self.path.read_text(encoding="utf-8"))
        for tier in receipt.TIERS:
            raw = self.ledgers[tier][0]
            for tf in ("1d", "4h"):
                with self.subTest(tier=tier, timeframe=tf):
                    out = REGISTRY.render("cs_regime_weekly", self.ctx(tf, tier))
                    self.assertIn(tier.title(), out["drawer"]["title"])
                    self.assertIn("2022-01-11 00:00 UTC", out["drawer"]["assumptions"])
                    self.assertIsNone(out["drawer"]["summary"]["net_pct"])
                    self.assertEqual(out["drawer"]["summary"]["trades"], 1)
                    trade = out["drawer"]["trades"][0]
                    self.assertEqual(trade["entry_price"], raw["entry_price"])
                    self.assertEqual(trade["exit_price"], raw["exit_price"])
                    self.assertEqual(trade["stop_price"], raw["initial_stop_price"])
                    self.assertEqual(trade["target_price"], raw["initial_tp_price"])
                    step = receipt.SECONDS[tf]

                    def bucket(t, step=step):
                        return min(t, END - 1) // step * step

                    markers = out["markers"]
                    self.assertEqual(
                        [(m["kind"], m["price"], m["time"]) for m in markers],
                        [
                            ("entry", raw["first_entry_price"], bucket(raw["entry_time"])),
                            ("exit", raw["last_exit_price"], bucket(raw["exit_time"])),
                            ("exit", raw["events"][1]["price"], bucket(raw["events"][1]["time"])),
                        ],
                    )
                    lines = {
                        line["id"].removeprefix(trade["id"] + ":"): line for line in out["lines"]
                    }
                    self.assertEqual(lines["half-tp"]["end_time"], bucket(raw["events"][1]["time"]))
                    self.assertEqual(lines["half-tp"]["end_price"], raw["initial_tp_price"])
                    self.assertEqual(
                        lines["initial-stop"]["end_time"], bucket(raw["events"][2]["time"])
                    )
                    self.assertEqual(lines["entry-price"]["end_price"], raw["first_entry_price"])
                    for i, e in enumerate(raw["events"][2:4]):
                        self.assertEqual(lines[f"stop:{i}"]["start_price"], e["stop_price"])
                        self.assertEqual(lines[f"stop:{i}"]["start_time"], bucket(e["time"]))
                        self.assertEqual(lines[f"stop-step:{i}"]["end_time"], bucket(e["time"]))
                        self.assertTrue(lines[f"stop:{i}"]["selected_only"])
                    self.assertEqual(lines["stop:1"]["end_time"], bucket(raw["exit_time"]))
                    self.assertTrue(all(m["time"] < END for m in markers))

    def test_limit_entry_and_partial_price_known_but_timeout_is_market(self):
        long, short = episode(), episode("short", terminal=True)
        long["events"][0]["reason"] = "entry_limit"
        short["events"][0]["reason"] = "entry_timeout"
        self.ledgers = {"mixed": [long], "taker": [short]}
        self.emit()
        original = self.path.read_bytes()
        for tier, directions in (
            ("mixed", ["buy", "sell", "sell"]),
            ("taker", ["sell", "buy", "buy"]),
        ):
            marks = REGISTRY.render("cs_regime_weekly", self.ctx(tier=tier))["markers"]
            self.assertEqual([m["order_side"] for m in marks], directions)
            self.assertEqual(marks[1]["order_type"], "market")
            self.assertNotIn("limit_price", marks[1])
            self.assertEqual(marks[2]["order_type"], "limit")
            self.assertEqual(marks[2]["limit_price"], marks[2]["price"])
            if tier == "mixed":
                self.assertEqual(marks[0]["order_type"], "limit")
                self.assertEqual(marks[0]["limit_price"], long["events"][0]["price"])
            else:
                self.assertEqual(marks[0]["order_type"], "market")
                self.assertNotIn("limit_price", marks[0])
        self.assertEqual(self.path.read_bytes(), original)

    def test_no_half_tp_does_not_invent_partial_or_trailing_events(self):
        self.ledgers["mixed"] = [episode(no_tp=True)]
        self.emit()
        out = REGISTRY.render("cs_regime_weekly", self.ctx())
        self.assertEqual(len(out["markers"]), 2)
        self.assertNotIn("stop:", "|".join(line["id"] for line in out["lines"]))
        self.assertFalse(any("stop-step:" in line["id"] for line in out["lines"]))
        stop = next(line for line in out["lines"] if line["id"].endswith(":initial-stop"))
        self.assertEqual(stop["end_time"], START + 4 * DAY)
        self.assertEqual(stop["start_price"], 90)
        self.assertEqual(stop["end_price"], 90)

    def test_completed_receipt_binding_and_unknown_vs_zero(self):
        def unknown(ctx=None):
            out = REGISTRY.render("cs_regime_weekly", ctx or self.ctx())
            self.assertTrue(out["drawer"]["message"])
            self.assertIsNone(out["drawer"]["summary"]["trades"])
            self.assertFalse(out["markers"])
            self.assertFalse(out["lines"])

        unknown()
        self.emit()
        self.completed.write_text(json.dumps({"status": "PARTIAL", "lock_id": self.lock}))
        unknown()
        self.emit()
        full = self.path.read_bytes()
        self.path.write_bytes(full + b" ")
        unknown()  # digest of payload alone is insufficient; completed receipt binds raw bytes.
        self.emit()
        self.protocol_file.write_bytes(
            receipt._encoded(dict(lock_id=self.lock, protocol={"other": 1}))
        )
        unknown()
        self.protocol_file.write_bytes(
            receipt._encoded(dict(lock_id=self.lock, protocol=self.protocol))
        )
        for ctx in [
            self.ctx(tier="maker"),
            self.ctx(symbol="NOTUSDT"),
            self.ctx(left=END, right=END + DAY),
        ]:
            unknown(ctx)
        out = REGISTRY.render("cs_regime_weekly", self.ctx(symbol="BTCUSDT"))
        self.assertEqual(out["drawer"]["summary"]["trades"], 0)
        self.assertTrue(out["drawer"]["message"])

    def test_receipt_refuses_missing_or_invalid_events_before_replacement(self):
        self.emit()
        old = self.path.read_bytes()
        mutations = [
            lambda t: t["events"][1].update(price=-1),
            lambda t: t["events"][2].update(qty_delta=1),
            lambda t: t["events"][2].update(time=t["entry_time"]),
            lambda t: t["events"][2].update(stop_price=80),
            lambda t: t["events"][1].update(pair="BTCUSDT"),
            lambda t: t["events"].pop(2),
            lambda t: t["events"].pop(),
            lambda t: t["events"][-1].update(qty_delta=-0.3),
            lambda t: t.update(last_stop_price=200),
            lambda t: t.update(net=float("inf")),
        ]
        for mutate in mutations:
            t = episode()
            mutate(t)
            self.ledgers["mixed"] = [t]
            with self.assertRaises(ValueError):
                self.emit()
            self.assertEqual(self.path.read_bytes(), old)

    def test_visible_entry_and_fully_closed_window_required(self):
        self.emit()
        for ctx in (self.ctx(left=START + DAY), self.ctx(right=START + 3 * DAY)):
            out = REGISTRY.render("cs_regime_weekly", ctx)
            self.assertEqual(out["drawer"]["summary"]["trades"], 0)
            self.assertFalse(out["markers"])
        # Same window, exact first bar is valid; even the terminal boundary exit
        # stays on the last candle covered by the sealed ledger.
        out = REGISTRY.render("cs_regime_weekly", self.ctx(tier="taker", right=END))
        self.assertEqual(out["drawer"]["summary"]["trades"], 1)
        self.assertEqual(out["markers"][1]["time"], END - DAY)
