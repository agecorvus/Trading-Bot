import datetime as dt, json, os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import schedule as S

ROOT = S.ROOT
SET = json.load(open(os.path.join(ROOT, "bot", "settings.json")))
CFG = {"no_entries_before": "09:45", "no_entries_after": "15:30", "flat_by": "15:55"}
NORMAL = {"date": "2026-12-03", "open": "09:30", "close": "16:00"}
EARLY = {"date": "2026-11-27", "open": "09:30", "close": "13:00"}


def ny(day, hhmm):
    return dt.datetime.combine(dt.date.fromisoformat(day), S.hm(hhmm), S.NY)


class Day(unittest.TestCase):
    def plan(self, cal):
        return S.plan_day(dt.date.fromisoformat(cal["date"]), cal, SET, CFG)

    def st(self, cal, hhmm):
        return S.status(ny(cal["date"], hhmm), self.plan(cal))

    def test_holiday_or_weekend(self):
        p = S.plan_day(dt.date(2026, 12, 25), None, SET, CFG)
        self.assertFalse(p["open"])
        self.assertFalse(S.status(ny("2026-12-25", "10:00"), p)["entries"])

    def test_observe_no_entries(self):
        s = self.st(NORMAL, "09:35")
        self.assertEqual(s["phase"], "observe")
        self.assertFalse(s["entries"])
        self.assertTrue(s["observe_range"])

    def test_main_window(self):
        s = self.st(NORMAL, "09:45")
        self.assertTrue(s["entries"])
        self.assertEqual(s["mode"], "normal")

    def test_reduced_window(self):
        s = self.st(NORMAL, "11:30")
        self.assertTrue(s["entries"])
        self.assertEqual(s["mode"], "reduced")

    def test_second_window_cut_by_config(self):
        self.assertTrue(self.st(NORMAL, "15:29")["entries"])
        self.assertFalse(self.st(NORMAL, "15:30")["entries"])  # no_entries_after manda sobre la ventana (15:45)

    def test_closing_and_flat(self):
        s = self.st(NORMAL, "15:45")
        self.assertTrue(s["propose_close"])
        self.assertFalse(s["flatten"])
        self.assertTrue(self.st(NORMAL, "15:55")["flatten"])

    def test_outside_session(self):
        self.assertEqual(self.st(NORMAL, "09:00")["phase"], "premarket")
        self.assertEqual(self.st(NORMAL, "16:00")["phase"], "after")

    def test_early_close(self):
        p = self.plan(EARLY)
        self.assertTrue(p["early_close"])
        self.assertEqual(p["limits"]["first_entry"].strftime("%H:%M"), "09:45")
        self.assertEqual(p["limits"]["last_entry"].strftime("%H:%M"), "12:30")
        self.assertEqual(p["limits"]["flat_by"].strftime("%H:%M"), "12:55")
        self.assertEqual(self.st(EARLY, "09:35")["phase"], "observe")
        self.assertTrue(self.st(EARLY, "10:00")["entries"])
        self.assertFalse(self.st(EARLY, "12:30")["entries"])
        self.assertTrue(self.st(EARLY, "12:45")["propose_close"])
        self.assertTrue(self.st(EARLY, "12:55")["flatten"])
        segs = p["segments"]
        for a, b in zip(segs, segs[1:]):
            self.assertLessEqual(a["end"], b["start"])  # nunca se solapan

    def test_stricter_config_wins(self):
        p = S.plan_day(dt.date(2026, 12, 3), NORMAL, SET, dict(CFG, no_entries_before="10:00", no_entries_after="14:30"))
        self.assertFalse(S.status(ny("2026-12-03", "09:50"), p)["entries"])
        self.assertTrue(S.status(ny("2026-12-03", "10:00"), p)["entries"])
        self.assertFalse(S.status(ny("2026-12-03", "14:30"), p)["entries"])


class Madrid(unittest.TestCase):
    def test_winter(self):  # diferencia normal: 6 h
        self.assertEqual(S.fmt(ny("2026-12-03", "09:30")), "09:30 NY (15:30 Madrid)")

    def test_summer(self):
        self.assertEqual(S.fmt(ny("2027-07-01", "09:30")), "09:30 NY (15:30 Madrid)")

    def test_us_changed_spain_not_yet(self):  # 15-26 mar 2027: solo 5 h
        self.assertEqual(S.fmt(ny("2027-03-16", "09:30")), "09:30 NY (14:30 Madrid)")

    def test_spain_changed_us_not_yet(self):  # 1-5 nov 2027: solo 5 h
        self.assertEqual(S.fmt(ny("2027-11-02", "09:30")), "09:30 NY (14:30 Madrid)")


if __name__ == "__main__":
    unittest.main()
