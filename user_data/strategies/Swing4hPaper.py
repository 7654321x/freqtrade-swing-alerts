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
from freqtrade.strategy import IStrategy
from freqtrade.strategy.price_action import BAR, WARMUP, price_action_4h, validated_bars
from freqtrade.strategy.swing_entries import (
    FOLLOW_BARS,
    follow_offsets,
    mark_swings,
    short_skip_reasons,
)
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
        if not isinstance(self.config.get("swing_atr_sizing", False), bool):
            raise OperationalException("swing_atr_sizing must be a boolean.")
        if self.config.get("swing_atr_sizing"):
            risk = self.config.get("swing_atr_risk_usdt", 4.5)
            if type(risk) not in (int, float) or not isfinite(risk) or risk <= 0:
                raise OperationalException("swing_atr_risk_usdt must be a positive number.")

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
                return 0.0
            frame, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
            atr = closed_atr(frame, current_time)
            # Both stop loss and a two-ATR excursion are expressed per unit of margin.
            exposure = max(abs(self.stoploss), 2 * atr * leverage / current_rate)
            stake = min(proposed_stake, max_stake, risk / exposure)
            if min_stake is not None and (not isfinite(min_stake) or stake < min_stake):
                return 0.0
            return stake
        except Exception as exc:
            # Freqtrade otherwise falls back to the full proposed stake on a callback exception.
            logger.warning("ATR sizing skipped %s (%s)", pair, type(exc).__name__)
            return 0.0

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        now = pd.Timestamp(dt_now())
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
