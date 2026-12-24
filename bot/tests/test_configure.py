import os, stat, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import configure


class ConfigureTest(unittest.TestCase):
    def test_write_env_merges_and_is_private(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, ".env")
            with open(p, "w") as f:
                f.write("LIVE=false\nTELEGRAM_CHAT_ID=old\n")
            configure.write_env({"TELEGRAM_CHAT_ID": "123", "ALPACA_PAPER_KEY_ID": "k"}, p)
            txt = open(p).read().splitlines()
            self.assertIn("LIVE=false", txt)
            self.assertIn("TELEGRAM_CHAT_ID=123", txt)
            self.assertNotIn("TELEGRAM_CHAT_ID=old", txt)
            self.assertIn("ALPACA_PAPER_KEY_ID=k", txt)
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
