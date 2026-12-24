"""Walk-forward study of the paper-only 1h/5m strategy under three execution costs."""

import argparse
import json
import sys
from dataclasses import asdict
from datetime import UTC, date, datetime
from math import fsum
from pathlib import Path

import pandas as pd


if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from freqtrade.strategy.swing_5m import (
    ARM_R,
    ATR_MULT,
    HORIZON,
    MAX_RISK,
    MIN_RISK,
    TARGET_R,
    Rules,
)
from scripts.analyze_swing_attribution import analyze, render_markdown
from scripts.batch_swing_study import REPORTS, windows
from scripts.swing_study.five_minute import (
    COSTS,
    MAX_OPEN,
    WALLET,
    eligible,
    portfolio,
    prepare_5m,
    stats,
)
from scripts.swing_study.history import STEP, read_market
from scripts.swing_study.inputs import DATA, contract, positive
from scripts.swing_study.replay import NOTIONAL


COINS = ("BTC", "ETH", "SOL", "BNB")
MIN_FOLDS = 6


def promotion(tiers):
    mixed = tiers["mixed"]
    summary = mixed["oos"]
    standard = {contract(c) for c in COINS}
    profits = mixed["by_pair"]
    positive_pairs = sum(profits.get(p, {}).get("net", 0) > 0 for p in standard)
    checks = {
        "at_least_120": summary["n"] >= 120,
        "return_and_payoff": (summary["net_drawdown"] or 0) >= 1.5
        and (summary["payoff"] or 0) >= 1.5,
        "positive_taker": tiers["taker"]["oos"]["net"] > 0,
        "three_of_four": set(profits) == standard and positive_pairs >= 3,
    }
    return {"passed": all(checks.values()), "checks": checks, "positive_pairs": positive_pairs}


def study(markets, train_days=45, test_days=15):
    start = max(m.candles.date.iloc[0] for m in markets.values())
    end = min(m.candles.date.iloc[-1] + STEP for m in markets.values())
    periods = windows(start, end, train_days, test_days)
    if len(periods) < MIN_FOLDS:
        raise ValueError(f"Require at least {MIN_FOLDS} complete OOS windows")
    rules = Rules()
    paths, signals = {}, []
    for coin, market in markets.items():
        paths[contract(coin)], part = prepare_5m(market, coin, rules)
        signals.extend(part)
    # Stable priority for simultaneous signals follows the declared whitelist order.
    signals.sort(key=lambda signal: signal.entry_time)
    tiers = {}
    for tier, cost in COSTS.items():
        all_oos, folds = [], []
        for fold, (left, split, right) in enumerate(periods, 1):
            # The rules are specified up front. Training is diagnostic, never used
            # to re-tune the parameters on an already observed test set.
            train, _ = portfolio(eligible(signals, left, split), paths, cost, rules)
            test, skips = portfolio(eligible(signals, split, right), paths, cost, rules)
            folds.append(
                {
                    "fold": fold,
                    "train_from": left.isoformat(),
                    "test_from": split.isoformat(),
                    "test_until": right.isoformat(),
                    "train": stats(train),
                    "test": stats(test),
                    "skipped": skips,
                }
            )
            all_oos.extend(dict(row, fold=fold, sample="oos") for row in test)
        attribution = analyze(all_oos, "5m")
        tiers[tier] = {
            "fee_per_side": cost[0],
            "slippage_per_side": cost[1],
            "folds": folds,
            "oos": stats(all_oos),
            "positive_folds": sum(f["test"]["net"] > 0 for f in folds),
            "cost_breakdown": {
                k: fsum(r[k] for r in all_oos)
                for k in ("gross", "funding", "fees", "slippage", "net")
            },
            "by_pair": {p: stats([r for r in all_oos if r["pair"] == p]) for p in paths},
            "top_3": attribution["top_3"],
            "oos_trades": all_oos,
        }
    return {
        "strategy": "Swing5mPaper",
        "parameters": {
            "pairs": list(paths),
            "train_days": train_days,
            "test_days": test_days,
            "folds": len(periods),
            "from_utc": start.isoformat(),
            "oos_from_utc": periods[0][1].isoformat(),
            "until_utc": end.isoformat(),
            "wallet_per_fold": WALLET,
            "notional_usdt": NOTIONAL,
            "max_open": MAX_OPEN,
            "frozen": True,
            "funding": "historical",
            "rules": asdict(rules),
            "limit_valid_bars": 1,
            "atr_mult": ATR_MULT,
            "risk_bounds": [MIN_RISK, MAX_RISK],
            "breakeven_r": ARM_R,
            "target_r": TARGET_R,
            "horizon_bars": HORIZON,
            "environment": "closed 1h, ATR14 / median100 <= 1.45, percentile180 <= 0.80",
            "trend": "3-bar EMA50 change / hourly ATR, neutral within +/-0.25",
            "structure": "12 completed hours high/low",
        },
        "tiers": tiers,
        "promotion": promotion(tiers),
    }


