"""Continuous historical baselines using existing 5m and 4h entry rules."""

from collections import Counter
from dataclasses import dataclass
from functools import partial

import numpy as np
import pandas as pd

from freqtrade.strategy.price_action import BAR, price_action_4h
from freqtrade.strategy.swing_5m import ATR_MULT, TARGET_R, RiskBook, Rules, levels
from freqtrade.strategy.swing_5m_core import (
    COSTS,
    MAX_OPEN,
    NOTIONAL,
    OPEN_POSITION,
    WALLET,
    Path,
    limit_outcome,
)
from freqtrade.strategy.swing_entries import mark_swings
from scripts.swing_study.five_minute import prepare_5m
from scripts.swing_study.history import STEP, resample
from scripts.swing_study.inputs import contract
from scripts.swing_study.replay import entry_volatility
from user_data.strategies.Swing4hPaper import Swing4hPaper


SECONDS = 300
FOUR_HORIZON = 24 * 3600


@dataclass(frozen=True)
class Entry4h:
    pair: str
    index: int
    entry_time: int
    short: bool
    bucket: str

    @property
    def label_at(self):
        return self.entry_time + FOUR_HORIZON


def prepare_4h(market, coin):
    src = market.candles
    end = src.date.iloc[-1] + STEP
    bars = resample(src, "4h")
    events = price_action_4h(bars, as_of=end)
    frame = mark_swings(bars, events, end)
    model = Swing4hPaper({})
    frame = model.populate_entry_trend(frame, {})
    frame = model.populate_exit_trend(frame, {})
    stamps = pd.DatetimeIndex(src.date).as_unit("s").asi8
    closes = pd.DatetimeIndex(frame.date + BAR).as_unit("s").asi8
    signals = []
    pair = contract(coin)
    vol = entry_volatility(frame, int(BAR.total_seconds())).vol_bucket.to_numpy()
    for i in np.flatnonzero(frame.enter_long | frame.enter_short):
        at = closes[i]
        j = stamps.searchsorted(at)
        if j >= len(stamps) or stamps[j] != at:
            continue
        signals.append(Entry4h(pair, int(j), int(at), bool(frame.enter_short.iat[i]), str(vol[i])))
    flags = []
    for name in ("exit_long", "exit_short"):
        arr = np.zeros(len(src), dtype=bool)
        at = stamps.searchsorted(closes[frame[name].astype(bool).to_numpy()]) - 1
        arr[at[(at >= 0) & (at < len(arr))]] = True
        flags.append(arr)
    path = Path(
        *(src[k].to_numpy() for k in ("open", "high", "low", "close", "volume")),
        *flags,
        market.funding.index.as_unit("s").asi8,
        np.r_[0.0, market.funding.to_numpy().cumsum()],
    )
    return path, signals


def prepare_all(markets, strategy, slope=1):
    paths, signals, starts = {}, [], {}
    for coin, market in markets.items():
        p = contract(coin)
        path, part = (
            prepare_5m(market, coin, Rules(), slope_threshold=0.25 * slope)
            if strategy == "5m"
            else prepare_4h(market, coin)
        )
        paths[p] = path
        signals.extend(part)
        starts[p] = int(market.candles.date.iat[0].timestamp())
    signals.sort(key=lambda x: x.entry_time)
    return signals, paths, starts


def _next_volume(path, j):
    while j < len(path.opening) and path.volume[j] <= 0:
        j += 1
    if j == len(path.opening):
        raise ValueError("Unresolved exit without a positive-volume candle")
    return j


