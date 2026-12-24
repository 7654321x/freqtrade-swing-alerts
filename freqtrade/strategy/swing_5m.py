"""Shared five-minute decisions and account limits for offline replay and dry run."""

from dataclasses import dataclass
from math import isfinite

import numpy as np
import pandas as pd
import talib

from freqtrade.strategy import merge_informative_pair
from freqtrade.strategy.price_action import WARMUP, price_action_snapshot
from freqtrade.strategy.swing_entries import follow_offsets, mark_swings
from freqtrade.strategy.swing_factors import closed_atr_series, volatility_regime_filter
from freqtrade.strategy.swing_risk import atr_stop_prices


STEP = pd.Timedelta(minutes=5)
HOUR = pd.Timedelta(hours=1)
HORIZON = 48
ATR_MULT = 1.8
MIN_RISK, MAX_RISK = 0.008, 0.02
ARM_R, TARGET_R = 1.2, 2.2
STOP_REASONS = {"stop", "stop_loss", "trailing_stop_loss", "stoploss_on_exchange", "breakeven"}


@dataclass(frozen=True)
class Rules:
    min_space: float = 0.006
    cooldown_bars: int = 12
    max_same_side: int = 2
    daily_limit: float = 0.03

    def __post_init__(self):
        for n in (self.cooldown_bars, self.max_same_side):
            if type(n) is not int or n < 1:
                raise ValueError("Positive integer required for cooldown and position limit")
        for x in (self.min_space, self.daily_limit):
            if type(x) not in (float, int) or not 0 < x < 1:
                raise ValueError("Space and daily loss fractions must be between 0 and 1")


class RiskBook:
    """Realized equity only. A trip remains latched through subsequent profits that day."""

    def __init__(self, wallet, rules):
        if not isfinite(wallet) or wallet <= 0:
            raise ValueError("Invalid starting equity")
        self.equity = self.day_open = wallet
        self.rules = rules
        self.day = None
        self.halted = False
        self.resume = {}

    def _advance(self, timestamp):
        day = timestamp // 86400
        if day != self.day:
            self.day, self.day_open, self.halted = day, self.equity, False

    def settle(self, timestamp, pair, pnl, reason):
        if not isfinite(pnl):
            raise ValueError("Non-finite realized profit")
        self._advance(timestamp)
        self.equity += pnl
        if self.equity <= self.day_open * (1 - self.rules.daily_limit) + 1e-10:
            self.halted = True
        if reason in STOP_REASONS:
            self.resume[pair] = timestamp + self.rules.cooldown_bars * 300

    def block(self, timestamp, pair, same_side):
        self._advance(timestamp)
        if self.halted or self.equity <= 0:
            return "daily_limit"
        if timestamp < self.resume.get(pair, 0):
            return "cooldown"
        if same_side >= self.rules.max_same_side:
            return "same_side"
        return None


def levels(entry, atr, short, fee_open, fee_close, *, atr_mult=ATR_MULT, target_r=TARGET_R):
    """Use the same absolute price levels for both directions, before slippage."""
    if not all(isfinite(x) and x > 0 for x in (entry, atr)):
        raise ValueError("Invalid entry price or ATR")
    if not all(isfinite(x) and 0 <= x < 1 for x in (fee_open, fee_close)):
        raise ValueError("Invalid fee")
    stop, activation, neutral = atr_stop_prices(
        entry,
        max(atr, entry * MIN_RISK / atr_mult),
        is_short=short,
        stop_mult=atr_mult,
        breakeven_r=ARM_R,
        fee_open=fee_open,
        fee_close=fee_close,
        stop_cap=MAX_RISK,
    )
    target = entry + (entry - stop) * target_r
    return tuple(float(x) for x in (stop, activation, neutral, target))


