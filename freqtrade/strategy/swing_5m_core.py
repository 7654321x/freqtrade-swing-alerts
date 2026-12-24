"""Shared 5m replay contract. This module depends only on the runtime strategy."""

from collections import Counter
from dataclasses import dataclass
from typing import Literal

import numpy as np

from freqtrade.strategy.swing_5m import HORIZON, STEP, RiskBook, levels


CostTier = Literal["maker", "mixed", "taker"]
NOTIONAL = 150.0
STEP_SECONDS = int(STEP.total_seconds())
WALLET = 1000.0
MAX_OPEN = 2
COSTS = {"maker": (0.0002, 0.0002), "mixed": (0.0004, 0.0004), "taker": (0.0005, 0.0006)}


@dataclass(frozen=True)
class Signal:
    pair: str
    index: int
    entry_time: int
    short: bool
    pattern: str
    atr: float
    bucket: str
    space: float

    @property
    def label_at(self):
        return self.entry_time + HORIZON * STEP_SECONDS


@dataclass
class Path:
    opening: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    exit_long: np.ndarray
    exit_short: np.ndarray
    settlements: np.ndarray
    cumulative: np.ndarray


# A filled position whose exit is not yet observable in a live replay window.
OPEN_POSITION = object()


def limit_outcome(path, signal, cost, *, price_levels=levels):
    """Use the next open as the quote proxy. An untouched limit expires after one candle."""
    fee, slip = cost
    i, short = signal.index, signal.short
    d = -1 if short else 1
    quote = path.opening[i]
    limit = path.close[i - 1]
    entry = float(max(quote, limit) if short else min(quote, limit))
    # Do not award a fill on a touch with unknown queue priority.
    if path.volume[i] <= 0 or (path.high[i] <= entry if short else path.low[i] >= entry):
        return None
    initial, arm, neutral, target = price_levels(entry, signal.atr, short, fee, fee)
    stop = initial
    opposite = path.exit_short if short else path.exit_long
    armed = False
    for j in range(i, i + HORIZON):
        if j >= len(path.opening):
            return OPEN_POSITION
        if path.volume[j] <= 0:
            continue  # No observable fill on a zero-volume candle.
        start = signal.entry_time + (j - i) * STEP_SECONDS
        best = path.low[j] if short else path.high[j]
        worst = path.high[j] if short else path.low[j]
        opening = path.opening[j]
        if j > i and d * (opening - target) >= 0:
            rate, reason, at = target, "target", start
            break
        if d * (worst - stop) <= 0:
            rate = max(stop, opening) if short else min(stop, opening)
            reason = "breakeven" if armed else "stop"
            at = start if d * (opening - stop) <= 0 else start + STEP_SECONDS - 1
            break
        # Favorable movement in a limit-fill candle might precede the entry.
        if j > i and d * (best - target) >= 0:
            rate, reason, at = target, "target", start + STEP_SECONDS - 1
            break
        if opposite[j]:
            if j + 1 >= len(path.opening):
                return OPEN_POSITION
            rate, reason, at = path.opening[j + 1], "opposite_deep", start + STEP_SECONDS
            break
        if j > i and d * (best - arm) >= 0:
            armed, stop = True, neutral  # First active on the following candle.
    else:
        if i + HORIZON >= len(path.opening):
            return OPEN_POSITION
        rate, reason, at = path.opening[i + HORIZON], "time_4h", signal.label_at

    quantity = NOTIONAL / entry
    turnover = (entry + rate) * quantity
    stamps = path.settlements
    lo, hi = stamps.searchsorted(signal.entry_time), stamps.searchsorted(at, side="right")
    funding = -d * quantity * (path.cumulative[hi] - path.cumulative[lo])
    gross = d * (rate - entry) * quantity
    fees, slippage = turnover * fee, turnover * slip
    return dict(
        pair=signal.pair,
        timeframe="5m",
        side="short" if short else "long",
        pattern=signal.pattern,
        vol_bucket=signal.bucket,
        entry_atr=signal.atr,
        expected_move_pct=signal.space,
        entry_time=signal.entry_time,
        label_at=signal.label_at,
        entry_price=entry,
        initial_stop=initial,
        target=target,
        exit_time=at,
        exit_price=float(rate),
        exit_reason=reason,
        gross=float(gross),
        funding=float(funding),
        fees=float(fees),
        slippage=float(slippage),
        net=float(gross + funding - fees - slippage),
    )


def portfolio(signals, paths, cost, rules, *, wallet=WALLET, on_skip=None):
    """Each fold starts flat. Commit future P&L only when the relevant fill becomes known."""
    book = RiskBook(wallet, rules)
    pending = {}
    records = []
    skipped = Counter()

    def release(now):
        due = sorted((when, pair) for pair, (when, _, _) in pending.items() if when <= now)
        for when, pair in due:
            _, _, trade = pending.pop(pair)
            if trade is not None:
                book.settle(when, pair, trade["net"], trade["exit_reason"])
                records.append(trade)

    for s in signals:
        release(s.entry_time)
        same = sum(short == s.short for _, short, _ in pending.values())
        reason = book.block(s.entry_time, s.pair, same)
        if s.pair in pending:
            reason = "pair_busy"
        if reason is None and (
            len(pending) >= MAX_OPEN or (len(pending) + 1) * NOTIONAL > 0.99 * book.equity
        ):
            reason = "capacity"
        if reason:
            if on_skip:
                on_skip(s, reason)
            skipped[reason] += 1
            continue
        record = limit_outcome(paths[s.pair], s, cost)
        if record is OPEN_POSITION:
            pending[s.pair] = (float("inf"), s.short, None)
            continue
        if record is None:
            if on_skip:
                on_skip(s, "unfilled")
            skipped["unfilled"] += 1
        # Both a filled and a waiting order reserve the slot throughout the entry bar.
        release_at = record["exit_time"] if record is not None else s.entry_time + STEP_SECONDS
        pending[s.pair] = (release_at, s.short, record)
    release(float("inf"))
    return records, dict(skipped)


@dataclass(frozen=True)
class CandidateParams:
    """Opt-in research parameters; the live paper strategy keeps its frozen legacy defaults."""

    stop_mult: float = 1.8
    tp_r: float = 1.8
    trail_mult: float = 2.2
    slope: float = 0.25

    def __post_init__(self):
        if not all(
            np.isfinite(x) and x > 0
            for x in (self.stop_mult, self.tp_r, self.trail_mult, self.slope)
        ):
            raise ValueError("Candidate parameters must be finite positive numbers")


def risk_notional(equity, risk_pct, stop_dist_pct, exposure, *, throttled=False, weight=1.0):
    """Budget risk from latest equity, subject to a per-position and total nominal limit."""
    if not all(np.isfinite(x) for x in (equity, risk_pct, stop_dist_pct, exposure, weight)):
        raise ValueError("Non-finite position sizing input")
    if not 0 < risk_pct <= 1 or not 0 < weight <= 1 or stop_dist_pct <= 0 or exposure < 0:
        raise ValueError("Invalid position sizing input")
    if equity <= 0:
        return 0.0
    risk = equity * risk_pct * weight * (0.5 if throttled else 1.0)
    return min(risk / max(stop_dist_pct, 0.008), equity * 1.5, max(0.0, 3.0 * equity - exposure))
