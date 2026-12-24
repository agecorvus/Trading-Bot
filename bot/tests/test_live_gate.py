import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import alpaca as A

P = {"ALPACA_PAPER_KEY_ID": "pk", "ALPACA_PAPER_SECRET_KEY": "ps"}
L = {"ALPACA_LIVE_KEY_ID": "lk", "ALPACA_LIVE_SECRET_KEY": "ls"}

class Gate(unittest.TestCase):
    def test_default_is_paper(self):
        self.assertEqual(A.mode(dict(P, LIVE="false"), {"paper": True})[:2], ("paper", A.PAPER_URL))
    def test_live_keys_alone_stay_paper(self):
        self.assertEqual(A.mode(dict(P, **L), {"paper": False})[0], "paper")
    def test_live_flag_needs_config(self):
        with self.assertRaises(A.AlpacaError):
            A.mode(dict(P, LIVE="true", **L), {"paper": True})
    def test_live_flag_needs_keys(self):
        with self.assertRaises(A.AlpacaError):
            A.mode(dict(P, LIVE="true"), {"paper": False})
    def test_all_three_is_live(self):
        self.assertEqual(A.mode(dict(P, LIVE="true", **L), {"paper": False})[:2], ("live", A.LIVE_URL))
    def test_no_paper_keys(self):
        with self.assertRaises(A.AlpacaError):
            A.mode({"LIVE": "false"}, {"paper": True})

if __name__ == "__main__":
    unittest.main()
