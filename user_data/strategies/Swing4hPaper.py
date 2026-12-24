"""Paper-only test of the 4h panel's deep alerts and closed-bar follow-through."""

import logging
from datetime import datetime, timedelta
from math import isfinite

import numpy as np
import pandas as pd
import talib
from pandas import DataFrame

from freqtrade.enums import RunMode
from freqtrade.exceptions import OperationalException
from freqtrade.persistence import Trade
from freqtrade.strategy import IStrategy, stoploss_from_absolute
from freqtrade.strategy.price_action import BAR, WARMUP, price_action_4h, validated_bars
from freqtrade.strategy.swing_entries import (
    FOLLOW_BARS,
    follow_offsets,
    mark_swings,
    short_skip_reasons,
)
from freqtrade.strategy.swing_risk import atr_stop_prices
from freqtrade.util import dt_now


logger = logging.getLogger(__name__)


def closed_atr(frame: DataFrame, current_time: datetime) -> float:
    """ATR(14) seeded by exactly 14 true ranges and the preceding close."""
    last = pd.Timestamp(current_time).tz_convert("UTC").floor(BAR) - BAR
    bars = frame.loc[frame.date <= last].tail(15)
    expected = pd.date_range(end=last, periods=15, freq=BAR)
    if len(bars) != 15 or not (bars.date.to_numpy() == expected.to_numpy()).all():
        raise ValueError("Incomplete or stale 4h history")
    validated_bars(bars, last_open=last)
    if not np.isfinite(bars.volume).all() or not bars.volume.gt(0).all():
        raise ValueError("Missing volume")
    atr = talib.ATR(
        *(bars[key].to_numpy(dtype=float) for key in ("high", "low", "close")), timeperiod=14
    )[-1]
    if not isfinite(atr) or atr <= 0:
        raise ValueError("Invalid ATR")
    return float(atr)


