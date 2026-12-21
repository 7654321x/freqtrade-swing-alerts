"""Run offline, or extend the locked study with --until YYYY-MM-DD (exclusive UTC)."""

import argparse
import json

import numpy as np
import pandas as pd

from freqtrade.strategy.swing_factors import FEATURES, probabilities
from scripts.swing_study.history import COINS, CORE, FRAMES, OUTPUT, START, samples
from scripts.swing_study.replay import performance, prepare, trades
from scripts.swing_study.selection import evaluate, fit, rule_mask, scan


def ready(runs):
    available = [run.events for run in runs if not run.events.empty]
    if not available:
        return pd.DataFrame()
    return pd.concat(available, ignore_index=True).dropna(subset=list(FEATURES))


def approved(stats, baseline):
    return bool(
        stats["n"] >= 30
        and stats["net_double_slip"] > 0
        and stats["net"] > baseline["net"]
        and stats["win_pct"] >= 50
        and (stats["payoff"] or 0) >= 2
    )


def score_direction(runs):
    train = ready([runs["train"][coin] for coin in CORE])
    model = fit(train)
    checks = {}
    for fold, markets in runs.items():
        if fold == "train":
            continue
        frame = ready([markets[coin] for coin in CORE])
        checks[fold] = evaluate(frame, model)
    allow = all(checks[fold]["passes"] for fold in ("validation", "test"))
    return model, checks, allow


def simulate(run, candidate, model):
    frame = run.events
    if frame.empty:
        return {
            "base": pd.DataFrame(),
            "trend": pd.DataFrame(),
            "grid": pd.DataFrame(),
            "model": pd.DataFrame(),
        }
    ready_mask = frame.regime.ne("unknown")
    baseline = trades(run, np.ones(len(frame), dtype=bool))
    trend = trades(run, frame.regime.isin(["down", "range"]).to_numpy())
    grid = (
        trades(run, rule_mask(frame, candidate[0]), candidate[1]) if candidate else pd.DataFrame()
    )
    if model and ready_mask.any():
        scores = np.full(len(frame), np.nan)
        scores[ready_mask] = probabilities(frame.loc[ready_mask], model)
        frame["p_down"] = scores
        selected = trades(run, scores >= 0.55)
    else:
        selected = pd.DataFrame()
    return {"base": baseline, "trend": trend, "grid": grid, "model": selected}


def reference(run, variants):
    frame = run.events
    return {
        **run.counts,
        "down": int(frame.down.sum()) if len(frame) else 0,
        "regimes": {
            reg: {"n": len(g), "down": int(g.down.sum())} for reg, g in frame.groupby("regime")
        }
        if len(frame)
        else {},
        "returns": {k: performance(variants[k]) for k in ("base", "trend")},
    }


def check_splits(audit):
    """Keep the pooled markets on the same side of each exclusive UTC boundary."""
    bounds = pd.DataFrame(audit).groupby("fold").agg({"from_utc": "min", "to_utc": "max"})
    for earlier, later in (("train", "validation"), ("validation", "test"), ("test", "forward")):
        if later in bounds.index and bounds.loc[earlier, "to_utc"] > bounds.loc[later, "from_utc"]:
            raise ValueError(f"Overlapping study dates: {earlier} and {later}")


def batch(end):
    books = {tf: {} for tf in FRAMES}
    audit = []
    for coin in COINS:
        for fold, market, start in samples(coin, end):
            print(coin, fold, len(market.candles), "candles", flush=True)
            for tf in FRAMES:
                run = prepare(market, coin, tf, fold, start)
                books[tf].setdefault(fold, {})[coin] = run
                audit.append(
                    {
                        "coin": coin,
                        "timeframe": tf,
                        "fold": fold,
                        "from_utc": start if start is not None else market.candles.date.iloc[0],
                        "to_utc": market.candles.date.iloc[-1] + pd.Timedelta("5min"),
                        **run.counts,
                    }
                )
    check_splits(audit)
    return books, audit


def collect(tf, runs, rule, model, section, signals, regimes, outcomes, summaries):
    for fold, markets in runs.items():
        pooled = {}
        for coin, run in markets.items():
            variants = simulate(run, rule, model if coin in CORE else None)
            identity = {"timeframe": tf, "coin": coin, "fold": fold}
            if not run.events.empty:
                signals.append(run.events)
                for regime, group in run.events.groupby("regime"):
                    regimes.append(
                        {
                            **identity,
                            "regime": regime,
                            "n": len(group),
                            "down_pct": group.down.mean() * 100,
                            "mean_return_pct": group.return_6_pct.mean(),
                        }
                    )
            if fold == "test":
                section["markets"][coin + "USDT"] = reference(run, variants)
            for variant, ledger in variants.items():
                if (variant == "model" and (not model or coin not in CORE)) or (
                    variant == "grid" and not rule
                ):
                    continue
                if not ledger.empty:
                    outcomes.append(ledger.assign(variant=variant))
                if coin in CORE:
                    pooled.setdefault(variant, []).append(ledger)
                summaries.append({**identity, "variant": variant, **performance(ledger)})
        for variant, ledgers in pooled.items():
            stats = performance(pd.concat(ledgers, ignore_index=True))
            summaries.append(
                {"timeframe": tf, "coin": "BTC+ETH", "fold": fold, "variant": variant, **stats}
            )


def analyze(end=None, save=False):
    books, audit = batch(end)
    summaries, grids, outcomes, signals, models, checks, regimes = [], [], [], [], {}, [], []
    report = {
        "version": 1,
        "features": FEATURES,
        "cutoff": int(START.timestamp()),
        "frames": {},
        "starts": {
            row["coin"] + "USDT": int(row["from_utc"].timestamp())
            for row in audit
            if row["fold"] == "test"
        },
    }
    for tf, runs in books.items():
        training = {coin: runs["train"][coin] for coin in CORE}
        grid, rule = scan(training)
        grids.append(grid.assign(timeframe=tf))
        model, quality, allow = score_direction(runs)
        models[tf] = {"parameters": model, "checks": quality, "allow": allow, "candidate": rule}
        checks.extend({"timeframe": tf, "fold": fold, **result} for fold, result in quality.items())
        section = {
            "model": model if allow else None,
            "markets": {},
            "status": "passed" if allow else "insufficient" if not model else "failed",
        }
        report["frames"][tf] = section
        collect(tf, runs, rule, model, section, signals, regimes, outcomes, summaries)
        print(tf, "training candidate", rule, "direction model", section["status"], flush=True)
    metrics = pd.DataFrame(summaries)
    pooled = metrics.loc[metrics.coin == "BTC+ETH"]
    for tf in FRAMES:
        records = pooled.loc[pooled.timeframe.eq(tf)].set_index(["fold", "variant"])
        for variant in ("trend", "grid", "model"):
            ok = all(
                (fold, variant) in records.index
                and approved(records.loc[(fold, variant)], records.loc[(fold, "base")])
                for fold in ("validation", "test")
            )
            if variant == "model":
                ok = ok and models[tf]["allow"]
            models[tf].setdefault("passed_trade_checks", {})[variant] = bool(ok)
    print(pooled.loc[pooled.fold.isin(["test", "forward"])].round(3).to_string(index=False))
    if save:
        OUTPUT.mkdir(parents=True, exist_ok=True)
        for name, table in {
            "audit": pd.DataFrame(audit),
            "summary": metrics,
            "grid": pd.concat(grids),
            "signals": pd.concat(signals),
            "trades": pd.concat(outcomes),
            "regimes": pd.DataFrame(regimes),
            "quality": pd.DataFrame(checks),
        }.items():
            table.to_csv(OUTPUT / (name + ".csv"), index=False)
        for key, value in (("models", {"features": FEATURES, "models": models}), ("panel", report)):
            path = OUTPUT / (key + ".json")
            tmp = path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8"
            )
            tmp.replace(path)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--save", action="store_true", help="Save research tables and read-only panel snapshot"
    )
    parser.add_argument(
        "--until", help="Also request Binance public bars until this UTC date, exclusive"
    )
    args = parser.parse_args()
    analyze(pd.Timestamp(args.until, tz="UTC") if args.until else None, args.save)
