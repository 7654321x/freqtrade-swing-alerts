"""Offline study: 15m 4H-aligned pullback with passive-limit execution & quality filters.

Compares identical entry rules across:
1. All-market execution (`replay_pullback`) vs strict trade-through passive limit
   entry/TP with market stops (`replay_pullback_limit`).
2. Single-factor low-DoF hypotheses derived from prior diagnostics:
   - Higher 4H EMA50 slope requirement (`0.25 -> 0.35` ATR).
   - Wider proportional barrier (`1.5%/4.8% -> 2.0%/6.4%`, same 3.2R ratio).
   - Both combined.
Outputs reports strictly under ignored `user_data/study_reports/opt_next/`.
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

from freqtrade.strategy.trend_pullback import (  # noqa: E402
    PullbackParams,
    pullback_signals,
    replay_pullback,
    replay_pullback_limit,
    resample_complete,
)
from scripts.download_multi_year_data import load_market  # noqa: E402
from scripts.run_trend_pullback_study import (  # noqa: E402
    CORE4,
    DEFAULT_5M,
    DEFAULT_HOURLY,
    OTHER6,
    POOLS,
    _load_5m_market,
    _summarize,
)
from scripts.swing_study.regime_eval import COINS, END, START  # noqa: E402


DEFAULT_OUT = PROJECT / "user_data/study_reports/opt_next"


def _cases() -> list[tuple[str, PullbackParams]]:
    return [
        ("base(s=0.25,1.5/4.8)", PullbackParams(slope_mult=0.25, stop_pct=0.015, tp_pct=0.048)),
        ("slope(s=0.35,1.5/4.8)", PullbackParams(slope_mult=0.35, stop_pct=0.015, tp_pct=0.048)),
        ("wide(s=0.25,2.0/6.4)", PullbackParams(slope_mult=0.25, stop_pct=0.020, tp_pct=0.064)),
        ("combo(s=0.35,2.0/6.4)", PullbackParams(slope_mult=0.35, stop_pct=0.020, tp_pct=0.064)),
    ]


def _pct(v: float | None) -> str:
    return "—" if v is None or not np.isfinite(v) else f"{v * 100:+.2f}%"


def _num(v: float | None, d: int = 2) -> str:
    return "—" if v is None or not np.isfinite(v) else f"{v:.{d}f}"


def _render_md(records: list[dict]) -> str:
    lines = [
        "# 后续实验 1：15m 4H 顺势回调 — 被动限价执行与降频提质对照",
        "",
        "- 数据：本地冻结 `v1_23_5m` 聚合 15m + `v1_22` 实际历史资金费，UTC `2022-01-01` → `2026-12-21`。",
        "- 执行口径对比：",
        "  - `market`：下一根开盘市价进出（与上轮完全一致，`mixed == taker`）。",
        "  - `limit_ttl1` / `limit_ttl2`：按 `min(open, prev_close)`（空单 `max`）挂被动限价，严格穿价才成交，固定止盈严格穿价挂被动单，**止损/跳空/到期强制市价 Taker**。",
        "  - `mixed` 为核心真实挂单档（进/止盈 `0.02%+0.03%`，止损 `0.05%+0.06%`）；`taker` 为最严苛市价兜底。",
        "- 注意：2022–2026 数据此前已研究过，结果用于执行与信号归因，不构成未来盲测晋级依据。",
        "",
        "## 全币池对比结果",
        "",
        "| 币池 | 方案 | 执行 | 成本 | 信号/成交/成交率 | 胜率 | 盈亏比 | PF | 全期净收益 | 净利(U) | 去前三(U) | 最大DD | 连亏 | Dev(U) | Fresh(U) | Sealed(U) | 毛利(U) | 费+滑(U) | 资金费(U) | 单笔毛期望% |",
        "| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in records:
        f = r["summary"]["Full"]
        fill_info = (
            f"{f['trades']}"
            if r["exec"] == "market"
            else f"{r['limit_signals']}/{r['limit_filled']}/{r['fill_rate']*100:.1f}%"
        )
        edge_pct = (f["gross"] / (f["trades"] * 150.0) * 100.0) if f["trades"] else 0.0
        lines.append(
            f"| {r['pool']} | {r['label']} | {r['exec']} | {r['cost']} | {fill_info} | "
            f"{_pct(f['win_rate'])} | {_num(f['payoff'])} | {_num(f['profit_factor'])} | "
            f"{_pct(f['net_return'])} | {f['net_usdt']:+.2f} | {f['ex_top3_net']:+.2f} | "
            f"{_pct(f['max_drawdown'])} | {f['max_losing_streak']} | "
            f"{r['summary']['Dev']['net_usdt']:+.2f} | {r['summary']['Fresh']['net_usdt']:+.2f} | "
            f"{r['summary']['Sealed']['net_usdt']:+.2f} | {f['gross']:+.2f} | "
            f"{f['fees'] + f['slippage']:.2f} | {f['funding']:+.2f} | {edge_pct:+.3f}% |"
        )
    return "\n".join(lines) + "\n"


def run_study(hourly_dir: Path, five_dir: Path, outdir: Path, timeframe: str = "15m") -> dict:
    lo, hi = int(START.timestamp()), int(END.timestamp())
    bars_cache = {}
    for c in COINS:
        five, rates, marks = _load_5m_market(c, five_dir, hourly_dir, END)
        exec_bars = resample_complete(five, "5m", timeframe)
        four_h = resample_complete(exec_bars, timeframe, "4h")
        bars_cache[c] = (exec_bars, four_h, rates, marks)

    prepared_by_slope: dict[float, dict] = {}
    records: list[dict] = []
    for label, params in _cases():
        if params.slope_mult not in prepared_by_slope:
            prepared_by_slope[params.slope_mult] = {
                c: (
                    pullback_signals(exec_bars, timeframe, four_hours=four_h, params=params),
                    rates,
                    marks,
                )
                for c, (exec_bars, four_h, rates, marks) in bars_cache.items()
            }
        prepared = prepared_by_slope[params.slope_mult]
        for pool_name, coins in POOLS.items():
            sub = {c: prepared[c] for c in coins}
            # Market baseline for pure signal attribution.
            mkt_taker = replay_pullback(sub, timeframe, lo, hi, "taker", params=params)
            records.append(
                {
                    "pool": pool_name,
                    "label": label,
                    "exec": "market",
                    "cost": "taker",
                    "summary": _summarize(mkt_taker),
                }
            )
            # Passive-limit execution (strict trade-through entry & TP, market stops).
            for ttl, tiers in ((1, ("maker", "mixed", "taker")), (2, ("mixed",))):
                for cost in tiers:
                    run = replay_pullback_limit(
                        sub, timeframe, lo, hi, cost, params=params, limit_ttl_bars=ttl
                    )
                    records.append(
                        {
                            "pool": pool_name,
                            "label": label,
                            "exec": f"limit_ttl{ttl}",
                            "cost": cost,
                            "limit_signals": run["limit_signals"],
                            "limit_filled": run["limit_filled"],
                            "limit_expired": run["limit_expired"],
                            "fill_rate": run["fill_rate"],
                            "summary": _summarize(run),
                        }
                    )

    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "pullback_limit_report.md").write_text(_render_md(records), encoding="utf-8")
    payload = {"records": records}
    (outdir / "pullback_limit_report.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hourly-dir", type=Path, default=DEFAULT_HOURLY)
    parser.add_argument("--five-dir", type=Path, default=DEFAULT_5M)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--timeframe", default="15m")
    args = parser.parse_args(argv)
    run_study(args.hourly_dir, args.five_dir, args.output, args.timeframe)
    print(f"Done -> {args.output / 'pullback_limit_report.md'}")


if __name__ == "__main__":
    main()
