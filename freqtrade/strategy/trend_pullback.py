"""Public, causal 4H-trend-aligned pullback research core. No live trading.

Design reflects the project's public cross-sample observations (no private code):
- Higher-timeframe regime: most recently closed 4H bar has close > EMA50 and
  EMA50 - EMA50[-3] > slope_mult * ATR14 (symmetric for shorts).
- Optional volatility expansion filter: fast ATR > slow ATR (e.g., ~2h vs ~24h).
- Pullback entry: within the last `pullback_bars`, price touched EMA20 while
  holding EMA50 on a closing basis, then closed back across EMA20 in trend
  direction with a directional candle body.
- Asymmetric exits: either fixed 1.5% stop / 4.8% target (~3.2R), or trailing
  protection that activates after a closed profit >= tp_pct and ratchets
  monotonically at max(lock, close - trail_atr_mult * fast_atr).
- Strictly causal: higher-timeframe values align by close time, entries execute
  at the next bar open, stops beat favorable intrabar extremes on ties, and
  trailing activation takes effect starting the following bar.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd
import talib

from freqtrade.strategy.chan_structure import SECONDS
from freqtrade.strategy.swing_candidate_replay import COST_PROFILES


ExitMode = Literal["fixed", "trail"]

# Default fast/slow ATR windows approximating ~2 hours vs ~1 day.
VOL_WINDOWS = {
    "5m": (24, 288),
    "15m": (8, 96),
    "1h": (2, 24),
}


@dataclass(frozen=True)
class PullbackParams:
    """Frozen, low-degree-of-freedom parameters for single-factor ablation."""

    ema_fast: int = 20
    ema_slow: int = 50
    slope_bars: int = 3
    slope_mult: float = 0.25
    pullback_bars: int = 6
    require_4h_trend: bool = True
    require_active_vol: bool = True
    stop_pct: float = 0.015
    tp_pct: float = 0.048
    trail_lock_ratio: float = 0.95
    trail_atr_mult: float = 4.0
    exit_mode: ExitMode = "fixed"
    max_hold_bars: int = 0

    def __post_init__(self):
        if self.ema_fast < 2 or self.ema_slow <= self.ema_fast:
            raise ValueError("Require 2 <= ema_fast < ema_slow")
        if self.slope_bars < 1 or self.pullback_bars < 1:
            raise ValueError("slope_bars and pullback_bars must be >= 1")
        if not np.isfinite(self.slope_mult) or self.slope_mult < 0:
            raise ValueError("slope_mult must be finite and non-negative")
        if not (0 < self.stop_pct < 0.5 and 0 < self.tp_pct < 2.0):
            raise ValueError("stop_pct and tp_pct must be sensible positive fractions")
        if not 0 < self.trail_lock_ratio <= 1.0 or not (
            np.isfinite(self.trail_atr_mult) and self.trail_atr_mult > 0
        ):
            raise ValueError("Invalid trailing stop parameters")
        if self.exit_mode not in ("fixed", "trail"):
            raise ValueError("exit_mode must be 'fixed' or 'trail'")
        if type(self.max_hold_bars) is not int or self.max_hold_bars < 0:
            raise ValueError("max_hold_bars must be a non-negative integer")


DEFAULT_PULLBACK = PullbackParams()


def resample_complete(bars: pd.DataFrame, source_tf: str, target_tf: str) -> pd.DataFrame:
    """Aggregate complete UTC candles only; drop incomplete edges."""
    source, target = SECONDS[source_tf], SECONDS[target_tf]
    if target < source or target % source:
        raise ValueError(f"Cannot resample {source_tf} to {target_tf}")
    frame = bars.copy()
    frame["date"] = pd.to_datetime(frame["date"], utc=True)
    frame = frame.sort_values("date").reset_index(drop=True)
    if source == target:
        return frame
    step = pd.Timedelta(seconds=target)
    grouped = frame.set_index("date").resample(step)
    out = grouped.agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    return out.loc[grouped.size().eq(target // source)].reset_index()


def _atr(bars: pd.DataFrame, period: int) -> pd.Series:
    if len(bars) < period + 1:
        return pd.Series(np.nan, index=bars.index, dtype=float)
    return pd.Series(
        talib.ATR(
            bars["high"].to_numpy(dtype=float),
            bars["low"].to_numpy(dtype=float),
            bars["close"].to_numpy(dtype=float),
            timeperiod=period,
        ),
        index=bars.index,
        dtype=float,
    )


def _ema(bars: pd.DataFrame, period: int) -> pd.Series:
    if len(bars) < period:
        return pd.Series(np.nan, index=bars.index, dtype=float)
    return pd.Series(
        talib.EMA(bars["close"].to_numpy(dtype=float), timeperiod=period),
        index=bars.index,
        dtype=float,
    )


def trend_4h_series(four_hours: pd.DataFrame, params: PullbackParams = DEFAULT_PULLBACK) -> pd.Series:
    """Return +1 (bull), -1 (bear), 0 (flat), or NaN (warmup), indexed by 4H CLOSE time."""
    if four_hours.empty:
        return pd.Series(dtype=float)
    bars = four_hours.copy()
    bars["date"] = pd.to_datetime(bars["date"], utc=True)
    bars = bars.sort_values("date").reset_index(drop=True)
    ema50 = _ema(bars, params.ema_slow)
    atr14 = _atr(bars, 14)
    slope = ema50.diff(params.slope_bars)
    close = bars["close"].astype(float)
    ready = ema50.notna() & slope.notna() & atr14.gt(0)
    bull = ready & close.gt(ema50) & slope.gt(params.slope_mult * atr14)
    bear = ready & close.lt(ema50) & slope.lt(-params.slope_mult * atr14)
    direction = np.select([bull, bear, ready], [1.0, -1.0, 0.0], default=np.nan)
    close_times = pd.DatetimeIndex(bars["date"] + pd.Timedelta(hours=4))
    return pd.Series(direction, index=close_times, name="trend_4h")


def pullback_signals(
    bars: pd.DataFrame,
    timeframe: str,
    *,
    four_hours: pd.DataFrame | None = None,
    params: PullbackParams = DEFAULT_PULLBACK,
) -> pd.DataFrame:
    """Compute strictly causal pullback signals on completed execution bars."""
    if timeframe not in VOL_WINDOWS:
        raise ValueError(f"Unsupported pullback timeframe: {timeframe}")
    frame = bars.copy()
    frame["date"] = pd.to_datetime(frame["date"], utc=True)
    frame = frame.sort_values("date").reset_index(drop=True)
    if four_hours is None:
        four_hours = resample_complete(frame, timeframe, "4h")

    trend_keyed = trend_4h_series(four_hours, params)
    step = pd.Timedelta(seconds=SECONDS[timeframe])
    bar_close = frame["date"] + step
    # Exact match to the most recently completed 4H close (no stale forward-fill).
    aligned_4h = bar_close.dt.floor(pd.Timedelta(hours=4))
    frame["trend_4h"] = trend_keyed.reindex(pd.DatetimeIndex(aligned_4h)).to_numpy(dtype=float)

    fast_n, slow_n = VOL_WINDOWS[timeframe]
    ema_fast = _ema(frame, params.ema_fast)
    ema_slow = _ema(frame, params.ema_slow)
    atr_fast = _atr(frame, fast_n)
    atr_slow = _atr(frame, slow_n)
    # 1h uses fast_n=2 where TA-Lib ATR requires 3 bars; valid positive volume checked below.
    frame["ema_fast"] = ema_fast
    frame["ema_slow"] = ema_slow
    frame["atr_fast"] = atr_fast
    frame["atr_slow"] = atr_slow

    close = frame["close"].astype(float)
    opening = frame["open"].astype(float)
    high = frame["high"].astype(float)
    low = frame["low"].astype(float)
    volume = frame["volume"].astype(float)

    # Prior pullback touch excludes the breakout bar itself so pullbacks and reclaim
    # are distinct events.
    touched_long = low.shift(1).le(ema_fast.shift(1)).rolling(params.pullback_bars).max().eq(1)
    held_long = close.shift(1).ge(ema_slow.shift(1)).rolling(params.pullback_bars).min().eq(1)
    reclaim_long = close.gt(ema_fast) & close.shift(1).le(ema_fast.shift(1)) & close.gt(opening)

    touched_short = high.shift(1).ge(ema_fast.shift(1)).rolling(params.pullback_bars).max().eq(1)
    held_short = close.shift(1).le(ema_slow.shift(1)).rolling(params.pullback_bars).min().eq(1)
    reclaim_short = close.lt(ema_fast) & close.shift(1).ge(ema_fast.shift(1)) & close.lt(opening)

    valid = (
        ema_fast.notna()
        & ema_slow.notna()
        & atr_fast.gt(0)
        & atr_slow.gt(0)
        & volume.gt(0)
        & np.isfinite(close)
    )
    if params.require_active_vol:
        valid &= atr_fast.gt(atr_slow)
    if params.require_4h_trend:
        long_regime = frame["trend_4h"].eq(1.0)
        short_regime = frame["trend_4h"].eq(-1.0)
    else:
        long_regime = close.gt(ema_slow)
        short_regime = close.lt(ema_slow)

    frame["enter_long"] = valid & long_regime & touched_long & held_long & reclaim_long
    frame["enter_short"] = valid & short_regime & touched_short & held_short & reclaim_short
    frame["enter_tag"] = np.where(
        frame["enter_long"],
        "pullback_long",
        np.where(frame["enter_short"], "pullback_short", ""),
    )
    return frame


@dataclass
class _OpenPos:
    pair: str
    side: int
    entry_time: int
    entry_price: float
    qty: float
    notional: float
    stop: float
    target: float
    trail_armed: bool = False
    fees: float = 0.0
    slippage: float = 0.0
    funding: float = 0.0
    bars_held: int = 0


def _aligned_funding_arrays(dates: pd.DatetimeIndex, rates: pd.Series, marks: pd.Series, step_s: int):
    """Map exact-open and intrabar settlements onto execution bar indices."""
    n = len(dates)
    open_credit = np.zeros(n, dtype=float)
    intra_credit = np.zeros(n, dtype=float)
    if rates.empty:
        return open_credit, intra_credit
    aligned = rates.index.floor(pd.Timedelta(seconds=step_s))
    locs = dates.get_indexer(aligned)
    exact = aligned == rates.index
    vals = marks.to_numpy(dtype=float)
    for loc, is_exact, credit in zip(locs, exact, vals, strict=True):
        if 0 <= loc < n and np.isfinite(credit):
            if is_exact:
                open_credit[loc] += credit
            else:
                intra_credit[loc] += credit
    return open_credit, intra_credit


def replay_pullback(
    prepared: dict[str, tuple[pd.DataFrame, pd.Series, pd.Series]],
    timeframe: str,
    start_epoch: int,
    end_epoch: int,
    cost_tier: str = "mixed",
    *,
    params: PullbackParams = DEFAULT_PULLBACK,
    wallet: float = 1000.0,
    notional: float = 150.0,
    max_open: int = 2,
    max_same_side: int = 2,
) -> dict:
    """Shared-wallet, bar-by-bar causal replay with funding and mark-to-market DD.

    Entries execute at the next bar's open at market cost (no optimistic maker
    assumption for breakout reclaims). Stop-loss always beats favorable extremes
    inside the same bar. Trailing protection arms only after a bar closes at or
    beyond `tp_pct` net of round-trip market costs, taking effect the next bar.
    """
    if cost_tier not in COST_PROFILES:
        raise ValueError(f"Unsupported cost tier: {cost_tier}")
    step_s = SECONDS[timeframe]
    cost = COST_PROFILES[cost_tier]
    fee_rate, slip_rate = cost.market_fee, cost.market_slip
    start_ts = pd.Timestamp(int(start_epoch), unit="s", tz="UTC")
    end_ts = pd.Timestamp(int(end_epoch), unit="s", tz="UTC")
    if end_ts <= start_ts:
        raise ValueError("end_epoch must be greater than start_epoch")

    grid = pd.date_range(start_ts, end_ts - pd.Timedelta(seconds=step_s), freq=pd.Timedelta(seconds=step_s))
    n = len(grid)
    pairs = sorted(prepared)
    data = {}
    for pair in pairs:
        sig, rates, marks = prepared[pair]
        indexed = sig.set_index("date").reindex(grid)
        open_c, intra_c = _aligned_funding_arrays(grid, rates, marks, step_s)
        data[pair] = (
            indexed["open"].to_numpy(dtype=float),
            indexed["high"].to_numpy(dtype=float),
            indexed["low"].to_numpy(dtype=float),
            indexed["close"].to_numpy(dtype=float),
            indexed["volume"].to_numpy(dtype=float),
            indexed["atr_fast"].to_numpy(dtype=float),
            indexed["enter_long"].fillna(False).to_numpy(dtype=bool),
            indexed["enter_short"].fillna(False).to_numpy(dtype=bool),
            open_c,
            intra_c,
        )

    cash = float(wallet)
    positions: dict[str, _OpenPos] = {}
    trades: list[dict] = []
    skipped: Counter = Counter()
    navs = np.empty(n + 1, dtype=float)
    navs[0] = cash

    def close_pos(pair: str, price: float, ts: int, reason: str):
        nonlocal cash
        pos = positions.pop(pair)
        gross = pos.side * pos.qty * (price - pos.entry_price)
        exit_val = pos.qty * price
        exit_fee = exit_val * fee_rate
        exit_slip = exit_val * slip_rate
        total_fees = pos.fees + exit_fee
        total_slip = pos.slippage + exit_slip
        net = gross - total_fees - total_slip + pos.funding
        # Opening fees/slip and funding were already applied to cash.
        cash += gross - exit_fee - exit_slip
        trades.append(
            dict(
                pair=pair,
                timeframe=timeframe,
                side="long" if pos.side == 1 else "short",
                entry_time=pos.entry_time,
                exit_time=ts,
                entry_price=pos.entry_price,
                exit_price=float(price),
                exit_reason=reason,
                qty=pos.qty,
                notional=pos.notional,
                gross=float(gross),
                fees=float(total_fees),
                slippage=float(total_slip),
                funding=float(pos.funding),
                net=float(net),
                bars_held=pos.bars_held,
            )
        )

    def mark_nav(i: int, use_close: bool) -> float:
        total = cash
        for pair, pos in positions.items():
            px = data[pair][3 if use_close else 0][i]
            if np.isfinite(px):
                total += pos.side * pos.qty * (px - pos.entry_price)
        return total

    # Precompute bars where at least one coin has a signal on the previous close.
    any_entry = np.zeros(n, dtype=bool)
    for pair in pairs:
        any_entry[1:] |= data[pair][6][:-1] | data[pair][7][:-1]
    signal_bars = np.flatnonzero(any_entry)
    sig_ptr = 0
    num_signals = len(signal_bars)

    i = 0
    while i < n:
        if not positions:
            while sig_ptr < num_signals and signal_bars[sig_ptr] < i:
                sig_ptr += 1
            nxt = int(signal_bars[sig_ptr]) if sig_ptr < num_signals else n
            if nxt > i:
                navs[i + 1 : nxt + 1] = cash
                i = nxt
                continue
        ts = int(grid[i].timestamp())
        # 1) Exact-open funding settlement belongs to carried-in positions.
        for pair, pos in positions.items():
            adj = -pos.side * pos.qty * data[pair][8][i]
            pos.funding += adj
            cash += adj

        # 2) Gap stops and max-hold exits at open.
        for pair in list(positions):
            pos = positions[pair]
            op, _, _, _, vol = (data[pair][c][i] for c in range(5))
            if not (np.isfinite(op) and vol > 0):
                continue
            if pos.side * (op - pos.stop) <= 0:
                close_pos(pair, op, ts, "trail_gap" if pos.trail_armed else "stop_gap")
            elif params.max_hold_bars > 0 and pos.bars_held >= params.max_hold_bars:
                close_pos(pair, op, ts, "time_limit")

        # 3) Entries from the previous CLOSED bar execute at this bar's open.
        if i > 0:
            for pair in pairs:
                if pair in positions:
                    continue
                go_long = bool(data[pair][6][i - 1])
                go_short = bool(data[pair][7][i - 1])
                if go_long == go_short:
                    continue
                side = 1 if go_long else -1
                if len(positions) >= max_open:
                    skipped["max_open"] += 1
                    continue
                if sum(p.side == side for p in positions.values()) >= max_same_side:
                    skipped["max_same_side"] += 1
                    continue
                op, _, _, _, vol = (data[pair][c][i] for c in range(5))
                if not (np.isfinite(op) and op > 0 and vol > 0):
                    skipped["no_print"] += 1
                    continue
                used = sum(
                    p.qty * (data[p_name][0][i] if np.isfinite(data[p_name][0][i]) else p.entry_price)
                    for p_name, p in positions.items()
                )
                if used + notional > 0.99 * mark_nav(i, False):
                    skipped["capital"] += 1
                    continue
                qty = notional / op
                entry_fee = notional * fee_rate
                entry_slip = notional * slip_rate
                cash -= entry_fee + entry_slip
                stop = op * (1.0 - side * params.stop_pct)
                target = op * (1.0 + side * params.tp_pct)
                positions[pair] = _OpenPos(
                    pair=pair,
                    side=side,
                    entry_time=ts,
                    entry_price=float(op),
                    qty=float(qty),
                    notional=float(notional),
                    stop=float(stop),
                    target=float(target),
                    fees=float(entry_fee),
                    slippage=float(entry_slip),
                )

        # 4) Intrabar settlements apply before intrabar stops/targets.
        for pair, pos in positions.items():
            adj = -pos.side * pos.qty * data[pair][9][i]
            pos.funding += adj
            cash += adj

        # 5) Intrabar exits (stop always takes priority over target).
        for pair in list(positions):
            pos = positions[pair]
            op, hi, lo, cl, vol, atr_f = (data[pair][c][i] for c in range(6))
            pos.bars_held += 1
            if not (np.isfinite(hi) and np.isfinite(lo) and vol > 0):
                continue
            worst = lo if pos.side == 1 else hi
            best = hi if pos.side == 1 else lo
            if pos.side * (worst - pos.stop) <= 0:
                close_pos(pair, pos.stop, ts + step_s - 1, "trail" if pos.trail_armed else "stop")
                continue
            if params.exit_mode == "fixed":
                if pos.bars_held > 1 and pos.side * (best - pos.target) >= 0:
                    close_pos(pair, pos.target, ts + step_s - 1, "target")
                    continue
            elif pos.bars_held > 1:
                # Close-confirmed trailing activation: only active on the NEXT bar.
                net_pct = pos.side * (cl - pos.entry_price) / pos.entry_price - 2 * (fee_rate + slip_rate)
                if not pos.trail_armed and net_pct >= params.tp_pct:
                    pos.trail_armed = True
                    lock_px = pos.entry_price * (1.0 + pos.side * params.tp_pct * params.trail_lock_ratio)
                    pos.stop = max(pos.stop, lock_px) if pos.side == 1 else min(pos.stop, lock_px)
                if pos.trail_armed and np.isfinite(atr_f) and atr_f > 0:
                    cand = cl - pos.side * params.trail_atr_mult * atr_f
                    lock_px = pos.entry_price * (1.0 + pos.side * params.tp_pct * params.trail_lock_ratio)
                    bound = max(lock_px, cand) if pos.side == 1 else min(lock_px, cand)
                    pos.stop = max(pos.stop, bound) if pos.side == 1 else min(pos.stop, bound)

        if i + 1 == n:
            for pair in list(positions):
                cl = data[pair][3][i]
                if np.isfinite(cl) and cl > 0:
                    close_pos(pair, cl, ts + step_s - 1, "end_of_study")

        navs[i + 1] = mark_nav(i, True)
        i += 1

    expected = wallet + sum(t["net"] for t in trades)
    if not np.isclose(navs[-1], expected, atol=1e-7, rtol=1e-10):
        raise RuntimeError(f"Pullback ledger mismatch: {navs[-1]} vs {expected}")
    index = pd.date_range(start_ts, periods=n + 1, freq=pd.Timedelta(seconds=step_s))
    nets = sorted((t["net"] for t in trades), reverse=True)
    return {
        "equity": pd.Series(navs, index=index, name="equity"),
        "trades": trades,
        "skipped": dict(skipped),
        "ex_top3_net": float(sum(nets[3:])) if len(nets) > 3 else 0.0,
    }


def replay_pullback_limit(
    prepared: dict[str, tuple[pd.DataFrame, pd.Series, pd.Series]],
    timeframe: str,
    start_epoch: int,
    end_epoch: int,
    cost_tier: str = "mixed",
    *,
    params: PullbackParams = DEFAULT_PULLBACK,
    wallet: float = 1000.0,
    notional: float = 150.0,
    max_open: int = 2,
    max_same_side: int = 2,
    limit_ttl_bars: int = 1,
) -> dict:
    """Conservative passive-limit replay: strict trade-through entry and TP, market stops.

    - Entry posts at `min(open_i, prev_close)` for longs (`max` for shorts) for up to
      `limit_ttl_bars` candles without chasing. A fill requires strict trade-through
      (`low < limit` for longs, `high > limit` for shorts). Untouched orders expire.
    - Under `mixed`, entry and fixed TP pay `entry_fee/entry_slip` and `tp_fee/tp_slip`;
      stops, gap stops, time limits and terminal liquidation pay `market_fee/market_slip`.
    - Inside the fill candle, only adverse stop-loss may trigger; TP requires `bars_held > 1`.
    - Returns `limit_signals`, `limit_filled`, `limit_expired` and `fill_rate` so selection
      bias from unfilled signals is always visible alongside return metrics.
    """
    if cost_tier not in COST_PROFILES:
        raise ValueError(f"Unsupported cost tier: {cost_tier}")
    if type(limit_ttl_bars) is not int or limit_ttl_bars < 1:
        raise ValueError("limit_ttl_bars must be a positive integer")
    step_s = SECONDS[timeframe]
    cost = COST_PROFILES[cost_tier]
    start_ts = pd.Timestamp(int(start_epoch), unit="s", tz="UTC")
    end_ts = pd.Timestamp(int(end_epoch), unit="s", tz="UTC")
    if end_ts <= start_ts:
        raise ValueError("end_epoch must be greater than start_epoch")

    grid = pd.date_range(
        start_ts, end_ts - pd.Timedelta(seconds=step_s), freq=pd.Timedelta(seconds=step_s)
    )
    n = len(grid)
    pairs = sorted(prepared)
    data = {}
    for pair in pairs:
        sig, rates, marks = prepared[pair]
        indexed = sig.set_index("date").reindex(grid)
        open_c, intra_c = _aligned_funding_arrays(grid, rates, marks, step_s)
        data[pair] = (
            indexed["open"].to_numpy(dtype=float),
            indexed["high"].to_numpy(dtype=float),
            indexed["low"].to_numpy(dtype=float),
            indexed["close"].to_numpy(dtype=float),
            indexed["volume"].to_numpy(dtype=float),
            indexed["atr_fast"].to_numpy(dtype=float),
            indexed["enter_long"].fillna(False).to_numpy(dtype=bool),
            indexed["enter_short"].fillna(False).to_numpy(dtype=bool),
            open_c,
            intra_c,
        )

    cash = float(wallet)
    positions: dict[str, _OpenPos] = {}
    # pending[pair] = (side, limit_price, expires_after_index)
    pending: dict[str, tuple[int, float, int]] = {}
    trades: list[dict] = []
    skipped: Counter = Counter()
    stats = Counter()
    navs = np.empty(n + 1, dtype=float)
    navs[0] = cash

    def close_pos(pair: str, price: float, ts: int, reason: str, passive_exit: bool):
        nonlocal cash
        pos = positions.pop(pair)
        gross = pos.side * pos.qty * (price - pos.entry_price)
        exit_val = pos.qty * price
        f_rate = cost.tp_fee if passive_exit else cost.market_fee
        s_rate = cost.tp_slip if passive_exit else cost.market_slip
        exit_fee = exit_val * f_rate
        exit_slip = exit_val * s_rate
        total_fees = pos.fees + exit_fee
        total_slip = pos.slippage + exit_slip
        net = gross - total_fees - total_slip + pos.funding
        cash += gross - exit_fee - exit_slip
        trades.append(
            dict(
                pair=pair,
                timeframe=timeframe,
                side="long" if pos.side == 1 else "short",
                entry_time=pos.entry_time,
                exit_time=ts,
                entry_price=pos.entry_price,
                exit_price=float(price),
                exit_reason=reason,
                qty=pos.qty,
                notional=pos.notional,
                gross=float(gross),
                fees=float(total_fees),
                slippage=float(total_slip),
                funding=float(pos.funding),
                net=float(net),
                bars_held=pos.bars_held,
            )
        )

    def mark_nav(i: int, use_close: bool) -> float:
        total = cash
        for pair, pos in positions.items():
            px = data[pair][3 if use_close else 0][i]
            if np.isfinite(px):
                total += pos.side * pos.qty * (px - pos.entry_price)
        return total

    any_entry = np.zeros(n, dtype=bool)
    for pair in pairs:
        any_entry[1:] |= data[pair][6][:-1] | data[pair][7][:-1]
    signal_bars = np.flatnonzero(any_entry)
    sig_ptr = 0
    num_signals = len(signal_bars)

    i = 0
    while i < n:
        if not positions and not pending:
            while sig_ptr < num_signals and signal_bars[sig_ptr] < i:
                sig_ptr += 1
            nxt = int(signal_bars[sig_ptr]) if sig_ptr < num_signals else n
            if nxt > i:
                navs[i + 1 : nxt + 1] = cash
                i = nxt
                continue
        ts = int(grid[i].timestamp())

        # 1) Exact-open funding settlement for carried-in positions.
        for pair, pos in positions.items():
            adj = -pos.side * pos.qty * data[pair][8][i]
            pos.funding += adj
            cash += adj

        # 2) Gap stops and max-hold exits at open.
        for pair in list(positions):
            pos = positions[pair]
            op, _, _, _, vol = (data[pair][c][i] for c in range(5))
            if not (np.isfinite(op) and vol > 0):
                continue
            if pos.side * (op - pos.stop) <= 0:
                close_pos(pair, op, ts, "trail_gap" if pos.trail_armed else "stop_gap", False)
            elif params.max_hold_bars > 0 and pos.bars_held >= params.max_hold_bars:
                close_pos(pair, op, ts, "time_limit", False)

        # 3) Post new passive entry limits from previous CLOSED bar (reserve capacity slot).
        if i > 0:
            for pair in pairs:
                if pair in positions or pair in pending:
                    continue
                go_long = bool(data[pair][6][i - 1])
                go_short = bool(data[pair][7][i - 1])
                if go_long == go_short:
                    continue
                side = 1 if go_long else -1
                active_count = len(positions) + len(pending)
                if active_count >= max_open:
                    skipped["max_open"] += 1
                    continue
                same_side = sum(p.side == side for p in positions.values()) + sum(
                    s == side for s, _, _ in pending.values()
                )
                if same_side >= max_same_side:
                    skipped["max_same_side"] += 1
                    continue
                op, _, _, _, vol = (data[pair][c][i] for c in range(5))
                prev_close = data[pair][3][i - 1]
                if not (np.isfinite(op) and op > 0 and np.isfinite(prev_close) and prev_close > 0 and vol > 0):
                    skipped["no_print"] += 1
                    continue
                used = sum(
                    p.qty * (data[pn][0][i] if np.isfinite(data[pn][0][i]) else p.entry_price)
                    for pn, p in positions.items()
                ) + len(pending) * notional
                if used + notional > 0.99 * mark_nav(i, False):
                    skipped["capital"] += 1
                    continue
                limit_px = float(min(op, prev_close) if side == 1 else max(op, prev_close))
                pending[pair] = (side, limit_px, i + limit_ttl_bars - 1)
                stats["limit_signals"] += 1

        # 4) Check strict trade-through fills for active limit orders.
        for pair in list(pending):
            side, limit_px, expires_at = pending[pair]
            _, hi, lo, _, vol = (data[pair][c][i] for c in range(5))
            filled = (
                np.isfinite(hi)
                and np.isfinite(lo)
                and vol > 0
                and ((lo < limit_px) if side == 1 else (hi > limit_px))
            )
            if filled:
                del pending[pair]
                qty = notional / limit_px
                entry_fee = notional * cost.entry_fee
                entry_slip = notional * cost.entry_slip
                cash -= entry_fee + entry_slip
                positions[pair] = _OpenPos(
                    pair=pair,
                    side=side,
                    entry_time=ts,
                    entry_price=limit_px,
                    qty=float(qty),
                    notional=float(notional),
                    stop=float(limit_px * (1.0 - side * params.stop_pct)),
                    target=float(limit_px * (1.0 + side * params.tp_pct)),
                    fees=float(entry_fee),
                    slippage=float(entry_slip),
                )
                stats["limit_filled"] += 1
            elif i >= expires_at:
                del pending[pair]
                stats["limit_expired"] += 1

        # 5) Intrabar funding settlements before intrabar exits.
        for pair, pos in positions.items():
            adj = -pos.side * pos.qty * data[pair][9][i]
            pos.funding += adj
            cash += adj

        # 6) Intrabar exits (stop always beats target; TP needs strict trade-through).
        for pair in list(positions):
            pos = positions[pair]
            _, hi, lo, cl, vol, atr_f = (data[pair][c][i] for c in range(6))
            pos.bars_held += 1
            if not (np.isfinite(hi) and np.isfinite(lo) and vol > 0):
                continue
            worst = lo if pos.side == 1 else hi
            best = hi if pos.side == 1 else lo
            if pos.side * (worst - pos.stop) <= 0:
                close_pos(
                    pair, pos.stop, ts + step_s - 1, "trail" if pos.trail_armed else "stop", False
                )
                continue
            if params.exit_mode == "fixed":
                if pos.bars_held > 1 and pos.side * (best - pos.target) > 0:
                    close_pos(pair, pos.target, ts + step_s - 1, "target", True)
                    continue
            elif pos.bars_held > 1:
                round_trip = cost.entry_fee + cost.entry_slip + cost.tp_fee + cost.tp_slip
                net_pct = pos.side * (cl - pos.entry_price) / pos.entry_price - round_trip
                if not pos.trail_armed and net_pct >= params.tp_pct:
                    pos.trail_armed = True
                    lock_px = pos.entry_price * (
                        1.0 + pos.side * params.tp_pct * params.trail_lock_ratio
                    )
                    pos.stop = max(pos.stop, lock_px) if pos.side == 1 else min(pos.stop, lock_px)
                if pos.trail_armed and np.isfinite(atr_f) and atr_f > 0:
                    cand = cl - pos.side * params.trail_atr_mult * atr_f
                    lock_px = pos.entry_price * (
                        1.0 + pos.side * params.tp_pct * params.trail_lock_ratio
                    )
                    bound = max(lock_px, cand) if pos.side == 1 else min(lock_px, cand)
                    pos.stop = max(pos.stop, bound) if pos.side == 1 else min(pos.stop, bound)

        if i + 1 == n:
            for pair in list(positions):
                cl = data[pair][3][i]
                if np.isfinite(cl) and cl > 0:
                    close_pos(pair, cl, ts + step_s - 1, "end_of_study", False)

        navs[i + 1] = mark_nav(i, True)
        i += 1

    expected = wallet + sum(t["net"] for t in trades)
    if not np.isclose(navs[-1], expected, atol=1e-7, rtol=1e-10):
        raise RuntimeError(f"Pullback limit ledger mismatch: {navs[-1]} vs {expected}")
    index = pd.date_range(start_ts, periods=n + 1, freq=pd.Timedelta(seconds=step_s))
    nets = sorted((t["net"] for t in trades), reverse=True)
    sigs = int(stats["limit_signals"])
    fills = int(stats["limit_filled"])
    return {
        "equity": pd.Series(navs, index=index, name="equity"),
        "trades": trades,
        "skipped": dict(skipped),
        "ex_top3_net": float(sum(nets[3:])) if len(nets) > 3 else 0.0,
        "limit_signals": sigs,
        "limit_filled": fills,
        "limit_expired": int(stats["limit_expired"]),
        "fill_rate": float(fills / sigs) if sigs else 0.0,
    }