def four_outcome(path, signal, cost, stop, target):
    """Default fixed stop/ROI of Swing4hPaper, intrabar execution on actual 5m bars."""
    i, short = signal.index, signal.short
    if path.volume[i] <= 0:
        return None
    direction = -1 if short else 1
    entry = float(path.opening[i])
    stop_px, target_px = entry * (1 - direction * stop), entry * (1 + direction * target)
    opposite = path.exit_short if short else path.exit_long
    for j in range(i, i + FOUR_HORIZON // SECONDS):
        if j >= len(path.opening):
            return OPEN_POSITION
        if path.volume[j] <= 0:
            continue
        begin = signal.entry_time + (j - i) * SECONDS
        opening = path.opening[j]
        bad = path.high[j] if short else path.low[j]
        good = path.low[j] if short else path.high[j]
        if direction * (opening - target_px) >= 0:
            px, reason, at = target_px, "target", begin
            break
        if direction * (bad - stop_px) <= 0:
            gap = direction * (opening - stop_px) <= 0
            ix, px, reason, at = (
                j,
                opening if gap else stop_px,
                "stop",
                begin if gap else begin + 299,
            )
            break
        if direction * (good - target_px) >= 0:
            px, reason, at = target_px, "target", begin + 299
            break
        if opposite[j]:
            ix = _next_volume(path, j + 1)
            px, reason, at = (
                path.opening[ix],
                "opposite_deep",
                signal.entry_time + (ix - i) * SECONDS,
            )
            break
    else:
        ix = _next_volume(path, i + FOUR_HORIZON // SECONDS)
        px, reason, at = path.opening[ix], "time_24h", signal.entry_time + (ix - i) * SECONDS
    return dict(
        pair=signal.pair,
        timeframe="4h",
        side="short" if short else "long",
        pattern="deep_follow",
        vol_bucket=signal.bucket,
        entry_time=signal.entry_time,
        label_at=signal.label_at,
        entry_price=entry,
        initial_stop=float(stop_px),
        target=float(target_px),
        exit_time=int(at),
        exit_price=float(px),
        exit_reason=reason,
    )


def _funding(path, entry_at, through, qty, direction, *, close_mark=False):
    lo = path.settlements.searchsorted(entry_at, side="right")
    hi = path.settlements.searchsorted(through, side="left" if close_mark else "right")
    return -direction * qty * float(path.cumulative[hi] - path.cumulative[lo])


def _record(raw, path, first, amount, cost):
    """Recompute costs including actual settlement strictly after the entry timestamp."""
    row = dict(raw)
    at = row["exit_time"]
    ix = (at - first) // SECONDS
    if path.volume[ix] <= 0:
        ix = _next_volume(path, ix)
        row["exit_time"] = first + ix * SECONDS
        row["exit_price"] = float(path.opening[ix])
    direction = -1 if row["side"] == "short" else 1
    qty = amount / row["entry_price"]
    fees, slippage = (qty * (row["entry_price"] + row["exit_price"]) * v for v in cost)
    gross = direction * qty * (row["exit_price"] - row["entry_price"])
    funding = _funding(path, row["entry_time"], row["exit_time"], qty, direction)
    return dict(
        row,
        notional=amount,
        gross=gross,
        funding=funding,
        fees=fees,
        slippage=slippage,
        net=gross + funding - fees - slippage,
    )


def _close_and_mark(now, pending, book, paths, starts, cost, rows):
    due = sorted((release, pair) for pair, (release, _, _) in pending.items() if release < now)
    for when, pair in due:
        _, _, row = pending.pop(pair)
        if row is not None:
            book.settle(when, pair, row["net"], row["exit_reason"])
            rows.append(row)
    marked = book.equity
    for p, (_, _, row) in pending.items():
        if row is None or row["entry_time"] >= now:
            continue
        path = paths[p]
        qty = row["notional"] / row["entry_price"]
        direction = -1 if row["side"] == "short" else 1
        close = path.close[(now - starts[p]) // SECONDS - 1]
        marked += direction * qty * (close - row["entry_price"]) - row["notional"] * sum(cost)
        marked += _funding(path, row["entry_time"], now, qty, direction, close_mark=True)
    return marked


def _release_at_open(now, pending, book, rows):
    due = sorted((release, pair) for pair, (release, _, _) in pending.items() if release <= now)
    for when, pair in due:
        _, _, row = pending.pop(pair)
        if row is not None:
            book.settle(when, pair, row["net"], row["exit_reason"])
            rows.append(row)


def baseline_account(prepared, strategy, start, end, tier, sizing, *, stop=1, target=1):
    """Continuous equity; no capital reset or artificial exit across internal folds."""
    signals, paths, starts = prepared
    cost = COSTS[tier]
    rules = Rules()
    book = RiskBook(WALLET, rules)
    rows, pending, skipped = [], {}, Counter()
    left, right = map(lambda x: int(x.timestamp()), (start, end))
    active = iter(s for s in signals if left <= s.entry_time and s.label_at < right)
    next_s = next(active, None)
    times = np.arange(left, right + SECONDS, SECONDS)
    curve = np.empty(len(times))
    default_stop, default_target = abs(Swing4hPaper.stoploss), Swing4hPaper.minimal_roi["0"]
    level_fn = partial(levels, atr_mult=ATR_MULT * stop, target_r=TARGET_R * target)
    for k, time in enumerate(times):
        now = int(time)
        curve[k] = _close_and_mark(now, pending, book, paths, starts, cost, rows)
        _release_at_open(now, pending, book, rows)
        while next_s is not None and next_s.entry_time == now:
            s = next_s
            next_s = next(active, None)
            same = sum(short == s.short for _, short, _ in pending.values())
            reason = book.block(now, s.pair, same) if strategy == "5m" else None
            if s.pair in pending:
                reason = "pair_busy"
            amount = NOTIONAL if sizing == "fixed" else max(0.0, 0.15 * curve[k])
            exposure = sum(
                r["notional"] if r is not None else amount for _, _, r in pending.values()
            )
            if reason is None and (
                amount <= 0 or len(pending) >= MAX_OPEN or exposure + amount > 0.99 * book.equity
            ):
                reason = "capacity"
            if reason:
                skipped[reason] += 1
                continue
            path = paths[s.pair]
            raw = (
                limit_outcome(path, s, cost, price_levels=level_fn)
                if strategy == "5m"
                else four_outcome(path, s, cost, default_stop * stop, default_target * target)
            )
            if raw is OPEN_POSITION:
                raise ValueError("Incomplete trade within OOS interval")
            row = _record(raw, path, starts[s.pair], amount, cost) if raw is not None else None
            if row is None:
                skipped["unfilled"] += 1
                pending[s.pair] = (now + SECONDS, s.short, None)
            else:
                if row["exit_time"] >= right:
                    raise ValueError("Unresolved terminal trade")
                pending[s.pair] = (row["exit_time"], s.short, row)
    if pending or next_s is not None:
        raise ValueError("Unresolved terminal account")
    if not np.isclose(book.equity, curve[-1], rtol=0, atol=1e-8):
        raise ValueError("Final NAV does not reconcile with realized P&L")
    return rows, pd.Series(curve, index=pd.to_datetime(times, unit="s", utc=True)), dict(skipped)
