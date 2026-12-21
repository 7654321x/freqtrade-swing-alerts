from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, patch

import pandas as pd

from freqtrade.enums import CandleType
from freqtrade.rpc.api_server.api_schemas import PairHistory
from freqtrade.rpc.rpc import RPC
from freqtrade.rpc.swing_annotations import swing_annotations
from freqtrade.strategy.price_action import BAR, WARMUP


PAIR = "ETH/USDT:USDT"
FLAT = (100, 105, 95, 100)
TOP = (104, 110, 99, 100)
BOTTOM = (96, 101, 88, 100)


def frame(*tail):
    bars = pd.DataFrame([FLAT] * WARMUP + list(tail), columns=["open", "high", "low", "close"])
    bars["date"] = pd.date_range("2026-01-01", periods=len(bars), freq=BAR, tz="UTC")
    bars["volume"] = 10
    return bars


class SwingAnnotationTests(TestCase):
    def setUp(self):
        self.config = {"exchange": {"name": "binance"}, "candle_type_def": CandleType.FUTURES}
        self.bars = frame(TOP, BOTTOM, FLAT)
        self.now = self.bars.date.iloc[-1].to_pydatetime()

    def test_native_points_are_closed_deep_only_and_never_backdated(self):
        bars = frame((102, 112, 101, 110), (109, 111, 98, 99), BOTTOM)
        original = bars.copy()
        result = swing_annotations(self.config, PAIR, "4h", bars, as_of=self.now)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["x"], bars.date.iloc[-2])
        self.assertEqual(result[0]["y"], 111)
        self.assertEqual(result[0]["label"], "顶")
        pd.testing.assert_frame_equal(bars, original)
        weak = frame((104, 110, 99, 101))
        self.assertEqual(swing_annotations(self.config, PAIR, "4h", weak, as_of=self.now), [])

    def test_excludes_other_markets_gaps_and_invalid_data(self):
        for config, pair, interval, bars in [
            (self.config, PAIR, "1h", self.bars),
            (self.config, "ETH/USDT", "4h", self.bars),
            (dict(self.config, candle_type_def=CandleType.SPOT), PAIR, "4h", self.bars),
            (dict(self.config, exchange={"name": "okx"}), PAIR, "4h", self.bars),
            (self.config, PAIR, "4h", self.bars.drop(index=5)),
            (self.config, PAIR, "4h", self.bars.assign(high=0)),
        ]:
            self.assertEqual(swing_annotations(config, pair, interval, bars, as_of=self.now), [])

    def test_chart_cached_and_history_rpc_return_matching_points_and_keep_strategy(self):
        bot = MagicMock()
        bot.config = dict(self.config, strategy="Demo")
        bot.exchange.timeframes = ["4h"]
        bot.exchange.get_historic_ohlcv.return_value = self.bars.copy()
        bot.dataprovider.get_analyzed_dataframe.return_value = (self.bars, self.now)
        original = [{"type": "area", "label": "strategy"}]
        bot.strategy.ft_plot_annotations.return_value = original
        rpc = RPC(bot)
        with (
            patch("freqtrade.rpc.rpc.dt_now", return_value=self.now),
            patch("freqtrade.rpc.rpc.load_data", return_value={PAIR: self.bars}),
        ):
            raw = rpc._rpc_chart_dataframe(PAIR, "4h", [])
            cached = rpc._rpc_analysed_dataframe(PAIR, "4h", None, None)
            history = rpc._rpc_analysed_history_full(
                dict(self.config, datadir=Path(), dataformat_ohlcv="feather"),
                PAIR,
                "4h",
                bot.exchange,
                None,
                False,
            )
        for result in (raw, cached, history):
            parsed = PairHistory.model_validate(result).model_dump(mode="json")
            self.assertFalse(any(parsed[f"{key}_signals"] for key in ("enter_long", "enter_short")))
            self.assertEqual(parsed["length"], len(self.bars))
            points = parsed["annotations"][-2:]
            self.assertEqual([item["label"] for item in points], ["顶", "底"])
            self.assertEqual([item["rotate"] for item in points], [180, 0])
            self.assertEqual([item["y"] for item in points], [110, 88])
            for i, point in enumerate(points):
                self.assertEqual(point["type"], "point")
                self.assertEqual(point["shape"], "triangle")
                self.assertEqual(pd.Timestamp(point["x"]), self.bars.date.iloc[WARMUP + i])
        self.assertEqual(raw["annotations"], history["annotations"])
        self.assertEqual(cached["annotations"], original + raw["annotations"])
        self.assertEqual(len(original), 1)
        self.assertNotIn("__date_ts", self.bars)
