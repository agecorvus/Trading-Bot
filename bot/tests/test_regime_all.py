import os, sys, tempfile, unittest
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import lessons


class RegimeAllTest(unittest.TestCase):
    def test_ratio_per_coin_and_short_history_skipped(self):
        up = [{"c": 100 + i} for i in range(210)]          # rising: last price above its 200-day mean
        down = [{"c": 300 - i} for i in range(210)]        # falling: below
        short = [{"c": 5} for _ in range(50)]              # too new: no verdict
        doc = {"bars": {"AAA/USD": up, "BBB/USD": down, "CCC/USD": short}}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(lessons, "ALL_CACHE", os.path.join(d, "c.json")), \
                mock.patch.object(lessons, "_get", return_value=doc):
            v = lessons.regimen_all(["AAA", "BBB", "CCC"], ttl=0)
        self.assertGreater(v["AAA"], 1); self.assertLess(v["BBB"], 1); self.assertNotIn("CCC", v)

    def test_no_data_returns_empty(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(lessons, "ALL_CACHE", os.path.join(d, "c.json")), \
                mock.patch.object(lessons, "_get", side_effect=OSError("down")):
            self.assertEqual(lessons.regimen_all(["AAA"], ttl=0), {})


if __name__ == "__main__":
    unittest.main()
