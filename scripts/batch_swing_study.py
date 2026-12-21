"""Walk-forward evaluation of the existing top-short replay on local USD-M data."""

import argparse
import csv
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd


if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from freqtrade.strategy.swing_factors import FACTOR_VERSION, FEATURES, WINDOW
from scripts.check_swing_alerts import HORIZON
from scripts.check_swing_top_short import FEE, SLIPPAGE
from scripts.swing_study.history import STEP, read_market
from scripts.swing_study.inputs import DATA, FRAMES, PROJECT, contract, positive
from scripts.swing_study.replay import BASE, NOTIONAL, performance, prepare, trades


COINS = ("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "LINK", "LTC", "AVAX")
REPORTS = PROJECT / "user_data/study_reports"
MIN_TRADES = 30


def windows(start, end, train_days, test_days):
    """Anchor at the last complete day. Extra history is indicator warm-up only."""
    train, test = pd.Timedelta(days=train_days), pd.Timedelta(days=test_days)
    if min(train_days, test_days) <= 0 or start + train + test > end:
        raise ValueError("Insufficient common history for one full training and test window")
    count = (end - start - train) // test
    return [
        (split - train, split, split + test)
        for split in (end - i * test for i in range(count, 0, -1))
    ]


def window_trades(replay, start, end, rule):
    """Only use entries with their entire six-bar horizon strictly inside the window."""
    if replay.events.empty:
        return pd.DataFrame()
    events = replay.events
    # A settlement at the next split must never influence the selection at that split.
    mask = (events.closed_at >= int(start.timestamp())) & (events.label_at < int(end.timestamp()))
    if rule == "trend":
        mask &= events.regime.isin(["down", "range"])
    elif rule != "base":
        raise ValueError("Unknown rule")
    return trades(replay, mask.to_numpy())


def combine(parts):
    valid = [part for part in parts if not part.empty]
    return pd.concat(valid, ignore_index=True) if valid else pd.DataFrame()


def stats(records):
    result = performance(records)
    return {**result, "under_30": result["n"] < MIN_TRADES}


def choose(train):
    """Freeze one rule per timeframe across all contracts, before reading the test results."""
    trend = train["trend"]
    if trend["n"] >= MIN_TRADES and trend["net"] > max(0, train["base"]["net"]):
        return "trend"
    return "base"


def evaluate(replays, periods, timeframe):
    rows = []
    by_coin = {coin: [] for coin in replays}
    benchmark = []
    for fold, (start, split, end) in enumerate(periods, 1):
        dates = {
            "fold": fold,
            "train_from": start.isoformat(),
            "test_from": split.isoformat(),
            "test_until": end.isoformat(),
            "timeframe": timeframe,
        }
        train = {}
        for rule in ("base", "trend"):
            pool = combine(window_trades(run, start, split, rule) for run in replays.values())
            train[rule] = stats(pool)
            rows.append({**dates, "coin": "ALL", "sample": "train", "rule": rule, **train[rule]})
        selected = choose(train)
        for coin, run in replays.items():
            held_out = window_trades(run, split, end, selected)
            by_coin[coin].append(held_out)
            benchmark.append(
                window_trades(run, split, end, "base") if selected != "base" else held_out
            )
            rows.append(
                {**dates, "coin": coin, "sample": "test", "rule": selected, **stats(held_out)}
            )
    # Never pool overlapping training samples or combine different timeframes into one wallet.
    totals = {
        "fold": "all",
        "train_from": "",
        "test_from": periods[0][1].isoformat(),
        "test_until": periods[-1][2].isoformat(),
        "timeframe": timeframe,
    }
    for coin, parts in by_coin.items():
        rows.append(
            {**totals, "coin": coin, "sample": "oos", "rule": "selected", **stats(combine(parts))}
        )
    for rule, parts in (
        ("base", benchmark),
        ("selected", [r for group in by_coin.values() for r in group]),
    ):
        rows.append(
            {**totals, "coin": "ALL", "sample": "oos", "rule": rule, **stats(combine(parts))}
        )
    return rows


def study(markets, timeframes, train_days, test_days):
    start = max(m.candles.date.iloc[0] for m in markets.values())
    end = min(m.candles.date.iloc[-1] + STEP for m in markets.values())
    periods = windows(start, end, train_days, test_days)
    rows = []
    for tf in timeframes:
        runs = {
            coin: prepare(market, coin, tf, "batch", exits=[BASE])
            for coin, market in markets.items()
        }
        results = evaluate(runs, periods, tf)
        rows.extend(results)
        pooled = results[-1]
        print(
            f"{tf} | {len(periods)} folds | out-of-sample {pooled['n']} trades | "
            f"net {pooled['net']:.2f} USDT" + (" | under 30" if pooled["under_30"] else ""),
            flush=True,
        )
    return {
        "factor_version": FACTOR_VERSION,
        "parameters": {
            "pairs": [contract(c) for c in markets],
            "timeframes": list(timeframes),
            "from_utc": start.isoformat(),
            "until_utc": end.isoformat(),
            "train_days": train_days,
            "test_days": test_days,
            "folds": len(periods),
            "window_bars": WINDOW,
            "horizon_bars": HORIZON,
            "features": list(FEATURES),
            "notional_usdt": NOTIONAL,
            "stop": BASE[0],
            "reward": BASE[1],
            "fee_per_side": FEE,
            "slippage_per_side": SLIPPAGE,
            "funding": "historical",
            "selection": "trend (down/range) if train net > max(0, base net) and n >= min_trades",
            "min_trades": MIN_TRADES,
            "portfolio": "independent short positions by coin and timeframe",
        },
        "results": rows,
    }


def save(report, output):
    output.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
    stem = output / f"swing_{stamp}"
    metadata = {"run_utc": now.isoformat(), "factor_version": report["factor_version"]}
    with stem.with_suffix(".json").open("x", encoding="utf-8") as stream:
        json.dump({**metadata, **report}, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")
    fields = {**metadata, "parameters": json.dumps(report["parameters"], separators=(",", ":"))}
    with stem.with_suffix(".csv").open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=[*fields, *report["results"][0]])
        writer.writeheader()
        for row in report["results"]:
            writer.writerow({**fields, **row})
    return stem


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", nargs="+", type=contract, default=[contract(c) for c in COINS])
    parser.add_argument("--timeframes", nargs="+", choices=FRAMES, default=FRAMES)
    parser.add_argument("--datadir", type=Path, default=DATA)
    parser.add_argument("--output", type=Path, default=REPORTS)
    parser.add_argument("--train-days", type=positive, default=180)
    parser.add_argument("--test-days", type=positive, default=30)
    args = parser.parse_args(argv)
    coins = list(dict.fromkeys(pair.split("/")[0] for pair in args.pairs))
    try:
        markets = {
            coin: read_market(args.datadir.resolve(), coin, complete_days=True) for coin in coins
        }
        report = study(
            markets, list(dict.fromkeys(args.timeframes)), args.train_days, args.test_days
        )
    except (FileNotFoundError, ValueError, KeyError) as error:
        parser.error(f"{error}. Check scripts/download_swing_data.py --pairs {' '.join(coins)}")
    print(f"Reports: {save(report, args.output)}.{{json,csv}}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