def table(report):
    def fmt(value):
        return "—" if value is None else f"{value:.3f}"

    lines = [
        "| 成本档 | 笔数 | 胜率 % | 平均盈亏比 | PF | 净收益 | 最大回撤 | 净收益 / 回撤 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for tier, info in report["tiers"].items():
        r = info["oos"]
        fields = ["win_pct", "payoff", "profit_factor", "net", "drawdown", "net_drawdown"]
        lines.append(f"| {tier} | {r['n']} | " + " | ".join(fmt(r[k]) for k in fields) + " |")
    return "\n".join(lines)


def save(report, output):
    now = datetime.now(UTC)
    folder = output / now.strftime("swing5m_%Y%m%dT%H%M%S%fZ")
    folder.mkdir(parents=True, exist_ok=False)

    def write(name, data):
        (folder / name).write_text(
            json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8"
        )

    summary = {"run_utc": now.isoformat(), **report, "tiers": {}}
    params = report["parameters"]
    lines = [
        "# Swing5mPaper · 样本外成本对照",
        "",
        f"{params['oos_from_utc']} 至 {params['until_utc']} 之前 · {params['folds']} 轮",
        "",
        table(report),
        "",
        f"每轮以 {params['wallet_per_fold']:.0f} USDT 独立起仓。"
        f"每笔名义金额 {params['notional_usdt']:.0f} USDT。",
        "金额单位为 USDT。三档均计入历史资金费。Maker 仅为费用假设。",
        "表中金额为所有测试窗口的累计值。每轮重置模拟资金。",
        "最大回撤按已平仓净收益计算。零回撤或无可比盈亏时比值留空。",
        "",
        "## 模拟观察门槛",
        "",
    ]
    checks = {
        "at_least_120": "基准档至少 120 笔",
        "return_and_payoff": "基准档净收益回撤比和平均盈亏比均不低于 1.5",
        "positive_taker": "严苛档净收益为正",
        "three_of_four": "标准四币中至少三个基准净收益为正",
    }
    for key, passed in report["promotion"]["checks"].items():
        lines.append(f"- {checks[key]} · " + ("通过" if passed else "未通过"))
    lines.extend(
        ["", "**通过模拟观察门槛**" if report["promotion"]["passed"] else "**未通过模拟观察门槛**"]
    )
    for tier, info in report["tiers"].items():
        summary["tiers"][tier] = {k: v for k, v in info.items() if k != "oos_trades"}
        ledger = f"{tier}.json"
        write(ledger, {"run_utc": now.isoformat(), "parameters": params, "tier": tier, **info})
        diag = analyze(info["oos_trades"], "5m")
        write(f"{tier}_attribution.json", diag)
        (folder / f"{tier}_attribution.md").write_text(
            render_markdown(diag, ledger), encoding="utf-8"
        )
        lines.extend(
            ["", f"## {tier} · [逐笔记录]({ledger}) · [亏损归因]({tier}_attribution.md)", ""]
        )
        costs = info["cost_breakdown"]
        lines.extend(
            [
                f"单边费率 {info['fee_per_side']:.2%} · 单边滑点 {info['slippage_per_side']:.2%} · "
                f"盈利窗口 {info['positive_folds']} / {params['folds']}。",
                f"毛盈亏 {costs['gross']:+.2f} · 资金费收支 {costs['funding']:+.2f} · "
                f"手续费 {costs['fees']:.2f} · 滑点 {costs['slippage']:.2f}。",
                "",
            ]
        )
        for pair, r in info["by_pair"].items():
            lines.append(f"- {pair} · {r['n']} 笔 · {r['net']:+.2f} USDT")
        lines.extend(["", "前三个亏损场景按亏损绝对值排列。", ""])
        for row in info["top_3"]:
            lines.append(
                f"- {row['key']} · {row['count']} 笔 · 亏损占比 {row['loss_share_pct']:.2f}%"
            )
    write("summary.json", summary)
    (folder / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--datadir", type=Path, default=DATA)
    parser.add_argument("--output", type=Path, default=REPORTS)
    parser.add_argument("--pairs", nargs="+", type=contract, default=[contract(c) for c in COINS])
    parser.add_argument("--until", type=date.fromisoformat, help="Exclusive UTC end YYYY-MM-DD")
    parser.add_argument("--train-days", type=positive, default=45)
    parser.add_argument("--test-days", type=positive, default=15)
    parser.add_argument(
        "--compounding", action="store_true", help="Continuous 5m and 4h baseline accounts"
    )
    parser.add_argument(
        "--sensitivity", type=float, default=0.15, help="Perturb baseline parameters by 15 percent"
    )
    args = parser.parse_args(argv)
    coins = list(dict.fromkeys(p.split("/")[0] for p in args.pairs))
    until = pd.Timestamp(args.until, tz="UTC") if args.until else None
    try:
        markets = {
            coin: read_market(args.datadir.resolve(), coin, complete_days=True, until=until)
            for coin in coins
        }
        if until is not None and any(
            m.candles.date.iloc[-1] + STEP != until for m in markets.values()
        ):
            raise ValueError("Requested UTC end not covered by all markets")
        if args.compounding:
            from scripts.swing_study.baseline_report import write_baselines

            folder = write_baselines(
                markets, args.train_days, args.test_days, args.sensitivity, args.output
            )
            print("Reports:", folder)
            return 0
        report = study(markets, args.train_days, args.test_days)
    except (ValueError, FileNotFoundError, KeyError) as error:
        parser.error(str(error))
    folder = save(report, args.output)
    print(table(report))
    print("Paper gate:", report["promotion"])
    print("Reports:", folder)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
