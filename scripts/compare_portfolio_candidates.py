"""Offline comparison of predeclared risk and strategy configurations."""

import argparse
import json
import os
import sys
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd


if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.batch_swing_study import REPORTS, windows
from scripts.swing_study.history import STEP, read_market
from scripts.swing_study.inputs import PROJECT, contract


COINS = ("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "LINK", "LTC", "AVAX")
DATA = PROJECT / "user_data/data/swing-v2"
END = "2026-12-21"
RISKS = (0.005, 0.0075, 0.01)
CONFIGS = {
    "reversal_15m": (("reversal", "15m"),),
    "reversal_1h": (("reversal", "1h"),),
    "trend_15m": (("trend", "15m"),),
    "trend_1h": (("trend", "1h"),),
    "dual_15m": (("reversal", "15m"), ("trend", "15m")),
    "dual_1h": (("reversal", "1h"), ("trend", "1h")),
}
TIERS = ("maker", "mixed", "taker")
PARAM_FIELDS = ("stop_mult", "tp_r", "trail_mult", "slope")


def variants(amount):
    yield "base", None, 1.0
    for field in (*PARAM_FIELDS, "trend_scale"):
        for factor in (1 - amount, 1 + amount):
            yield f"{field}_{factor:.2f}", field, factor


def applicable(field, engines):
    names = {name for name, _ in engines}
    return (field != "trend_scale" or "trend" in names) and (
        field != "slope" or "reversal" in names
    )


def signal_factor(engine, field, factor):
    return factor if (engine, field) in {("reversal", "slope"), ("trend", "trend_scale")} else 1.0


def fold_metrics(curve, trades, periods, account_metrics):
    result = []
    for i, (_, split, right) in enumerate(periods, 1):
        rows = [
            r for r in trades if int(split.timestamp()) <= r["exit_time"] < int(right.timestamp())
        ]
        segment = curve.loc[split:right]
        details = (
            account_metrics(rows, segment)
            if segment.iloc[0] > 0
            else {"status": "NON_POSITIVE_START_EQUITY"}
        )
        result.append({"fold": i, "from": split.isoformat(), "until": right.isoformat(), **details})
    return result


def metrics_only(run, periods, account_metrics, attribution):
    m = account_metrics(run["trades"], run["equity"])
    for name, field in (("by_pair", "pair"), ("by_regime", "vol_bucket"), ("by_engine", "engine")):
        m[name] = attribution(run["trades"], field)
    m["folds"] = fold_metrics(run["equity"], run["trades"], periods, account_metrics)
    m["costs"] = {
        k: sum(float(row.get(k, 0)) for row in run["trades"])
        for k in ("gross", "funding", "fees", "slippage", "net")
    }
    return m


def json_scalar(value):
    if isinstance(value, np.generic):
        return value.item()
    raise TypeError(f"Unsupported JSON value: {type(value).__name__}")


def write_json(path, obj):
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, allow_nan=False, default=json_scalar)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    temporary.replace(path)


def fmt(v, pct=False):
    return "N/A" if v is None else f"{v:.2%}" if pct else f"{v:.3f}"


