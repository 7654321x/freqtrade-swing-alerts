"""Frozen 5-minute USD-M execution data for weekly research, independent of v1.22.

Binance publishes monthly/day ZIPs and matching SHA256 files. Verify each archive,
then cross-check entire 5m aggregates with the existing immutable v1.22 hourly tape.
An unavailable or incomplete archive may be recovered from the exchange REST klines; never
impute data.
"""

import argparse
import hashlib
import io
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pandas as pd
import requests


PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from scripts.download_multi_year_data import (  # noqa: E402
    BASE,
    COINS,
    OHLCV,
    digest,
    json_bytes,
    ms,
    page,
    utc,
    validate_candles,
    write_atomic,
)
from scripts.download_multi_year_data import (  # noqa: E402
    DATA as HOURLY_DATA,
)
from scripts.download_multi_year_data import (  # noqa: E402
    verify_manifest as verify_hourly,
)


DATA = PROJECT / "user_data/data/v1_23_5m"
STUDY_SOURCE = "https://github.com/binance/binance-public-data"
ARCHIVE = "https://data.binance.vision/data/futures/um"
STEP = 300_000
NATIVE_COLUMNS = [
    "open_time",
    *OHLCV,
    "close_time",
    "quote_volume",
    "count",
    "taker_buy_volume",
    "taker_buy_quote_volume",
    "ignore",
]


class CandleGridError(ValueError):
    """An integrity-verified exchange archive did not cover its UTC grid."""


def windows(first, stop):
    """Whole calendar months, then whole days for partial months (UTC right-open)."""
    start, end = utc(first), utc(stop)
    if end <= start or start != start.floor("D") or end != end.floor("D"):
        raise ValueError("Expected full UTC day bounds")
    cursor = start
    while cursor < end:
        next_month = cursor + pd.offsets.MonthBegin()
        if cursor.day == 1 and next_month <= end:
            yield "monthly", cursor, next_month, cursor.strftime("%Y-%m")
            cursor = next_month
        else:
            tomorrow = cursor + pd.Timedelta(days=1)
            yield "daily", cursor, tomorrow, cursor.strftime("%Y-%m-%d")
            cursor = tomorrow


def get_public(session, url):
    for attempt in range(5):
        try:
            response = session.get(url, timeout=(10, 55))
            response.raise_for_status()
            return response.content
        except requests.HTTPError as error:
            if error.response.status_code == 404:
                raise FileNotFoundError(url) from error
            if error.response.status_code in (418, 429):
                wait = int(error.response.headers.get("Retry-After", "60"))
                if wait > 120 or attempt == 4:
                    raise
                time.sleep(wait + 1)
                continue
            if error.response.status_code < 500 or attempt == 4:
                raise
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 4:
                raise
        time.sleep(min(2**attempt, 16))
    raise RuntimeError("Unreachable public download state")


def checksum_value(payload, name):
    parts = payload.decode("ascii").strip().split()
    if (
        len(parts) != 2
        or parts[1].lstrip("*") != name
        or not re.fullmatch(r"[0-9a-fA-F]{64}", parts[0])
    ):
        raise ValueError(f"Invalid checksum receipt: {name}")
    return parts[0].lower()


def archive_frame(payload, name, first, stop):
    """Parse only the exchange-designated CSV, with CRC and strict open/close times."""
    csv_name = name.removesuffix(".zip") + ".csv"
    with ZipFile(io.BytesIO(payload)) as archive:
        if archive.namelist() != [csv_name]:
            raise ValueError(f"Unexpected ZIP member: {name}")
        csv = archive.read(csv_name)  # zipfile validates CRC while reading
    # Old archive files can be headerless. Accept only the documented header or data row.
    has_header = csv.startswith(b"open_time,")
    frame = pd.read_csv(
        io.BytesIO(csv),
        header=0 if has_header else None,
        names=None if has_header else NATIVE_COLUMNS,
    )
    if list(frame.columns[:7]) != NATIVE_COLUMNS[:7]:
        raise ValueError(f"Unexpected candle schema: {name}")
    return normalize_rows(frame, first, stop)


