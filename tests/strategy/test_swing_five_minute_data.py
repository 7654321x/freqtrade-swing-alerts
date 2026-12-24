"""Offline contract tests for supplemental Binance 5m execution candles."""

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np
import pandas as pd

from scripts import download_five_minute_data as d


class TestFiveMinuteData(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.start = d.utc("2022-01-01")
        self.stop = self.start + pd.Timedelta(hours=1)
        self.name = "BTCUSDT-5m-2022-01-01.zip"

    def native(self):
        times = np.arange(d.ms(self.start), d.ms(self.stop), d.STEP)
        return pd.DataFrame(
            {
                "open_time": times,
                "open": 100.0,
                "high": 102.0,
                "low": 97.0,
                "close": 99.0,
                "volume": 2.0,
                "close_time": times + d.STEP - 1,
                "quote_volume": 200.0,
                "count": 2,
                "taker_buy_volume": 1.0,
                "taker_buy_quote_volume": 100.0,
                "ignore": 0,
            }
        )

    def archive(self, bars, *, header=True, member=None):
        stream = io.BytesIO()
        with ZipFile(stream, "w") as archive:
            archive.writestr(
                member or self.name.replace(".zip", ".csv"),
                bars.to_csv(index=False, header=header),
            )
        return stream.getvalue()

    def test_calendar_windows_full_and_partial_month(self):
        chunks = list(d.windows("2024-02-28", "2024-04-03"))
        self.assertEqual(
            [(mode, label) for mode, _, _, label in chunks],
            [
                ("daily", "2024-02-28"),
                ("daily", "2024-02-29"),
                ("monthly", "2024-03"),
                ("daily", "2024-04-01"),
                ("daily", "2024-04-02"),
            ],
        )
        self.assertEqual(sum((right - left).days for _, left, right, _ in chunks), 35)
        with self.assertRaises(ValueError):
            list(d.windows("2024-04-01T10:00:00Z", "2024-04-03"))

    def test_archive_header_or_headerless_original_prices(self):
        for header in (True, False):
            frame = d.archive_frame(
                self.archive(self.native(), header=header), self.name, self.start, self.stop
            )
            self.assertEqual(len(frame), 12)
            self.assertEqual(str(frame.date.dt.tz), "UTC")
            self.assertTrue(frame.close.eq(99).all())
        with self.assertRaises(ValueError):
            d.archive_frame(
                self.archive(self.native(), member="other.csv"), self.name, self.start, self.stop
            )

    def test_gap_duplicate_fractional_close_time_and_bad_price_fail(self):
        good = self.native()
        for bad in (
            good.iloc[:-1],
            good.iloc[[0, 0, *range(2, 12)]],
            good.assign(open_time=good.open_time + 0.25),
            good.assign(close_time=good.close_time + 1),
            good.assign(high=90),
            good.assign(volume=-1),
            good.assign(close=np.nan),
        ):
            with self.subTest(bad_shape=bad.shape), self.assertRaises(ValueError):
                d.archive_frame(self.archive(bad), self.name, self.start, self.stop)

    def test_archive_checksum_and_atomic_cache(self):
        payload = self.archive(self.native())
        checksum = hashlib.sha256(payload).hexdigest()
        receipt = f"{checksum}  {self.name}".encode()
        with patch.object(d, "get_public", side_effect=[receipt, payload]) as get:
            for _ in range(2):
                bars, metadata = d.archive_segment(
                    None, self.root, "BTC", "daily", self.start, self.stop, "2022-01-01"
                )
                self.assertEqual(len(bars), 12)
                self.assertEqual(metadata["sha256"], checksum)
            self.assertEqual(get.call_count, 2)
        (self.root / "BTC" / self.name).write_bytes(b"corrupted")
        with self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
            d.archive_segment(None, self.root, "BTC", "daily", self.start, self.stop, "2022-01-01")
        self.assertFalse(list(self.root.rglob("*.partial")))

    def test_verified_incomplete_archive_reports_source_and_never_fakes_rows(self):
        payload = self.archive(self.native().iloc[:-1])
        checksum = hashlib.sha256(payload).hexdigest()
        receipt = f"{checksum}  {self.name}".encode()
        with patch.object(d, "get_public", side_effect=[receipt, payload]):
            with self.assertRaisesRegex(d.CandleGridError, checksum):
                d.archive_segment(
                    None, self.root, "BTC", "daily", self.start, self.stop, "2022-01-01"
                )
        self.assertEqual((self.root / "BTC" / self.name).read_bytes(), payload)

    def test_hourly_crosscheck_records_differences_without_rewriting(self):
        bars = d.normalize_rows(self.native(), self.start, self.stop)
        hourly = bars.iloc[:1].reset_index(drop=True).assign(volume=24)
        self.assertEqual(d.crosscheck_hourly(bars, hourly), [])
        hourly.loc[0, "volume"] = 25
        difference = d.crosscheck_hourly(bars, hourly)
        self.assertEqual(
            difference,
            [{"date": self.start.isoformat(), "field": "volume", "from_5m": 24.0, "hourly": 25.0}],
        )
        self.assertEqual(hourly.volume.iloc[0], 25)
        self.assertTrue(bars.volume.eq(2).all())
        with self.assertRaisesRegex(ValueError, "Incomplete hourly coverage"):
            d.crosscheck_hourly(bars.iloc[:-1], hourly)

    def test_reconcile_only_when_rest_agrees_with_frozen_hourly(self):
        for volume, use_rest in ((25.0, True), (26.0, False)):
            bars = d.normalize_rows(self.native(), self.start, self.stop)
            hourly = bars.iloc[:1].reset_index(drop=True).assign(volume=25.0)
            rest = bars.copy()
            rest.loc[0, "volume"] = volume - 22.0
            with patch.object(d, "rest_segment", return_value=(rest, {"source": "REST"})):
                before, audit, after = d.reconcile_hourly(None, self.root, "BTC", bars, hourly)
            self.assertEqual(len(before), 1)
            self.assertEqual(audit[0]["rest_matches_frozen_1h"], use_rest)
            self.assertEqual(len(after), 0 if use_rest else 1)
            self.assertEqual(bars.volume.sum(), 25.0 if use_rest else 24.0)
            self.assertEqual(hourly.volume.iat[0], 25.0)

    def test_closed_candle_cutoff_and_utc(self):
        bars = d.normalize_rows(self.native(), self.start, self.stop)
        d.write_atomic(self.root / "BTC" / "5m.feather", bars)
        self.assertEqual(
            len(d.load_candles("BTC", self.root, until=self.start + pd.Timedelta(minutes=9))), 1
        )
        self.assertEqual(
            len(d.load_candles("BTC", self.root, until=self.start + pd.Timedelta(minutes=10))), 2
        )
        self.assertEqual(len(d.load_candles("BTC", self.root, until=self.start)), 0)
        self.assertEqual(len(d.load_candles("BTC", self.root)), 12)

    def test_manifest_binds_sealed_hourly_and_5m_files(self):
        hourly_root, sub = self.root / "hourly", self.root / "minute"
        paths = {}
        for name in ("1h.feather", "4h.feather", "1d.feather", "funding.feather"):
            path = hourly_root / "BTC" / name
            d.write_atomic(path, name.encode())
            paths[name] = d.digest(path)
        bounds = {"start": self.start.isoformat(), "end_exclusive": self.stop.isoformat()}
        hourly = {
            "status": "complete",
            **bounds,
            "coins": [{"coin": "BTC", "file_sha256": paths}],
        }
        d.write_atomic(hourly_root / "manifest.json", d.json_bytes(hourly))
        path = sub / "BTC" / "5m.feather"
        d.write_atomic(path, self.native())
        manifest = {
            "schema": 2,
            "status": "complete",
            **bounds,
            "hourly_manifest_sha256": d.digest(hourly_root / "manifest.json"),
            "coins": [{"coin": "BTC", **bounds, "bars": 12, "file_sha256": d.digest(path)}],
        }
        d.write_atomic(sub / "manifest.json", d.json_bytes(manifest))
        self.assertEqual(d.verify_manifest(sub, ("BTC",), hourly_root), manifest)
        path.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "sealed 5m file changed"):
            d.verify_manifest(sub, ("BTC",), hourly_root)
        (hourly_root / "manifest.json").write_text(json.dumps(hourly), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "v1.22 frozen input changed"):
            d.verify_manifest(sub, ("BTC",), hourly_root)
        with self.assertRaisesRegex(ValueError, "must not overlap"):
            d.collect(hourly_root, hourly_root, ("BTC",))


if __name__ == "__main__":
    unittest.main()
