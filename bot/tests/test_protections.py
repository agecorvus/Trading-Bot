import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import protections  # noqa: E402

NOW = datetime(2026, 12, 24, 12, 0, 0).timestamp()


def tr(minutes_ago, pnl, sym="ETH"):
    t = NOW - minutes_ago * 60
    return (t, {"symbol": sym, "pnl": pnl, "exit_t": datetime.fromtimestamp(t).isoformat(timespec="seconds")})


class TestProtections(unittest.TestCase):
    def test_guard_locks_after_three_losses(self):
        trades = [tr(100, -10, "A"), tr(80, -10, "B"), tr(20, -10, "C")]
        g, _ = protections.check(trades, 10000, {"drawdown": None, "pair": None}, NOW)
        self.assertIsNotNone(g)
        self.assertGreater(g["until"], NOW)

    def test_guard_expires(self):
        trades = [tr(1000, -10, "A"), tr(900, -10, "B"), tr(800, -10, "C")]
        g, _ = protections.check(trades, 10000, {"drawdown": None, "pair": None}, NOW)
        self.assertIsNone(g)          # el último cierre fue hace 800 min > 240 de bloqueo

    def test_wins_do_not_lock(self):
        trades = [tr(30, 10), tr(20, 10), tr(10, 10)]
        g, p = protections.check(trades, 10000, None, NOW)
        self.assertIsNone(g)
        self.assertEqual(p, {})

    def test_drawdown(self):
        trades = [tr(300, 50, "A"), tr(120, -200, "B"), tr(60, -150, "C")]
        g, _ = protections.check(trades, 10000, {"guard": None, "pair": None}, NOW)
        self.assertIsNotNone(g)
        self.assertIn("MaxDrawdown", g["why"])

    def test_pair_lock(self):
        trades = [tr(3000, -20, "SUSHI"), tr(1000, -15, "SUSHI"), tr(500, 30, "BTC")]
        g, p = protections.check(trades, 10000, {"guard": None, "drawdown": None}, NOW)
        self.assertIsNone(g)
        self.assertIn("SUSHI", p)
        self.assertNotIn("BTC", p)

    def test_disabled(self):
        trades = [tr(100, -10), tr(80, -10), tr(20, -10)]
        self.assertEqual(protections.check(trades, 10000, {"enabled": False}, NOW), (None, {}))


if __name__ == "__main__":
    unittest.main()
