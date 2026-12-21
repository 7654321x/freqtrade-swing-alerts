"""No displayed score before the test cutoff or for a different market."""

import json
from unittest import TestCase
from unittest.mock import patch

from freqtrade.rpc.swing_research import research_snapshot
from freqtrade.strategy.chan_structure import LOWER
from freqtrade.strategy.swing_factors import FEATURES
from tests.strategy.test_swing_study import history


class ResearchDisplayTests(TestCase):
    def setUp(self):
        self.bars, self.events = history()
        self.time = self.events[0]["time"]
        self.now = self.events[0]["closed_at"]
        row = {
            "n": 1,
            "net": -1,
            "net_double_slip": -1.1,
            "payoff": None,
            "drawdown": 1,
            "win_pct": 0,
        }
        period = {
            "eligible": 1,
            "down": 0,
            "regimes": {"range": {"n": 1, "down": 0}},
            "returns": {"base": row, "trend": row},
        }
        model = {
            "weights": [0] * len(FEATURES),
            "scale": [1] * len(FEATURES),
            "mean": [0] * len(FEATURES),
            "bias": 0,
        }
        section = {
            "status": "passed",
            "model": model,
            "markets": {"ETHUSDT": period, "MUUSDT": period},
        }
        self.report = {
            "version": 1,
            "features": FEATURES,
            "cutoff": self.now,
            "starts": {"ETHUSDT": 0, "MUUSDT": 0},
            "frames": dict.fromkeys(LOWER, section),
        }

    def get(self, symbol="ETHUSDT"):
        with patch("freqtrade.rpc.swing_research.PANEL") as path:
            path.read_text.return_value = json.dumps(self.report)
            return research_snapshot(symbol, "4h", self.bars, self.events, self.now + 10)

    def test_allow_only_after_cutoff_same_contract_and_validated_model(self):
        result = self.get()
        self.assertEqual(result["context"][str(self.time)]["probability"], 0.5)
        self.assertNotIn("model", result)
        self.assertEqual(set(result["periods"]), set(LOWER))
        self.assertEqual(self.get("SOLUSDT")["state"], "uncovered")
        self.assertNotIn("probability", self.get("MUUSDT")["context"][str(self.time)])
        self.report["cutoff"] += 1
        self.assertNotIn("probability", self.get()["context"][str(self.time)])
        self.report["cutoff"] -= 1
        self.report["frames"]["4h"]["status"] = "failed"
        self.assertNotIn("probability", self.get()["context"][str(self.time)])

    def test_missing_or_inconsistent_report_does_not_break_the_chart(self):
        with patch("freqtrade.rpc.swing_research.PANEL") as path:
            path.read_text.side_effect = FileNotFoundError
            result = research_snapshot("ETHUSDT", "4h", self.bars, self.events, self.now)
            self.assertEqual(result["state"], "unavailable")
            self.assertIn(str(self.time), result["context"])
        del self.report["frames"]["1d"]
        with self.assertLogs("freqtrade.rpc.swing_research", level="WARNING"):
            self.assertEqual(self.get()["state"], "invalid")
