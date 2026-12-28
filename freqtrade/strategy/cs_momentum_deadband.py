"""Single-factor research extensions for cross-sectional momentum rotation.

Reuses the immutable v1.22 `cs_momentum` engine read-only so archived protocol
locks stay untouched. Adds two independent, default-off switches:

1. `rebalance_band`: relative notional deadband for same-side incumbents. A leg
   that remains in the target basket with the same sign is skipped if
   `|target - existing| <= band * max(|target|, |existing|)`. Entries, exits,
   sign flips, stops, and hard leverage reductions always execute immediately.
2. `carry_weight` / `carry_days`: risk-adjusted carry deduction using only
   funding settlements strictly before the UTC midnight decision timestamp.
   Subtracting cumulative funding rate paid by longs from momentum score aligns
   both long and short rankings with realized total return per unit volatility.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

import numpy as np
import pandas as pd

from freqtrade.strategy.cs_momentum import (
    DAY,
    DEFAULT_PARAMS,
    HOUR,
    MAX_LEVERAGE,
    VARIANTS,
    MomentumPanel,
    MomentumParams,
    _Book,
    _daily,
    _finish_stats,
    _gross_lev,
    _guard,
    _observe_leverage,
    _replay_setup,
    _set_tactical,
    _stops,
    _targets,
    _trailing,
    prepare_momentum,
)
from freqtrade.strategy.swing_candidate_replay import COST_PROFILES


@dataclass(frozen=True)
class DeadbandParams:
    """Opt-in friction, regime-hysteresis and carry controls; defaults match archived v1.22."""

    rebalance_band: float = 0.0
    carry_days: int = 0
    carry_weight: float = 0.0
    regime_confirm_days: int = 1
    regime_buffer_pct: float = 0.0

    def __post_init__(self):
        if not np.isfinite(self.rebalance_band) or not 0.0 <= self.rebalance_band < 1.0:
            raise ValueError("rebalance_band must satisfy 0 <= band < 1")
        if type(self.carry_days) is not int or self.carry_days < 0:
            raise ValueError("carry_days must be a non-negative integer")
        if not np.isfinite(self.carry_weight) or self.carry_weight < 0.0:
            raise ValueError("carry_weight must be a finite non-negative number")
        if self.carry_weight > 0.0 and self.carry_days < 1:
            raise ValueError("carry_days must be >= 1 when carry_weight > 0")
        if type(self.regime_confirm_days) is not int or self.regime_confirm_days < 1:
            raise ValueError("regime_confirm_days must be an integer >= 1")
        if not np.isfinite(self.regime_buffer_pct) or not 0.0 <= self.regime_buffer_pct < 0.25:
            raise ValueError("regime_buffer_pct must satisfy 0 <= buffer < 0.25")


DEFAULT_DEADBAND = DeadbandParams()


def apply_regime_hysteresis(
    btc_market,
    base_panel: MomentumPanel,
    *,
    params: MomentumParams = DEFAULT_PARAMS,
    confirm_days: int = 1,
    buffer_pct: float = 0.0,
) -> tuple[MomentumPanel, int]:
    """Return a cloned panel with smoothed BTC regimes and switch count.

    Strictly causal: each day's regime at UTC 00:00 uses only BTC daily closes
    completed before that midnight. `buffer_pct` applies a Schmitt trigger around
    EMA50; `confirm_days` requires consecutive daily observations before switching.
    """
    if confirm_days == 1 and buffer_pct == 0.0:
        # Count raw regime transitions for apples-to-apples reporting.
        btc_idx = next(
            (j for j, c in enumerate(base_panel.coins) if c.split("/")[0] in ("BTC", "BTCUSDT")),
            None,
        )
        switches = 0
        prev = None
        if btc_idx is not None:
            for ts in sorted(base_panel.daily):
                row = base_panel.daily[ts]
                if btc_idx not in row:
                    continue
                cur = row[btc_idx][4]
                if prev is not None and cur != prev:
                    switches += 1
                prev = cur
        return base_panel, switches

    btc_idx = next(
        (j for j, c in enumerate(base_panel.coins) if c.split("/")[0] in ("BTC", "BTCUSDT")), None
    )
    if btc_idx is None:
        raise ValueError("BTC history required for regime hysteresis")

    import talib

    frame = _daily(btc_market.candles, params)
    price = frame["close"].to_numpy(dtype=float)
    e20 = talib.EMA(price, timeperiod=20)
    e50 = talib.EMA(price, timeperiod=50)

    # Step 1: Schmitt-trigger raw classification using EMA50 hysteresis band.
    raw_states: dict[int, str] = {}
    state = "warmup"
    for ts, px, fast, slow in zip(frame.index, price, e20, e50, strict=True):
        epoch = int(ts.timestamp())
        if not np.isfinite(slow):
            raw_states[epoch] = "warmup"
            continue
        if buffer_pct == 0.0:
            if px > slow and fast > slow:
                state = "bull"
            elif px < slow and fast < slow:
                state = "bear"
            else:
                state = "transition"
        else:
            if state == "bull":
                if px < slow * (1.0 - buffer_pct) or fast <= slow:
                    state = "bear" if (px < slow * (1.0 - buffer_pct) and fast < slow) else "transition"
            elif state == "bear":
                if px > slow * (1.0 + buffer_pct) or fast >= slow:
                    state = "bull" if (px > slow * (1.0 + buffer_pct) and fast > slow) else "transition"
            else:
                if px > slow * (1.0 + buffer_pct) and fast > slow:
                    state = "bull"
                elif px < slow * (1.0 - buffer_pct) and fast < slow:
                    state = "bear"
                else:
                    state = "transition"
        raw_states[epoch] = state

    # Step 2: Consecutive-day confirmation before changing active regime.
    daily: dict[int, dict[int, tuple]] = {ts: dict(row) for ts, row in base_panel.daily.items()}
    confirmed = "warmup"
    pending: str | None = None
    streak = 0
    switches = 0
    for epoch in sorted(daily):
        row = daily[epoch]
        if btc_idx not in row:
            continue
        raw = raw_states.get(epoch, row[btc_idx][4])
        if raw == "warmup" or confirmed == "warmup":
            confirmed = raw
            pending = None
            streak = 0
        elif raw == confirmed:
            pending = None
            streak = 0
        elif confirm_days <= 1:
            confirmed = raw
            switches += 1
            pending = None
            streak = 0
        else:
            if raw == pending:
                streak += 1
            else:
                pending = raw
                streak = 1
            if streak >= confirm_days:
                confirmed = raw
                switches += 1
                pending = None
                streak = 0
        score, vol, last_rate, atr, _ = row[btc_idx]
        row[btc_idx] = (score, vol, last_rate, atr, confirmed)

    return (
        MomentumPanel(
            base_panel.coins,
            base_panel.index,
            base_panel.windows,
            base_panel.opening,
            base_panel.high,
            base_panel.low,
            base_panel.close,
            base_panel.volume,
            base_panel.opening_credit,
            base_panel.intrabar_credit,
            daily,
        ),
        switches,
    )


def _funding_sum_before(rates: pd.Series, days_index: pd.DatetimeIndex, carry_days: int) -> pd.Series:
    """Cumulative settled funding rate over [d - carry_days, d), strictly causal."""
    if carry_days < 1 or rates.empty:
        return pd.Series(np.nan, index=days_index, dtype=float)
    ordered = rates.sort_index()
    # Compare actual UTC instants rather than raw int64 ticks (which differ for ms/us/ns).
    idx = pd.DatetimeIndex(ordered.index).tz_convert("UTC")
    days = pd.DatetimeIndex(days_index).tz_convert("UTC")
    prefix = np.concatenate(([0.0], np.cumsum(ordered.to_numpy(dtype=float))))
    hi = idx.searchsorted(days, side="left")
    lo = idx.searchsorted(days - pd.Timedelta(days=carry_days), side="left")
    counts = hi - lo
    sums = prefix[hi] - prefix[lo]
    valid = counts >= carry_days
    return pd.Series(np.where(valid, sums, np.nan), index=days_index, dtype=float)


def prepare_carry_momentum(
    markets: dict,
    *,
    params: MomentumParams = DEFAULT_PARAMS,
    carry_days: int = 0,
    carry_weight: float = 0.0,
) -> MomentumPanel:
    """Prepare a MomentumPanel, optionally adjusting momentum scores by realized carry."""
    panel = prepare_momentum(markets, params=params)
    if carry_weight == 0.0 or carry_days < 1:
        return panel
    # Clone the daily feature dict so callers' references remain isolated.
    daily: dict[int, dict[int, tuple]] = {ts: dict(row) for ts, row in panel.daily.items()}
    for j, coin in enumerate(panel.coins):
        market = markets[coin]
        frame = _daily(market.candles, params)
        carry = _funding_sum_before(market.funding_rates, frame.index, carry_days)
        for day_ts, carry_val in carry.items():
            epoch = int(day_ts.timestamp())
            row = daily.get(epoch)
            if row is None or j not in row:
                continue
            score, vol, last_rate, atr, regime = row[j]
            if np.isfinite(score) and np.isfinite(vol) and vol > 0 and np.isfinite(carry_val):
                # Longs pay positive funding; subtracting carry ranks by risk-adjusted total return.
                row[j] = (float(score - carry_weight * carry_val / vol), vol, last_rate, atr, regime)
            elif not np.isfinite(carry_val):
                row[j] = (np.nan, vol, last_rate, atr, regime)
    return MomentumPanel(
        panel.coins,
        panel.index,
        panel.windows,
        panel.opening,
        panel.high,
        panel.low,
        panel.close,
        panel.volume,
        panel.opening_credit,
        panel.intrabar_credit,
        daily,
    )


def _apply_weights_deadband(
    book: _Book,
    weights: dict[int, float],
    prices: np.ndarray,
    lev: float,
    ts: int,
    reason: str,
    nav: float,
    band: float,
    counts: Counter,
):
    """Apply target weights with an optional deadband for same-side incumbents.

    Incumbents within the deadband are pinned at their current notional before
    computing the remaining fee-adjusted targets, guaranteeing gross leverage
    cannot exceed `lev` because of skipped reductions.
    """
    current = {j: p.side * p.qty * prices[j] for j, p in book.positions.items()}
    keys = sorted(set(weights) | set(current))
    k = book.cost.market_fee + book.cost.market_slip
    threshold = 1e-12 * max(1.0, nav)

    post = nav
    locked: set[int] = set()
    if band <= 0.0:
        for _ in range(8):
            post = nav - k * sum(
                abs(weights.get(j, 0.0) * lev * post - current.get(j, 0.0)) for j in keys
            )
    else:
        for _ in range(8):
            locked_now: set[int] = set()
            for j in keys:
                existing = current.get(j, 0.0)
                desired = weights.get(j, 0.0) * lev * post
                if existing != 0.0 and desired != 0.0 and existing * desired > 0.0:
                    scale = max(abs(desired), abs(existing))
                    if abs(desired - existing) <= band * scale:
                        locked_now.add(j)
            locked = locked_now
            turnover_est = sum(
                0.0 if j in locked else abs(weights.get(j, 0.0) * lev * post - current.get(j, 0.0))
                for j in keys
            )
            post = nav - k * turnover_est

    if post <= 0:
        weights = {}
        locked = set()

    # If pinned incumbents exceed gross budget, release the largest over-weight ones
    # so reductions keep total leverage within the intended cap.
    budget = lev * max(0.0, post)
    targets = {
        j: (current[j] if j in locked else weights.get(j, 0.0) * lev * post)
        for j in keys
    }
    if locked and sum(abs(v) for v in targets.values()) > budget * (1 + 1e-9):
        for j in sorted(locked, key=lambda idx: abs(current[idx]) - abs(weights[idx] * lev * post), reverse=True):
            locked.discard(j)
            targets[j] = weights.get(j, 0.0) * lev * post
            if sum(abs(v) for v in targets.values()) <= budget * (1 + 1e-9):
                break

    for j in sorted(locked):
        counts["rebalance_skipped_in_band"] += 1

    def execute(j: int, direction: int, qty_delta: float, tag: str):
        book.fill(j, direction, qty_delta, prices[j], ts, tag, nav)
        book.record_interfill(prices, ts, qty_delta > 0)
        counts[tag] += 1

    # Always close/reduce before opening/adding.
    for j in keys:
        existing = current.get(j, 0.0)
        target = targets[j]
        if existing and target * existing <= 0.0:
            p = book.positions[j]
            execute(j, p.side, -p.qty, "rebalance_exit" if reason == "rebalance" else reason)
            current[j] = 0.0
        elif existing and abs(existing) - abs(target) > threshold:
            p = book.positions[j]
            execute(
                j,
                p.side,
                (abs(target) - abs(existing)) / prices[j],
                "rebalance_resize" if reason == "rebalance" else reason,
            )
            current[j] = target
    for j in keys:
        target = targets[j]
        existing = current.get(j, 0.0)
        if abs(target) - abs(existing) > threshold:
            direction = 1 if target > 0.0 else -1
            tag = (
                ("rebalance_entry" if existing == 0.0 else "rebalance_resize")
                if reason == "rebalance"
                else reason
            )
            execute(j, direction, (abs(target) - abs(existing)) / prices[j], tag)


def _rebalance_with_band(
    book: _Book,
    weights: dict[int, float],
    prices: np.ndarray,
    leverage: float,
    stamp: int,
    reason: str,
    band: float,
    counts: Counter,
):
    nav = book.nav(prices)
    if nav <= 0 or not np.isfinite(nav):
        raise ValueError("Insolvent or unmarkable portfolio")
    _apply_weights_deadband(book, weights, prices, leverage, stamp, reason, nav, band, counts)


def _daily_rebalance_deadband(
    book: _Book,
    day: dict,
    params: MomentumParams,
    btc: int | None,
    prices: np.ndarray,
    volume: np.ndarray,
    leverage: float,
    ts: int,
    skipped: Counter,
    band: float,
    counts: Counter,
):
    held = {j: p.side for j, p in book.positions.items()}
    weights, tactical, _regime = _targets(day, held, params, book.variant, btc)
    if not weights:
        skipped["no_eligible_basket_or_flat"] += 1
    if any(not np.isfinite(prices[j]) for j in weights):
        raise ValueError("No observable execution open for selected member")
    if any(not volume[j] > 0 for j in weights.keys() | held.keys()):
        skipped["rebalance_no_print"] += 1
        return
    _rebalance_with_band(book, weights, prices, leverage, ts, "rebalance", band, counts)
    _set_tactical(book, tactical, day, prices, params)


def replay_momentum_deadband(
    panel: MomentumPanel,
    start_epoch: int,
    end_epoch: int,
    tier: str = "taker",
    *,
    variant: str = "cs_regime_4h_1d_flat",
    leverage: float = 1.5,
    wallet: float = 1000.0,
    params: MomentumParams = DEFAULT_PARAMS,
    deadband: DeadbandParams = DEFAULT_DEADBAND,
    external_throttle=None,
    keep_events: bool = False,
) -> dict:
    """Replay momentum rotation with an optional same-side rebalance deadband.

    Uses taker execution costs (`COST_PROFILES["taker"]`) by default to match
    archived v1.22 accounting exactly; `tier` may also be `"maker"` or `"mixed"`
    only when explicitly testing cost sensitivity.
    """
    if variant not in VARIANTS:
        raise ValueError(f"Unsupported momentum variant: {variant}")
    start, end = int(start_epoch), int(end_epoch)
    left, right, ext = _replay_setup(
        panel, start, end, wallet, leverage, variant, tier, params, external_throttle
    )
    cost = COST_PROFILES[tier]
    book = _Book(float(wallet), panel.coins, variant, cost, keep_events)
    navs = np.empty(right - left + 1)
    exposure = np.empty((right - left, 6)) if ext is not None else None
    navs[0] = peak = wallet
    btc = next(
        (j for j, c in enumerate(panel.coins) if c.split("/")[0] in ("BTC", "BTCUSDT")), None
    )
    if btc is None and variant != "cs_neutral_1d":
        raise ValueError("BTC regime needs real BTC history")
    skipped: Counter = Counter()
    counts: Counter = Counter()
    stats = {
        "max_post_trade_leverage": 0.0,
        "max_pre_trade_leverage": 0.0,
        "max_close_mark_leverage": 0.0,
        "observed_leverage_cap_ok": True,
        "throttled_hours": 0,
    }
    slowed = was_slowed = False
    day = {}
    for ii, k in enumerate(range(left, right)):
        ts = start + ii * HOUR
        prices = panel.opening[k]
        book.settle(panel.opening_credit[k])
        volume = panel.volume[k]
        _observe_leverage(stats, "pre_trade", book, prices, ts, exposure, ii, 0)
        _stops(book, prices, ts, volume)
        active = bool(ext[ii]) if ext is not None else slowed
        if ts % DAY == 0:
            day = panel.daily.get(ts, {})
            _daily_rebalance_deadband(
                book,
                day,
                params,
                btc,
                prices,
                volume,
                leverage * (0.5 if active else 1.0),
                ts,
                skipped,
                deadband.rebalance_band,
                counts,
            )
        cap = leverage * 0.5 if active and not was_slowed else MAX_LEVERAGE
        nav = book.nav(prices)
        _guard(book, prices, volume, cap, ts, nav, _gross_lev(book, prices, nav))
        _observe_leverage(stats, "post_trade", book, prices, ts, exposure, ii, 2)
        stats["throttled_hours"] += int(active)
        book.settle(panel.intrabar_credit[k])
        _stops(book, panel.low[k], ts + HOUR - 1, volume, high=panel.high[k])
        trail_day = panel.daily.get(ts + HOUR, day)
        _trailing(book, panel.high[k], panel.low[k], ts + HOUR, trail_day, params)
        _observe_leverage(stats, "close_mark", book, panel.close[k], ts + HOUR, exposure, ii, 4)
        if k + 1 == right:
            if any(not volume[j] > 0 for j in book.positions):
                raise ValueError("No observed print for terminal liquidation")
            _rebalance_with_band(
                book, {}, panel.close[k], leverage, ts + HOUR - 1, "end_of_study", 0.0, counts
            )
        now = book.nav(panel.close[k])
        if now <= 0 or not np.isfinite(now):
            raise ValueError("Observed non-positive or unmarkable hourly equity")
        navs[ii + 1] = now
        if now > peak:
            peak, slowed = now, False
        elif now < 0.88 * peak:
            slowed = True
        was_slowed = active
    if not np.isclose(navs[-1], wallet + sum(t["net"] for t in book.trades), atol=1e-7, rtol=1e-10):
        raise RuntimeError("Rotation ledger and continuous account do not reconcile")
    if stats["max_post_trade_leverage"] > MAX_LEVERAGE * (1 + 1e-8):
        raise RuntimeError("Gross leverage cap exceeded after execution")
    _finish_stats(stats, book, tier)
    stats["fill_breakdown"] = dict(counts)
    stats["rebalance_band"] = deadband.rebalance_band
    stats["carry_days"] = deadband.carry_days
    stats["carry_weight"] = deadband.carry_weight
    stats["regime_confirm_days"] = deadband.regime_confirm_days
    stats["regime_buffer_pct"] = deadband.regime_buffer_pct
    index = pd.date_range(pd.Timestamp(start, unit="s", tz="UTC"), periods=len(navs), freq="h")
    result = {
        "equity": pd.Series(navs, index=index, name="equity"),
        "trades": book.trades,
        "skipped": dict(skipped),
        "diagnostics": stats,
        "events": book.events,
    }
    if exposure is not None:
        result["exposure_marks"] = pd.DataFrame(
            exposure,
            index=index[:-1],
            columns=["pre_nav", "pre_gross", "post_nav", "post_gross", "close_nav", "close_gross"],
        )
    return result
