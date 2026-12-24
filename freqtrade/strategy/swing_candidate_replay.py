"""Portfolio replay on one underlying execution grid. All trade times are UTC seconds.

The signal is known before a limit is posted. A one-execution-bar passive order needs
a strict trade-through (not just a quoted touch); price improvement is not assumed
within the bar. OHLCV cannot establish queue position. Stops win uncertain
intrabar ties. Favorable movement in the entry candle cannot take profit. Wallet and
drawdown are marked at each execution close, NOT at an unseen intrabar extreme.
"""

from collections import Counter
from dataclasses import dataclass

import numpy as np
import pandas as pd

from freqtrade.strategy.swing_5m_core import CandidateParams, risk_notional


@dataclass(frozen=True)
class ExecutionCost:
    entry_fee: float
    entry_slip: float
    tp_fee: float
    tp_slip: float
    market_fee: float
    market_slip: float

    @property
    def round_trip(self):
        return self.entry_fee + self.entry_slip + self.market_fee + self.market_slip


# Mixed uses passive entry/TP and market stop/signal/time exits. Its conservative
# stop round trip remains 0.16%, matching the old mixed aggregate cost assumption.
COST_PROFILES = {
    "maker": ExecutionCost(0.0002, 0.0002, 0.0002, 0.0002, 0.0002, 0.0002),
    "mixed": ExecutionCost(0.0002, 0.0003, 0.0002, 0.0003, 0.0005, 0.0006),
    "taker": ExecutionCost(0.0005, 0.0006, 0.0005, 0.0006, 0.0005, 0.0006),
}


def _bar_event(j, i, direction, stop, tp, partial_bar, op, worst, best, pending):
    """Price, reason, at-open flag. Stop has priority when OHLC cannot resolve order."""
    if j > i and direction * (op - stop) <= 0:
        return op, "trail" if partial_bar is not None else "stop", True
    if pending:
        return op, pending, True
    if direction * (worst - stop) <= 0:
        return stop, "trail" if partial_bar is not None else "stop", False
    if j > i and partial_bar is None and direction * (best - tp) > 0:
        return tp, "partial", direction * (op - tp) > 0
    return None, "", False


def _limit_levels(tape, i, d, limit, atr, cost, p):
    if tape.volume[i] <= 0:
        return None
    opening = tape.opening[i]
    entry = min(opening, limit) if d == 1 else max(opening, limit)
    no_trade_through = tape.low[i] >= entry if d == 1 else tape.high[i] <= entry
    if no_trade_through:
        return None
    dist = max(p.stop_mult * atr, entry * 0.008)
    stop, tp = entry - d * dist, entry + d * p.tp_r * dist
    if min(stop, tp) <= 0:
        raise ValueError("Candidate price levels would be non-positive")
    neutral = (
        entry
        * (1 + d * (cost.entry_fee + cost.entry_slip))
        / (1 - d * (cost.market_fee + cost.market_slip))
    )
    trail = tape.trail_mult * (p.trail_mult / 2.2)
    return entry, dist, stop, tp, neutral, trail


