"""Independent short sleeves. Precompute each distinct exit path once per signal."""

from dataclasses import dataclass
from itertools import product

import numpy as np
import pandas as pd

from freqtrade.strategy.chan_structure import SECONDS
from freqtrade.strategy.price_action import price_action_snapshot
from freqtrade.strategy.swing_entries import top_short_events
from freqtrade.strategy.swing_factors import short_factors
from scripts.check_swing_alerts import HORIZON
from scripts.check_swing_top_short import FEE, SLIPPAGE
from scripts.swing_study.history import STEP, resample


NOTIONAL = 150.0
STOPS = (0.01, 0.015, 0.02, 0.03)
REWARDS = (1.5, 2.0, 2.5, 3.0)
BASE = (0.03, 2.0)
STEP_SECONDS = int(STEP.total_seconds())


@dataclass
class Replay:
    events: pd.DataFrame
    outcomes: dict
    counts: dict


def exit_path(opens, highs, lows, last_close, stop, reward):
    """Resolve a 5m gap first. For ambiguous hits inside the same bar the stop wins."""
    entry = opens[:, 0]
    ceiling = entry * (1 + stop)
    floor = entry * (1 - stop * reward)
    up, down = highs >= ceiling[:, None], lows <= floor[:, None]
    touched = up | down
    hit = touched.any(axis=1)
    i = np.where(hit, touched.argmax(axis=1), opens.shape[1] - 1)
    row = np.arange(len(entry))
    opening = opens[row, i]
    stopped = hit & up[row, i] & (opening > floor)
    price = np.where(stopped, np.maximum(opening, ceiling), np.where(hit, floor, last_close))
    reason = np.select([stopped, hit], ["stop", "target"], default="timeout")
    return i, price, reason


def settle(market, start, stop_at, entry, exit_price):
    """Match Freqtrade's inclusive settlement timestamps for a 1x short."""
    stamps = market.funding.index.as_unit("s").asi8
    cumulative = np.r_[0.0, market.funding.to_numpy().cumsum()]
    funding = (
        cumulative[stamps.searchsorted(stop_at, "right")] - cumulative[stamps.searchsorted(start)]
    )
    qty = NOTIONAL / entry
    turnover = (entry + exit_price) * qty
    return pd.DataFrame(
        {
            "exit_time": stop_at,
            "exit_price": exit_price,
            "gross": (entry - exit_price) * qty,
            "funding": funding * qty,
            "fees": turnover * FEE,
            "slippage": turnover * SLIPPAGE,
        }
    )


def prepare(market, coin, tf, fold, start=None, exits=None):
    seconds = SECONDS[tf]
    interval = pd.Timedelta(seconds=seconds)
    src = market.candles
    if start is not None:
        # Enough prefix for the full factor buffer and the unfinished first bucket.
        src = src.loc[src.date >= start - interval * 100].reset_index(drop=True)
    bars = resample(src, tf)
    as_of = src.date.iloc[-1] + STEP
    signals, _ = price_action_snapshot(bars, as_of=as_of, interval=interval)
    events = top_short_events(bars, signals, as_of=as_of, interval=interval)
    if start is not None:
        events = [event for event in events if event["closed_at"] >= int(start.timestamp())]
    counts = {"raw": len(events), "immature": 0, "no_volume": 0, "eligible": 0, "factor_ready": 0}
    if not events:
        return Replay(pd.DataFrame(), {}, counts)
    features = short_factors(bars, events, seconds)
    frame = pd.DataFrame(events).join(features, on="time")
    dates = pd.DatetimeIndex(src.date).as_unit("s").asi8
    n = HORIZON * seconds // STEP_SECONDS
    entry_at = dates.searchsorted(frame.closed_at.to_numpy())
    complete = entry_at + n <= len(src)
    counts["immature"] = int((~complete).sum())
    frame = frame.loc[complete]
    entry_at = entry_at[complete]
    if not np.array_equal(dates[entry_at], frame.closed_at.to_numpy()):
        raise ValueError("Entry must be the next open")
    missing = np.r_[0, (src.volume.to_numpy() <= 0).cumsum()]
    valid = missing[entry_at + n] == missing[entry_at]
    counts["no_volume"] = int((~valid).sum())
    frame = frame.loc[valid].reset_index(drop=True)
    if frame.empty:
        return Replay(frame, {}, counts)
    index = entry_at[valid, None] + np.arange(n)
    opens, highs, lows = (src[key].to_numpy()[index] for key in ("open", "high", "low"))
    first, last = opens[:, 0], src.close.to_numpy()[index[:, -1]]
    frame["entry_price"] = first
    frame["down"] = (last < frame.price).astype(int)
    frame["return_6_pct"] = (last / frame.price - 1) * 100
    frame["label_at"] = frame.closed_at + HORIZON * seconds
    frame["regime"] = frame.regime.fillna("unknown")
    counts["eligible"] = len(frame)
    counts["factor_ready"] = int(frame.regime.ne("unknown").sum())
    outcomes = {}
    for stop, reward in exits if exits is not None else product(STOPS, REWARDS):
        i, price, reason = exit_path(opens, highs, lows, last, stop, reward)
        # Protective orders are timestamped to the 5m bar open, a timed exit to the last close.
        exit_time = np.where(reason == "timeout", frame.label_at, dates[index[:, 0] + i])
        result = settle(market, frame.closed_at.to_numpy(), exit_time, first, price)
        result["reason"] = reason
        result["net"] = result.gross + result.funding - result.fees - result.slippage
        result["free_at"] = dates[index[:, 0] + i] + STEP_SECONDS
        outcomes[stop, reward] = result
    return Replay(frame.assign(coin=coin, timeframe=tf, fold=fold), outcomes, counts)


def accepted(entry, free, mask):
    """One position at a time in each coin/timeframe. Re-run after every entry change."""
    indices = np.flatnonzero(mask)
    if len(indices) < 2 or (entry[indices[1:]] >= free[indices[:-1]]).all():
        return indices
    kept = []
    available = -1
    for i in indices:
        if entry[i] >= available:
            kept.append(i)
            available = free[i]
    return np.array(kept, dtype=int)


def trades(replay, mask, exit_pair=BASE):
    if replay.events.empty:
        return pd.DataFrame()
    frame, outcome = replay.events, replay.outcomes[exit_pair]
    use = accepted(frame.closed_at.to_numpy(), outcome.free_at.to_numpy(), mask)
    return pd.concat([frame.iloc[use], outcome.iloc[use]], axis=1).assign(
        stop=exit_pair[0], reward=exit_pair[1]
    )


def performance(records):
    if records.empty:
        return {
            "n": 0,
            "net": 0.0,
            "win_pct": None,
            "payoff": None,
            "drawdown": 0.0,
            "net_double_slip": 0.0,
            "expectancy": None,
        }
    net = records.net
    pnl = records.groupby("exit_time").net.sum().cumsum().to_numpy()
    wins, losses = net[net > 0], net[net < 0]
    return {
        "n": len(net),
        "net": float(net.sum()),
        "win_pct": float(net.gt(0).mean() * 100),
        "payoff": float(-wins.mean() / losses.mean()) if len(wins) and len(losses) else None,
        "drawdown": float((np.maximum.accumulate(np.r_[0.0, pnl])[1:] - pnl).max()),
        "net_double_slip": float((net - records.slippage).sum()),
        "expectancy": float(net.mean()),
    }
