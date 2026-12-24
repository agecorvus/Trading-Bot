import datetime as dt, os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import context as C

def it(title, src="Yahoo", sym="F", link=None):
    return C.item(src, title, link, "2026-12-02T15:00:00Z", symbols=[sym])

class Classify(unittest.TestCase):
    def test_recall_negative_high(self):
        self.assertEqual(C.classify("Ford Recalls 704,000 SUVs"), ("-", "alta"))
    def test_beat_positive(self):
        self.assertEqual(C.classify("Acme beats estimates, raises guidance")[0], "+")
    def test_plain_neutral_low(self):
        self.assertEqual(C.classify("Acme to present at conference"), ("=", "baja"))

class Dedupe(unittest.TestCase):
    def test_same_story_merged_and_priority(self):
        a = it("Ford Recalls Over 704,000 SUVs Over Carbon Monoxide Leak Risk", "Alpaca/x")
        b = it("Ford recalls 700,000 vehicles due to potential deadly carbon monoxide fumes")
        out = C.dedupe([b, a])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["source"], "Alpaca/x")
        self.assertEqual(out[0]["n"], 2)
    def test_different_stories_kept(self):
        out = C.dedupe([it("Ford recalls 700,000 SUVs"), it("Ford announces $1 billion investment in Thailand")])
        self.assertEqual(len(out), 2)
    def test_same_link(self):
        self.assertEqual(len(C.dedupe([it("A b c", link="x"), it("Totally other", link="x")])), 1)

class MacroBlock(unittest.TestCase):
    ev = [{"t": "2026-12-09T19:00:00Z", "name": "FOMC", "imp": "alta"},
          {"t": "2026-12-09T15:00:00Z", "name": "Minor", "imp": "media"}]
    def at(self, h, m):
        return dt.datetime(2026, 12, 9, h, m, tzinfo=dt.timezone.utc)
    def test_inside_window(self):
        self.assertEqual(C.macro_block(self.ev, self.at(18, 45), 15)["name"], "FOMC")
        self.assertEqual(C.macro_block(self.ev, self.at(19, 15), 15)["name"], "FOMC")
    def test_outside_window(self):
        self.assertIsNone(C.macro_block(self.ev, self.at(18, 44), 15))
        self.assertIsNone(C.macro_block(self.ev, self.at(19, 16), 15))
    def test_medium_never_blocks(self):
        self.assertIsNone(C.macro_block(self.ev, self.at(15, 0), 15))

class Times(unittest.TestCase):
    def test_dst_madrid(self):  # verano y invierno: la conversión la hace zoneinfo
        self.assertEqual(C.both("2026-12-09T19:00:00Z"), "14:00 NY (20:00 Madrid)")
        self.assertEqual(C.both("2026-03-18T18:00:00Z"), "14:00 NY (19:00 Madrid)")  # EE. UU. ya en verano, España no

if __name__ == "__main__":
    unittest.main()
