import os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import watchdog


class WatchdogTest(unittest.TestCase):
    def setUp(self):
        watchdog.INC = tempfile.mkdtemp()
        self.calls = []
        self.run = lambda cmd, **k: self.calls.append(cmd)

    def test_service_of(self):
        self.assertEqual(watchdog.service_of("crypto-bot: sin latido"), "crypto-bot")
        self.assertIsNone(watchdog.service_of("otra-cosa: x"))

    def test_restarts_then_gives_up(self):
        st = {}
        for i in range(3):
            a = watchdog.fix(["crypto-bot: sin latido desde hace 20 min"], st, now=1000 + i, runner=self.run)
            self.assertIn("restarted", a[0])
        a = watchdog.fix(["crypto-bot: sin latido desde hace 20 min"], st, now=1010, runner=self.run)
        self.assertIn("needs a human", a[0])
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.calls[0], ["systemctl", "--user", "restart", "crypto-bot.service"])

    def test_window_expires(self):
        st = {"restarts": {"crypto-bot": [1, 2, 3]}}
        a = watchdog.fix(["crypto-bot: servicio failed"], st, now=1 + 7 * 3600, runner=self.run)
        self.assertIn("restarted", a[0])


if __name__ == "__main__":
    unittest.main()
