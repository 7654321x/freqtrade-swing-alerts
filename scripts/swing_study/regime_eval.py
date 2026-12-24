"""Predeclared, causal portfolio diagnostics for the v1.22 research cohort.

NAV is indexed at the end of each execution candle, including a starting cash row.
A day's regime uses BTC information available at the beginning, not end, of that day.
No exchange credentials, trading service, optimiser, or live settings are required.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise

import numpy as np
import pandas as pd

from scripts.swing_study.metrics import account_metrics, attribution


def utc(day):
    return pd.Timestamp(day, tz="UTC")


START, FRESH, PRIOR, SEALED, END = map(
    utc, ("2022-01-01", "2024-07-01", "2025-06-29", "2025-08-13", "2026-12-21")
)
SEGMENTS = {"Dev": (START, FRESH), "Fresh": (FRESH, SEALED), "Sealed": (SEALED, END)}
TIERS = ("maker", "mixed", "taker")
RISKS = (0.005, 0.0075, 0.01)
LEVERAGES = (1.0, 1.5, 2.0)
MOMENTUM = ("cs_neutral_1d", "cs_regime_4h_1d_neutral", "cs_regime_4h_1d_flat")
A_FIELDS = ("short_z", "long_z", "short_rate", "stop_atr", "tp_r", "trail_atr")
B_FIELDS = ("fast_days", "slow_days", "vol_days", "short_funding_floor", "long_funding_ceiling")
COINS = ("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "LINK", "LTC", "AVAX")


@dataclass(frozen=True)
class Model:
    kind: str
    variant: str
    size: float
    eligible: bool

    @property
    def name(self):
        return f"{self.kind}:{self.variant}:{self.size:g}"


def models():
    yield Model("legacy", "1h", 0.01, False)
    for tf in ("1h", "4h"):
        for risk in RISKS:
            yield Model("unfiltered", tf, risk, False)
            yield Model("A", tf, risk, True)
    for variant in MOMENTUM:
        for leverage in LEVERAGES:
            yield Model("B", variant, leverage, True)
    for tf, variant in (("1h", MOMENTUM[0]), ("4h", MOMENTUM[1])):
        yield Model("C", f"{tf}+{variant}", 0.5, True)


def stresses(m):
    """One factor at a time, Mixed only; directions never chosen from results."""
    if not m.eligible:
        return
    if m.kind in ("A", "C"):
        for field in A_FIELDS:
            for scale in (0.85, 1.15):
                yield "A", field, scale
    if m.kind in ("B", "C"):
        variant = m.variant.split("+")[-1]
        for field in B_FIELDS + (() if variant == MOMENTUM[0] else ("trail_atr",)):
            for scale in (0.85, 1.15):
                yield "B", field, scale


def stress_name(stress):
    if stress is None:
        return "base"
    family, field, scale = stress
    return f"{family}.{field}*{scale:g}"


def regime_series(market):
    # Only full 24-hour UTC candles; label the next day using the prior close.
    bars = market.candles.set_index("date")["close"].resample("1D").agg(["last", "count"])
    if (bars["count"] != 24).any():
        raise ValueError("Incomplete BTC calendar day in regime reference")
    close = bars["last"]
    # Standard TA-Lib EMA initial SMA seed, consistent with the strategy.
    import talib

    slow = pd.Series(talib.EMA(close.to_numpy(float), 50), index=close.index)
    fast = pd.Series(talib.EMA(close.to_numpy(float), 20), index=close.index)
    values = np.select(
        (slow.isna(), (close > slow) & (fast > slow), (close < slow) & (fast < slow)),
        ("warmup", "bull", "bear"),
        default="range",
    )
    return pd.Series(values, index=close.index + pd.Timedelta(days=1), name="regime")


def joint_throttle(nav):
    """State at each bar open based on NAV *before* that bar's trades.

    An equal high does not unlatch. History before the experiment is not consulted.
    """
    a = nav.to_numpy(dtype=float)
    if len(a) == 0 or not np.isfinite(a).all() or (a <= 0).any():
        raise ValueError("Invalid joint NAV")
    peak = np.maximum.accumulate(a)
    new_high = np.r_[True, a[1:] > peak[:-1]]
    n = np.arange(len(a))
    last_peak = np.maximum.accumulate(np.where(new_high, n, -1))
    last_drop = np.maximum.accumulate(np.where(a < 0.88 * peak, n, -1))
    return pd.Series(last_drop > last_peak, index=nav.index, dtype=bool)


def replay_joint(index, sleeve_a: Callable, sleeve_b: Callable):
    """Resolve the shared drawdown control forward in time, with prefix certification.

    Constant 500+500 initial wealth; neither profits nor cash move between sleeves.
    A provisional trajectory supplies NO sizing decisions before the corresponding
    observed opening. Each divergence advances the certified prefix by >= 1 bar.
    Return ONLY the path whose entire schedule agrees with its own realized NAV.
    """
    mode = pd.Series(False, index=index, dtype=bool)
    fixed = 0
    for iteration in range(1, len(index) + 2):
        a, b = sleeve_a(mode), sleeve_b(mode)
        if not a["equity"].index.equals(index) or not b["equity"].index.equals(index):
            raise ValueError("Sleeves do not share execution clock")
        total = a["equity"] + b["equity"]
        expected = joint_throttle(total)
        diffs = np.flatnonzero(expected.to_numpy() != mode.to_numpy())
        if not len(diffs):
            events = [dict(t, sleeve=s) for s, run in (("A", a), ("B", b)) for t in run["trades"]]
            events.sort(key=lambda r: (r["exit_time"], r["entry_time"], r["pair"], r["sleeve"]))
            caps = [x.get("diagnostics", {}).get("max_post_trade_leverage") for x in (a, b)]
            exposure = joint_exposure(a, b, index)
            return {
                "equity": total,
                "trades": events,
                "diagnostics": {
                    "joint_throttle_verified": True,
                    **exposure,
                    "iterations": iteration,
                    "throttled_hourly_observations": int(mode.sum()),
                    "sleeve_max_post_trade_leverage": caps,
                    "max_post_trade_leverage_upper_bound": (
                        max(caps) if all(v is not None for v in caps) else None
                    ),
                },
            }
        first = int(diffs[0])
        if first < fixed:
            raise RuntimeError("Causality error: changing future control changed certified prefix")
        # Hold the just-observed state until a later observation invalidates it.
        mode.iloc[first:] = bool(expected.iloc[first])
        fixed = first + 1
    raise RuntimeError("Shared risk controller failed prefix certification")


def joint_exposure(a, b, index):
    """Gross (no cross-sleeve netting) at simultaneous observable marks."""
    marks = [x.get("exposure_marks") for x in (a, b)]
    if any(frame is None for frame in marks):
        return {"observed_leverage_cap_ok": False}
    required = [side + f for side in ("pre", "post", "close") for f in ("_gross", "_nav")]
    if any(
        not frame.index.equals(index[:-1])
        or not set(required) <= set(frame)
        or not np.isfinite(frame[required].to_numpy(float)).all()
        for frame in marks
    ):
        raise ValueError("Incomplete joint exposure timeline")
    values = {}
    for mark in ("pre", "post", "close"):
        nav = marks[0][mark + "_nav"] + marks[1][mark + "_nav"]
        gross = marks[0][mark + "_gross"] + marks[1][mark + "_gross"]
        if (nav <= 0).any() or (gross < 0).any():
            raise ValueError("Invalid joint leverage components")
        values[mark] = float((gross / nav).max())
    # No cross-instrument tick series for intrabar fills. Even if all coincident
    # grid marks are safe, do not certify a portfolio with unexplained sleeve
    # breaches between grid marks; conservative proof, not a claim of tick data.
    within = all(x.get("diagnostics", {}).get("observed_leverage_cap_ok") is True for x in (a, b))
    return {
        "sleeve_observations_conservative_ok": within,
        "observed_leverage_cap_ok": within and max(values.values()) <= 2.5 * (1 + 1e-8),
        **{"joint_max_" + mark + "_leverage": v for mark, v in values.items()},
    }


def daily_returns(nav):
    daily = nav.reindex(pd.date_range(nav.index[0], nav.index[-1], freq="D"))
    if daily.isna().any() or (daily <= 0).any():
        raise ValueError("Missing or non-positive daily NAV")
    return daily.pct_change().dropna()


def period_metrics(run, left, right, regimes, *, detail=True):
    nav = run["equity"].loc[left:right]
    if len(nav) < 2 or nav.index[0] != left or nav.index[-1] != right:
        raise ValueError("Missing boundary marks")
    lo, hi = int(left.timestamp()), int(right.timestamp())
    # Trades are realized on exit, account return uses MTM and need not equal
    # the sum of all exit-trade returns when a position straddles a boundary.
    rows = [
        t
        for t in run["trades"]
        if lo <= t["exit_time"] < hi or (t["exit_time"] == hi and right == run["equity"].index[-1])
    ]
    m = account_metrics(rows, nav)
    inherited_peak = float(run["equity"].loc[:left].max())
    m["carried_peak_drawdown"] = float((1.0 - nav / nav.cummax().clip(lower=inherited_peak)).max())
    if not detail:
        return {
            k: m[k]
            for k in (
                "trades",
                "net_return",
                "calmar",
                "profit_factor",
                "max_drawdown",
                "carried_peak_drawdown",
            )
        }
    daily = daily_returns(nav)
    labels = regimes.reindex(daily.index - pd.Timedelta(days=1)).fillna("warmup").to_numpy()
    m["by_regime"] = {
        label: {
            "days": int((labels == label).sum()),
            "return": float((1 + daily.loc[labels == label]).prod() - 1),
            "mtm_pnl": float(
                nav.reindex(pd.date_range(left, right, freq="D"))
                .diff()
                .dropna()
                .loc[labels == label]
                .sum()
            ),
        }
        for label in ("bull", "bear", "range", "warmup")
    }
    if "events" in run:
        fills = [
            e
            for e in run["events"]
            if lo <= e["time"] < hi or (e["time"] == hi and right == run["equity"].index[-1])
        ]
        turn = float(sum(abs(e["qty_delta"]) * e["price"] for e in fills))
        m["fill_count"] = len(fills)
        m["turnover_usdt"] = turn
        m["notional_turnover_per_year"] = turn / float(nav.mean()) * 365.25 / (right - left).days
    m["by_pair"] = attribution(rows, "pair")
    m["components"] = {
        f: float(sum(t.get(f, 0) for t in rows))
        for f in ("gross", "funding", "fees", "slippage", "net")
    }
    c = m["components"]
    notionals = np.array([t["notional"] for t in rows], dtype=float)
    if (notionals <= 0).any() or not np.isfinite(notionals).all():
        raise ValueError("Invalid trade notional")
    m["gross_expectancy_pct"] = (
        float(np.mean([t["gross"] / t["notional"] for t in rows])) if rows else None
    )
    m["friction_expectancy_pct"] = (
        float(np.mean([(t["fees"] + t["slippage"]) / t["notional"] for t in rows]))
        if rows
        else None
    )
    m["funding_expectancy_pct"] = (
        float(np.mean([t["funding"] / t["notional"] for t in rows])) if rows else None
    )
    m["friction_vs_abs_gross"] = (
        (c["fees"] + c["slippage"]) / abs(c["gross"]) if c["gross"] else None
    )
    m["trades_year"] = len(rows) * 365.25 / (right - left).days
    m["boundary_mtm_residual"] = m["final_equity"] - m["initial_equity"] - c["net"]
    return m


def rolling_oos(run, left, right):
    # Non-overlapping 15-day reporting slices, final partial slice retained.
    cuts = list(pd.date_range(left, right, freq="15D"))
    if cuts[-1] != right:
        cuts.append(right)
    out = []
    for start, end in pairwise(cuts):
        nav = run["equity"].loc[start:end]
        ret = float(nav.iat[-1] / nav.iat[0] - 1)
        out.append(
            {"start": start.date().isoformat(), "until": end.date().isoformat(), "return": ret}
        )
    return out


def gate(model, centers, stress, required=("Fresh", "Sealed"), metadata=None):
    checks = {}
    expected = {stress_name(s) for s in stresses(model)}
    for label in required:
        base = centers[label]["mixed"]
        taker = centers[label]["taker"]
        valid = base.get("calmar") is not None and base["calmar"] >= 1.5
        changes = stress.get(label, {})
        checks.update(
            {
                label + ".taker_net_positive": taker["net_return"] > 0,
                label + ".mixed_calmar_ge_1.5": valid,
                label + ".mixed_pf_ge_1.35": base["profit_factor"] is not None
                and base["profit_factor"] >= 1.35,
                label + ".mixed_maxdd_le_25pct": base["max_drawdown"] <= 0.25,
                label + ".mixed_carried_dd_le_25pct": base["carried_peak_drawdown"] <= 0.25,
                label + ".all_mixed_stresses_present": bool(expected) and set(changes) == expected,
                label + ".all_stresses_positive": bool(changes)
                and all(x["net_return"] > 0 for x in changes.values()),
                label + ".all_stresses_retain_half_calmar": bool(changes)
                and base["calmar"] is not None
                and base["calmar"] > 0
                and all(
                    x["calmar"] is not None and x["calmar"] >= 0.5 * base["calmar"]
                    for x in changes.values()
                ),
                label + ".two_regimes_positive": sum(
                    base["by_regime"][regime]["days"] > 0
                    and base["by_regime"][regime]["return"] > 0
                    for regime in ("bull", "bear", "range")
                )
                >= 2,
            }
        )
    if metadata is not None:
        checks.update(metadata)
    return {"passed": bool(model.eligible and checks and all(checks.values())), "checks": checks}


def funding_contrast(control, filtered):
    n0, n1 = control["trades"], filtered["trades"]
    keys = ("gross_expectancy_pct", "friction_expectancy_pct", "funding_expectancy_pct")
    return {
        "unfiltered_trades": n0,
        "filtered_trades": n1,
        "trade_reduction": 1 - n1 / n0 if n0 else None,
        **{k + "_delta": filtered[k] - control[k] if n1 and n0 else None for k in keys},
        "net_return_delta": filtered["net_return"] - control["net_return"],
    }


def first_cost_matrix(curves, left, right):
    """Pairwise correlations of aligned daily account returns, not trade timestamps."""
    matrix = pd.DataFrame(
        {name: daily_returns(nav.loc[left:right]) for name, nav in curves.items()}
    )
    corr = matrix.corr(min_periods=2)
    return {
        x: {y: None if pd.isna(corr.at[x, y]) else float(corr.at[x, y]) for y in corr} for x in corr
    }
