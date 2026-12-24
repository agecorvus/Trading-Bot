import os, sys, time, unittest
from datetime import datetime, timezone
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import crypto


def bar(t, c):
    return {"t": datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "c": c}


class Signal(unittest.TestCase):
    def rows(self, last_close, gap=False):
        now = int(time.time() // 300 * 300) - 300        # última vela cerrada
        rows = [bar(now - 300 * (13 - k) - (4100 if gap and k == 0 else 0), 100.0) for k in range(14)]
        rows[-1]["c"] = rows[-2]["c"] = last_close
        rows.append(bar(now + 300, last_close))          # vela en formación: se ignora
        return rows

    def test_caida(self):
        s = crypto.signal(self.rows(95.0), 0.04)
        self.assertIsNotNone(s); self.assertAlmostEqual(s[0], -0.05)

    def test_sin_caida(self):
        self.assertIsNone(crypto.signal(self.rows(97.0), 0.04))

    def test_hueco_de_datos(self):
        self.assertIsNone(crypto.signal(self.rows(90.0, gap=True), 0.04))

    def test_pico_falso_no_dispara(self):
        r = self.rows(100.0); r[1]["c"] = 160.0               # una vela absurda hace 1 h (como TRUMP 04-12)
        self.assertIsNone(crypto.signal(r, 0.04))

    def test_minimo_falso_no_dispara(self):
        r = self.rows(100.0); r[-2]["c"] = 60.0               # una sola vela de último minuto absurda
        self.assertIsNone(crypto.signal(r, 0.04))

    def test_pocas_velas(self):
        self.assertIsNone(crypto.signal(self.rows(90.0)[:5], 0.04))


if __name__ == "__main__":
    unittest.main()


class Challenge(unittest.TestCase):
    def setUp(self):
        self.msgs = []
        self._say, self._save, self._log = crypto.say, crypto.save, crypto.log
        crypto.say = self.msgs.append; crypto.save = lambda *a: None; crypto.log = lambda *a: None
        self.b = object.__new__(crypto.Bot)
        self.b.conf = {"challenge": {"target_pct": 10, "daily_loss_pct": 5, "total_loss_pct": 10}}
        self.b.st = {}

    def tearDown(self):
        crypto.say, crypto.save, crypto.log = self._say, self._save, self._log

    def test_aprobada(self):
        self.b.challenge(100); self.b.challenge(105); self.assertFalse(self.msgs)
        self.b.challenge(110.5)
        self.assertIn("APROBADA", self.msgs[-1])
        self.b.challenge(110.5)                       # empieza el intento 2 desde 110,5
        self.assertEqual(self.b.st["ch"]["attempt"], 2); self.assertEqual(self.b.st["ch"]["start"], 110.5)

    def test_perdida_diaria(self):
        self.b.challenge(100); self.b.challenge(94.9)
        self.assertIn("pérdida del día", self.msgs[-1])

    def test_perdida_total_en_varios_dias(self):
        self.b.challenge(100)
        ch = self.b.st["ch"]
        for eq in (96, 92, 89.9):                     # cada día pierde menos del 5 %
            ch["day"] = "2000-01-01"; self.b.challenge(eq)
        self.assertIn("pérdida total", self.msgs[-1])


class Coordinator(unittest.TestCase):
    def test_perdida_del_dia_entre_cuentas(self):
        import coordinator
        self.assertAlmostEqual(coordinator.day_loss_pct({"a": 85.5, "b": 9500}, {"a": 90, "b": 10000}), -5.0, places=1)
        self.assertEqual(coordinator.day_loss_pct({"a": 90}, {}), 0.0)


class Trend(unittest.TestCase):
    def test_senal(self):
        import trend
        self.assertIsNone(trend.signal([1.0] * 199))
        self.assertTrue(trend.signal([1.0] * 199 + [2.0])[0])
        self.assertFalse(trend.signal([2.0] * 199 + [1.0])[0])


class Multi(unittest.TestCase):
    def test_pausa_por_bot(self):
        import tempfile, multi
        old = multi.ST; multi.ST = tempfile.mkdtemp()
        try:
            self.assertIsNone(multi.bot_paused("cripto"))
            self.assertIn("pausa", multi.on_button("bp", "cripto"))
            self.assertIsNotNone(multi.bot_paused("cripto"))
            multi.on_button("br", "cripto")
            self.assertIsNone(multi.bot_paused("cripto"))
            self.assertEqual(multi.on_button("bp", "nada"), "Bot desconocido.")
        finally:
            multi.ST = old
