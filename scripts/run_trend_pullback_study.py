"""Offline single-factor ablation study: 4H-trend-aligned pullback strategy.

Evaluates the public causal `trend_pullback` rules across frozen 2022-2026
Binance USD-M data (`v1_22` for 1h, optional `v1_23_5m` for 15m/5m). Outputs
reports only under ignored `user_data/study_reports/opt_1_2/`.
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
    DEFAULT_PULLBACK,
    PullbackParams,
    pullback_signals,
    replay_pullback,
    resample_complete,
)
from scripts.download_multi_year_data import load_market  # noqa: E402
from scripts.swing_study.metrics import account_metrics  # noqa: E402
from scripts.swing_study.regime_eval import COINS, END, SEGMENTS, START  # noqa: E402


DEFAULT_HOURLY = PROJECT / "user_data/data/v1_22"
DEFAULT_5M = PROJECT / "user_data/data/v1_23_5m"
DEFAULT_OUT = PROJECT / "user_data/study_reports/opt_1_2"
CORE4 = ("BTC", "ETH", "SOL", "BNB")
OTHER6 = ("XRP", "DOGE", "ADA", "LINK", "LTC", "AVAX")
POOLS = {"Core4": CORE4, "Other6": OTHER6, "All10": COINS}


def _load_5m_market(coin: str, five_dir: Path, hourly_dir: Path, until: pd.Timestamp):
    hourly = load_market(coin, hourly_dir, until=until)
    path = five_dir / coin / "5m.feather"
    bars = pd.read_feather(path)
    bars["date"] = pd.to_datetime(bars["date"], utc=True)
    bars = bars.loc[bars["date"] < until].sort_values("date").reset_index(drop=True)
    return bars, hourly.funding_rates, hourly.funding


def _max_losing_streak(trades: list[dict]) -> int:
    ordered = sorted(trades, key=lambda t: (t["exit_time"], t["pair"]))
    best = cur = 0
    for t in ordered:
        if t["net"] < 0:
            cur += 1
            best = max(best, cur)
        else:
            cur = 0
    return best


def _summarize(run: dict) -> dict:
    equity = run["equity"]
    trades = run["trades"]
    full = account_metrics(trades, equity)
    full["gross"] = float(sum(t["gross"] for t in trades))
    full["fees"] = float(sum(t["fees"] for t in trades))
    full["slippage"] = float(sum(t["slippage"] for t in trades))
    full["funding"] = float(sum(t["funding"] for t in trades))
    full["net_usdt"] = float(sum(t["net"] for t in trades))
    full["ex_top3_net"] = float(run["ex_top3_net"])
    full["max_losing_streak"] = _max_losing_streak(trades)
    segs = {}
    for name, (left, right) in SEGMENTS.items():
        sliced = equity.loc[(equity.index >= left) & (equity.index <= right)]
        if len(sliced) < 2:
            continue
        lo_s, hi_s = int(left.timestamp()), int(right.timestamp())
        seg_t = [t for t in trades if lo_s <= t["exit_time"] < hi_s]
        segs[name] = account_metrics(seg_t, sliced)
        segs[name]["net_usdt"] = float(sum(t["net"] for t in seg_t))
    return {"Full": full, **segs}


def _build_prepared(bars_cache: dict, timeframe: str, params: PullbackParams) -> dict:
    out = {}
    for coin, (exec_bars, four_h, rates, marks) in bars_cache.items():
        sig = pullback_signals(exec_bars, timeframe, four_hours=four_h, params=params)
        out[coin] = (sig, rates, marks)
    return out


def _variants() -> list[tuple[str, PullbackParams]]:
    return [
        ("no_4h_fixed", PullbackParams(require_4h_trend=False, exit_mode="fixed")),
        ("with_4h_fixed", PullbackParams(require_4h_trend=True, exit_mode="fixed")),
        ("with_4h_trail", PullbackParams(require_4h_trend=True, exit_mode="trail")),
        ("with_4h_fixed_no_vol", PullbackParams(require_4h_trend=True, require_active_vol=False, exit_mode="fixed")),
    ]


def _sensitivities() -> list[tuple[str, PullbackParams]]:
    return [
        ("slope*0.85", PullbackParams(exit_mode="trail", slope_mult=DEFAULT_PULLBACK.slope_mult * 0.85)),
        ("slope*1.15", PullbackParams(exit_mode="trail", slope_mult=DEFAULT_PULLBACK.slope_mult * 1.15)),
        ("stop*0.85", PullbackParams(exit_mode="trail", stop_pct=DEFAULT_PULLBACK.stop_pct * 0.85)),
        ("stop*1.15", PullbackParams(exit_mode="trail", stop_pct=DEFAULT_PULLBACK.stop_pct * 1.15)),
        ("tp*0.85", PullbackParams(exit_mode="trail", tp_pct=DEFAULT_PULLBACK.tp_pct * 0.85)),
        ("tp*1.15", PullbackParams(exit_mode="trail", tp_pct=DEFAULT_PULLBACK.tp_pct * 1.15)),
        ("trail*0.85", PullbackParams(exit_mode="trail", trail_atr_mult=DEFAULT_PULLBACK.trail_atr_mult * 0.85)),
        ("trail*1.15", PullbackParams(exit_mode="trail", trail_atr_mult=DEFAULT_PULLBACK.trail_atr_mult * 1.15)),
    ]


def _pct(v: float | None) -> str:
    return "—" if v is None or not np.isfinite(v) else f"{v * 100:+.2f}%"


def _num(v: float | None, d: int = 2) -> str:
    return "—" if v is None or not np.isfinite(v) else f"{v:.{d}f}"


def _render_md(records: list[dict], sensitivity: list[dict]) -> str:
    lines = [
        "# 实验 2：4H 顺势过滤 + 回调 + 大盈亏比/追踪止盈",
        "",
        "- 规则为公开原创、严格因果实现（`freqtrade/strategy/trend_pullback.py`），不含任何私有策略逻辑。",
        "- 数据：本地冻结 `v1_22`（1h）与 `v1_23_5m`（15m），UTC `2022-01-01` → `2026-12-21`。",
        "- 账户：初始 1,000 U，每笔名义 150 U，最多 2 仓、同向 2 仓，下一根开盘市价执行，同根止损优先，含实际历史资金费。",
        "- 注意：2022–2026 历史已被多轮研究查看；本结果用于消融与跨币池右尾诊断，最终晋级仍须等待未见新数据。",
        "",
        "## 单变量消融（Mixed / Taker / Maker）",
        "",
        "| 周期 | 币池 | 方案 | 成本 | 笔数 | 胜率 | 盈亏比 | PF | 全期净收益 | 净利(U) | 去前三盈利(U) | 最大DD | 最长连亏 | Dev(U) | Fresh(U) | Sealed(U) | 毛利(U) | 费+滑(U) | 资金费(U) |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in records:
        f = r["summary"]["Full"]
        lines.append(
            f"| {r['timeframe']} | {r['pool']} | {r['label']} | {r['cost']} | {f['trades']} | "
            f"{_pct(f['win_rate'])} | {_num(f['payoff'])} | {_num(f['profit_factor'])} | "
            f"{_pct(f['net_return'])} | {f['net_usdt']:+.2f} | {f['ex_top3_net']:+.2f} | "
            f"{_pct(f['max_drawdown'])} | {f['max_losing_streak']} | "
            f"{r['summary']['Dev']['net_usdt']:+.2f} | {r['summary']['Fresh']['net_usdt']:+.2f} | "
            f"{r['summary']['Sealed']['net_usdt']:+.2f} | {f['gross']:+.2f} | "
            f"{f['fees'] + f['slippage']:.2f} | {f['funding']:+.2f} |"
        )
    if sensitivity:
        lines.extend(
            [
                "",
                "## ±15% 单因子敏感性（with_4h_trail，All10，mixed）",
                "",
                "| 周期 | 扰动 | 笔数 | PF | 全期净收益 | 净利(U) | 去前三盈利(U) | 最大DD |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for s in sensitivity:
            f = s["summary"]["Full"]
            lines.append(
                f"| {s['timeframe']} | {s['label']} | {f['trades']} | {_num(f['profit_factor'])} | "
                f"{_pct(f['net_return'])} | {f['net_usdt']:+.2f} | {f['ex_top3_net']:+.2f} | "
                f"{_pct(f['max_drawdown'])} |"
            )
    return "\n".join(lines) + "\n"


def run_study(hourly_dir: Path, five_dir: Path, outdir: Path, timeframes: tuple[str, ...]) -> dict:
    lo, hi = int(START.timestamp()), int(END.timestamp())
    records: list[dict] = []
    sens_records: list[dict] = []

    for tf in timeframes:
        if tf == "1h":
            markets = {c: load_market(c, hourly_dir, until=END) for c in COINS}
            bars_cache = {
                c: (m.candles, resample_complete(m.candles, "1h", "4h"), m.funding_rates, m.funding)
                for c, m in markets.items()
            }
        else:
            bars_cache = {}
            for c in COINS:
                five, rates, marks = _load_5m_market(c, five_dir, hourly_dir, END)
                exec_bars = resample_complete(five, "5m", tf)
                four_h = resample_complete(exec_bars, tf, "4h")
                bars_cache[c] = (exec_bars, four_h, rates, marks)

        trail_prepared = None
        for label, params in _variants():
            prepared = _build_prepared(bars_cache, tf, params)
            if label == "with_4h_trail":
                trail_prepared = prepared
            for pool_name, coins in POOLS.items():
                sub = {c: prepared[c] for c in coins}
                maker_run = replay_pullback(sub, tf, lo, hi, "maker", params=params)
                taker_run = replay_pullback(sub, tf, lo, hi, "taker", params=params)
                # Under all-market execution, mixed shares taker's market_fee/market_slip.
                for cost, summary in (
                    ("maker", _summarize(maker_run)),
                    ("mixed", _summarize(taker_run)),
                    ("taker", _summarize(taker_run)),
                ):
                    records.append(
                        {
                            "timeframe": tf,
                            "pool": pool_name,
                            "label": label,
                            "cost": cost,
                            "summary": summary,
                        }
                    )

        for label, params in _sensitivities():
            # Only slope perturbations alter entry signals; reuse signals for exit sensitivities.
            prepared = (
                _build_prepared(bars_cache, tf, params)
                if label.startswith("slope") or trail_prepared is None
                else trail_prepared
            )
            run = replay_pullback(prepared, tf, lo, hi, "mixed", params=params)
            sens_records.append({"timeframe": tf, "label": label, "summary": _summarize(run)})

    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "trend_pullback_report.md").write_text(
        _render_md(records, sens_records), encoding="utf-8"
    )
    payload = {"records": records, "sensitivity": sens_records}
    (outdir / "trend_pullback_report.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hourly-dir", type=Path, default=DEFAULT_HOURLY)
    parser.add_argument("--five-dir", type=Path, default=DEFAULT_5M)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--timeframes", nargs="+", default=["1h", "15m"])
    args = parser.parse_args(argv)
    run_study(args.hourly_dir, args.five_dir, args.output, tuple(args.timeframes))
    print(f"Done -> {args.output / 'trend_pullback_report.md'}")


if __name__ == "__main__":
    main()
