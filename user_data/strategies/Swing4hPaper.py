"""Paper-only test of the 4h panel's deep alerts and closed-bar follow-through."""

from datetime import datetime, timedelta

import pandas as pd
from pandas import DataFrame

from freqtrade.enums import RunMode
from freqtrade.exceptions import OperationalException
from freqtrade.persistence import Trade
from freqtrade.strategy import IStrategy
from freqtrade.strategy.price_action import WARMUP, price_action_4h
from freqtrade.strategy.swing_entries import (
    FOLLOW_BARS,
    follow_offsets,
    mark_swings,
    short_skip_reasons,
)
from freqtrade.util import dt_now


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