def _path(tape, signal, cost, p, right):
    """Per-unit filled path, with chronological net P&L known at each execution close."""
    stamp, i, d, limit, atr, _, tag, regime = signal
    levels = _limit_levels(tape, i, d, limit, atr, cost, p)
    if levels is None:
        return None
    entry, dist, stop, tp, neutral, trail = levels
    opposite = tape.exit_long if d == 1 else tape.exit_short
    remaining = 1.0
    gross = funding = weighted_exit = 0.0
    fees, slip = entry * cost.entry_fee, entry * cost.entry_slip
    partial_bar = None
    partial_at = None
    changes = []
    previous = 0.0
    pending_reason = ""
    for j in range(i, int(tape.dates.searchsorted(right))):
        at = int(tape.dates[j])
        if j > i:
            # Opening settlement belongs to the position carried in from the previous candle.
            funding -= d * remaining * tape.funding[j]
            if not pending_reason and (opposite[j] or at - stamp >= tape.horizon):
                pending_reason = "opposite" if opposite[j] else "time_limit"
        volume = tape.volume[j]
        op, cl = tape.opening[j], tape.close[j]
        worst, best = (tape.low[j], tape.high[j]) if d == 1 else (tape.high[j], tape.low[j])
        reason = ""
        fill = None
        fill_time = at + tape.step - 1
        if volume > 0:
            fill, reason, at_open = _bar_event(
                j, i, d, stop, tp, partial_bar, op, worst, best, pending_reason
            )
            if at_open:
                fill_time = at
            if reason == "partial":
                # Conservative price for a resting TP even if price gaps through it.
                gross += d * 0.5 * (tp - entry)
                fees += 0.5 * tp * cost.tp_fee
                slip += 0.5 * tp * cost.tp_slip
                weighted_exit += 0.5 * tp
                remaining = 0.5
                partial_bar = j
                partial_at = fill_time
                stop = neutral
            elif fill is not None:
                gross += d * remaining * (fill - entry)
                fees += remaining * fill * cost.market_fee
                slip += remaining * fill * cost.market_slip
                weighted_exit += remaining * fill
                remaining = 0.0
            if remaining and partial_bar is not None:
                # Only the ATR known at the OPEN of this closed execution bar is
                # used. Its high/low can tighten the stop for the NEXT bar only.
                known_atr = tape.atr_at_open[j]
                if np.isfinite(known_atr) and known_atr > 0:
                    updated = best - d * trail * known_atr
                    stop = max(stop, updated) if d == 1 else min(stop, updated)
        value = gross + funding - fees - slip + d * remaining * (cl - entry)
        changes.append(value - previous)
        previous = value
        if not remaining:
            return (
                entry,
                partial_bar,
                j,
                np.asarray(changes),
                {
                    "pair": tape.pair,
                    "engine": tape.engine,
                    "timeframe": tape.timeframe,
                    "side": "long" if d == 1 else "short",
                    "pattern": tag,
                    "vol_bucket": regime,
                    "entry_time": stamp,
                    "entry_price": float(entry),
                    "entry_atr": float(atr),
                    "initial_stop": float(entry - d * dist),
                    "exit_time": int(fill_time),
                    "exit_price": float(weighted_exit),
                    "last_exit_price": float(fill),
                    "exit_reason": reason,
                    "partial_time": partial_at,
                    "partial_price": float(tp) if partial_at is not None else None,
                    "gross": float(gross),
                    "fees": float(fees),
                    "slippage": float(slip),
                    "funding": float(funding),
                    "net": float(value),
                },
            )
    raise ValueError(f"Unresolved position at end of window: {tape.pair} @ {stamp}")


def _unit_path(tape, signal, cost, params, end, cache):
    # Cache only price/quantity=1 outcomes, not entry admission, sizing or account results.
    # Holding a reference to tape (object identity) prevents accidental id reuse.
    if cache is None:
        return _path(tape, signal, cost, params, end)
    key = (tape, signal, cost, params, end)
    if key not in cache:
        cache[key] = _path(tape, signal, cost, params, end)
    return cache[key]


def _schedule(prepared, start, end, step, cost):
    before = Counter()
    timeline = []
    for tape_index, tape in enumerate(prepared):
        if tape.step != step or tape.dates[0] > start or tape.dates[-1] + step < end:
            raise ValueError("Execution data must cover identical study boundaries")
        for signal in tape.signals:
            ts = signal[0]
            if not start <= ts < end:
                continue
            if ts + tape.horizon >= end:
                before["right_edge"] += 1
                continue
            if not np.isfinite(signal[5]) or signal[5] < max(0.012, 8 * cost.round_trip):
                before["insufficient_space"] += 1
                continue
            timeline.append((ts, tape_index, signal))
    timeline.sort(key=lambda x: (x[0], x[1]))
    return before, timeline


def _mark(increments, k, nav, peak, last, throttled):
    if k > last:
        values = nav + np.cumsum(increments[last + 1 : k + 1])
        peaks = np.maximum.accumulate(np.maximum(values, peak))
        new_high = np.flatnonzero(values > np.r_[peak, peaks[:-1]])
        slowed = np.flatnonzero(values < 0.88 * peaks)
        if len(slowed) or len(new_high):
            throttled = (slowed[-1] if len(slowed) else -1) > (
                new_high[-1] if len(new_high) else -1
            )
        nav, peak, last = float(values[-1]), float(peaks[-1]), k
    return nav, peak, last, throttled


