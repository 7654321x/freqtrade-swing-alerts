"""Paper-only Freqtrade wrapper for the public 4H-aligned pullback strategy."""

import logging
from datetime import datetime

import pandas as pd
from pandas import DataFrame

from freqtrade.enums import RunMode
from freqtrade.exceptions import OperationalException
from freqtrade.persistence import Trade
from freqtrade.strategy import IStrategy, stoploss_from_absolute
from freqtrade.strategy.trend_pullback import DEFAULT_PULLBACK, PullbackParams, pullback_signals


logger = logging.getLogger(__name__)


class TrendPullback4hPaper(IStrategy):
    """Causal 4H-trend pullback strategy with fixed RR or trailing exits (dry-run only)."""

    INTERFACE_VERSION = 3
    timeframe = "15m"
    informative_timeframe = "4h"
    can_short = True
    process_only_new_candles = True
    startup_candle_count = 160
    use_exit_signal = False
    position_adjustment_enable = False
    params = DEFAULT_PULLBACK
    stoploss = -params.stop_pct
    minimal_roi = {"0": params.tp_pct}
    use_custom_stoploss = False

    def bot_start(self, **kwargs) -> None:
        if (
            self.config.get("dry_run") is not True
            or self.config.get("runmode") == RunMode.LIVE
            or getattr(getattr(self, "dp", None), "runmode", None) == RunMode.LIVE
        ):
            raise OperationalException("TrendPullback4hPaper refuses live trading. Use --dry-run.")
        if self.timeframe not in {"5m", "15m", "1h"}:
            raise OperationalException("TrendPullback4hPaper supports 5m, 15m, or 1h execution.")
        mode = self.config.get("pullback_exit_mode", "fixed")
        if mode not in {"fixed", "trail"}:
            raise OperationalException("pullback_exit_mode must be 'fixed' or 'trail'.")
        self.params = PullbackParams(exit_mode=mode)
        self.stoploss = -self.params.stop_pct
        self.minimal_roi = {} if mode == "trail" else {"0": self.params.tp_pct}
        self.use_custom_stoploss = mode == "trail"
        self.config["use_custom_stoploss"] = self.use_custom_stoploss

    def informative_pairs(self):
        return [(pair, self.informative_timeframe) for pair in self.dp.current_whitelist()]

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        four_hours = self.dp.get_pair_dataframe(
            pair=metadata["pair"], timeframe=self.informative_timeframe
        )
        return pullback_signals(dataframe, self.timeframe, four_hours=four_hours, params=self.params)

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["enter_long"] = dataframe["enter_long"].astype(int)
        dataframe["enter_short"] = dataframe["enter_short"].astype(int)
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"] = 0
        dataframe["exit_short"] = 0
        return dataframe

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
        if not self.use_custom_stoploss:
            return None
        try:
            side = -1 if trade.is_short else 1
            fee_drag = 2 * (trade.fee_open + trade.fee_close)
            frame, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
            closed = frame.loc[frame["date"] < pd.Timestamp(current_time).tz_convert("UTC")]
            if closed.empty:
                return None
            last = closed.iloc[-1]
            armed = trade.get_custom_data("pb_trail_armed") is True
            net_pct = side * (float(last["close"]) - trade.open_rate) / trade.open_rate - fee_drag
            if not armed and net_pct >= self.params.tp_pct:
                armed = True
                trade.set_custom_data("pb_trail_armed", True)
            if not armed:
                return None
            lock_px = trade.open_rate * (
                1.0 + side * self.params.tp_pct * self.params.trail_lock_ratio
            )
            atr = float(last["atr_fast"])
            if pd.notna(atr) and atr > 0:
                cand = float(last["close"]) - side * self.params.trail_atr_mult * atr
                bound = max(lock_px, cand) if side == 1 else min(lock_px, cand)
            else:
                bound = lock_px
            prev_stop = trade.get_custom_data("pb_trail_stop")
            if prev_stop is not None:
                bound = max(float(prev_stop), bound) if side == 1 else min(float(prev_stop), bound)
            trade.set_custom_data("pb_trail_stop", float(bound))
            return stoploss_from_absolute(float(bound), current_rate, trade.is_short, trade.leverage) or None
        except Exception as exc:
            logger.warning("Keeping existing pullback stop %s (%s)", pair, type(exc).__name__)
            return None
