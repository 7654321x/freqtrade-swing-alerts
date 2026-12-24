from unittest import TestCase
from unittest.mock import patch

import numpy as np
import pandas as pd

from freqtrade.rpc.api_server.swing_alerts import snapshot
from freqtrade.rpc.quant_overlay import build_quant_5m_overlay
from freqtrade.strategy.swing_5m import HOUR, STEP, Rules, indicators
from scripts.swing_study.five_minute import COSTS, Path, Signal, limit_outcome
from tests.strategy.test_swing5m_paper import setup


class QuantTests(TestCase):
    def test_closed_only_and_original_fill(self):
        bars, hours = setup()
        bars.loc[23, "high"] = 105
        end = bars.date.iloc[24]
        result = build_quant_5m_overlay(bars, hours, end)
        (trade,) = result["trades"]
        frame = indicators(bars, hours, end)
        path = Path(
            *(bars[k].to_numpy() for k in ("open", "high", "low", "close", "volume")),
            np.zeros(30),
            np.zeros(30),
            np.array([]),
            np.zeros(1),
        )
        expected = limit_outcome(
            path,
            Signal(
                "chart",
                22,
                int(bars.date.iloc[22].timestamp()),
                True,
                "turn",
                frame.entry_atr.iloc[21],
                "chart",
                0.03,
            ),
            COSTS["mixed"],
        )
        for key in ("entry_time", "entry_price", "exit_time", "exit_price", "side"):
            self.assertEqual(trade[key], expected[key])
        self.assertAlmostEqual(trade["pnl_pct"], expected["net"] / 150 * 100)
        self.assertEqual(trade["exit_reason"], "止损")
        self.assertEqual(build_quant_5m_overlay(bars, hours, end - STEP)["trades"], [])
        bars.loc[bars.date + STEP > end, "high"] = 9999
        hours.loc[hours.date + HOUR > end, "high"] = 9999
        self.assertEqual(build_quant_5m_overlay(bars, hours, end), result)

    def test_market_vetoes_cooldown_and_no_phantom_fill(self):
        bars, hours = setup()
        end = bars.date.iloc[-1] + STEP

        def read(**kw):
            return build_quant_5m_overlay(bars, hours, end, **kw)

        self.assertEqual(read(rules=Rules(min_space=0.1))["vetoed"][0]["label"], "空间不足10%")
        frame = indicators(bars, hours, end)
        frame.loc[21, ["environment_ready", "is_high_vol_1h", "short_space", "slope_1h"]] = [
            False,
            True,
            0.001,
            1.0,
        ]
        with patch("freqtrade.rpc.quant_overlay.indicators", return_value=frame):
            self.assertEqual(read()["vetoed"][0]["label"], "1H高波动 / 1H逆大势 / 空间不足0.6%")
        bars.loc[22, "high"] = 100
        self.assertEqual(read()["vetoed"][0]["label"], "限价未成交")
        bars.loc[22, "high"] = 105

        def follow(frame, short, interval):
            return pd.Series([int(short and i in (21, 24)) for i in range(len(frame))])

        with patch("freqtrade.strategy.swing_5m.follow_offsets", follow):
            self.assertEqual(read()["vetoed"][0]["label"], "止损冷却中")
            self.assertEqual(read(rules=Rules(daily_limit=0.001))["vetoed"][0]["label"], "单日熔断")

    def test_rule_and_portfolio_vetoes_use_signal_bar_not_entry_bar(self):
        bars, hours = setup()
        end = bars.date.iat[-1] + STEP

        def expect_marker(rules, index, code):
            (marker,) = build_quant_5m_overlay(bars, hours, end, rules)["vetoed"]
            self.assertEqual(marker["codes"], [code])
            self.assertEqual(marker["time"], int(bars.date.iat[index].timestamp()))
            self.assertEqual(marker["price"], bars.high.iat[index])
            if code == "unfilled":
                self.assertEqual(marker["order_type"], "limit")
                self.assertEqual(
                    marker["limit_price"], max(bars.close.iat[index], bars.open.iat[index + 1])
                )
            else:
                self.assertNotIn("order_type", marker)
                self.assertNotIn("limit_price", marker)

        expect_marker(Rules(min_space=0.1), 21, "low_space")
        bars.loc[22, "high"] = 100
        expect_marker(Rules(), 21, "unfilled")
        bars.loc[22, "high"] = 105

        def follow(frame, short, interval):
            return pd.Series([int(short and i in (21, 24)) for i in range(len(frame))])

        with patch("freqtrade.strategy.swing_5m.follow_offsets", follow):
            expect_marker(Rules(), 24, "cooldown")

    def test_cost_tiers_price_the_same_fill_and_default_to_mixed(self):
        bars, hours = setup()
        bars.loc[23, "high"] = 105
        end = bars.date.iat[24]
        default = build_quant_5m_overlay(bars, hours, end)
        pnl = {}
        for tier in ("maker", "mixed", "taker"):
            result = build_quant_5m_overlay(bars, hours, end, cost_tier=tier)
            (trade,) = result["trades"]
            self.assertEqual(trade["entry_time"], int(bars.date.iat[22].timestamp()))
            self.assertEqual(trade["exit_price"], default["trades"][0]["exit_price"])
            pnl[tier] = trade["pnl_pct"]
            if tier == "mixed":
                self.assertEqual(result, default)
        self.assertGreater(pnl["maker"], pnl["mixed"])
        self.assertGreater(pnl["mixed"], pnl["taker"])
        with self.assertRaisesRegex(ValueError, "cost tier"):
            build_quant_5m_overlay(bars, hours, end, cost_tier="typo")

    @patch("freqtrade.rpc.api_server.swing_alerts.public_klines")
    def test_quant_is_opt_in_and_5m_only(self, fetch):
        bars, hours = setup()

        def rows(frame):
            return [
                [int(b.date.timestamp() * 1000), b.open, b.high, b.low, b.close, b.volume]
                for b in frame.itertuples()
            ]

        with patch("freqtrade.rpc.chan_market._lower_bars", return_value={}):
            args = ("BTCUSDT", rows(bars), bars.date.iloc[-1], "5m")
            self.assertNotIn("quant_overlay", snapshot(*args))
            other = snapshot("BTCUSDT", rows(hours), hours.date.iloc[-1], "1h", quant=True)
            self.assertFalse(other["quant_overlay"]["supported"])
            fetch.assert_not_called()
            fetch.return_value = rows(hours.loc[hours.date <= bars.date.iloc[-1]])
            self.assertTrue(snapshot(*args, quant=True)["quant_overlay"]["supported"])
            fetch.assert_called_once_with("BTCUSDT", timeframe="1h", closed_only=True)