def normalize_rows(frame, first, stop):
    opens = pd.to_numeric(frame.open_time, errors="raise").to_numpy()
    closes = pd.to_numeric(frame.close_time, errors="raise").to_numpy()
    expected = np.arange(ms(first), ms(stop), STEP)
    if not np.array_equal(opens, expected) or not np.array_equal(closes, expected + STEP - 1):
        raise CandleGridError(
            f"5m open/close time grid mismatch: expected {len(expected)}, observed {len(opens)} "
            f"(first={opens[0] if len(opens) else None}, last={opens[-1] if len(opens) else None})"
        )
    out = frame[OHLCV].astype(float)
    out.insert(0, "date", pd.to_datetime(frame.open_time, unit="ms", utc=True))
    validate_candles(out, ms(first), ms(stop), STEP)
    return out.reset_index(drop=True)


def archive_segment(session, cache, coin, mode, first, stop, label):
    symbol = coin + "USDT"
    name = f"{symbol}-5m-{label}.zip"
    url = f"{ARCHIVE}/{mode}/klines/{symbol}/5m/{name}"
    path = cache / coin / name
    checksum_path = path.with_suffix(".zip.CHECKSUM")
    if checksum_path.exists():
        receipt = checksum_path.read_bytes()
    else:
        receipt = get_public(session, url + ".CHECKSUM")
        checksum_value(receipt, name)
        write_atomic(checksum_path, receipt)
    expected = checksum_value(receipt, name)
    if path.exists():
        payload = path.read_bytes()
    else:
        payload = get_public(session, url)
    if hashlib.sha256(payload).hexdigest() != expected:
        raise ValueError(f"Archive SHA256 mismatch: {url}")
    if not path.exists():
        write_atomic(path, payload)
    try:
        frame = archive_frame(payload, name, first, stop)
    except CandleGridError as error:
        raise CandleGridError(f"{url}; published SHA256={expected}; {error}") from error
    return frame, {
        "start": first.isoformat(),
        "end_exclusive": stop.isoformat(),
        "source": url,
        "sha256": expected,
        "checksum_url": url + ".CHECKSUM",
        "rows": (ms(stop) - ms(first)) // STEP,
    }


def rest_segment(session, raw, coin, first, stop, reason):
    """Strict alternate public tape when an archive is unavailable, never fill synthetic rows."""
    rows, receipts = [], []
    right_bound = ms(stop)
    for left in range(ms(first), right_bound, 1000 * STEP):
        right = min(left + 1000 * STEP, right_bound)
        symbol = coin + "USDT"
        chunk = page(session, raw, "klines", symbol, left, right, "5m")
        rows.extend(chunk)
        p = raw / symbol / f"klines-5m-{left}-{right}.json.gz"
        receipts.append({"start_ms": left, "end_ms_exclusive": right, "sha256": digest(p)})
    frame = pd.DataFrame(rows, columns=NATIVE_COLUMNS)
    return normalize_rows(frame, first, stop), {
        "start": first.isoformat(),
        "end_exclusive": stop.isoformat(),
        "source": BASE + "/klines",
        "interval": "5m",
        "alternate_reason": reason,
        "pages": receipts,
        "rows": len(frame),
    }


def crosscheck_hourly(bars, hourly):
    """Report exact field differences without changing either authoritative source."""
    hour = bars.set_index("date").resample("1h")
    if not hour.size().eq(12).all():
        raise ValueError("Incomplete hourly coverage from 5m")
    rolled = hour.agg(dict(zip(OHLCV, ["first", "max", "min", "last", "sum"], strict=True)))
    native = hourly.set_index("date")
    if not rolled.index.equals(native.index):
        raise ValueError("Hourly and 5m UTC coverage differ")
    bad = ~np.isclose(native[OHLCV], rolled[OHLCV], rtol=1e-10, atol=1e-8)
    return [
        {
            "date": native.index[r].isoformat(),
            "field": OHLCV[c],
            "hourly": float(native[OHLCV[c]].iat[r]),
            "from_5m": float(rolled[OHLCV[c]].iat[r]),
        }
        for r, c in np.argwhere(bad)
    ]


