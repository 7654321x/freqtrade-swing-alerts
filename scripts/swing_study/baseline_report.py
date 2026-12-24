"""Private walk-forward baseline reporting. Frozen rules, continuous OOS account."""

import json
from bisect import bisect_left
from datetime import UTC, datetime

from scripts.batch_swing_study import windows
from scripts.swing_study.baseline import baseline_account, prepare_all
from scripts.swing_study.five_minute import COSTS
from scripts.swing_study.history import STEP
from scripts.swing_study.metrics import account_metrics, attribution, promotion_checks


def _save(path, value):
    path.write_text(
        json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8"
    )


def _fmt(v):
    return "n/a" if v is None else f"{v:.4f}"


def _center_ledger(folder, key, tier, rows, curve, folds):
    exits = [r["exit_time"] for r in rows]
    receipt = []
    for _, a, b in folds:
        x = bisect_left(exits, int(a.timestamp()))
        y = bisect_left(exits, int(b.timestamp()))
        # The fold earns marked equity change, not necessarily realized P&L.
        receipt.append(
            dict(
                start=a.isoformat(),
                end=b.isoformat(),
                opened_equity=float(curve[a]),
                closed_equity=float(curve[b]),
                net_return=float(curve[b] / curve[a] - 1),
                closed_trades=y - x,
            )
        )
    curve.rename("equity").to_csv(folder / f"{key}_{tier}_equity.csv.gz")
    _save(folder / f"{key}_{tier}_trades.json", rows)
    return receipt


def _stress_checks(variants):
    reference = {tier: v["metrics"] for tier, v in variants["base"].items()}
    stress = [v for k, v in variants.items() if k != "base"]
    return {
        "all_cost_stress_positive": bool(stress)
        and all(v[t]["metrics"]["net_return"] > 0 for t in reference for v in stress),
        "all_cost_stress_half_base_calmar": bool(stress)
        and all(
            reference[t]["calmar"] is not None
            and v[t]["metrics"]["calmar"] is not None
            and v[t]["metrics"]["calmar"] >= reference[t]["calmar"] / 2
            for t in reference
            for v in stress
        ),
    }


def write_baselines(markets, train_days, test_days, sensitivity, output):
    if not 0 < sensitivity < 1:
        raise ValueError("Sensitivity must be between 0 and 1")
    start = max(m.candles.date.iat[0] for m in markets.values())
    end = min(m.candles.date.iat[-1] + STEP for m in markets.values())
    folds = windows(start, end, train_days, test_days)
    if len(folds) < 6:
        raise ValueError("Require at least 6 complete OOS windows")
    left = folds[0][1]
    end = folds[-1][2]
    folder = output / datetime.now(UTC).strftime("baseline_%Y%m%dT%H%M%S%fZ")
    folder.mkdir(parents=True, exist_ok=False)
    split_dates = [
        {"train_start": tr.isoformat(), "test_start": a.isoformat(), "test_end": b.isoformat()}
        for tr, a, b in folds
    ]
    report = dict(
        universe=list(markets),
        start=start.isoformat(),
        oos_start=left.isoformat(),
        end=end.isoformat(),
        train_days=train_days,
        test_days=test_days,
        folds=split_dates,
        perturbation=sensitivity,
        marking=(
            "5m contract close including open P&L, entry fees and historical settlements; "
            "not tick/intrabar drawdown"
        ),
        policy=(
            "Frozen rules (training for warmup only); no fitting or per-fold reset/purge. "
            "Previously inspected history is not a pristine holdout."
        ),
        funding=(
            "Signed actual rate x historical settlement mark x held size. Excludes simultaneous "
            "fresh entry, includes a previously held position exiting at settlement."
        ),
        sizing=(
            "fixed: 150 USDT; fractional: 15% current close-marked NAV at entry (hypothetical). "
            "Each independently starts with 1000 USDT."
        ),
        baseline_4h=(
            "Exact deep follow and opposite rules; default 3% stop / 6% ROI / 24h exit, "
            "5m OHLC fill proxy. No MA/slope parameter (N/A)."
        ),
        rules=(
            "Right-edge entries without a full max holding horizon before the terminal UTC date "
            "excluded, identical policy across internal folds; private historical simulation, "
            "no orders."
        ),
        results={},
    )
    lines = [
        "# OOS baseline study: frozen 5m and 4h rules",
        "",
        f"{left.isoformat()} to {end.isoformat()} (exclusive), "
        f"{len(folds)} contiguous test folds, {len(markets)} markets.",
        "",
        report["policy"],
        "",
        report["sizing"],
        "",
        report["marking"],
        "",
        "All ratios are decimals, not percent. Funding uses historical settlements, "
        "costs are model assumptions.",
        "",
        "|strategy / sizing|variation|cost|trades|end USDT|net|CAGR|MaxDD|Calmar|"
        "Sharpe|PF|payoff|win|",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for strategy in ("5m", "4h"):
        for slope in [1, 1 - sensitivity, 1 + sensitivity] if strategy == "5m" else [1]:
            prepared = prepare_all(markets, strategy, slope)
            specs = [("base", 1, 1)]
            if slope != 1:
                specs = [(f"slope_{slope:g}", 1, 1)]
            else:
                for n in (1 - sensitivity, 1 + sensitivity):
                    specs.extend([(f"stop_{n:g}", n, 1), (f"target_{n:g}", 1, n)])
            for name, stop, target in specs:
                for sizing in ("fixed", "fractional"):
                    key = f"{strategy}_{sizing}"
                    variants = report["results"].setdefault(key, {})
                    variants[name] = {}
                    for tier in COSTS:
                        rows, curve, skipped = baseline_account(
                            prepared, strategy, left, end, tier, sizing, stop=stop, target=target
                        )
                        m = account_metrics(rows, curve)
                        tier_result = {
                            "metrics": m,
                            "by_pair": attribution(rows, "pair"),
                            "by_regime": attribution(rows, "vol_bucket"),
                            "skipped": skipped,
                        }
                        if name == "base":
                            tier_result["folds"] = _center_ledger(
                                folder, key, tier, rows, curve, folds
                            )
                        variants[name][tier] = tier_result
                        fields = [
                            "final_equity",
                            "net_return",
                            "cagr",
                            "max_drawdown",
                            "calmar",
                            "sharpe",
                            "profit_factor",
                            "payoff",
                            "win_rate",
                        ]
                        lines.append(
                            f"|{key}|{name}|{tier}|{m['trades']}|"
                            + "|".join(_fmt(m[k]) for k in fields)
                            + "|"
                        )
                print(f"{strategy} {name} complete", flush=True)
        for sizing in ("fixed", "fractional"):
            variants = report["results"][f"{strategy}_{sizing}"]
            checks = promotion_checks(
                {k: v["metrics"] for k, v in variants["base"].items()},
                [t["mixed"]["metrics"] for n, t in variants.items() if n != "base"],
                stress_all=[
                    v["metrics"] for n, t in variants.items() if n != "base" for v in t.values()
                ],
            )
            checks.update(_stress_checks(variants))
            report.setdefault("gates", {})[f"{strategy}_{sizing}"] = {
                "passed": all(checks.values()),
                "checks": checks,
            }
        _save(folder / "baseline.json", report)
    lines += [
        "",
        "## Gates",
        "",
        *[f"- {k}: {v}" for k, v in report["gates"].items()],
        "",
        "Data, fees and 5m fill/mark assumptions are not a guarantee of live execution "
        "or future results.",
    ]
    (folder / "baseline.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder
