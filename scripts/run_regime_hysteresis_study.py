"""Offline study: BTC regime hysteresis & confirmation-day smoothing for momentum rotation.

Tests strictly causal ways to reduce whipsaw `regime_exit` turnover in `cs_momentum`:
1. Consecutive-day confirmation (`regime_confirm_days` = 2, 3, 5).
2. Schmitt-trigger EMA50 buffer (`regime_buffer_pct` = 0.01, 0.02, 0.03).
3. Combined check with the previously consistent `rebalance_band=0.10`.
Outputs reports strictly under ignored `user_data/study_reports/opt_next/`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np


PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from freqtrade.strategy.cs_momentum import DEFAULT_PARAMS, prepare_momentum, replay_momentum  # noqa: E402
from freqtrade.strategy.cs_momentum_deadband import (  # noqa: E402
    DeadbandParams,
    apply_regime_hysteresis,
    replay_momentum_deadband,
)
from scripts.download_multi_year_data import load_market  # noqa: E402
from scripts.run_momentum_deadband_study import DEFAULT_DATA, _fmt_num, _fmt_pct, _segment_summary  # noqa: E402
from scripts.swing_study.regime_eval import COINS, END, START  # noqa: E402


DEFAULT_OUT = PROJECT / "user_data/study_reports/opt_next"


def _experiments() -> list[tuple[str, int, float, float]]:
    # (label, confirm_days, buffer_pct, rebalance_band)
    return [
        ("baseline", 1, 0.0, 0.0),
        ("confirm=2d", 2, 0.0, 0.0),
        ("confirm=3d", 3, 0.0, 0.0),
        ("confirm=5d", 5, 0.0, 0.0),
        ("buf=1%", 1, 0.01, 0.0),
        ("buf=2%", 1, 0.02, 0.0),
        ("buf=3%", 1, 0.03, 0.0),
        ("band=0.10+confirm=3d", 3, 0.0, 0.10),
        ("band=0.10+buf=2%", 1, 0.02, 0.10),
    ]


def _render_md(results: list[dict], check_note: str) -> str:
    lines = [
        "# 后续实验 2：动量轮动状态切换迟滞缓冲（压低 `regime_exit` 换手）",
        "",
        "- 数据：本地冻结 `user_data/data/v1_22`（10 币，UTC `2022-01-01` → `2026-12-21`）。",
        "- 成本：全额市价 Taker（单边 `0.05%` 费 + `0.06%` 滑点），与 `v1.22` 完全同口径。",
        f"- 基线一致性校验：{check_note}",
        "- 注意：2022–2026 历史已被 `v1.21–v1.23` 多次研究，本实验用于机制归因，不构成未来盲测晋级依据。",
        "",
        "## 全期与分段结果",
        "",
        "| 策略 | 杠杆 | 实验 | 状态切换数 | 全期净收益 | 全期DD | Calmar | PF | Dev | Fresh | Sealed | 总成交数 | 换腿/清仓数 | resize数 | 换手(USDT) | 摩擦(USDT) | 资金费(USDT) | 毛利(USDT) |",
        "| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for item in results:
        s = item["segments"]
        f = s["Full"]
        fb = f["fill_breakdown"]
        lines.append(
            f"| {item['variant']} | {item['leverage']:g} | {item['label']} | "
            f"{item['regime_switches']} | {_fmt_pct(f['net_return'])} | "
            f"{_fmt_pct(f['max_drawdown'])} | {_fmt_num(f['calmar'], 3)} | "
            f"{_fmt_num(f['profit_factor'], 3)} | {_fmt_pct(s['Dev']['net_return'])} | "
            f"{_fmt_pct(s['Fresh']['net_return'])} | {_fmt_pct(s['Sealed']['net_return'])} | "
            f"{f['fills']} | {fb.get('rebalance_exit', 0)} | {fb.get('rebalance_resize', 0)} | "
            f"{f['turnover_usdt']:,.0f} | {f['friction']:.2f} | {f['funding']:+.2f} | {f['gross']:+.2f} |"
        )
    lines.extend(["", "## 相对各组基线的变化", ""])
    lines.append("| 策略 | 杠杆 | 实验 | 切换降幅 | 换手降幅 | 摩擦差 | 全期净收益差 | DD差 |")
    lines.append("| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |")
    bases = {(r["variant"], r["leverage"]): r for r in results if r["label"] == "baseline"}
    for item in results:
        if item["label"] == "baseline":
            continue
        b = bases[(item["variant"], item["leverage"])]
        f, bf = item["segments"]["Full"], b["segments"]["Full"]
        sw_drop = (1 - item["regime_switches"] / b["regime_switches"]) * 100 if b["regime_switches"] else 0.0
        to_drop = (1 - f["turnover_usdt"] / bf["turnover_usdt"]) * 100 if bf["turnover_usdt"] else 0.0
        lines.append(
            f"| {item['variant']} | {item['leverage']:g} | {item['label']} | "
            f"{sw_drop:.1f}% | {to_drop:.1f}% | {f['friction'] - bf['friction']:+.2f} U | "
            f"{(f['net_return'] - bf['net_return']) * 100:+.2f} pp | "
            f"{(f['max_drawdown'] - bf['max_drawdown']) * 100:+.2f} pp |"
        )
    return "\n".join(lines) + "\n"


def run_study(datadir: Path, outdir: Path, variants: tuple[str, ...], leverages: tuple[float, ...]) -> dict:
    markets = {c: load_market(c, datadir, until=END) for c in COINS}
    base_panel = prepare_momentum(markets, params=DEFAULT_PARAMS)
    btc_market = markets["BTC"]
    lo, hi = int(START.timestamp()), int(END.timestamp())

    panel_cache = {}
    results = []
    verified = 0
    for variant in variants:
        for lev in leverages:
            ref = replay_momentum(base_panel, lo, hi, "taker", variant=variant, leverage=lev)
            for label, confirm_days, buffer_pct, band in _experiments():
                key = (confirm_days, buffer_pct)
                if key not in panel_cache:
                    panel_cache[key] = apply_regime_hysteresis(
                        btc_market,
                        base_panel,
                        params=DEFAULT_PARAMS,
                        confirm_days=confirm_days,
                        buffer_pct=buffer_pct,
                    )
                panel, switches = panel_cache[key]
                cfg = DeadbandParams(
                    rebalance_band=band,
                    regime_confirm_days=confirm_days,
                    regime_buffer_pct=buffer_pct,
                )
                run = replay_momentum_deadband(
                    panel, lo, hi, "taker", variant=variant, leverage=lev, deadband=cfg
                )
                if label == "baseline":
                    if not np.isclose(
                        run["equity"].iloc[-1], ref["equity"].iloc[-1], rtol=1e-10, atol=1e-7
                    ) or run["diagnostics"]["fills"] != ref["diagnostics"]["fills"]:
                        raise RuntimeError(f"Baseline mismatch for {variant}:{lev}")
                    verified += 1
                results.append(
                    {
                        "variant": variant,
                        "leverage": lev,
                        "label": label,
                        "regime_switches": switches,
                        "segments": _segment_summary(run),
                    }
                )

    note = f"{verified}/{len(variants) * len(leverages)} 组基线与原版 cs_momentum 位级一致"
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "regime_hysteresis_report.md").write_text(
        _render_md(results, note), encoding="utf-8"
    )
    payload = {"note": note, "results": results}
    (outdir / "regime_hysteresis_report.json").write_text(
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
        default=["cs_regime_4h_1d_flat", "cs_regime_4h_1d_neutral"],
    )
    parser.add_argument("--leverages", nargs="+", type=float, default=[1.0, 1.5])
    args = parser.parse_args(argv)
    payload = run_study(args.datadir, args.output, tuple(args.variants), tuple(args.leverages))
    print(f"Done: {payload['note']} -> {args.output / 'regime_hysteresis_report.md'}")


if __name__ == "__main__":
    main()