def reconcile_hourly(session, raw, coin, bars, hourly):
    """Use verified REST for discrepant hours only when it matches the frozen 1h OHLCV.

    This predeclared source-quality rule does not look at trades or strategy outcomes.
    Keep both exchange sources in the raw cache; unresolved aggregate differences stay visible.
    """
    before = crosscheck_hourly(bars, hourly)
    receipts = []
    for value in sorted({item["date"] for item in before}):
        first = utc(value)
        stop = first + pd.Timedelta(hours=1)
        rows = hourly.loc[hourly.date.eq(first)]
        mask = bars.date.ge(first) & bars.date.lt(stop)
        rest, receipt = rest_segment(
            session, raw, coin, first, stop, "independent discrepant-hour audit"
        )
        residual = crosscheck_hourly(rest, rows)
        used = not residual
        if used:
            bars.loc[mask, OHLCV] = rest[OHLCV].to_numpy()
        receipts.append(
            {
                "date": value,
                "rest_matches_frozen_1h": used,
                "preferred_execution_source": "REST" if used else "original",
                "rest_receipt": receipt,
                "rest_hourly_mismatches": residual,
            }
        )
    return before, receipts, crosscheck_hourly(bars, hourly)


def load_candles(coin, datadir=DATA, until=None):
    """The executable tape of completed 5m bars, never a closing event beyond until."""
    if coin not in COINS:
        raise ValueError("Unsupported frozen-study coin")
    bars = pd.read_feather(Path(datadir) / coin / "5m.feather")
    if until is not None:
        stop = utc(until)
        bars = bars.loc[(bars.date + pd.Timedelta(minutes=5)) <= stop]
    return bars.reset_index(drop=True)


def collect_coin(coin, root, hourly_root, bounds):
    first, stop = utc(bounds["start"]), utc(bounds["end_exclusive"])
    hourly = pd.read_feather(hourly_root / coin / "1h.feather")
    chunks, sources = [], []
    raw = root / "raw"
    with requests.Session() as session:
        for index, (mode, left, right, label) in enumerate(windows(first, stop), start=1):
            try:
                chunk, receipt = archive_segment(
                    session, raw / "archive", coin, mode, left, right, label
                )
            except (FileNotFoundError, CandleGridError) as missing:
                print(
                    f"{coin}: official archive unavailable/incomplete ({missing}); REST", flush=True
                )
                chunk, receipt = rest_segment(
                    session, raw / "rest", coin, left, right, str(missing)
                )
            chunks.append(chunk)
            sources.append(receipt)
            if index % 10 == 0:
                print(f"{coin}: {index} ranges collected, through {right.date()}", flush=True)
    bars = pd.concat(chunks, ignore_index=True)
    validate_candles(bars, ms(first), ms(stop), STEP)
    with requests.Session() as session:
        before, audit, differences = reconcile_hourly(
            session, raw / "reconcile_rest", coin, bars, hourly
        )
    validate_candles(bars, ms(first), ms(stop), STEP)
    path = root / coin / "5m.feather"
    write_atomic(path, bars)
    item = {
        "coin": coin,
        "start": first.isoformat(),
        "end_exclusive": stop.isoformat(),
        "bars": len(bars),
        "file_sha256": digest(path),
        "archive_ranges": len([x for x in sources if "sha256" in x]),
        "rest_ranges": len([x for x in sources if "pages" in x]),
        "sources": sources,
        "hourly_mismatches_before_reconciliation": before,
        "hourly_reconciliation": audit,
        "hourly_mismatches": differences,
    }
    write_atomic(root / coin / "receipt.json", json_bytes(item))
    print(
        f"{coin}: OK {len(bars)} 5m candles; "
        f"hourly field differences {len(before)} -> {len(differences)}",
        flush=True,
    )
    return item


