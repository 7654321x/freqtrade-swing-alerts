"""Walk-forward evaluation of the existing top-short replay on local USD-M data."""

import argparse
import csv
import json
import sys
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from math import isfinite
from pathlib import Path

import numpy as np
import pandas as pd


if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from freqtrade.strategy.chan_structure import SECONDS
from freqtrade.strategy.swing_factors import (
    FACTOR_V2,
    FACTOR_VERSION,
    FACTOR_VERSIONS,
    WINDOW,
    funding_snapshot,
    volatility_regime_filter,
)
from scripts.check_swing_alerts import HORIZON
from scripts.check_swing_top_short import FEE, SLIPPAGE
from scripts.swing_study.history import STEP, read_market, resample
from scripts.swing_study.inputs import DATA, FRAMES, PROJECT, contract, positive
from scripts.swing_study.replay import BASE, NOTIONAL, performance, prepare, trades


COINS = ("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "LINK", "LTC", "AVAX")
REPORTS = PROJECT / "user_data/study_reports"
MIN_TRADES = 30


@dataclass(frozen=True)
class StudyOptions:
    factor_version: str = FACTOR_VERSION
    no_funding_filter: bool = False
    short_threshold: float = -0.0005
    atr_exit: bool = False
    atr_stop_mult: float = 1.5
    atr_breakeven_r: float = 1.0
    skip_high_vol: bool = False
    funding_mode: str = "fixed"

    def __post_init__(self):
        if self.funding_mode not in {"fixed", "rolling"}:
            raise ValueError("Unknown funding mode")
        if self.funding_mode == "rolling" and (
            not self.funding_filter or self.short_threshold != -0.0005
        ):
            raise ValueError(
                "Rolling funding requires the v2 filter without a custom fixed threshold"
            )
        if self.factor_version not in FACTOR_VERSIONS:
            raise ValueError("Unknown factor version")
        if self.factor_version != FACTOR_V2 and (
            self.no_funding_filter or self.atr_exit or self.short_threshold != -0.0005
        ):
            raise ValueError("Funding options and ATR exits require swing-factors-v2")
        if not isfinite(self.short_threshold) or self.short_threshold >= 0:
            raise ValueError("Short funding threshold must be finite and negative")
        if not all(isfinite(x) and x > 0 for x in (self.atr_stop_mult, self.atr_breakeven_r)):
            raise ValueError("ATR parameters must be finite and positive")
        if not self.atr_exit and (self.atr_stop_mult, self.atr_breakeven_r) != (1.5, 1.0):
            raise ValueError("Custom ATR parameters require --atr-exit")

    @property
    def funding_filter(self):
        return self.factor_version == FACTOR_V2 and not self.no_funding_filter


def candidate_run(run, market, options):
    """Reuse exactly the same signals, timestamps and cost model for the two versions."""
    if run.events.empty:
        return run
    events = run.events
    if options.funding_filter:
        snapshot = funding_snapshot(
            market.funding_rates,
            pd.to_datetime(events.closed_at, unit="s", utc=True),
            options.short_threshold,
            mode=options.funding_mode,
        )
        events = events.join(snapshot.set_axis(events.index))
    if options.skip_high_vol:
        tf = events.timeframe.iat[0]
        interval = pd.Timedelta(seconds=SECONDS[tf])
        bars = resample(market.candles, tf)
        regime = volatility_regime_filter(
            bars, market.candles.date.iloc[-1] + STEP, interval=interval
        )
        features = regime[["vol_ratio", "vol_pct", "is_high_vol", "vol_ready"]].copy()
        features.index = pd.DatetimeIndex(regime.date).as_unit("s").asi8
        events = events.join(features, on="time")
        events["vol_skip"] = ~events.vol_ready.eq(True) | events.is_high_vol.eq(True)
    outcome = run.outcomes["atr" if options.atr_exit else BASE]
    return replace(run, events=events, outcomes={BASE: outcome})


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
        return pd.DataFrame(), 0
    events = replay.events
    # A settlement at the next split must never influence the selection at that split.
    mask = (events.closed_at >= int(start.timestamp())) & (events.label_at < int(end.timestamp()))
    if rule == "trend":
        mask &= events.regime.isin(["down", "range"])
    elif rule != "base":
        raise ValueError("Unknown rule")
    filters = [name for name in ("funding_skip", "vol_skip") if name in events]
    if not filters:
        return trades(replay, mask.to_numpy()), 0
    # Filter before allocating positions. A rejected signal cannot occupy a slot.
    blocked = events[filters].any(axis=1)
    kept = trades(replay, (mask & ~blocked).to_numpy())
    rejected = events.loc[mask & blocked, "closed_at"].to_numpy()
    # Exclude signals that would have been ignored anyway during an open position.
    prior = kept.closed_at.to_numpy().searchsorted(rejected, side="right")
    available = np.r_[-1, kept.free_at.to_numpy()][prior]
    return kept, int((rejected >= available).sum())


def combine(parts):
    valid = [part for part in parts if not part.empty]
    return pd.concat(valid, ignore_index=True) if valid else pd.DataFrame()


def stats(parts):
    result = performance(combine(records for records, _ in parts))
    return {
        **result,
        "under_30": result["n"] < MIN_TRADES,
        "filter_blocked": sum(count for _, count in parts),
    }


def choose(train):
    """Freeze one rule per timeframe across all contracts, before reading the test results."""
    trend = train["trend"]
    if trend["n"] >= MIN_TRADES and trend["net"] > max(0, train["base"]["net"]):
        return "trend"
    return "base"


def trade_details(records, fold, rule):
    """Export only executed out-of-sample positions, never a second copy of the benchmark."""
    if records.empty:
        return []
    fields = [
        "coin",
        "timeframe",
        "closed_at",
        "exit_time",
        "entry_price",
        "exit_price",
        "pattern",
        "side",
        "entry_atr",
        "entry_atr_pct",
        "vol_bucket",
        "gross",
        "funding",
        "fees",
        "slippage",
        "net",
        "reason",
    ]
    fields.extend(
        k
        for k in (
            "funding_rate",
            "funding_reason",
            "funding_threshold",
            "funding_rolling",
            "vol_ratio",
            "vol_pct",
        )
        if k in records
    )
    frame = records[fields].rename(columns={"closed_at": "entry_time", "reason": "exit_reason"})
    frame = frame.assign(
        pair=frame.pop("coin").map(contract), side="short", sample="oos", fold=fold, rule=rule
    )
    return frame.astype(object).where(frame.notna(), None).to_dict("records")


def evaluate(replays, periods, timeframe, *, details=None):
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
            pool = [window_trades(run, start, split, rule) for run in replays.values()]
            train[rule] = stats(pool)
            rows.append({**dates, "coin": "ALL", "sample": "train", "rule": rule, **train[rule]})
        selected = choose(train)
        for coin, run in replays.items():
            held_out = window_trades(run, split, end, selected)
            by_coin[coin].append(held_out)
            if details is not None:
                details.extend(trade_details(held_out[0], fold, selected))
            benchmark.append(
                window_trades(run, split, end, "base") if selected != "base" else held_out
            )
            rows.append(
                {**dates, "coin": coin, "sample": "test", "rule": selected, **stats([held_out])}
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
        rows.append({**totals, "coin": coin, "sample": "oos", "rule": "selected", **stats(parts)})
    for rule, parts in (
        ("base", benchmark),
        ("selected", [r for group in by_coin.values() for r in group]),
    ):
        rows.append({**totals, "coin": "ALL", "sample": "oos", "rule": rule, **stats(parts)})
    return rows


def study(markets, timeframes, train_days, test_days, options=None):
    options = options or StudyOptions()
    start = max(m.candles.date.iloc[0] for m in markets.values())
    end = min(m.candles.date.iloc[-1] + STEP for m in markets.values())
    periods = windows(start, end, train_days, test_days)
    rows, details, comparison = [], [], {}
    atr_exit = (options.atr_stop_mult, options.atr_breakeven_r) if options.atr_exit else None
    for tf in timeframes:
        runs = {
            coin: prepare(market, coin, tf, "batch", exits=[BASE], atr_exit=atr_exit)
            for coin, market in markets.items()
        }
        if options.factor_version == FACTOR_V2 or options.skip_high_vol:
            baseline = evaluate(runs, periods, tf)
            candidates = {c: candidate_run(run, markets[c], options) for c, run in runs.items()}
            results = evaluate(candidates, periods, tf, details=details)
        else:
            results = baseline = evaluate(runs, periods, tf, details=details)
        for ref, row in zip(baseline, results, strict=True):
            row.update(v1_rule=ref["rule"], v1_net=ref["net"], net_delta=row["net"] - ref["net"])
        comparison[tf] = {
            "v1_n": baseline[-1]["n"],
            "v1_net": baseline[-1]["net"],
            "v1_drawdown": baseline[-1]["drawdown"],
            "drawdown": results[-1]["drawdown"],
            "n": results[-1]["n"],
            "net": results[-1]["net"],
            "filter_blocked": results[-1]["filter_blocked"],
            "net_delta": results[-1]["net_delta"],
        }
        rows.extend(results)
        pooled = results[-1]
        print(
            f"{tf} | {len(periods)} folds | out-of-sample {pooled['n']} trades | "
            f"net {pooled['net']:.2f} USDT | blocked {pooled['filter_blocked']} | "
            f"vs v1 {pooled['net_delta']:+.2f}" + (" | under 30" if pooled["under_30"] else ""),
            flush=True,
        )
    return {
        "factor_version": options.factor_version,
        "comparison": comparison,
        "parameters": {
            "pairs": [contract(c) for c in markets],
            "timeframes": list(timeframes),
            "from_utc": start.isoformat(),
            "until_utc": end.isoformat(),
            "train_days": train_days,
            "test_days": test_days,
            "folds": len(periods),
            "window_bars": WINDOW,
            "volatility": "14 closed true ranges / close vs prior 60 ATR% terciles",
            "horizon_bars": HORIZON,
            "features": list(FACTOR_VERSIONS[options.factor_version]),
            "skip_high_vol": options.skip_high_vol,
            "high_vol_filter": {
                "atr": 14,
                "median": 100,
                "ratio_cap": 1.45,
                "rank": 180,
                "pct_cap": 0.8,
            }
            if options.skip_high_vol
            else None,
            "funding_filter": options.funding_filter,
            "funding_mode": options.funding_mode if options.funding_filter else None,
            "funding_quantile": {"days": 90, "tail": 0.1}
            if options.funding_mode == "rolling"
            else None,
            "short_threshold": options.short_threshold
            if options.funding_filter and options.funding_mode == "fixed"
            else None,
            "atr_exit": options.atr_exit,
            "atr_stop_mult": options.atr_stop_mult if options.atr_exit else None,
            "atr_breakeven_r": options.atr_breakeven_r if options.atr_exit else None,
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
        "oos_trades": details,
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
    parser.add_argument("--until", type=date.fromisoformat, help="Exclusive UTC end YYYY-MM-DD")
    parser.add_argument("--train-days", type=positive, default=180)
    parser.add_argument("--test-days", type=positive, default=30)
    parser.add_argument("--factor-version", choices=FACTOR_VERSIONS, default=FACTOR_VERSION)
    parser.add_argument("--no-funding-filter", action="store_true", help="Isolate v2 exit changes")
    parser.add_argument("--short-threshold", type=float, default=-0.0005)
    parser.add_argument("--atr-exit", action="store_true")
    parser.add_argument("--skip-high-vol", action="store_true")
    parser.add_argument("--funding-mode", choices=("fixed", "rolling"), default="fixed")
    parser.add_argument("--atr-stop-mult", type=float, default=1.5)
    parser.add_argument("--atr-breakeven-r", type=float, default=1.0)
    args = parser.parse_args(argv)
    try:
        options = StudyOptions(
            factor_version=args.factor_version,
            no_funding_filter=args.no_funding_filter,
            short_threshold=args.short_threshold,
            atr_exit=args.atr_exit,
            atr_stop_mult=args.atr_stop_mult,
            atr_breakeven_r=args.atr_breakeven_r,
            skip_high_vol=args.skip_high_vol,
            funding_mode=args.funding_mode,
        )
    except ValueError as error:
        parser.error(str(error))
    coins = list(dict.fromkeys(pair.split("/")[0] for pair in args.pairs))
    try:
        until = pd.Timestamp(args.until, tz="UTC") if args.until else None
        markets = {
            coin: read_market(args.datadir.resolve(), coin, complete_days=True, until=until)
            for coin in coins
        }
        if until and any(m.candles.date.iloc[-1] + STEP != until for m in markets.values()):
            raise ValueError("Requested UTC end not covered by all markets")
        report = study(
            markets, list(dict.fromkeys(args.timeframes)), args.train_days, args.test_days, options
        )
    except (FileNotFoundError, ValueError, KeyError) as error:
        parser.error(f"{error}. Check scripts/download_swing_data.py --pairs {' '.join(coins)}")
    print(f"Reports: {save(report, args.output)}.{{json,csv}}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
