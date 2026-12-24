"""Pure checks of the predeclared study protocol."""

import unittest

from scripts.compare_portfolio_candidates import (
    CONFIGS,
    TIERS,
    applicable,
    candidate_gate,
    variants,
)


class PortfolioProtocolTests(unittest.TestCase):
    def test_variants(self):
        for name, engines in CONFIGS.items():
            stress = [
                label for label, field, _ in variants(0.15) if field and applicable(field, engines)
            ]
            self.assertEqual(len(stress), 10 if name.startswith("dual") else 8)
            self.assertEqual(len(stress), len(set(stress)))

    def test_gate_requires_all_cost_stress(self):
        good = dict(trades=200, net_return=0.4, calmar=2.5, profit_factor=1.5, max_drawdown=0.2)
        center = {t: dict(good) for t in TIERS}
        stresses = {t: dict(good) for t in TIERS}
        entry = dict(
            tiers=center, sensitivity={"s": stresses["mixed"]}, sensitivity_all={"s": stresses}
        )
        self.assertTrue(candidate_gate(entry)["passed"])
        stresses["taker"]["net_return"] = -0.01
        self.assertFalse(candidate_gate(entry)["passed"])
        stresses["taker"]["net_return"] = 0.4
        stresses["taker"]["calmar"] = 1.2
        self.assertFalse(candidate_gate(entry)["passed"])
        del stresses["taker"]
        self.assertFalse(candidate_gate(entry)["passed"])


if __name__ == "__main__":
    unittest.main()