class Swing4hPaper(IStrategy):
    INTERFACE_VERSION = 3
    timeframe = "4h"
    can_short = True
    process_only_new_candles = True
    startup_candle_count = WARMUP + FOLLOW_BARS
    ignore_buying_expired_candle_after = 300
    stoploss = -0.03
    minimal_roi = {"0": 0.06}
    use_exit_signal = True
    position_adjustment_enable = False

    def bot_start(self, **kwargs) -> None:
        if self.config.get("dry_run") is not True or self.config.get("runmode") == RunMode.LIVE:
            raise OperationalException("Swing4hPaper refuses live trading. Use --dry-run.")
        if self.timeframe != "4h" or self.config.get("timeframe", "4h") != "4h":
            raise OperationalException("Swing4hPaper requires 4h candles.")
        for key in ("swing_atr_sizing", "swing_atr_exit"):
            if not isinstance(self.config.get(key, False), bool):
                raise OperationalException(f"{key} must be a boolean.")
        settings = {"swing_atr_stop_mult": 1.5, "swing_atr_breakeven_r": 1.0}
        if self.config.get("swing_atr_sizing"):
            settings["swing_atr_risk_usdt"] = 4.5
        for key, default in settings.items():
            value = self.config.get(key, default)
            if type(value) not in (int, float) or not isfinite(value) or value <= 0:
                raise OperationalException(f"{key} must be a positive finite number.")
        if "swing_max_same_side_trades" in self.config:
            limit = self.config["swing_max_same_side_trades"]
            if type(limit) is not int or limit < 1:
                raise OperationalException("swing_max_same_side_trades must be a positive integer.")
        self.use_custom_stoploss = self.config.get("swing_atr_exit") is True
        self.config["use_custom_stoploss"] = self.use_custom_stoploss

    def confirm_trade_entry(
        self,
        pair: str,
        order_type: str,
        amount: float,
        rate: float,
        time_in_force: str,
        current_time: datetime,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> bool:
        limit = self.config.get("swing_max_same_side_trades")
        if limit is None:
            return True  # Existing configurations keep their original global limit.
        if side not in {"long", "short"}:
            return False
        try:
            active = Trade.get_trades_proxy(is_open=True)
            count = sum(t.is_short == (side == "short") for t in active)
        except Exception as exc:
            # Freqtrade's wrapper permits entry on an uncaught callback error.
            logger.warning("Entry skipped %s (position lookup: %s)", pair, type(exc).__name__)
            return False
        if count >= limit:
            logger.info("Entry skipped %s (%s limit %d)", pair, side, limit)
            return False
        return True

    def custom_stoploss(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        after_fill: bool = False,
        **kwargs,
    ) -> float | None:
        """Lock entry volatility on the fill callback. Never use a later bar on recovery."""
        if not self.use_custom_stoploss:
            return None
        try:
            atr = trade.get_custom_data("swing_entry_atr")
            if atr is None:
                frame, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
                atr = closed_atr(frame, trade.open_date_utc)
                trade.set_custom_data("swing_entry_atr", atr)
            leverage = trade.leverage
            if not all(
                isfinite(x) and x > 0 for x in (trade.open_rate, current_rate, atr, leverage)
            ):
                raise ValueError("Invalid ATR stop inputs")
            if not all(isfinite(x) and 0 <= x < 1 for x in (trade.fee_open, trade.fee_close)):
                raise ValueError("Invalid fees")
            initial, trigger, neutral = atr_stop_prices(
                trade.open_rate,
                atr,
                is_short=trade.is_short,
                stop_mult=self.config.get("swing_atr_stop_mult", 1.5),
                breakeven_r=self.config.get("swing_atr_breakeven_r", 1.0),
                fee_open=trade.fee_open,
                fee_close=trade.fee_close,
                stop_cap=abs(self.stoploss) / leverage,
            )
            armed = trade.get_custom_data("swing_breakeven") is True
            if not armed and (
                current_rate <= trigger if trade.is_short else current_rate >= trigger
            ):
                trade.set_custom_data("swing_breakeven", True)
                armed = True
            target = neutral if armed else initial
            return (
                stoploss_from_absolute(float(target), current_rate, trade.is_short, leverage)
                or None
            )
        except Exception as exc:
            logger.warning("Keeping existing stop %s (%s)", pair, type(exc).__name__)
            return None

    def _skip_stake(self, pair: str, reason: str) -> float:
        logger.warning("ATR sizing skipped %s (%s)", pair, reason)
        return 0.0

    def custom_stake_amount(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_stake: float,
        min_stake: float | None,
        max_stake: float,
        leverage: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        if self.config.get("swing_atr_sizing") is not True:
            return proposed_stake
        try:
            risk = self.config.get("swing_atr_risk_usdt", 4.5)
            if not all(
                isfinite(x) and x > 0
                for x in (risk, current_rate, proposed_stake, max_stake, leverage)
            ):
                return self._skip_stake(pair, "invalid_stake_inputs")
            frame, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
            try:
                atr = closed_atr(frame, current_time)
            except (KeyError, ValueError, AttributeError):
                return self._skip_stake(pair, "missing_closed_atr")
            # Both stop loss and a two-ATR excursion are expressed per unit of margin.
            exposure = max(abs(self.stoploss), 2 * atr * leverage / current_rate)
            stake = min(proposed_stake, max_stake, risk / exposure)
            if min_stake is not None and not isfinite(min_stake):
                return self._skip_stake(pair, "invalid_min_stake")
            if min_stake is not None and stake < min_stake:
                return self._skip_stake(pair, "below_min_stake")
            if not isfinite(stake) or stake <= 0:
                return self._skip_stake(pair, "invalid_computed_stake")
            return stake
        except Exception as exc:
            # Freqtrade otherwise falls back to the full proposed stake on a callback exception.
            return self._skip_stake(pair, type(exc).__name__)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        now = (
            pd.Timestamp(dt_now())
            if self.config.get("runmode") in (RunMode.DRY_RUN, RunMode.LIVE)
            else dataframe.date.iloc[-1]
        )
        events = price_action_4h(dataframe, as_of=now)
        return mark_swings(dataframe, events, now)

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        for direction in ("long", "short"):
            entry = follow_offsets(dataframe, short=direction == "short").gt(0)
            dataframe[f"enter_{direction}"] = entry.astype(int)
            dataframe.loc[entry, "enter_tag"] = f"deep_{direction}_follow"
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"] = dataframe.swing_top.astype(int)
        dataframe["exit_short"] = dataframe.swing_bottom.astype(int)
        dataframe.loc[dataframe.swing_top | dataframe.swing_bottom, "exit_tag"] = "opposite_deep"
        return dataframe

    def custom_exit(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        **kwargs,
    ) -> str | None:
        if current_time - trade.open_date_utc >= timedelta(hours=24):
            return "time_24h"
        return None


class Swing4hTopShortPaper(Swing4hPaper):
    """Paper variant: skip a first countertrend short after three rising bars."""

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        frame = super().populate_entry_trend(dataframe, metadata)
        # Veto only completed entries so older setups stay cancelled and exits stay intact.
        follow = frame.enter_short.eq(1)
        frame["short_skip_reason"] = short_skip_reasons(frame, follow)
        blocked = follow & frame.short_skip_reason.ne("")
        frame.loc[blocked, "enter_short"] = 0
        frame.loc[blocked, "enter_tag"] = ""
        frame.loc[follow & ~blocked, "enter_tag"] = "top_short_follow"
        return frame