def indicators(bars, hourly, as_of):
    """Align each decision to its 5m close. The hour ending at 12:00 first joins 11:55."""
    frame = bars.copy()
    cutoff = min(pd.Timestamp(as_of), frame.date.iloc[-1] + STEP)
    source = frame.loc[frame.date + STEP <= cutoff]
    events, _ = price_action_snapshot(source, as_of=cutoff, interval=STEP)
    frame = mark_swings(frame, events, cutoff, interval=STEP)
    frame["entry_atr"] = closed_atr_series(frame, STEP).where(frame.swing_closed)
    frame["setup_ready"] = frame.volume.gt(0).rolling(WARMUP + 1).sum().eq(WARMUP + 1)
    if hourly is None or hourly.empty:
        frame["environment_ready"] = False
        for field in ("long_space", "short_space", "slope_1h"):
            frame[field] = np.nan
        return frame

    info = volatility_regime_filter(hourly, cutoff, interval=HOUR)
    ema = pd.Series(talib.EMA(info.close.to_numpy(dtype=float), timeperiod=50), index=info.index)
    info["slope"] = ema.diff(3) / (info.natr * info.close).replace(0, np.nan)
    info["resistance"] = info.high.rolling(12).max()
    info["support"] = info.low.rolling(12).min()
    info["vol_ready"] &= info.volume.gt(0) & info.slope.notna()
    cols = [
        "date",
        "vol_ready",
        "is_high_vol",
        "slope",
        "support",
        "resistance",
        "vol_pct",
        "vol_ratio",
    ]
    merged = merge_informative_pair(frame, info[cols], "5m", "1h", ffill=True)
    merged.index = frame.index
    # Do not carry an outdated hour through a missing informative candle.
    latest = (merged.date + STEP).dt.floor("h") - HOUR
    merged["environment_ready"] = (
        merged.swing_closed
        & merged.date_1h.eq(latest)
        & merged.vol_ready_1h.eq(True)
        & merged.is_high_vol_1h.eq(False)
    )
    merged["long_space"] = (merged.resistance_1h - merged.close) / merged.close
    merged["short_space"] = (merged.close - merged.support_1h) / merged.close
    return merged


def entries(frame, rules, *, audit=None, slope_threshold=0.25):
    """Require the first closed follow-through after a deep sweep or turn."""
    ready = frame.environment_ready & frame.entry_atr.gt(0) & frame.setup_ready
    frame["enter_tag"] = ""
    frame["expected_move_pct"] = np.nan
    for side in ("long", "short"):
        short = side == "short"
        offset = follow_offsets(frame, short=short, interval=STEP)
        follow = offset.gt(0)
        space = frame[f"{side}_space"]
        frame.loc[follow, "expected_move_pct"] = space
        aligned = (
            frame.slope_1h.le(slope_threshold) if short else frame.slope_1h.ge(-slope_threshold)
        )
        enough = space.ge(rules.min_space)
        take = follow & ready & aligned & enough
        if audit is not None:
            for j in np.flatnonzero(follow):
                codes = []
                if not ready.iat[j]:
                    high = (
                        frame.get("is_high_vol_1h") is not None
                        and frame.date_1h.iat[j] == (frame.date.iat[j] + STEP).floor("h") - HOUR
                        and pd.notna(frame.is_high_vol_1h.iat[j])
                        and frame.is_high_vol_1h.iat[j]
                    )
                    codes.append("high_vol" if high else "not_ready")
                if "not_ready" not in codes and not aligned.iat[j]:
                    codes.append("trend_veto")
                if "not_ready" not in codes and not enough.iat[j]:
                    codes.append("low_space")
                audit(int(j), side, codes)
        frame[f"enter_{side}"] = take.astype(int)
        positions = np.flatnonzero(take)
        turns = frame.swing_turn.to_numpy()[positions - offset.to_numpy()[positions]]
        frame.loc[take, "enter_tag"] = np.where(turns, "turn_" + side, "sweep_" + side)
    return frame


def exits(frame):
    frame["exit_long"] = frame.swing_top.astype(int)
    frame["exit_short"] = frame.swing_bottom.astype(int)
    frame.loc[frame.swing_top | frame.swing_bottom, "exit_tag"] = "opposite_deep"
    return frame