def replay_candidates(
    prepared,
    start_epoch,
    end_epoch,
    tier,
    risk_pct=0.0075,
    engine_weights=None,
    params=None,
    wallet=1000.0,
    unit_cache=None,
):
    """Run all selected engines in ONE account. The right bound excludes candles.

    A simultaneous batch sizes off the last known execution-close equity. Pending
    limits reserve nominal risk until their execution candle closes. After a half
    exit, half of the open quantity is released for subsequent decisions. Positions
    with horizons spanning the final dataset boundary are not opened; intermediate
    walk-forward folds are attribution slices, not fictitious liquidations.
    """
    p = params or CandidateParams()
    cost = COST_PROFILES[tier]
    start, end = int(start_epoch), int(end_epoch)
    if not prepared or not np.isfinite(wallet) or wallet <= 0 or not 0 < risk_pct <= 1:
        raise ValueError("Invalid candidate account")
    step = prepared[0].step
    if end <= start or start % step or end % step:
        raise ValueError("Invalid UTC replay boundaries")
    engines = {t.engine for t in prepared}
    weights = {k: 1 / len(engines) for k in engines} if engine_weights is None else engine_weights
    if (
        set(weights) != engines
        or not all(np.isfinite(w) and 0 < w <= 1 for w in weights.values())
        or not np.isclose(sum(weights.values()), 1.0, rtol=0, atol=1e-12)
    ):
        raise ValueError("Risk budget weights must cover each selected engine and sum to one")
    before, timeline = _schedule(prepared, start, end, step, cost)
    n = (end - start) // step
    increments = np.zeros(n + 1)
    nav = peak = float(wallet)
    last = 0
    throttled = False
    trades = []
    busy = {}
    # Record includes waiting orders as well as filled positions until their effects
    # become observable. Sorting future-known exit times never drives new entries.
    for ts, tidx, sig in timeline:
        tape = prepared[tidx]
        k = (ts - start) // step
        nav, peak, last, throttled = _mark(increments, k, nav, peak, last, throttled)
        busy = {q: x for q, x in busy.items() if x[0] > ts}
        if tape.pair in busy:
            before["pair_busy"] += 1
            continue
        if len(busy) >= 4 or sum(row[1] == sig[2] for row in busy.values()) >= 3:
            before["position_limit"] += 1
            continue
        exposure = 0.0
        for _, _, nominal, entry, half, other in busy.values():
            loc = int((ts - other.dates[0]) // step)
            exposure += (
                nominal
                / entry
                * other.opening[loc]
                * (0.5 if half is not None and ts >= half else 1.0)
            )
        op = tape.opening[sig[1]]
        estimate = min(op, sig[3]) if sig[2] == 1 else max(op, sig[3])
        stop_pct = max(0.008, p.stop_mult * sig[4] / estimate)
        nominal = risk_notional(
            nav, risk_pct, stop_pct, exposure, throttled=throttled, weight=weights[tape.engine]
        )
        if nominal <= 0:
            before["exposure_limit"] += 1
            continue
        outcome = _unit_path(tape, sig, cost, p, end, unit_cache)
        if outcome is None:
            before["unfilled"] += 1
            busy[tape.pair] = (ts + step, sig[2], nominal, estimate, None, tape)
            continue
        entry, part, ex, changes, row = outcome
        row = row.copy()  # Do not scale the cached per-unit result.
        qty = nominal / entry
        increments[k + 1 : k + 1 + len(changes)] += changes * qty
        for key in ("gross", "fees", "slippage", "funding", "net"):
            row[key] *= qty
        row.update(qty=qty, notional=nominal, entry_equity=nav, throttled=bool(throttled))
        trades.append(row)
        busy[tape.pair] = (
            int(tape.dates[ex]) + step,
            sig[2],
            nominal,
            entry,
            None if part is None else int(tape.dates[part]) + step,
            tape,
        )
    index = pd.date_range(
        pd.Timestamp(start, unit="s", tz="UTC"), periods=n + 1, freq=pd.Timedelta(seconds=step)
    )
    curve = pd.Series(wallet + np.cumsum(increments), index=index, name="equity")
    if not np.isclose(curve.iat[-1], wallet + sum(t["net"] for t in trades), atol=1e-7, rtol=1e-10):
        raise RuntimeError("Candidate equity and trade ledger do not reconcile")
    trades.sort(key=lambda t: (t["exit_time"], t["entry_time"], t["pair"]))
    return {"trades": trades, "equity": curve, "skipped": dict(before)}
