import math, os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import metrics, sizing


class MetricsTest(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(metrics.stats([]), {"n": 0})
        self.assertEqual(metrics.text({"n": 0}), "no trades")

    def test_basic(self):
        s = metrics.stats([{"pnl": 6}, {"pnl": -5}, {"pnl": 6}, {"pnl": -5}], capital=100)
        self.assertEqual(s["n"], 4)
        self.assertAlmostEqual(s["win_rate"], 0.5)
        self.assertAlmostEqual(s["profit_factor"], 1.2)
        self.assertAlmostEqual(s["expectancy"], 0.5)
        self.assertEqual(s["longest_losing_streak"], 1)

    def test_drawdown(self):
        s = metrics.stats([{"pnl": -10}, {"pnl": -10}, {"pnl": 5}], capital=100)
        self.assertAlmostEqual(s["max_drawdown_pct"], 20.0)
        self.assertEqual(s["longest_losing_streak"], 2)

    def test_all_wins(self):
        s = metrics.stats([{"pnl": 1}, {"pnl": 2}], 100)
        self.assertEqual(s["profit_factor"], math.inf)

    def test_kelly(self):
        self.assertEqual(metrics.kelly(0.3, 1, 1), 0.0)
        self.assertAlmostEqual(metrics.kelly(0.6, 1, 1), 0.2)
        self.assertEqual(metrics.kelly(0.5, 0, 1), 0.0)

    def test_verdict(self):
        self.assertIn("Too few", metrics.verdict(metrics.stats([{"pnl": 1}] * 5)))
        loser = metrics.stats([{"pnl": -1}, {"pnl": 1}, {"pnl": -2}] * 12)
        self.assertIn("No edge", metrics.verdict(loser))


class SizingTest(unittest.TestCase):
    def test_inverse_vol(self):
        w = sizing.inverse_vol_weights({"A": 0.02, "B": 0.01})
        self.assertAlmostEqual(sum(w.values()), 1.0)
        self.assertAlmostEqual(w["B"], 2 / 3)
        self.assertEqual(sizing.inverse_vol_weights({"A": 0}), {})

    def test_capped(self):
        w = sizing.capped({"A": 0.7, "B": 0.2, "C": 0.1}, 0.5)
        self.assertAlmostEqual(sum(w.values()), 1.0)
        self.assertLessEqual(max(w.values()), 0.5 + 1e-9)
        with self.assertRaises(ValueError):
            sizing.capped({"A": 0.5, "B": 0.5}, 0.4)

    def test_risk_size(self):
        self.assertAlmostEqual(sizing.risk_size(10000, 1, 100, 95), 20.0)
        self.assertEqual(sizing.risk_size(10000, 1, 100, 100), 0.0)


if __name__ == "__main__":
    unittest.main()
