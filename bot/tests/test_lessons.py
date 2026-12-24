import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import lessons


class TestLessons(unittest.TestCase):
    def test_revision_detecta_objetivo_con_perdida_y_rachas(self):
        d = tempfile.mkdtemp()
        lessons.ST = d; lessons.TRADES = os.path.join(d, "t.jsonl"); lessons.TREND_TRADES = os.path.join(d, "tr.jsonl")
        lessons.BLOCKED = os.path.join(d, "b.jsonl"); lessons.CACHE = os.path.join(d, "c.json")
        lessons.regimen = lambda ttl=0: None
        for i, (why, pnl) in enumerate([("objetivo", -5.0), ("tiempo", -9.0), ("tiempo", -3.0), ("stop", -7.0)]):
            lessons.append(lessons.TRADES, {"t": "2026-12-04T23:56:%02d" % i, "symbol": "X%d" % i, "drop": -10, "why": why, "pnl": pnl})
        txt = lessons.revision(write=False)
        self.assertIn("«objetivo» con PÉRDIDA", txt)
        self.assertIn("Compras en racha", txt)

    def test_regimen_sin_datos_no_bloquea(self):
        lessons.CACHE = os.path.join(tempfile.mkdtemp(), "c.json")
        lessons._get = lambda p: (_ for _ in ()).throw(OSError("sin red"))
        self.assertIsNone(lessons.regimen(ttl=0))


if __name__ == "__main__":
    unittest.main()
