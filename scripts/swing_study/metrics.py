"""Continuous OOS account metrics; daily Sharpe and 5m mark-to-market drawdown."""

from math import sqrt

import numpy as np
import pandas as pd


YEAR_DAYS = 365.25


def account_metrics(rows, equity_curve):
    nav = equity_curve.astype(float)
    t = nav.index
    if (
        not isinstance(t, pd.DatetimeIndex)
        or t.tz is None
        or not t.is_monotonic_increasing
        or not t.is_unique
        or len(t) < 2
        or not np.isfinite(nav).all()
        or nav.iloc[0] <= 0
    ):
        raise ValueError("Invalid equity timeline")
    nav.index = nav.index.tz_convert("UTC")
    start, end = nav.index[0], nav.index[-1]
    midnights = pd.date_range(start.ceil("D"), end.floor("D"), freq="D")
    daily = nav.reindex(midnights)
    if daily.isna().any():
        raise ValueError("Missing UTC daily equity observation")
    daily_ret = daily.pct_change().dropna() if (nav > 0).all() else pd.Series(dtype=float)
    sigma = daily_ret.std()
    sharpe = (
        float(daily_ret.mean() / sigma * sqrt(YEAR_DAYS))
        if np.isfinite(sigma) and sigma > 0
        else None
    )
    initial, final = float(nav.iloc[0]), float(nav.iloc[-1])
    cagr = (max(0.0, final) / initial) ** (YEAR_DAYS * 86400 / (end - start).total_seconds()) - 1
    drawdown = float((1.0 - nav / nav.cummax()).max())
    net = np.asarray([row["net"] for row in rows], dtype=float)
    if not np.isfinite(net).all():
        raise ValueError("Non-finite realized P&L")
    wins, losses = net[net > 0], net[net < 0]
    return dict(
        trades=len(rows),
        initial_equity=initial,
        final_equity=final,
        net_return=final / initial - 1,
        cagr=cagr,
        max_drawdown=drawdown,
        calmar=cagr / drawdown if drawdown else None,
        sharpe=sharpe,
        profit_factor=float(wins.sum() / -losses.sum()) if len(losses) else None,
        payoff=float(wins.mean() / -losses.mean()) if len(wins) and len(losses) else None,
        win_rate=float((net > 0).mean()) if len(net) else None,
    )


def attribution(rows, key):
    result = {}
    for row in rows:
        name = row.get(key, "unknown")
        item = result.setdefault(
            name, dict(trades=0, net=0.0, wins=0, losses=0, fees=0.0, slippage=0.0, funding=0.0)
        )
        item["trades"] += 1
        item["net"] += float(row["net"])
        item["wins"] += int(row["net"] > 0)
        item["losses"] += int(row["net"] < 0)
        for field in ("fees", "slippage", "funding"):
            item[field] += float(row.get(field, 0.0))
    return result


def promotion_checks(center, stress, *, stress_all=None):
    mixed = center["mixed"]
    stress_all = list(stress if stress_all is None else stress_all)
    minimum_calmar = mixed["calmar"] / 2 if mixed["calmar"] is not None else float("inf")
    return {
        "mixed_at_least_120": mixed["trades"] >= 120,
        "mixed_calmar_at_least_2": mixed["calmar"] is not None and mixed["calmar"] >= 2,
        "mixed_pf_at_least_1_4": mixed["profit_factor"] is not None
        and mixed["profit_factor"] >= 1.4,
        "center_maxdd_at_most_25pct": all(v["max_drawdown"] <= 0.25 for v in center.values()),
        "taker_net_positive": center["taker"]["net_return"] > 0,
        "mixed_stress_profitable": bool(stress) and all(v["net_return"] > 0 for v in stress),
        "mixed_stress_half_base_calmar": bool(stress)
        and all(v["calmar"] is not None and v["calmar"] >= minimum_calmar for v in stress),
        "stress_maxdd_at_most_25pct": bool(stress_all)
        and all(v["max_drawdown"] <= 0.25 for v in stress_all),
    }
