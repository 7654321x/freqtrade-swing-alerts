"""Translate the web backtest's indicator conditions into Freqtrade signals."""

from functools import reduce
from operator import and_, or_

import talib.abstract as ta
from pandas import DataFrame, Series

from freqtrade.strategy import IStrategy


class RuleBacktestStrategy(IStrategy):
    INTERFACE_VERSION = 3
    can_short = True
    timeframe = "5m"
    startup_candle_count = 300
    minimal_roi = {}
    stoploss = -0.01
    use_exit_signal = True

    def __init__(self, config):
        super().__init__(config)
        self.can_short = str(config.get("trading_mode")) == "futures"
        self.rules = config.get("rule_request", {})
        if self.rules:
            self.stoploss = -self.rules["stop_pct"] / 100
            self.minimal_roi = (
                {"0": self.rules["target_pct"] / 100} if self.rules["target_pct"] else {}
            )

    @staticmethod
    def _indicator(df, kind, p):
        close = df.close
        if kind in ("sma", "ema"):
            average = ta.SMA if kind == "sma" else ta.EMA
            return average(df, timeperiod=int(p[0])), average(df, timeperiod=int(p[1])), None
        if kind == "macd":
            values = ta.MACD(df, fastperiod=int(p[0]), slowperiod=int(p[1]), signalperiod=int(p[2]))
            return values.macd, values.macdsignal, None
        if kind == "sar":
            return close, ta.SAR(df, acceleration=p[0], maximum=p[1]), None
        if kind == "rsi":
            return ta.RSI(df, timeperiod=int(p[0])), Series(p[1], index=df.index), None
        if kind == "boll":
            bands = ta.BBANDS(df, timeperiod=int(p[0]), nbdevup=p[1], nbdevdn=p[1])
            return close, bands.middleband, (bands.upperband, bands.lowerband)
        highest = df.high.rolling(int(p[0])).max()
        lowest = df.low.rolling(int(p[0])).min()
        spread = highest - lowest
        rsv = ((close - lowest) / spread * 100).mask(spread.eq(0), 50)
        k = rsv.ewm(alpha=1 / p[1], adjust=False).mean()
        return k, k.ewm(alpha=1 / p[2], adjust=False).mean(), None

    @staticmethod
    def _event(left, right, bands, event):
        if event.endswith("upper"):
            right = bands[0]
        elif event.endswith("lower"):
            right = bands[1]
        if event in ("cross_up", "cross_upper"):
            return left.gt(right) & left.shift().le(right.shift())
        if event in ("cross_down", "cross_lower"):
            return left.lt(right) & left.shift().ge(right.shift())
        return left.gt(right) if event in ("above", "above_upper") else left.lt(right)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        mirror = dict(
            cross_up="cross_down",
            cross_down="cross_up",
            above="below",
            below="above",
            above_upper="below_lower",
            below_lower="above_upper",
            cross_upper="cross_lower",
            cross_lower="cross_upper",
        )
        computed = {}
        for group in ("entry", "exit"):
            signals = {"long": [], "short": []}
            for rule in self.rules.get(group, []):
                key = rule["indicator"], tuple(rule["params"])
                if key not in computed:
                    computed[key] = self._indicator(dataframe, *key)
                event = rule["event"]
                signals["long"].append(self._event(*computed[key], event))
                signals["short"].append(self._event(*computed[key], mirror[event]))
            combine = or_ if self.rules.get(f"{group}_mode") == "any" else and_
            for side, values in signals.items():
                dataframe[f"rule_{group}_{side}"] = reduce(combine, values) if values else False
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        side = self.rules.get("side", "long")
        for direction in ("long", "short"):
            if side in (direction, "both"):
                hit = dataframe[f"rule_entry_{direction}"] & dataframe.volume.gt(0)
                dataframe.loc[hit, [f"enter_{direction}", "enter_tag"]] = (1, f"rules_{direction}")
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        for direction in ("long", "short"):
            dataframe.loc[dataframe[f"rule_exit_{direction}"], f"exit_{direction}"] = 1
        return dataframe