def write_summary(folder, report):
    lines = [
        "# Quantitative candidates: fixed models, historical OOS",
        "",
        f"{report['oos_from']} to {report['oos_until']} UTC, {report['fold_count']} folds.",
        "Predetermined scenarios; no fitting using test-fold outcomes.",
        "Selecting among historical candidates is exploratory; independent future holdout needed.",
        "Maker fills are candle models; no live execution, order-book or liquidation simulation.",
        "",
        "| Model | Risk | Tier | Trades | Return | CAGR | MaxDD | Calmar | PF | Sharpe | Gate |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for name, entry in report["candidates"].items():
        for tier, r in entry["tiers"].items():
            vals = [
                fmt(r.get(k), pct)
                for k, pct in (
                    ("net_return", True),
                    ("cagr", True),
                    ("max_drawdown", True),
                    ("calmar", False),
                    ("profit_factor", False),
                    ("sharpe", False),
                )
            ]
            gate = "PASS" if entry["promotion"]["passed"] else "FAIL"
            lines.append(
                f"|{name}|{entry['risk']:.2%}|{tier}|{r['trades']}|" + "|".join(vals) + f"|{gate}|"
            )
    for name, entry in report["candidates"].items():
        failed = ", ".join(k for k, v in entry["promotion"]["checks"].items() if not v)
        lines.extend(
            [
                "",
                f"## {name}",
                f"Failed checks: {failed}",
                "",
                "| Perturbation / cost | Return | Calmar | MaxDD |",
                "|---|---:|---:|---:|",
            ]
        )
        for key, tiers in entry["sensitivity_all"].items():
            for tier, r in tiers.items():
                lines.append(
                    f"|{key}/{tier}|{fmt(r.get('net_return'), True)}|"
                    f"{fmt(r.get('calmar'))}|{fmt(r.get('max_drawdown'), True)}|"
                )
    (folder / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def record_run(folder, entry, name, tier, label, run, stats):
    if label == "base":
        entry["tiers"][tier] = stats
        run["equity"].rename("equity").to_frame().reset_index().to_feather(
            folder / f"{name}_{tier}_equity.feather"
        )
        write_json(folder / f"{name}_{tier}_trades.json", run["trades"])
    else:
        entry["sensitivity_all"].setdefault(label, {})[tier] = stats
        if tier == "mixed":
            entry["sensitivity"][label] = stats


def candidate_gate(entry):
    from scripts.swing_study.metrics import promotion_checks

    tiers, stress = entry["tiers"], entry["sensitivity_all"]
    checks = promotion_checks(
        tiers,
        entry["sensitivity"].values(),
        stress_all=(r for ts in stress.values() for r in ts.values()),
    )
    checks["all_stress_tiers_complete"] = bool(stress) and all(
        set(ts) == set(TIERS) for ts in stress.values()
    )
    checks["all_stress_tiers_positive"] = bool(stress) and all(
        v["net_return"] > 0 for ts in stress.values() for v in ts.values()
    )
    checks["each_stress_keeps_half_tier_calmar"] = bool(stress) and all(
        tiers[tier]["calmar"] is not None
        and tiers[tier]["calmar"] > 0
        and val["calmar"] is not None
        and val["calmar"] >= tiers[tier]["calmar"] / 2
        for ts in stress.values()
        for tier, val in ts.items()
    )
    return {"passed": all(checks.values()), "checks": checks}


def study(args):
    from freqtrade.strategy.swing_candidates import (
        CandidateParams,
        prepare_reversal,
        replay_candidates,
    )
    from freqtrade.strategy.trend_breakout import prepare_trend
    from scripts.swing_study.metrics import account_metrics, attribution

    until = pd.Timestamp(args.until, tz="UTC")
    markets = {
        contract(c): read_market(args.datadir, c, complete_days=True, until=until)
        for c in args.coins
    }
    start = max(m.candles.date.iloc[0] for m in markets.values())
    end = min(m.candles.date.iloc[-1] + STEP for m in markets.values())
    periods = windows(start, end, args.train_days, args.test_days)
    if len(periods) < 6 or periods[-1][2] != until:
        raise ValueError("Require six complete OOS folds and identical exclusive end")
    left, right = periods[0][1], periods[-1][2]
    folder = args.output / datetime.now(UTC).strftime("portfolio_%Y%m%dT%H%M%S%fZ")
    folder.mkdir(parents=True)
    base = CandidateParams()
    report = {
        "status": "RUNNING",
        "coins": list(markets),
        "data_from": start.isoformat(),
        "oos_from": left.isoformat(),
        "oos_until": right.isoformat(),
        "fold_count": len(periods),
        "train_days": args.train_days,
        "test_days": args.test_days,
        "sensitivity": args.sensitivity,
        "models": {k: CONFIGS[k] for k in args.models},
        "risks": args.risks,
        "parameters": asdict(base),
        "candidates": {},
    }
    write_json(folder / "manifest.json", report)
    print(f"REPORT={folder}", flush=True)
    prepared = {}
    completed = 0
    receipts = folder / "receipts"
    receipts.mkdir()
    for label, field, factor in variants(args.sensitivity):
        params = (
            replace(base, **{field: getattr(base, field) * factor})
            if field in PARAM_FIELDS
            else base
        )
        for model in args.models:
            engines = CONFIGS[model]
            if not applicable(field, engines):
                continue
            for engine, tf in engines:
                key = (engine, tf, signal_factor(engine, field, factor))
                if key not in prepared:
                    prepared[key] = [
                        prepare_reversal(m, pair, tf, params)
                        if engine == "reversal"
                        else prepare_trend(m, pair, tf, trend_scale=key[2])
                        for pair, m in markets.items()
                    ]
            signals = [
                r for e, tf in engines for r in prepared[e, tf, signal_factor(e, field, factor)]
            ]
            weights = {e: 1 / len(engines) for e, _ in engines}
            for tier in TIERS:
                unit_cache = {}
                for risk in args.risks:
                    name = f"{model}_{risk:.4f}"
                    entry = report["candidates"].setdefault(
                        name, {"risk": risk, "tiers": {}, "sensitivity": {}, "sensitivity_all": {}}
                    )
                    run = replay_candidates(
                        signals,
                        int(left.timestamp()),
                        int(right.timestamp()),
                        tier,
                        risk_pct=risk,
                        engine_weights=weights,
                        params=params,
                        wallet=1000,
                        unit_cache=unit_cache,
                    )
                    stats = metrics_only(run, periods, account_metrics, attribution)
                    record_run(folder, entry, name, tier, label, run, stats)
                    print(name, tier, label, stats["trades"], stats["net_return"], flush=True)
                    write_json(receipts / f"{name}_{tier}_{label}.json", stats)
                    completed += 1
                    write_json(
                        folder / "progress.json",
                        {
                            "status": "RUNNING",
                            "completed": completed,
                            "last": f"{name}/{tier}/{label}",
                        },
                    )
        prepared = {k: v for k, v in prepared.items() if k[2] == 1.0}
    for entry in report["candidates"].values():
        entry["promotion"] = candidate_gate(entry)
    report["status"] = "COMPLETE"
    write_json(folder / "summary.json", report)
    write_summary(folder, report)
    print(f"COMPLETE={folder}", flush=True)
    return folder


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--datadir", type=Path, default=DATA)
    parser.add_argument("--output", type=Path, default=REPORTS)
    parser.add_argument("--coins", nargs="+", default=COINS)
    parser.add_argument("--until", default=END)
    parser.add_argument("--train-days", type=int, default=45)
    parser.add_argument("--test-days", type=int, default=15)
    parser.add_argument("--sensitivity", type=float, default=0.15)
    parser.add_argument("--models", nargs="+", choices=CONFIGS, default=tuple(CONFIGS))
    parser.add_argument("--risks", type=float, nargs="+", default=RISKS)
    args = parser.parse_args(argv)
    if not 0 < args.sensitivity < 1 or any(not 0 < x <= 0.01 for x in args.risks):
        parser.error("Invalid sensitivity or risk")
    if min(args.train_days, args.test_days) <= 0:
        parser.error("Require positive fold durations")
    study(args)


if __name__ == "__main__":
    main()
