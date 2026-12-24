"""Read-only history endpoint: archived evidence, stable pagination and local-only access."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient

from freqtrade.rpc import swing_history as h
from scripts.swing_study.metrics import account_metrics, attribution
from swing_viewer import create_app


API = "/api/v1/swing-alerts/history"
START = int(pd.Timestamp("2025-08-13T00:00:00Z").timestamp())
END = START + 2 * 86400


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def when(t):
    return pd.Timestamp(t, unit="s", tz="UTC")


def trade(coin, direction, entry, exit_, net):
    return dict(
        pair=f"{coin}/USDT:USDT",
        timeframe="5m",
        side=direction,
        pattern="turn",
        vol_bucket="low",
        entry_time=entry,
        exit_time=exit_,
        entry_price=100.0,
        exit_price=102.0,
        initial_stop=98.0 if direction == "long" else 104.0,
        target=104.0 if direction == "long" else 98.0,
        exit_reason="target" if direction == "long" else "stop",
        gross=net + 1,
        funding=0.1,
        fees=0.5,
        slippage=0.6,
        net=net,
        notional=150.0,
        private_data="not for the chart",
    )


class HistoryTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.reports = root / "baseline"
        self.markets = root / "candles"
        self.reports.mkdir()
        self.markets.mkdir()
        for name, value in (
            ("REPORTS", self.reports),
            ("CANDLES", self.markets),
            ("START", START),
            ("END", END),
        ):
            self.enterContext(patch.object(h, name, value))
        self.rows = [
            trade("ETH", "long", START + 600, START + 899, 2.0),
            trade("BTC", "short", START + 3600, START + 3900, -1.0),
            trade("ETH", "long", END - 3600, END - 3301, 4.0),
        ]
        index = pd.date_range(when(START), when(END), freq="5min")
        nav = pd.Series(1000.0, index=index)
        for t in self.rows:
            nav.loc[when(t["exit_time"]).ceil("5min") :] += t["net"]
        report = {
            "universe": list(h.COINS),
            "oos_start": str(when(START)),
            "end": str(when(END)),
            "results": {
                f"5m_{sizing}": {
                    "base": {
                        tier: dict(
                            metrics=account_metrics(self.rows, nav),
                            by_pair=attribution(self.rows, "pair"),
                        )
                        for tier in h.TIERS
                    }
                }
                for sizing in h.SIZINGS
            },
        }
        (self.reports / "baseline.json").write_text(json.dumps(report), encoding="utf8")
        for sizing in h.SIZINGS:
            for tier in h.TIERS:
                key = f"5m_{sizing}_{tier}"
                (self.reports / f"{key}_trades.json").write_text(
                    json.dumps(self.rows), encoding="utf8"
                )
                nav.rename("equity").to_csv(self.reports / f"{key}_equity.csv.gz")
        self.pins = {p.name: sha(p) for p in self.reports.iterdir()}
        self.enterContext(patch.object(h, "BASELINE_SHA256", self.pins))

        coins = []
        for coin in ("ETH", "BTC"):
            (self.markets / coin).mkdir()
            path = self.markets / coin / "5m.feather"
            pd.DataFrame(
                dict(
                    date=index[:-1].as_unit("ms"),
                    open=100.0,
                    high=105.0,
                    low=95.0,
                    close=101.0,
                    volume=3.0,
                )
            ).to_feather(path)
            coins.append(
                dict(
                    coin=coin,
                    start=str(when(START)),
                    end_exclusive=str(when(END)),
                    bars=len(index) - 1,
                    file_sha256=sha(path),
                )
            )
        self.manifest = self.markets / "manifest.json"
        self.manifest.write_text(
            json.dumps(dict(status="complete", end_exclusive=str(when(END)), coins=coins)),
            encoding="utf8",
        )
        self.enterContext(patch.object(h, "CANDLE_MANIFEST_SHA256", sha(self.manifest)))
        self.client = self.enterContext(
            TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 34567))
        )

    def data(self, endpoint="", **params):
        r = self.client.get(API + endpoint, params=params)
        self.assertEqual(r.status_code, 200, r.text[:300])
        self.assertEqual(r.headers["cache-control"], "no-store")
        return r.json()

    def test_portfolio_and_per_symbol_pages_and_shared_return(self):
        catalog = self.data("/catalog")
        self.assertEqual((catalog["start"], catalog["end"]), (START, END))
        self.assertEqual(catalog["sizings"], ["fixed", "fractional"])
        self.assertEqual(len(catalog["symbols"]), 10)
        for sizing in h.SIZINGS:
            for tier in h.TIERS:
                a = self.data(symbol="ALL", sizing=sizing, cost_tier=tier, page_size=2)
                self.assertEqual((a["portfolio"]["trades"], a["total"], a["pages"]), (3, 3, 2))
                self.assertEqual(a["portfolio"]["final_equity"], 1005.0)
                self.assertEqual(a["contribution"]["net"], 5)
                self.assertEqual(a["equity"][0], [START, 1000.0])
                self.assertEqual(a["equity"][-1], [END, 1005.0])
                b = self.data(symbol="ALL", sizing=sizing, cost_tier=tier, page=2, page_size=2)
                self.assertEqual([t["id"] for t in b["trades"]], [f"5m:{sizing}:{tier}:0"])
                self.assertNotEqual(a["trades"][0]["id"], b["trades"][0]["id"])
                e = self.data(symbol="ETHUSDT", sizing=sizing, cost_tier=tier)
                self.assertEqual(e["portfolio"], a["portfolio"])
                self.assertEqual(e["contribution"]["net"], 6)
                self.assertEqual(e["total"], 2)
                self.assertNotIn("private_data", e["trades"][0])
        empty = self.data(symbol="ADAUSDT")
        self.assertEqual(empty["total"], 0)
        self.assertEqual(empty["contribution"]["net"], 0)
        self.assertEqual(empty["portfolio"]["trades"], 3)

    def test_trade_windows_use_real_candles_and_action_markers_no_fake_edge(self):
        rows = self.data(symbol="ETHUSDT")["trades"]
        selected = rows[-1]
        d = self.data("/candles", symbol="ETHUSDT", trade_id=selected["id"], limit=96)
        self.assertEqual(d["selected_trade_id"], selected["id"])
        self.assertEqual(d["window_start"], START)
        self.assertEqual(d["window_end"], START + 96 * 300)
        self.assertEqual(len(d["candles"]), 96)
        self.assertEqual(d["candles"][0], [START, 100, 105, 95, 101, 3])
        marks = d["strategy"]["markers"]
        self.assertEqual([m["order_side"] for m in marks], ["buy", "sell"])
        self.assertEqual(marks[0]["limit_price"], selected["entry_price"])
        self.assertEqual(marks[1]["price"], selected["exit_price"])
        self.assertTrue(all(m["time"] % 300 == 0 for m in marks))
        self.assertFalse(any(c["id"] == "vetoed" for c in d["strategy"]["controls"]))

        # A candle window which includes only a real exit must not invent an entry.
        b = self.data("/candles", symbol="BTCUSDT", start=START + 3900, limit=96)
        self.assertEqual([m["kind"] for m in b["strategy"]["markers"]], ["exit"])
        self.assertEqual(b["strategy"]["markers"][0]["order_side"], "buy")
        self.assertEqual(b["strategy"]["lines"], [])
        last = self.data("/candles", symbol="ETHUSDT", start=END - 300, limit=96)
        self.assertEqual(last["window_end"], END)
        self.assertEqual(len(last["candles"]), 1)
        self.assertEqual(last["candles"][0][0], END - 300)
        self.assertEqual(last["strategy"]["markers"], [])

    def test_invalid_queries_and_remote_peer_fail_closed(self):
        for path, params in (
            ("", {"symbol": "NOTREALUSDT"}),
            ("", {"page": 999}),
            ("/candles", {"trade_id": "5m:fixed:mixed:1"}),  # BTC trade, not ETH default
            ("/candles", {"trade_id": "5m:fractional:mixed:0"}),
            ("/candles", {"start": START + 1}),
            ("/candles", {"start": END}),
            ("/candles", {"trade_id": "5m:fixed:mixed:0", "start": START}),
        ):
            self.assertEqual(self.client.get(API + path, params=params).status_code, 404)
        remote = self.enterContext(
            TestClient(create_app(), base_url="http://localhost", client=("198.51.100.12", 12345))
        )
        for path in ("", "/catalog", "/candles"):
            self.assertEqual(remote.get(API + path).status_code, 403)

    def test_cached_verified_file_then_tamper_or_missing_is_unavailable(self):
        self.data()
        before = h._scenario.cache_info()
        self.data(page_size=1, page=2)
        after = h._scenario.cache_info()
        self.assertGreater(after.hits, before.hits)
        self.assertEqual(after.misses, before.misses)
        path = self.reports / "5m_fixed_mixed_trades.json"
        content = path.read_bytes()
        path.write_bytes(content + b" ")
        r = self.client.get(API)
        self.assertEqual(r.status_code, 503)
        self.assertNotIn(str(path), r.text)
        path.write_bytes(content)
        self.data()
        self.data("/candles")
        candle = self.markets / "ETH/5m.feather"
        candle.write_bytes(candle.read_bytes() + b" ")
        self.assertEqual(self.client.get(API + "/candles").status_code, 503)
        path.unlink()
        self.assertEqual(self.client.get(API).status_code, 503)

    def test_matching_new_digest_cannot_mask_unreconciled_trade_or_curve(self):
        path = self.reports / "5m_fixed_mixed_trades.json"
        items = json.loads(path.read_text())
        items[0]["net"] += 1
        path.write_text(json.dumps(items), encoding="utf8")
        self.pins[path.name] = sha(path)
        self.assertEqual(self.client.get(API).status_code, 503)
