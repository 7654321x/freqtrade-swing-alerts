"""Evidence and frozen gates for the final weekly-versus-daily rotation study."""

from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal

from scripts.swing_study.regime_eval import TIERS, period_metrics


FIELDS = (
    "fast_days",
    "slow_days",
    "vol_days",
    "ema_fast",
    "ema_slow",
    "initial_atr",
    "profit_r",
    "trail_atr",
)


@dataclass(frozen=True)
class Case:
    strategy: str
    leverage: float
    tier: str
    field: str = ""
    scale: float = 1.0

    @property
    def model(self):
        return f"{self.strategy}:{self.leverage:g}"

    @property
    def stress(self):
        return f"{self.field}*{self.scale:g}" if self.field else "base"

    @property
    def name(self):
        return f"{self.model.replace(':', '_')}_{self.tier}_{self.stress.replace('*', '_')}"


def cases():
    for leverage in (1.0, 1.5):
        for strategy in ("daily_5m", "weekly"):
            for tier in TIERS:
                yield Case(strategy, leverage, tier)
        for field in FIELDS:
            for scale in (0.85, 1.15):
                yield Case("weekly", leverage, "mixed", field, scale)


def parameterize(base, case):
    if not case.field:
        return base
    if case.strategy != "weekly" or case.field not in FIELDS or case.scale not in (0.85, 1.15):
        raise ValueError("Undeclared parameter variation")
    old = getattr(base, case.field)
    value = Decimal(str(old)) * Decimal(str(case.scale))
    new = (
        int(value.to_integral_value(rounding=ROUND_HALF_UP))
        if isinstance(old, int)
        else float(value)
    )
    return replace(base, **{case.field: new})


def sliced_metrics(run, left, right, regimes, *, detail=True):
    """Preserve hourly comparison and additionally retain actual 5m DD where recorded."""
    m = period_metrics(run, left, right, regimes, detail=detail)
    dense = run.get("equity_5m")
    if dense is not None:
        nav = dense.loc[left:right]
        if nav.empty or nav.index[0] != left or nav.index[-1] != right:
            raise ValueError("Missing 5m drawdown boundary")
        # No fake observed intrabar mark: this is the actual engine curve at 5m ends.
        peak = float(dense.loc[:left].max())
        m["dense_drawdown"] = float((1.0 - nav / nav.cummax()).max())
        m["dense_carried_drawdown"] = float((1.0 - nav / nav.cummax().clip(lower=peak)).max())
        m["hourly_calmar"] = m["calmar"]
        cagr = m.get(
            "cagr", (1.0 + m["net_return"]) ** (365.25 * 86400 / (right - left).total_seconds()) - 1
        )
        m["calmar"] = cagr / m["dense_drawdown"] if m["dense_drawdown"] else None
    return m


def gate(base, stress, caps):
    """Apply every original v1.22 redline, independently in both required samples."""
    expected = {f"{field}*{scale:g}" for field in FIELDS for scale in (0.85, 1.15)}
    checks = {
        "observed_cap_all_scenarios": len(caps) == len(TIERS) + len(expected) and all(caps.values())
    }
    for segment in ("Fresh", "Sealed"):
        b = base[segment]["mixed"]
        t = base[segment]["taker"]
        changes = stress[segment]
        cal, pf = b["calmar"], b["profit_factor"]
        flags = {
            "taker_net_positive": t["net_return"] > 0,
            "mixed_calmar_ge_1.5": cal is not None and cal >= 1.5,
            "mixed_pf_ge_1.35": pf is not None and pf >= 1.35,
            "mixed_maxdd_le_25pct": b["max_drawdown"] <= 0.25,
            "mixed_carried_dd_le_25pct": b["carried_peak_drawdown"] <= 0.25,
            "all_stresses_present": set(changes) == expected,
            "all_stresses_positive": bool(changes)
            and all(x["net_return"] > 0 for x in changes.values()),
            "all_stresses_retain_half_calmar": bool(changes)
            and cal is not None
            and cal > 0
            and all(x["calmar"] is not None and x["calmar"] >= cal * 0.5 for x in changes.values()),
            "two_regimes_positive": sum(
                b["by_regime"][regime]["days"] > 0 and b["by_regime"][regime]["return"] > 0
                # A flat range regime is 0% for directional eligibility. Keep the
                # actual boundary-close P&L in the overall return/attribution.
                for regime in ("bull", "bear")
            )
            >= 2,
        }
        # If 5m marks are available, do not pass an objectively observed intrahour
        # breach that is hidden by hourly evaluation. The comparable metric stays hourly.
        flags["mixed_5m_drawdown_le_25pct"] = b.get("dense_drawdown", float("inf")) <= 0.25
        flags["mixed_5m_carried_dd_le_25pct"] = (
            b.get("dense_carried_drawdown", float("inf")) <= 0.25
        )
        checks.update({segment + "." + name: flag for name, flag in flags.items()})
    return {"passed": all(checks.values()), "checks": checks}


def turnover_goal(weekly, daily, archive):
    n = weekly["trades"]
    d, a = daily["trades"], archive["trades"]
    year = weekly["trades_year"]
    return {
        "weekly_trades": n,
        "weekly_per_year": year,
        "daily_5m_trades": d,
        "archive_daily_trades": a,
        "reduction_daily_5m": 1 - n / d if d else None,
        "reduction_archive": 1 - n / a if a else None,
        "annual_30_60": 30 <= year <= 60,
        "reduction_ge_75pct_5m": bool(d and 1 - n / d >= 0.75),
        "reduction_ge_75pct_archive": bool(a and 1 - n / a >= 0.75),
    }


def frequency_verified(goals):
    """Primary Taker and Mixed must meet both target benchmarks in every segment."""
    return all(
        label in goals
        and all(
            tier in goals[label]
            and all(
                goals[label][tier].get(key) is True
                for key in ("annual_30_60", "reduction_ge_75pct_5m", "reduction_ge_75pct_archive")
            )
            for tier in ("mixed", "taker")
        )
        for label in ("Dev", "Fresh", "Sealed")
    )