def collect(datadir=DATA, hourly_datadir=HOURLY_DATA, coins=COINS, workers=6):
    root, hourly_root = Path(datadir), Path(hourly_datadir)
    if (
        root.resolve() == hourly_root.resolve()
        or root.resolve().is_relative_to(hourly_root.resolve())
        or hourly_root.resolve().is_relative_to(root.resolve())
    ):
        raise ValueError("Supplemental data must not overlap the frozen v1.22 files")
    hourly = verify_hourly(hourly_root, coins)
    hourly_digest = digest(hourly_root / "manifest.json")
    bounds = {item["coin"]: item for item in hourly["coins"]}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda c: collect_coin(c, root, hourly_root, bounds[c]), coins))
    verify_hourly(hourly_root, coins)
    if hourly_digest != digest(hourly_root / "manifest.json"):
        raise ValueError("v1.22 manifest changed during 5m collection")
    manifest = {
        "schema": 2,
        "status": "complete",
        "start": hourly["start"],
        "end_exclusive": hourly["end_exclusive"],
        "hourly_manifest_sha256": hourly_digest,
        "archive_documentation": STUDY_SOURCE,
        "archive": ARCHIVE,
        "note": (
            "5m for execution only. Prefer official archive; if aggregate disagrees, "
            "use complete official REST 5m only when it independently agrees with frozen "
            "1h. Preserve rejected and alternate sources; do not alter 1h."
        ),
        "coins": results,
    }
    write_atomic(root / "manifest.json", json_bytes(manifest))
    return manifest


def verify_manifest(datadir=DATA, coins=COINS, hourly_datadir=HOURLY_DATA):
    """Verify sealed canonical files and authoritative v1.22 data, offline."""
    root, hourly_root = Path(datadir), Path(hourly_datadir)
    manifest = json.loads((root / "manifest.json").read_bytes())
    hourly = verify_hourly(hourly_root, coins)
    if (
        manifest.get("status") != "complete"
        or manifest.get("schema") != 2
        or manifest["hourly_manifest_sha256"] != digest(hourly_root / "manifest.json")
        or manifest["start"] != hourly["start"]
        or manifest["end_exclusive"] != hourly["end_exclusive"]
    ):
        raise ValueError("5m manifest missing or v1.22 frozen input changed")
    by_coin = {row["coin"]: row for row in manifest["coins"]}
    for coin in coins:
        if coin not in by_coin or coin not in COINS:
            raise ValueError(f"{coin}: missing sealed 5m source")
        item = by_coin[coin]
        if item["file_sha256"] != digest(root / coin / "5m.feather"):
            raise ValueError(f"{coin}: sealed 5m file changed")
        if item["bars"] != (ms(item["end_exclusive"]) - ms(item["start"])) // STEP:
            raise ValueError(f"{coin}: invalid manifest bar coverage")
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--datadir", type=Path, default=DATA)
    parser.add_argument("--hourly-datadir", type=Path, default=HOURLY_DATA)
    parser.add_argument("--coins", choices=COINS, nargs="+", default=COINS)
    parser.add_argument("--workers", type=int, choices=range(1, 7), default=6)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args(argv)
    coins = tuple(dict.fromkeys(args.coins))
    if args.verify_only:
        result = verify_manifest(args.datadir, coins, args.hourly_datadir)
        print(
            f"Verified {len(coins)} 5m inputs, matching manifest {result['hourly_manifest_sha256']}"
        )
    else:
        collect(args.datadir, args.hourly_datadir, coins, args.workers)


if __name__ == "__main__":
    main()
