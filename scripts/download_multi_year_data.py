"""Incrementally collect public Binance USD-M multi-year data; no credentials or trading.

All windows are UTC, right exclusive. Real millisecond settlement timestamps are never
rounded in the tape used by research. Older funding records sometimes omit their
settlement mark; in that case explicitly identify the official hourly mark open as
a proxy, never as a published per-settlement mark. No trades/spot prices or fills.
"""

import argparse
import gzip
import hashlib
import io
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import numpy as np
import pandas as pd
import requests


PROJECT = Path(__file__).resolve().parents[1]
DATA = PROJECT / "user_data/data/v1_22"
COINS = ("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "LINK", "LTC", "AVAX")
BASE = "https://fapi.binance.com/fapi/v1"
ARCHIVE = "https://data.binance.vision/data/futures/um/monthly/fundingRate"
START, END = "2022-01-01", "2026-12-21"
HOUR_MS = 3_600_000
STEPS = {"1h": 1, "4h": 4, "1d": 24}
OHLCV = ["open", "high", "low", "close", "volume"]


def utc(value):
    return pd.to_datetime(value, utc=True)


def ms(stamp):
    return int(utc(stamp).value // 1_000_000)


def write_atomic(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid4().hex + ".partial")
    try:
        if isinstance(payload, pd.DataFrame):
            payload.reset_index(drop=True).to_feather(tmp)
        else:
            tmp.write_bytes(payload)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def json_bytes(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2).encode()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fetch(session, endpoint, params):
    for attempt in range(6):
        try:
            response = session.get(f"{BASE}/{endpoint}", params=params, timeout=(10, 35))
            if response.status_code in (418, 429):
                # Respect exchange back-off. Do not rotate through other hosts/proxies.
                wait = int(response.headers.get("Retry-After", 60))
                if wait > 120 or attempt == 5:
                    response.raise_for_status()
                time.sleep(wait + 1)
                continue
            response.raise_for_status()
            result = response.json()
            if int(response.headers.get("X-MBX-USED-WEIGHT-1M", 0)) > 1750:
                time.sleep(61)
            return result
        except (requests.Timeout, requests.ConnectionError):
            if attempt == 5:
                raise
        except requests.HTTPError as exc:
            if exc.response.status_code < 500 or attempt == 5:
                raise
        time.sleep(min(2**attempt, 16))
    raise RuntimeError("Unreachable: no exchange response")


def page(session, cache, endpoint, symbol, left, right, interval=None):
    params = {"symbol": symbol, "startTime": left, "endTime": right - 1, "limit": 1000}
    if interval:
        params["interval"] = interval
    path = cache / symbol / f"{endpoint}-{interval or 'event'}-{left}-{right}.json.gz"
    if path.exists():
        return json.loads(gzip.decompress(path.read_bytes()))
    rows = fetch(session, endpoint, params)
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{symbol} {endpoint}: missing chunk {left}:{right}")
    write_atomic(path, gzip.compress(json_bytes(rows), compresslevel=1, mtime=0))
    return rows


def kline_rows(session, cache, endpoint, symbol, start, end, interval):
    step = STEPS[interval] * HOUR_MS
    rows = []
    # USD-M does not impose the COIN-M 200d window; stay within 180d anyway.
    width = min(1000 * step, 180 * 24 * HOUR_MS)
    for left in range(start, end, width):
        right = min(left + width, end)
        items = page(session, cache, endpoint, symbol, left, right, interval)
        ts = np.array([int(row[0]) for row in items], dtype="int64")
        if not np.array_equal(ts, np.arange(left, right, step)):
            raise ValueError(f"{symbol} {endpoint} {interval}: discontinuity {left}:{right}")
        if any(int(row[6]) != int(row[0]) + step - 1 for row in items):
            raise ValueError(f"{symbol} {endpoint}: invalid candle close time")
        rows.extend([r[:6] for r in items])
    frame = pd.DataFrame(rows, columns=["date", *OHLCV])
    frame["date"] = pd.to_datetime(frame["date"], unit="ms", utc=True)
    frame[OHLCV] = frame[OHLCV].astype(float)
    validate_candles(frame, start, end, step)
    return frame


def validate_candles(frame, start, end, step):
    expected = np.arange(start, end, step)
    dates = pd.DatetimeIndex(frame.date)
    if dates.tz is None or not np.array_equal(dates.as_unit("ms").asi8, expected):
        raise ValueError("Candle timestamps missing, duplicated, misaligned or out of order")
    numeric = frame[OHLCV].to_numpy(dtype=float)
    if not np.isfinite(numeric).all() or (numeric[:, :4] <= 0).any() or (numeric[:, 4] < 0).any():
        raise ValueError("Invalid OHLCV value")
    if (
        (frame.high < frame[["open", "close", "low"]].max(axis=1))
        | (frame.low > frame[["open", "close", "high"]].min(axis=1))
    ).any():
        raise ValueError("Inconsistent OHLC extremes")


def crosscheck(daily_or_4h, hourly, timeframe):
    hour = hourly.set_index("date")
    rule = pd.Timedelta(hours=STEPS[timeframe])
    sums = hour.resample(rule).agg(
        dict(zip(OHLCV, ["first", "max", "min", "last", "sum"], strict=True))
    )
    expected = sums.reindex(daily_or_4h.date)
    diff = ~np.isclose(
        daily_or_4h[OHLCV].to_numpy(), expected[OHLCV].to_numpy(), rtol=1e-10, atol=1e-8
    )
    # The exchange occasionally republishes inconsistent aggregate candles around
    # maintenance. Preserve BOTH real sources, report every discrepancy, and run the
    # common study on resampled hourly candles instead of inventing corrections.
    return [
        {
            "timeframe": timeframe,
            "date": daily_or_4h.date.iat[r].isoformat(),
            "field": OHLCV[c],
            "exchange": float(daily_or_4h[OHLCV[c]].iat[r]),
            "from_hourly": float(expected[OHLCV[c]].iat[r]),
        }
        for r, c in np.argwhere(diff)
    ]


def funding_rows(session, cache, symbol, start, end):
    raw = []
    # Fixed 30d chunks fit the documented maximum of 1000 at >=1h settlements.
    width = 30 * 24 * HOUR_MS
    for left in range(start, end, width):
        right = min(left + width, end)
        items = page(session, cache, "fundingRate", symbol, left, right)
        if len(items) >= 1000 or any(
            row["symbol"] != symbol or not left <= int(row["fundingTime"]) < right for row in items
        ):
            raise ValueError(f"{symbol}: truncated or mismatched settlement chunk")
        raw.extend(items)
    times = np.asarray([int(r["fundingTime"]) for r in raw], dtype="int64")
    settled = times // HOUR_MS * HOUR_MS
    if (
        not len(times)
        or np.any(np.diff(settled) <= 0)
        or np.max(times - settled) >= 60_000
        or settled[0] - start >= 8 * HOUR_MS
        or end - settled[-1] > 8 * HOUR_MS
        or np.any(np.diff(settled) > 8 * HOUR_MS)
    ):
        raise ValueError(f"{symbol}: missing/invalid settlement cadence")
    rates = np.asarray([float(r["fundingRate"]) for r in raw])
    direct = pd.to_numeric(
        pd.Series([r.get("markPrice") for r in raw]).replace("", None), errors="raise"
    )
    marks = direct.to_numpy(dtype=float, copy=True)
    missing = np.isnan(marks)
    sources = np.full(len(marks), "fee_record", dtype=object)
    if missing.any():
        # Fetch official mark price candles, only for segments lacking the fee-linked mark.
        # Chunk bounds need not imply an exact 1st-tick settlement match: record this caveat.
        left, right = int(settled[missing].min()), int(settled[missing].max() + HOUR_MS)
        bars = kline_rows(session, cache, "markPriceKlines", symbol, left, right, "1h")
        by_time = pd.Series(
            bars.open.to_numpy(), index=pd.DatetimeIndex(bars.date).as_unit("ms").asi8
        )
        marks[missing] = by_time.loc[settled[missing]].to_numpy()
        sources[missing] = "mark_kline_open_proxy"
    if not np.isfinite(rates).all() or not np.isfinite(marks).all() or (marks <= 0).any():
        raise ValueError(f"{symbol}: invalid rate or mark")
    return pd.DataFrame(
        {
            "date": pd.to_datetime(times, unit="ms", utc=True),
            "scheduled_hour": pd.to_datetime(settled, unit="ms", utc=True),
            "funding_rate": rates,
            "mark_price": marks,
            "mark_source": sources,
        }
    )


def validate_irregular_months(session, cache, symbol, funding, start, end):
    """Sub-8h historical regimes need stronger proof than 'all gaps <= 8h'."""
    irregular = funding.scheduled_hour.dt.hour % 8 != 0
    months = sorted(funding.loc[irregular, "date"].dt.strftime("%Y-%m").unique())
    receipts = {}
    for month in months:
        name = f"{symbol}-fundingRate-{month}"
        url = f"{ARCHIVE}/{symbol}/{name}.zip"
        path = cache / symbol / (name + ".zip")
        if not path.exists():
            reply = session.get(url, timeout=(10, 35))
            reply.raise_for_status()
            with ZipFile(io.BytesIO(reply.content)) as archive:
                if archive.namelist() != [name + ".csv"] or archive.testzip():
                    raise ValueError(f"{symbol}: invalid historical funding ZIP")
            write_atomic(path, reply.content)
        with ZipFile(path) as archive:
            recorded = pd.read_csv(archive.open(name + ".csv"))
        recorded = recorded.loc[(recorded.calc_time >= start) & (recorded.calc_time < end)]
        mon = funding.loc[funding.date.dt.strftime("%Y-%m") == month]
        if not np.array_equal(
            pd.DatetimeIndex(mon.date).as_unit("ms").asi8, recorded.calc_time.to_numpy()
        ) or not np.allclose(
            mon.funding_rate.to_numpy(), recorded.last_funding_rate.to_numpy(), rtol=0, atol=1e-14
        ):
            raise ValueError(f"{symbol}: REST vs archive settlement mismatch in {month}")
        receipts[month] = {
            "rows": len(recorded),
            "url": url,
            "published_intervals_hours": sorted(
                int(x) for x in recorded.funding_interval_hours.unique()
            ),
        }
    return receipts


def load_market(coin, datadir=DATA, until=None):
    """Hourly execution candles and two Series indexed by ACTUAL publication/settlement times."""
    from scripts.swing_study.history import Market

    base = Path(datadir) / coin
    bars = pd.read_feather(base / "1h.feather")
    f = pd.read_feather(base / "funding.feather")
    if until is not None:
        stop = utc(until)
        bars = bars.loc[(bars.date + pd.Timedelta(hours=1)) <= stop]
        f = f.loc[f.date < stop]
    f = f.set_index("date")
    return Market(bars.reset_index(drop=True), f.funding_rate * f.mark_price, f.funding_rate)


def contract_dates(info):
    return {
        s["symbol"].removesuffix("USDT"): int(s["onboardDate"])
        for s in info["symbols"]
        if s["contractType"] == "PERPETUAL"
        and s["quoteAsset"] == "USDT"
        and s["symbol"].endswith("USDT")
    }


def collect_coin(coin, root, onboard, start, end):
    # Never fabricate partial history before listing; enter after first complete hourly candle.
    start = max(start, (onboard + HOUR_MS - 1) // HOUR_MS * HOUR_MS)
    if start >= end:
        raise ValueError(f"{coin}: contract unavailable throughout requested period")
    print(f"Collecting {coin}", flush=True)
    out, cache, symbol = root / coin, root / "raw", coin + "USDT"
    with requests.Session() as session:
        frames = {}
        discrepancies = []
        for tf, hours in STEPS.items():
            step = HOUR_MS * hours
            first = (start + step - 1) // step * step
            right = end // step * step
            frames[tf] = kline_rows(session, cache, "klines", symbol, first, right, tf)
            if tf != "1h":
                discrepancies.extend(crosscheck(frames[tf], frames["1h"], tf))
        funding = funding_rows(session, cache, symbol, start, end)
        irregular = validate_irregular_months(session, cache, symbol, funding, start, end)
    counts = funding.mark_source.value_counts().to_dict()
    paths = {}
    for name, frame in {**frames, "funding": funding}.items():
        path = out / f"{name}.feather"
        write_atomic(path, frame)
        paths[path.name] = digest(path)
    raw_hours = funding.scheduled_hour.diff().dt.total_seconds().dropna() / 3600
    bounds = [
        ("dev", utc("2022-01-01"), utc("2024-07-01")),
        ("fresh_oos", utc("2024-07-01"), utc("2025-08-13")),
        ("prior_1_21_holdout", utc("2025-08-13"), utc("2026-12-21")),
    ]
    by_period = {
        label: funding.loc[(funding.date >= first) & (funding.date < stop), "mark_source"]
        .value_counts()
        .to_dict()
        for label, first, stop in bounds
    }
    result = {
        "coin": coin,
        "onboard": pd.to_datetime(onboard, unit="ms", utc=True).isoformat(),
        "start": pd.to_datetime(start, unit="ms", utc=True).isoformat(),
        "end_exclusive": pd.to_datetime(end, unit="ms", utc=True).isoformat(),
        "bars": {k: len(v) for k, v in frames.items()},
        "settlements": len(funding),
        "mark_sources": counts,
        "mark_sources_by_period": by_period,
        "observed_interval_hours": raw_hours.value_counts().sort_index().to_dict(),
        "max_settlement_offset_ms": int(
            (funding.date - funding.scheduled_hour).max().total_seconds() * 1000
        ),
        "file_sha256": paths,
        "cross_timeframe_mismatches": discrepancies,
        "irregular_funding_archive_checks": irregular,
    }
    write_atomic(out / "receipt.json", json_bytes(result))
    print(f"{coin}: OK {result['bars']} funding={len(funding)} mark={counts}", flush=True)
    return result


def collect(datadir, start=START, end=END, coins=COINS, workers=3):
    root = Path(datadir)
    left, right = ms(start), ms(end)
    if left >= right or left % (24 * HOUR_MS) or right % (24 * HOUR_MS):
        raise ValueError("Expected increasing full UTC day bounds")
    with requests.Session() as session:
        info = fetch(session, "exchangeInfo", {})
    onboard = contract_dates(info)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(
            pool.map(lambda coin: collect_coin(coin, root, onboard[coin], left, right), coins)
        )
    manifest = {
        "schema": 1,
        "source": BASE,
        "price_endpoint": "klines",
        "fee_endpoint": "fundingRate",
        "legacy_missing_mark": "markPriceKlines 1h open proxy; not a published fee-linked mark",
        "start": utc(start).isoformat(),
        "end_exclusive": utc(end).isoformat(),
        "research_tape": (
            "Aggregate complete native 1h candles; higher-frame discrepancies are in receipts."
        ),
        "coins": results,
        "status": "complete",
    }
    write_atomic(root / "manifest.json", json_bytes(manifest))
    return manifest


def verify_manifest(datadir, coins=COINS):
    """Recheck frozen byte identity before an offline run; no public API is contacted."""
    root = Path(datadir)
    manifest = json.loads((root / "manifest.json").read_bytes())
    by_coin = {c["coin"]: c for c in manifest["coins"]}
    if manifest.get("status") != "complete" or not set(coins).issubset(by_coin):
        raise ValueError("Incomplete manifest")
    for coin in coins:
        files = by_coin[coin]["file_sha256"]
        if coin not in COINS or set(files) != {
            "1h.feather",
            "4h.feather",
            "1d.feather",
            "funding.feather",
        }:
            raise ValueError(f"{coin}: incomplete file inventory")
        for name, expected in files.items():
            if digest(root / coin / name) != expected:
                raise ValueError(f"{coin}: source file changed: {name}")
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--datadir", type=Path, default=DATA)
    parser.add_argument("--start", default=START)
    parser.add_argument("--end-exclusive", default=END)
    parser.add_argument("--coins", choices=COINS, nargs="+", default=COINS)
    parser.add_argument("--workers", choices=range(1, 7), type=int, default=3)
    parser.add_argument("--verify-only", action="store_true", help="Offline file identity check")
    args = parser.parse_args(argv)
    if args.verify_only:
        verify_manifest(args.datadir, args.coins)
        print(f"Verified study files for {len(set(args.coins))} contracts")
        return
    collect(
        args.datadir, args.start, args.end_exclusive, tuple(dict.fromkeys(args.coins)), args.workers
    )


if __name__ == "__main__":
    main()
