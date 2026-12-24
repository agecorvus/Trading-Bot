import io, os, sys, unittest, urllib.error
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import alpaca, notify


class Resp:
    def __init__(self, txt): self.b = txt.encode()
    def read(self): return self.b
    def __enter__(self): return self
    def __exit__(self, *a): return False


def client():
    return alpaca.Alpaca(env={"ALPACA_PAPER_KEY_ID": "k", "ALPACA_PAPER_SECRET_KEY": "s"}, config={"paper": True})


class RetryTest(unittest.TestCase):
    def setUp(self):
        self.p = mock.patch.object(alpaca, "BACKOFF", 0); self.p.start()

    def tearDown(self):
        self.p.stop()

    def test_get_retries_then_works(self):
        seq = [urllib.error.URLError("timed out"), Resp('{"ok": 1}')]
        def fake(req, timeout=0):
            r = seq.pop(0)
            if isinstance(r, Exception): raise r
            return r
        with mock.patch("urllib.request.urlopen", fake):
            self.assertEqual(client()._req("GET", "http://x/y"), {"ok": 1})

    def test_get_gives_up_after_three(self):
        n = []
        def fake(req, timeout=0):
            n.append(1); raise urllib.error.URLError("timed out")
        with mock.patch("urllib.request.urlopen", fake):
            with self.assertRaises(alpaca.AlpacaError):
                client()._req("GET", "http://x/y")
        self.assertEqual(len(n), 3)

    def test_post_never_retried(self):
        n = []
        def fake(req, timeout=0):
            n.append(1); raise urllib.error.URLError("timed out")
        with mock.patch("urllib.request.urlopen", fake):
            with self.assertRaises(alpaca.AlpacaError):
                client()._req("POST", "http://x/orders", body={"a": 1})
        self.assertEqual(len(n), 1)

    def test_get_retries_5xx_but_not_4xx(self):
        codes = []
        def fake(req, timeout=0):
            codes.append(1)
            raise urllib.error.HTTPError("u", 403, "no", {}, io.BytesIO(b"forbidden"))
        with mock.patch("urllib.request.urlopen", fake):
            with self.assertRaises(alpaca.AlpacaError):
                client()._req("GET", "http://x/y")
        self.assertEqual(len(codes), 1)

    def test_telegram_retries_network(self):
        seq = [OSError("reset"), Resp('{"ok": true, "result": 7}')]
        def fake(req, timeout=0):
            r = seq.pop(0)
            if isinstance(r, Exception): raise r
            return r
        with mock.patch("urllib.request.urlopen", fake):
            self.assertEqual(notify.api("sendMessage", {}, env={"TELEGRAM_BOT_TOKEN": "t"}, sleep=lambda s: None), 7)


if __name__ == "__main__":
    unittest.main()
