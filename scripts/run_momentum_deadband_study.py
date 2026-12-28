"""Offline single-factor study: rebalance deadband & carry-adjusted momentum.

Reads the frozen local `user_data/data/v1_22` 10-coin dataset (2022-2026) and
writes markdown/JSON reports under ignored `user_data/study_reports/opt_1_2/`.
Never touches live configs, locked v1.22/v1.23 source files, or exchange keys.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd


PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from freqtrade.strategy.cs_momentum import DEFAULT_PARAMS, prepare_momentum, replay_momentum  # noqa: E402
from freqtrade.strategy.cs_momentum_deadband import (  # noqa: E402
    DeadbandParams,
    prepare_carry_momentum,
    replay_momentum_deadband,
)
from scripts.download_multi_year_data import load_market  # noqa: E402
from scripts.swing_study.metrics import account_metrics  # noqa: E402
from scripts.swing_study.regime_eval import COINS, END, SEGMENTS, START  # noqa: E402


DEFAULT_DATA = PROJECT / "user_data/data/v1_22"
DEFAULT_OUT = PROJECT / "user_data/study_reports/opt_1_2"
BANDS = (0.0, 0.10, 0.20, 0.30, 0.40)
CARRY_EXPERIMENTS = ((14, 0.5), (14, 1.0), (14, 1.5))


def _segment_summary(run: dict) -> dict:
    equity = run["equity"]
    trades = run["trades"]
    peak = equity.cummax()
    out = {}
    for seg_name, (left, right) in SEGMENTS.items():
        sliced_nav = equity.loc[(equity.index >= left) & (equity.index <= right)]
        lo_s, hi_s = int(left.timestamp()), int(right.timestamp())
        seg_trades = [t for t in trades if lo_s <= t["exit_time"] < hi_s]
        metrics = account_metrics(seg_trades, sliced_nav)
        carried_dd = float((1.0 - sliced_nav / peak.loc[sliced_nav.index]).max())
        metrics["carried_drawdown"] = carried_dd
        metrics["gross"] = float(sum(t["gross"] for t in seg_trades))
        metrics["fees"] = float(sum(t["fees"] for t in seg_trades))
        metrics["slippage"] = float(sum(t["slippage"] for t in seg_trades))
        metrics["funding"] = float(sum(t["funding"] for t in seg_trades))
        metrics["friction"] = metrics["fees"] + metrics["slippage"]
        out[seg_name] = metrics
    full = account_metrics(trades, equity)
    full["gross"] = float(sum(t["gross"] for t in trades))
    full["fees"] = float(sum(t["fees"] for t in trades))
    full["slippage"] = float(sum(t["slippage"] for t in trades))
    full["funding"] = float(sum(t["funding"] for t in trades))
    full["friction"] = full["fees"] + full["slippage"]
    diag = run["diagnostics"]
    full["fills"] = int(diag["fills"])
    full["turnover_usdt"] = float(diag["turnover_usdt"])
    full["fill_breakdown"] = diag.get("fill_breakdown", {})
    out["Full"] = full
    return out


def _fmt_pct(val: float | None) -> str:
    return "—" if val is None or not np.isfinite(val) else f"{val * 100:+.2f}%"


def _fmt_num(val: float | None, digits: int = 2) -> str:
    return "—" if val is None or not np.isfinite(val) else f"{val:.{digits}f}"


def _render_markdown(results: list[dict], check_note: str) -> str:
    lines = [
        "# 实验 1：动量轮动降摩擦研究（调仓死区与 Carry 修正）",
        "",
        "- 数据：本地冻结 `user_data/data/v1_22`（10 币，UTC `2022-01-01` → `2026-12-21`）。",
        "- 成本：全额市价 Taker（单边手续费 `0.05%` + 滑点 `0.06%`），与 `v1.22` 完全同口径。",
        f"- 基线一致性校验：{check_note}",
        "- 注意：2022–2026 历史已被 `v1.21–v1.23` 多次研究，本实验用于机制归因（诊断假设），不构成全新盲测晋级依据。",
        "",
        "## 全期与分段结果（单变量对照）",
        "",
        "| 策略 | 杠杆 | 实验 | 全期净收益 | 全期DD | 全期Calmar | PF | Dev | Fresh | Sealed | 总成交数 | resize数 | 跳过微调 | 换手(USDT) | 摩擦(USDT) | 资金费(USDT) | 毛利(USDT) |",
        "| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for item in results:
        s = item["segments"]
        full = s["Full"]
        fb = full["fill_breakdown"]
        lines.append(
            f"| {item['variant']} | {item['leverage']:g} | {item['label']} | "
            f"{_fmt_pct(full['net_return'])} | {_fmt_pct(full['max_drawdown'])} | "
            f"{_fmt_num(full['calmar'], 3)} | {_fmt_num(full['profit_factor'], 3)} | "
            f"{_fmt_pct(s['Dev']['net_return'])} | {_fmt_pct(s['Fresh']['net_return'])} | "
            f"{_fmt_pct(s['Sealed']['net_return'])} | {full['fills']} | "
            f"{fb.get('rebalance_resize', 0)} | {fb.get('rebalance_skipped_in_band', 0)} | "
            f"{full['turnover_usdt']:,.0f} | {full['friction']:.2f} | "
            f"{full['funding']:+.2f} | {full['gross']:+.2f} |"
        )
    lines.extend(["", "## 相对于各组基线（band=0, carry=0）的变化", ""])
    lines.append("| 策略 | 杠杆 | 实验 | 全期净收益差 | DD差 | 摩擦变化 | resize降幅 |")
    lines.append("| --- | ---: | --- | ---: | ---: | ---: | ---: |")
    bases = {
        (r["variant"], r["leverage"]): r
        for r in results
        if r["label"] == "baseline(band=0)"
    }
    for item in results:
        if item["label"] == "baseline(band=0)":
            continue
        base = bases[(item["variant"], item["leverage"])]
        f, b = item["segments"]["Full"], base["segments"]["Full"]
        b_res = b["fill_breakdown"].get("rebalance_resize", 0)
        f_res = f["fill_breakdown"].get("rebalance_resize", 0)
        drop = f"{(1 - f_res / b_res) * 100:.1f}%" if b_res else "—"
        lines.append(
            f"| {item['variant']} | {item['leverage']:g} | {item['label']} | "
            f"{(f['net_return'] - b['net_return']) * 100:+.2f} pp | "
            f"{(f['max_drawdown'] - b['max_drawdown']) * 100:+.2f} pp | "
            f"{f['friction'] - b['friction']:+.2f} U | {drop} |"
        )
    return "\n".join(lines) + "\n"


def run_study(datadir: Path, outdir: Path, variants: tuple[str, ...], leverages: tuple[float, ...]) -> dict:
    markets = {c: load_market(c, datadir, until=END) for c in COINS}
    base_panel = prepare_momentum(markets, params=DEFAULT_PARAMS)
    carry_panels = {
        (days, weight): prepare_carry_momentum(
            markets, params=DEFAULT_PARAMS, carry_days=days, carry_weight=weight
        )
        for days, weight in CARRY_EXPERIMENTS
    }
    lo, hi = int(START.timestamp()), int(END.timestamp())

    results: list[dict] = []
    verified_pairs = 0
    for variant in variants:
        for lev in leverages:
            ref = replay_momentum(base_panel, lo, hi, "taker", variant=variant, leverage=lev)
            for band in BANDS:
                cfg = DeadbandParams(rebalance_band=band)
                run = replay_momentum_deadband(
                    base_panel, lo, hi, "taker", variant=variant, leverage=lev, deadband=cfg
                )
                if band == 0.0:
                    if not np.isclose(
                        run["equity"].iloc[-1], ref["equity"].iloc[-1], rtol=1e-10, atol=1e-7
                    ):
                        raise RuntimeError(f"Baseline mismatch for {variant}:{lev}")
                    if run["diagnostics"]["fills"] != ref["diagnostics"]["fills"]:
                        raise RuntimeError(f"Fill count mismatch for {variant}:{lev}")
                    verified_pairs += 1
                results.append(
                    {
                        "variant": variant,
                        "leverage": lev,
                        "label": "baseline(band=0)" if band == 0.0 else f"band={band:.2f}",
                        "rebalance_band": band,
                        "carry_days": 0,
                        "carry_weight": 0.0,
                        "segments": _segment_summary(run),
                    }
                )
            for (days, weight), panel in carry_panels.items():
                cfg = DeadbandParams(rebalance_band=0.0, carry_days=days, carry_weight=weight)
                run = replay_momentum_deadband(
                    panel, lo, hi, "taker", variant=variant, leverage=lev, deadband=cfg
                )
                results.append(
                    {
                        "variant": variant,
                        "leverage": lev,
                        "label": f"carry({days}d,w={weight:g})",
                        "rebalance_band": 0.0,
                        "carry_days": days,
                        "carry_weight": weight,
                        "segments": _segment_summary(run),
                    }
                )

    note = f"{verified_pairs}/{len(variants) * len(leverages)} 组基线与原版 cs_momentum 净值及成交数位级一致"
    outdir.mkdir(parents=True, exist_ok=True)
    md = _render_markdown(results, note)
    (outdir / "momentum_deadband_report.md").write_text(md, encoding="utf-8")
    payload = {"note": note, "results": results}
    (outdir / "momentum_deadband_report.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--datadir", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT)
    parser.add_argument(
        "--variants",
        nargs="+",
        default=["cs_regime_4h_1d_flat", "cs_regime_4h_1d_neutral", "cs_neutral_1d"],
    )
    parser.add_argument("--leverages", nargs="+", type=float, default=[1.0, 1.5])
    args = parser.parse_args(argv)
    payload = run_study(args.datadir, args.output, tuple(args.variants), tuple(args.leverages))
    print(f"Done: {payload['note']} -> {args.output / 'momentum_deadband_report.md'}")


if __name__ == "__main__":
    main()
