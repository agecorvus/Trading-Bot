import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import cexits  # noqa: E402

POS = {"entry": 100.0, "stop": 95.0, "target": 106.0, "t0": 1000.0}


class TestCexits(unittest.TestCase):
    def test_sin_config_es_fijo(self):
        stop, tgt, peak, why = cexits.levels(POS, 103, 1000 + 600, {})
        self.assertEqual((stop, tgt, why), (95.0, 106.0, "stop"))
        self.assertEqual(peak, 103)

    def test_breakeven(self):
        cf = {"exits": {"breakeven_at_pct": 2, "breakeven_lock_pct": 0.6}}
        stop, _, _, why = cexits.levels(dict(POS, peak=102.5), 101, 1000, cf)
        self.assertAlmostEqual(stop, 100.6)
        self.assertEqual(why, "breakeven")

    def test_trailing_sigue_al_maximo(self):
        cf = {"exits": {"breakeven_at_pct": 2, "trail_at_pct": 3, "trail_pct": 1.5}}
        stop, _, _, why = cexits.levels(dict(POS, peak=105), 104, 1000, cf)
        self.assertAlmostEqual(stop, 105 * 0.985)
        self.assertEqual(why, "trailing")

    def test_roi_decreciente(self):
        cf = {"exits": {"roi": [[0, 6], [120, 4], [180, 2.5]]}}
        self.assertAlmostEqual(cexits.levels(POS, 100, 1000 + 60, cf)[1], 106.0)
        self.assertAlmostEqual(cexits.levels(POS, 100, 1000 + 130 * 60, cf)[1], 104.0)
        self.assertAlmostEqual(cexits.levels(POS, 100, 1000 + 200 * 60, cf)[1], 102.5)

    def test_stop_nunca_baja(self):
        cf = {"exits": {"trail_at_pct": 3, "trail_pct": 10}}
        self.assertEqual(cexits.levels(dict(POS, peak=104), 100, 1000, cf)[0], 95.0)


if __name__ == "__main__":
    unittest.main()
