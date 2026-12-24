"""Offline funding-conditioned reversals. Signals, settlements and execution have separate clocks.

Signals are the closed-bar v1.21 reversal (1h) or the Swing4hPaper deep/follow rule (4h).
Funding decisions use the last 90 individually settled observations, including the latest;
the raw-rate alternative still requires that warmup. For flat funding, Z is undefined: only
the raw-rate branch is usable. An asof never rounds a settlement backward to an earlier decision.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from types import SimpleNamespace

import numpy as np
import pandas as pd

from freqtrade.strategy.price_action import BAR, price_action_4h
from freqtrade.strategy.swing_candidate_replay import COST_PROFILES
from freqtrade.strategy.swing_candidates import (
    PreparedEngine,
    _bars,
    prepare_from_frame,
    prepare_reversal,
)
from freqtrade.strategy.swing_entries import follow_offsets, mark_swings
from freqtrade.strategy.swing_factors import closed_atr_series


HOUR = 3600
NS = 1_000_000_000
LEVERAGE = 2.5


@dataclass(frozen=True)
class FundingParams:
    short_z: float = 1.5
    long_z: float = -1.0
    short_rate: float = 0.0003
    long_rate: float = 0.0
    stop_atr: float = 2.0
    tp_r: float = 2.0
    trail_atr: float = 2.5

    def __post_init__(self):
        if not all(np.isfinite(v) for v in vars(self).values()):
            raise ValueError("Non-finite funding reversal parameter")
        if not (self.long_z < 0 < self.short_z and self.long_rate < self.short_rate):
            raise ValueError("Invalid funding thresholds")
        if min(self.stop_atr, self.tp_r, self.trail_atr) <= 0:
            raise ValueError("Invalid ATR/target multiple")


@dataclass(eq=False)
class FundingTape:
    base: PreparedEngine
    # Keyed by the exact signal decision UTC second: (known count <=90, latest raw rate, Z).
    features: dict
    # Credits in USD per single unit of a SHORT. At-open vs strictly-after-open events.
    at_open: np.ndarray
    after_open: np.ndarray


def funding_features(rates, decisions):
    """No rounding: a hh:00:00.001 publication is unavailable at hh:00:00.000."""
    idx = pd.DatetimeIndex(rates.index)
    if idx.tz is None or not idx.is_monotonic_increasing or idx.has_duplicates:
        raise ValueError("Funding must be ordered, timezone aware and unique")
    raw = rates.to_numpy(dtype=float)
    if not np.isfinite(raw).all():
        raise ValueError("Non-finite funding")
    stamp = np.asarray(decisions, dtype=np.int64)
    found = np.searchsorted(idx.as_unit("ns").asi8, stamp * NS, side="right") - 1
    values = pd.Series(raw)
    rolling = values.rolling(90)
    z = ((values - rolling.mean()) / rolling.std(ddof=0).replace(0.0, np.nan)).to_numpy()
    return {
        int(s): (min(i + 1, 90), raw[i], z[i]) if i >= 0 else (0, np.nan, np.nan)
        for s, i in zip(stamp, found, strict=True)
    }


def funding_rejection(direction, feature, params):
    count, rate, z = feature
    if count < 90:
        return "funding_warmup"
    if direction == 1:
        return None if z <= params.long_z or rate <= params.long_rate else "funding_not_flushed"
    if direction == -1:
        return None if z >= params.short_z or rate >= params.short_rate else "funding_not_crowded"
    raise ValueError("Invalid direction")


def _four_hour_base(market, pair):
    bars = _bars(market.candles, 4 * HOUR)
    cutoff = bars.date.iloc[-1] + BAR
    frame = mark_swings(bars, price_action_4h(bars, as_of=cutoff), cutoff)
    frame["enter_tag"] = ""
    for side in ("long", "short"):
        # Identical to Swing4hPaper.populate_entry_trend; no bot/strategy instance required.
        active = follow_offsets(frame, short=side == "short").gt(0)
        frame["enter_" + side] = active
        frame.loc[active, "enter_tag"] = "deep_" + side + "_follow"
    frame["exit_long"], frame["exit_short"] = frame.swing_top, frame.swing_bottom
    frame["entry_atr"] = closed_atr_series(frame, BAR)
    # No cost/space gate exists in this historical four-hour entry rule.
    frame["expected_move_pct"] = np.nan
    return prepare_from_frame(market, pair, "4h", "reversal", frame, 96, 2.5)


def prepare_funding_reversal(market, pair, timeframe):
    """Prepare once; rates are raw numbers and credits are signed rate * actual mark."""
    if timeframe not in ("1h", "4h"):
        raise ValueError("Use 1h or 4h")
    rates = market.funding_rates
    if rates is None or not rates.index.equals(market.funding.index):
        raise ValueError("Need matching exact funding-rate and settlement-credit timestamps")
    # v1.21 signal preparation also binds an aligned funding grid. Feed the strictly
    # signal-only builder no settlements; preserve exact instants in the new tape.
    inputs = SimpleNamespace(candles=market.candles, funding=market.funding.iloc[:0])
    base = (
        prepare_reversal(inputs, pair, timeframe)
        if timeframe == "1h"
        else _four_hour_base(inputs, pair)
    )
    if base.step != HOUR:
        raise ValueError("v1.22 needs the hourly execution tape")
    feats = funding_features(rates, [s[0] for s in base.signals])
    at = pd.DatetimeIndex(rates.index).as_unit("ns").asi8
    unit_credits = market.funding.to_numpy(dtype=float)
    if not np.isfinite(unit_credits).all():
        raise ValueError("Non-finite settlement credits")
    slots, rem = np.divmod(at - int(base.dates[0]) * NS, HOUR * NS)
    valid = (slots >= 0) & (slots < len(base.dates))
    exact = np.zeros(len(base.dates))
    later = np.zeros_like(exact)
    for bucket, output in ((rem == 0, exact), (rem != 0, later)):
        ix = valid & bucket
        np.add.at(output, slots[ix], unit_credits[ix])
    # For legacy comparison ONLY (no new-A decisions use this approximate aligned field).
    base.funding = exact + later
    return FundingTape(base, feats, exact, later)


@dataclass
class _Position:
    tape: FundingTape
    entry_time: int
    direction: int
    entry: float
    atr: float
    initial: float
    remaining: float
    initial_stop: float
    stop: float
    target: float
    tag: str
    entry_equity: float
    throttled: bool
    partial_time: int | None = None
    gross: float = 0.0
    fees: float = 0.0
    slippage: float = 0.0
    funding: float = 0.0
    weighted_exit: float = 0.0


def replay_funding_reversal(  # noqa: C901 (chronological execution order is intentional)
    tapes,
    start_epoch,
    end_epoch,
    tier,
    *,
    risk_pct=0.0075,
    filtered=True,
    params=None,
    wallet=1000.0,
    external_throttle=None,
    finalize=True,
):
    """Chronological hourly account, no trade-path forecasts; marked NAV at each close.

    Maker/Mixed entries require strict trade-through; Taker enters at the next open.
    The resting partial TP needs strict price traversal in all fee scenarios.
    The maker scenario still charges taker fees/slippage on stops, forced cuts and time exits.
    Events exactly at open settle previous exposure; gap/time exits occur next, then delayed
    in-hour settlements, then intrabar passive fills/stops. Tick order within a bar is unknown.
    Simultaneous entry budgets are reserved without using later fill outcomes. Leverage is
    enforced on observed opens/closes and order admission; intrabar prices/gaps can overshoot.
    Pre/post/close marks are pre-action OPEN, post-open-order OPEN and pre-cap/terminal
    CLOSE respectively. Passive fills are modeled intrabar; a fill-time estimate marks
    the executing contract at its fill quote and all others at their observable opens.
    This is not a claim about simultaneous intrabar quotes.
    """
    p = params or FundingParams()
    cost, market_cost = COST_PROFILES[tier], COST_PROFILES["taker"]
    exit_fee, exit_slip = market_cost.market_fee, market_cost.market_slip
    start, end = int(start_epoch), int(end_epoch)
    if not tapes or start >= end or start % HOUR or end % HOUR or not 0 < risk_pct <= 1:
        raise ValueError("Invalid funding study configuration")
    if not np.isfinite(wallet) or wallet <= 0:
        raise ValueError("Invalid wallet")
    if len({t.base.pair for t in tapes}) != len(tapes):
        raise ValueError("One reversal strategy per contract per replay")
    dates = pd.date_range(
        pd.Timestamp(start, unit="s", tz="UTC"), pd.Timestamp(end, unit="s", tz="UTC"), freq="h"
    )
    n = len(dates) - 1
    if external_throttle is not None:
        ext = external_throttle.reindex(dates[:-1])
        if ext.isna().any() or not pd.api.types.is_bool_dtype(ext):
            raise ValueError("External throttle must cover all hourly opens with booleans")
        ext = ext.to_numpy(dtype=bool)
    else:
        ext = None
    schedule = defaultdict(list)
    skipped = Counter()
    proposed = passed = 0
    audit_events = []
    for tape in sorted(tapes, key=lambda t: t.base.pair):
        base = tape.base
        if base.dates[-1] + HOUR < end:
            raise ValueError(f"{base.pair}: execution data ends before requested account")
        for sig in base.signals:
            ts, _, d = sig[:3]
            if not start <= ts < end:
                continue
            proposed += 1
            reason = funding_rejection(d, tape.features[ts], p) if filtered else None
            audit_events.append(
                {"time": ts, "pair": base.pair, "reason": reason or "passed_funding"}
            )
            if reason:
                skipped[reason] += 1
                continue
            passed += 1
            # Fixed space veto from v1.21 1h; not part of the original 4h rule.
            if base.timeframe == "1h" and sig[5] < max(
                0.012, 8 * (cost.entry_fee + cost.entry_slip + exit_fee + exit_slip)
            ):
                skipped["insufficient_space"] += 1
                continue
            schedule[(ts - start) // HOUR].append((tape, sig))
    cash = peak = float(wallet)
    slowed = False
    cap_cuts = ambiguous_funding = 0
    stats = {
        "observed_leverage_cap_ok": True,
        "max_pre_trade_leverage": 0.0,
        "max_post_trade_leverage": 0.0,
        "max_close_mark_leverage": 0.0,
        "max_exact_fill_leverage": 0.0,
        "max_intrabar_fill_estimate_leverage": 0.0,
        "max_order_reservation_leverage": 0.0,
        "checked_exact_fills": 0,
        "checked_intrabar_fills": 0,
    }
    marks = np.empty((n, 6)) if ext is not None else None
    positions, trades = {}, []
    gross_exposure = np.zeros(n + 1)
    equity = np.empty(n + 1)
    equity[0] = cash

    def fill(pos, qty, price, fee, slip, at, why):
        nonlocal cash
        qty = min(qty, pos.remaining)
        gross = pos.direction * qty * (price - pos.entry)
        commission, spread = qty * price * fee, qty * price * slip
        cash += gross - commission - spread
        pos.gross += gross
        pos.fees += commission
        pos.slippage += spread
        pos.weighted_exit += qty * price
        pos.remaining -= qty
        if pos.remaining == 0:
            base = pos.tape.base
            trades.append(
                {
                    "pair": base.pair,
                    "engine": "funding_reversal" if filtered else "unfiltered_reversal",
                    "timeframe": base.timeframe,
                    "pattern": pos.tag,
                    "side": "long" if pos.direction == 1 else "short",
                    "entry_time": pos.entry_time,
                    "exit_time": at,
                    "entry_price": pos.entry,
                    "entry_atr": pos.atr,
                    "initial_stop": pos.initial_stop,
                    "entry_equity": pos.entry_equity,
                    "exit_price": pos.weighted_exit / pos.initial,
                    "last_exit_price": price,
                    "exit_reason": why,
                    "qty": pos.initial,
                    "notional": pos.initial * pos.entry,
                    "throttled": pos.throttled,
                    "gross": pos.gross,
                    "fees": pos.fees,
                    "slippage": pos.slippage,
                    "funding": pos.funding,
                    "partial_time": pos.partial_time,
                    "partial_price": pos.target if pos.partial_time is not None else None,
                    "net": pos.gross + pos.funding - pos.fees - pos.slippage,
                }
            )
            del positions[base.pair]

    def settle(pos, credit):
        nonlocal cash
        amount = -pos.direction * pos.remaining * credit
        cash += amount
        pos.funding += amount

    def mark(k, at_close=False, quote=None):
        # An isolated intrabar fill establishes just that instrument's execution price.
        nav, gross = cash, 0.0
        for pos in positions.values():
            b = pos.tape.base
            i = (start - int(b.dates[0])) // HOUR + k
            px = b.close[i] if at_close else b.opening[i]
            if quote is not None and quote[0] == b.pair:
                px = quote[1]
            nav += pos.direction * pos.remaining * (px - pos.entry)
            gross += pos.remaining * px
        return nav, gross

    def observe(key, nav, gross, stamp, k=None, offset=None):
        if k is not None and marks is not None:
            marks[k, offset : offset + 2] = (nav, gross)
        if nav > 0:
            leverage = gross / nav
            stats["max_" + key + "_leverage"] = max(stats["max_" + key + "_leverage"], leverage)
        else:
            leverage = np.inf
        if leverage > LEVERAGE * (1 + 1e-8):
            stats["observed_leverage_cap_ok"] = False
            stats[key + "_cap_breaches"] = stats.get(key + "_cap_breaches", 0) + 1
            stats.setdefault("first_" + key + "_cap_breach_utc", stamp)

    def check_fill(k, stamp, *, at_close=False, quote=None):
        # All OPEN/CLOSE executions have same-grid marks. Intrabar fills cannot know
        # every contemporaneous cross-coin quote; preserve the estimate and withhold
        # qualification if even this observable-anchor check exceeds the hard cap.
        key = "exact_fill" if quote is None else "intrabar_fill_estimate"
        count = "checked_exact_fills" if quote is None else "checked_intrabar_fills"
        stats[count] += 1
        observe(key, *mark(k, at_close, quote), stamp)

    def cap(stamp, k, at_close):
        nonlocal cap_cuts
        nav, gross = cash, 0.0
        quotes = []
        for pos in positions.values():
            b = pos.tape.base
            i = (start - int(b.dates[0])) // HOUR + k
            price = b.close[i] if at_close else b.opening[i]
            nav += pos.direction * pos.remaining * (price - pos.entry)
            gross += pos.remaining * price
            quotes.append((pos, price, b.volume[i]))
        if gross > max(nav, 0.0) * LEVERAGE + 1e-9:
            # Solve (G-x) <= L*(NAV-x*c); fees must not push the resized book over the cap.
            fraction = min(
                1.0, (gross - LEVERAGE * nav) / (gross * (1 - LEVERAGE * (exit_fee + exit_slip)))
            )
            for pos, px, volume in quotes:
                if volume <= 0:
                    raise ValueError("Cannot enforce leverage on non-executable bar")
                fill(pos, pos.remaining * fraction, px, exit_fee, exit_slip, stamp, "leverage_cut")
                check_fill(k, stamp, at_close=at_close)
            nav -= gross * fraction * (exit_fee + exit_slip)
            gross *= 1 - fraction
            cap_cuts += 1
        if nav <= 0:
            raise ValueError("Account insolvent before leverage enforcement")
        if gross > nav * LEVERAGE * (1 + 1e-8):
            raise RuntimeError("Leverage cap cannot be restored at executable mark")
        return nav, gross

    def enter(orders, k, ts, nav, throttle):
        nonlocal cash
        for tape, i, d, entry, atr, qty, tag in orders:
            b = tape.base
            not_traversed = b.low[i] >= entry if d == 1 else b.high[i] <= entry
            if b.volume[i] <= 0 or (tier != "taker" and not_traversed):
                skipped["unfilled"] += 1
                continue
            fee, slip = qty * entry * cost.entry_fee, qty * entry * cost.entry_slip
            stop = entry - d * p.stop_atr * atr
            positions[b.pair] = _Position(
                tape,
                ts,
                d,
                entry,
                atr,
                qty,
                qty,
                stop,
                stop,
                entry + d * p.tp_r * p.stop_atr * atr,
                tag,
                nav,
                throttle,
                fees=fee,
                slippage=slip,
            )
            cash -= fee + slip
            check_fill(k, ts, quote=None if tier == "taker" else (b.pair, entry))

    for k in range(n):
        ts = start + k * HOUR
        last_at = ts + HOUR - 1
        if not positions and k not in schedule:
            equity[k + 1] = cash
            if marks is not None:
                marks[k] = (cash, 0.0, cash, 0.0, cash, 0.0)
            continue
        for pos in positions.values():
            tape, b = pos.tape, pos.tape.base
            i = (ts - int(b.dates[0])) // HOUR
            settle(pos, tape.at_open[i])
        observe("pre_trade", *mark(k), ts, k, 0)
        for pos in tuple(positions.values()):
            b = pos.tape.base
            i = (ts - int(b.dates[0])) // HOUR
            op = b.opening[i]
            gap = pos.direction * (op - pos.stop) <= 0
            timed = ts - pos.entry_time >= b.horizon
            if (gap or timed) and b.volume[i] > 0:
                why = ("stop" if pos.partial_time is None else "trail") if gap else "time_limit"
                fill(pos, pos.remaining, op, exit_fee, exit_slip, ts, why)
                check_fill(k, ts)
        nav, exposure = cap(ts, k, False)
        # Opening gaps and settled fees are now known. Do not spend an unrealized intrabar gain.
        if nav > peak:
            peak, slowed = nav, False
        elif nav < peak * 0.88:
            slowed = True
        throttle = bool(ext[k]) if ext is not None else slowed
        orders = []
        reserved_fees = 0.0
        reserved_mark = exposure
        for tape, sig in schedule.get(k, ()):
            b = tape.base
            _, i, d, limit, atr, _, tag, _ = sig
            if b.pair in positions:
                skipped["pair_busy"] += 1
                continue
            # Limit known from the previous close; do not assume intrabar improvement.
            entry = (
                b.opening[i]
                if tier == "taker"
                else (min(b.opening[i], limit) if d == 1 else max(b.opening[i], limit))
            )
            distance = p.stop_atr * atr
            if min(entry - d * distance, entry + d * p.tp_r * distance) <= 0:
                skipped["unreachable_price_level"] += 1
                continue
            # Reserve fees and any adverse difference between fill limit and observable open.
            reserve_price = max(entry, b.opening[i])
            spare = max(0.0, LEVERAGE * nav - exposure)
            qty = min(
                nav * risk_pct * (0.5 if throttle else 1) / distance,
                spare / (reserve_price + LEVERAGE * entry * (cost.entry_fee + cost.entry_slip)),
            )
            if qty * entry <= 1e-9:
                skipped["exposure_limit"] += 1
                continue
            exposure += qty * (
                reserve_price + LEVERAGE * entry * (cost.entry_fee + cost.entry_slip)
            )
            reserved_fees += qty * entry * (cost.entry_fee + cost.entry_slip)
            reserved_mark += qty * reserve_price
            observe("order_reservation", nav - reserved_fees, reserved_mark, ts)
            orders.append((tape, i, d, entry, atr, qty, tag))

        if tier == "taker":
            enter(orders, k, ts, nav, throttle)
        observe("post_trade", *mark(k), ts, k, 2)
        # Fractional-millisecond settlement is not visible to the sizing decision.
        # Taker entries are already filled; modeled passive fills belong after it.
        for pos in positions.values():
            i = (ts - int(pos.tape.base.dates[0])) // HOUR
            credit = pos.tape.after_open[i]
            if credit:
                settle(pos, credit)
                ambiguous_funding += 1
        if tier != "taker":
            enter(orders, k, ts, nav, throttle)
        for pos in tuple(positions.values()):
            b, d = pos.tape.base, pos.direction
            i = (ts - int(b.dates[0])) // HOUR
            if b.volume[i] <= 0:
                continue
            worst, best = (b.low[i], b.high[i]) if d == 1 else (b.high[i], b.low[i])
            if d * (worst - pos.stop) <= 0:
                fill(
                    pos,
                    pos.remaining,
                    pos.stop,
                    exit_fee,
                    exit_slip,
                    last_at,
                    "stop" if pos.partial_time is None else "trail",
                )
                check_fill(k, last_at, quote=(b.pair, pos.stop))
                continue
            if ts > pos.entry_time and pos.partial_time is None and d * (best - pos.target) > 0:
                pos.partial_time = last_at
                fill(
                    pos,
                    pos.remaining / 2,
                    pos.target,
                    cost.tp_fee,
                    cost.tp_slip,
                    last_at,
                    "half_tp",
                )
                check_fill(k, last_at, quote=(b.pair, pos.target))
                pos.stop = (
                    pos.entry
                    * (1 + d * (cost.entry_fee + cost.entry_slip))
                    / (1 - d * (exit_fee + exit_slip))
                )
            atr = b.atr_at_open[i]
            if pos.partial_time is not None and np.isfinite(atr) and atr > 0:
                next_stop = best - d * p.trail_atr * atr
                pos.stop = max(pos.stop, next_stop) if d == 1 else min(pos.stop, next_stop)
        observe("close_mark", *mark(k, at_close=True), ts + HOUR, k, 4)
        nav, gross_exposure[k + 1] = cap(last_at, k, True)
        if k == n - 1 and finalize:
            for pos in tuple(positions.values()):
                b = pos.tape.base
                i = (ts - int(b.dates[0])) // HOUR
                if b.volume[i] <= 0:
                    raise ValueError("Cannot terminal-close an untradable contract")
                fill(pos, pos.remaining, b.close[i], exit_fee, exit_slip, last_at, "study_end")
                check_fill(k, last_at, at_close=True)
            nav = cash
            gross_exposure[k + 1] = 0.0
        equity[k + 1] = nav
        if nav > peak:
            peak, slowed = nav, False
        elif nav < peak * 0.88:
            slowed = True
    if finalize and not np.isclose(
        equity[-1], wallet + sum(t["net"] for t in trades), rtol=1e-10, atol=1e-7
    ):
        raise RuntimeError("Ledger does not reconcile to terminal equity")
    result = {
        "equity": pd.Series(equity, index=dates, name="equity"),
        "gross_exposure": pd.Series(gross_exposure, index=dates, name="gross_exposure"),
        "audit_events": audit_events,
        "trades": trades,
        "skipped": dict(skipped),
        "diagnostics": {
            "proposed": proposed,
            "passed_funding": passed,
            "filtered": proposed - passed,
            **stats,
            "leverage_rebalances": cap_cuts,
            "delayed_settlements_on_carried_positions": ambiguous_funding,
            "open_positions": len(positions),
        },
    }
    if marks is not None:
        result["exposure_marks"] = pd.DataFrame(
            marks,
            index=dates[:-1],
            columns=["pre_nav", "pre_gross", "post_nav", "post_gross", "close_nav", "close_gross"],
        )
    return result
