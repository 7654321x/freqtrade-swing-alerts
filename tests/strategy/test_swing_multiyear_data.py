"""Offline contract/coverage tests for the Binance public study downloader."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

import numpy as np
import pandas as pd

from scripts import download_multi_year_data as d


class TestMultiYearData(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.start = d.ms("2022-01-01")

    def bars(self, periods, hours=1):
        times = pd.date_range("2022-01-01", periods=periods, freq=f"{hours}h", tz="UTC")
        return pd.DataFrame(
            {
                "date": times,
                "open": 100.0,
                "high": 102.0,
                "low": 97.0,
                "close": 99.0,
                "volume": 2.0 * hours,
            }
        )

    def test_incremental_request_atomic_cache_and_inclusive_exchange_bound(self):
        fetch = Mock(return_value=[[1, 2]])
        with patch.object(d, "fetch", fetch):
            for _ in range(2):
                rows = d.page(None, self.root, "klines", "BTCUSDT", 0, 100, "1h")
                self.assertEqual(rows, [[1, 2]])
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args[2]["endTime"], 99)
        self.assertFalse(list(self.root.rglob("*.partial")))

    def test_no_candle_gap_or_nonfinite_value(self):
        f = self.bars(4)
        d.validate_candles(f, self.start, self.start + 4 * d.HOUR_MS, d.HOUR_MS)
        for broken in [
            f.drop(index=1),
            f.iloc[[0, 0, 2, 3]],
            f.assign(close=np.inf),
            f.assign(low=103),
        ]:
            with self.assertRaises(ValueError):
                d.validate_candles(broken, self.start, self.start + 4 * d.HOUR_MS, d.HOUR_MS)

    def test_published_and_missing_mark_and_variable_cadence(self):
        offsets = [5, 0, 20, 1, 2]
        raw = [
            {
                "symbol": "BTCUSDT",
                "fundingTime": self.start + h * d.HOUR_MS + ms,
                "fundingRate": "-0.0001",
                "markPrice": str(105 + h) if i != 0 else "",
            }
            for i, (h, ms) in enumerate(zip([0, 8, 12, 16, 20], offsets, strict=True))
        ]
        with (
            patch.object(d, "page", return_value=raw),
            patch.object(d, "kline_rows", return_value=self.bars(1)),
        ):
            f = d.funding_rows(None, self.root, "BTCUSDT", self.start, self.start + 24 * d.HOUR_MS)
        self.assertEqual(f.mark_source.tolist(), ["mark_kline_open_proxy", *(["fee_record"] * 4)])
        self.assertEqual(f.mark_price.tolist(), [100, 113, 117, 121, 125])
        self.assertEqual(f.date.iat[0].microsecond, 5000)
        self.assertEqual(
            (f.scheduled_hour.diff().dt.total_seconds().dropna() / 3600).tolist(), [8, 4, 4, 4]
        )

    def test_missing_funding_event_duplicate_or_wrong_mark_fails(self):
        base = [
            {
                "symbol": "BTCUSDT",
                "fundingTime": self.start + h * d.HOUR_MS,
                "fundingRate": "0.01",
                "markPrice": "100",
            }
            for h in [0, 8, 16]
        ]
        for broken in [base[::2], [base[0], *base], [dict(base[0], markPrice="0"), *base[1:]]]:
            with patch.object(d, "page", return_value=broken), self.assertRaises(ValueError):
                d.funding_rows(None, self.root, "BTCUSDT", self.start, self.start + 24 * d.HOUR_MS)

    def test_preserves_native_and_reports_cross_frame_inconsistency(self):
        hourly = self.bars(8)
        four = self.bars(2, 4)
        self.assertEqual(d.crosscheck(four, hourly, "4h"), [])
        four.loc[1, "close"] = 98
        diff = d.crosscheck(four, hourly, "4h")
        self.assertEqual(len(diff), 1)
        self.assertEqual(diff[0]["field"], "close")
        self.assertEqual(diff[0]["exchange"], 98)
        self.assertEqual(diff[0]["from_hourly"], 99)
        self.assertEqual(four.close.iat[1], 98)

    def test_closed_candle_and_exact_cutoff_no_future_settlement(self):
        f = self.bars(4)
        d.write_atomic(self.root / "BTC" / "1h.feather", f)
        rates = pd.DataFrame(
            {
                "date": [
                    f.date.iat[0] + pd.Timedelta(milliseconds=5),
                    f.date.iat[2] + pd.Timedelta(milliseconds=1),
                ],
                "funding_rate": [-0.001, 0.002],
                "mark_price": [100.0, 200.0],
            }
        )
        d.write_atomic(self.root / "BTC" / "funding.feather", rates)
        result = d.load_market("BTC", self.root, until=f.date.iat[2] + pd.Timedelta(milliseconds=1))
        self.assertEqual(len(result.candles), 2)
        self.assertEqual(result.funding.tolist(), [-0.1])
        self.assertEqual(result.funding_rates.index[0], rates.date.iat[0])
        self.assertEqual(result.funding_rates.tolist(), [-0.001])

    def test_filters_only_usdt_perpetual_onboard_dates(self):
        good = {
            "symbol": "BTCUSDT",
            "onboardDate": 2,
            "quoteAsset": "USDT",
            "contractType": "PERPETUAL",
        }
        info = {
            "symbols": [
                good,
                dict(good, symbol="BTCUSD", quoteAsset="USD"),
                dict(good, contractType="FUTURE"),
            ]
        }
        self.assertEqual(d.contract_dates(info), {"BTC": 2})

    def test_irregular_funding_month_archive_detects_missing_4h_event(self):
        hours = [0, 4, 8, 12, 16, 20]
        times = [self.start + h * d.HOUR_MS + i for i, h in enumerate(hours)]
        proof = pd.DataFrame(
            {"calc_time": times, "last_funding_rate": [0.01] * 6, "funding_interval_hours": [4] * 6}
        )
        rows = pd.DataFrame(
            {
                "date": pd.to_datetime(times, unit="ms", utc=True),
                "scheduled_hour": pd.to_datetime(times, unit="ms", utc=True).floor("h"),
                "funding_rate": [0.01] * 6,
            }
        )
        stream = io.BytesIO()
        with ZipFile(stream, "w") as archive:
            archive.writestr("BTCUSDT-fundingRate-2022-01.csv", proof.to_csv(index=False))
        session = Mock()
        session.get.return_value.content = stream.getvalue()
        keep = d.validate_irregular_months(
            session, self.root, "BTCUSDT", rows, self.start, self.start + 24 * d.HOUR_MS
        )
        self.assertEqual(keep["2022-01"]["published_intervals_hours"], [4])
        with self.assertRaisesRegex(ValueError, "settlement mismatch"):
            d.validate_irregular_months(
                session,
                self.root,
                "BTCUSDT",
                rows.drop(index=1),
                self.start,
                self.start + 24 * d.HOUR_MS,
            )
        session.get.assert_called_once()

    def test_offline_freeze_verification_detects_tampered_or_missing_files(self):
        paths = {}
        for name in ("1h.feather", "4h.feather", "1d.feather", "funding.feather"):
            dest = self.root / "BTC" / name
            d.write_atomic(dest, name.encode())
            paths[name] = d.digest(dest)
        manifest = {"status": "complete", "coins": [{"coin": "BTC", "file_sha256": paths}]}
        (self.root / "manifest.json").write_text(json.dumps(manifest))
        self.assertEqual(d.verify_manifest(self.root, ("BTC",)), manifest)
        (self.root / "BTC" / "1h.feather").write_bytes(b"x")
        with self.assertRaisesRegex(ValueError, "source file changed"):
            d.verify_manifest(self.root, ("BTC",))
        with self.assertRaisesRegex(ValueError, "Incomplete manifest"):
            d.verify_manifest(self.root, ("ETH",))
