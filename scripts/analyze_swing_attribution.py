"""Attribute realized losses from selected out-of-sample trades. No account access."""

import argparse
import csv
import json
from collections import defaultdict
from math import fsum, isfinite
from pathlib import Path


DIMENSIONS = {
    "exit_reason": "出场原因",
    "pattern_side": "形态与方向",
    "pair": "合约",
    "vol_bucket": "入场波动率",
}
LABELS = {
    "stop": "止损",
    "target": "止盈",
    "timeout": "持有到期",
    "time_24h": "24 小时到期",
    "time_4h": "4 小时到期",
    "opposite_deep": "反向信号",
    "breakeven": "保本止损",
    "low": "低",
    "medium": "中",
    "high": "高",
    "unknown": "未知",
}


def normalize(rows):
    if not isinstance(rows, list):
        raise ValueError("Expected a list of individual trades")
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError(f"Trade {i} must be an object")
        sample = str(row.get("sample", "oos")).lower()
        if sample in {"train", "training", "validation", "in_sample", "is"}:
            continue
        if sample not in {"test", "oos", "out_of_sample", "out-of-sample"}:
            raise ValueError(f"Trade {i} has an unknown sample designation")
        if "n" in row and "exit_time" not in row:
            raise ValueError("Summary rows cannot be attributed. Rerun batch_swing_study.py.")
        raw = row.get("net", row.get("net_return", row.get("profit_abs")))
        try:
            value = float(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Missing or invalid net P&L in trade {i}") from exc
        if not isfinite(value) or isinstance(raw, bool):
            raise ValueError(f"Invalid net P&L in trade {i}")
        side = row.get("side") or "unknown"
        if "is_short" in row:
            side = "short" if str(row["is_short"]).lower() in {"1", "true"} else "long"
        yield {
            "net": value,
            "exit_reason": row.get("exit_reason") or row.get("reason") or "unknown",
            "pattern_side": f"{row.get('pattern') or 'unknown'}/{side}",
            "pair": row.get("pair") or row.get("coin") or "unknown",
            "vol_bucket": row.get("vol_bucket") or "unknown",
            "timeframe": row.get("timeframe") or "unknown",
        }


def load_trades(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        if path.suffix.lower() == ".csv":
            reader = csv.DictReader(stream)
            if not set(reader.fieldnames or []) & {"net", "net_return", "profit_abs"}:
                raise ValueError("Expected a trade CSV with net, net_return or profit_abs")
            return list(reader)
        data = json.load(stream)
    if isinstance(data, dict):
        if "oos_trades" not in data and "trades" not in data:
            raise ValueError("No trade details. Rerun batch_swing_study.py to export oos_trades.")
        return data.get("oos_trades", data.get("trades"))
    return data


def metrics(key, values, all_losses):
    gross_profit = fsum(v for v in values if v > 0)
    gross_loss = fsum(-v for v in values if v < 0)
    n = len(values)
    return {
        "key": key,
        "count": n,
        "win_rate": 100 * sum(v > 0 for v in values) / n if n else 0,
        "mean_net": fsum(values) / n if n else 0,
        "net_return": fsum(values),
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "profit_factor": gross_profit / gross_loss if gross_loss else None,
        "loss_share_pct": 100 * gross_loss / all_losses if all_losses else 0,
    }


def analyze(rows, timeframe=None):
    trades = [t for t in normalize(rows) if not timeframe or t["timeframe"] == timeframe]
    values = [t["net"] for t in trades]
    losses = fsum(-v for v in values if v < 0)

    def group(fields):
        groups = defaultdict(list)
        for t in trades:
            groups[tuple(str(t[k]) for k in fields)].append(t["net"])
        slices = [metrics(" · ".join(key), pnl, losses) for key, pnl in groups.items()]
        return sorted(slices, key=lambda r: (-r["gross_loss"], r["key"]))

    # Intersections are mutually exclusive. Ranking marginals would count one loss four times.
    scenarios = group(["timeframe", *DIMENSIONS])
    return {
        "timeframe": timeframe or "all",
        "overall": metrics("all", values, losses),
        "top_3": [row for row in scenarios if row["gross_loss"] > 0][:3],
        "sections": {key: group([key]) for key in DIMENSIONS},
    }


def render_markdown(report, source):
    total = report["overall"]
    lines = [
        "# 样本外亏损归因",
        "",
        f"来源 `{source}` · {report['timeframe']} · 共 {total['count']} 笔 · "
        f"净收益 {total['net_return']:+.2f} USDT · 亏损合计 {total['gross_loss']:.2f} USDT",
        "",
        "## 亏损贡献最大的三个场景",
        "",
        "按周期、出场、形态与方向、合约、波动率的组合排序。各维度单独统计。请勿跨表相加。",
        "",
    ]

    def table(rows):
        if not rows:
            lines.extend(["没有亏损交易。" if total["count"] else "没有样本外交易。", ""])
            return
        lines.extend(
            [
                "| 切片 | 笔数 | 胜率 | 平均净收益 | 累计净收益 | 总亏损 | 利润因子 | 亏损占比 |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for r in rows:
            pf = "—" if r["profit_factor"] is None else f"{r['profit_factor']:.2f}"
            label = " · ".join(LABELS.get(x, x) for x in r["key"].split(" · "))
            label = label.replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| {label} | {r['count']} | {r['win_rate']:.2f}% | "
                f"{r['mean_net']:+.4f} | {r['net_return']:+.2f} | "
                f"{r['gross_loss']:.2f} | {pf} | {r['loss_share_pct']:.2f}% |"
            )
        lines.append("")

    table(report["top_3"])
    for key, title in DIMENSIONS.items():
        lines.extend([f"## {title}", ""])
        table(report["sections"][key])
    lines.append(
        "金额单位为 USDT。利润因子为总盈利除以总亏损绝对值。无亏损时记为 —。"
        "亏损占比按亏损交易的净损失绝对值计算。盈利交易不抵减该数值。"
    )
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--timeframe", choices=["5m", "15m", "1h", "4h", "1d"])
    args = parser.parse_args(argv)
    try:
        report = analyze(load_trades(args.input), args.timeframe)
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))
    folder = args.output_dir or args.input.parent
    folder.mkdir(parents=True, exist_ok=True)
    suffix = f"_{args.timeframe}" if args.timeframe else ""
    name = f"{args.input.stem}{suffix}_attribution"
    (folder / f"{name}.json").write_text(
        json.dumps(
            {"source": args.input.name, **report}, indent=2, ensure_ascii=False, allow_nan=False
        )
        + "\n",
        encoding="utf-8",
    )
    (folder / f"{name}.md").write_text(render_markdown(report, args.input.name), encoding="utf-8")
    print(f"Attribution: {folder / name}.{{json,md}} ({report['overall']['count']} trades)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
