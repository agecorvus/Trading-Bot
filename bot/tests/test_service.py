import datetime as dt, json, os, sys, tempfile, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db, guards, notify, service as SV, proposals as P

CHAT = "6666902823"
for _h in list(SV.log.handlers):  # los tests no escriben en logs/bot.log
    SV.log.removeHandler(_h)
SV.log.addHandler(__import__("logging").NullHandler())


def order(sym, buy, sell, when, qty=2):
    return {"symbol": sym, "side": "buy", "order_class": "bracket", "filled_at": when, "filled_qty": str(qty),
            "filled_avg_price": str(buy), "legs": [{"filled_at": when, "filled_qty": str(qty), "filled_avg_price": str(sell)}]}


class Guards(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.p = mock.patch.object(guards, "PAUSE", os.path.join(self.tmp, "pause.json"))
        self.p.start()
        self.s = {"max_weekly_loss_usd": 6.0, "max_consecutive_losses": 3, "max_open_positions": 1}
        self.c = {"max_daily_loss_usd": 3.0}

    def tearDown(self):
        self.p.stop()

    def client(self, orders, positions=()):
        m = mock.Mock()
        m.orders.side_effect = lambda status="open", nested=True, **k: orders if status == "all" else []
        m.positions.return_value = list(positions)
        return m

    def test_trades_and_streak(self):
        tr = guards.realized_trades([order("A", 10, 9, "2026-12-01T15:00:00Z"), order("B", 10, 11, "2026-12-01T16:00:00Z"),
                                     order("C", 10, 9.5, "2026-12-02T15:00:00Z"), order("D", 10, 9.5, "2026-12-02T16:00:00Z")])
        self.assertEqual([t["pnl"] for t in tr], [-2.0, 2.0, -1.0, -1.0])
        self.assertEqual(guards.consecutive_losses(tr), 2)

    def test_daily_limit_pauses_until_tomorrow(self):
        c = self.client([order("A", 10, 9.25, "2026-12-02T15:00:00Z", 4)])  # -3 $
        ok, why, info = guards.check(c, self.s, self.c, dt.date(2026, 12, 2))
        self.assertFalse(ok)
        self.assertIn("mañana", info["notify"])
        self.assertEqual(guards.read_pause()["until"], "2026-12-03")
        self.assertFalse(guards.check(c, self.s, self.c, dt.date(2026, 12, 2))[0])  # sigue en pausa
        self.assertIsNone(guards.paused("2026-12-03"))  # caduca sola

    def test_weekly_limit_pauses_until_monday(self):
        os_ = [order("A", 10, 9, "2026-11-30T15:00:00Z"), order("B", 10, 9, "2026-12-01T15:00:00Z"),
               order("C", 10, 9, "2026-12-02T15:00:00Z"), order("D", 10, 12, "2026-12-02T16:00:00Z")]  # -6 +4 ... semana -2
        ok, _, _ = guards.check(self.client(os_), self.s, self.c, dt.date(2026, 12, 3))
        self.assertTrue(ok)
        os_.append(order("E", 10, 7, "2026-12-03T15:00:00Z", 1))  # día -3 ya pausa diaria; usar semana sin día:
        os2 = [order("A", 10, 8.5, "2026-11-30T15:00:00Z"), order("B", 10, 8.5, "2026-12-01T15:00:00Z")]  # -6
        ok, why, info = guards.check(self.client(os2), self.s, self.c, dt.date(2026, 12, 3))
        self.assertFalse(ok)
        self.assertEqual(guards.read_pause()["until"], "2026-12-07")

    def test_three_losses_in_a_row(self):
        os_ = [order(s, 10, 9.9, "2026-12-0%dT15:00:00Z" % d, 1) for s, d in (("A", 1), ("B", 2), ("C", 2))]
        ok, why, _ = guards.check(self.client(os_), self.s, self.c, dt.date(2026, 12, 2))
        self.assertFalse(ok)
        self.assertEqual(why, "pérdidas seguidas")

    def test_max_open_positions(self):
        ok, why, _ = guards.check(self.client([], positions=[{"symbol": "F"}]), self.s, self.c, dt.date(2026, 12, 2))
        self.assertFalse(ok)
        self.assertIn("máximo 1", why)


class Service(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.patches = [mock.patch.object(db, "DB", os.path.join(self.tmp, "t.db")),
                        mock.patch.object(SV, "say", return_value=1), mock.patch.object(SV, "close_message"),
                        mock.patch.object(notify, "answer")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def row(self, mode="paper", minutes_ago=1, entry=10.0):
        created = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
        p = {"symbol": "F", "entry": entry, "hit": {}, "plan": {}, "qty": 2}
        pid = db.insert({"created_utc": created, "mode": mode, "symbol": "F", "status": "pending", "context_json": p})
        return db.get(pid)

    def test_unauthorized_chat_ignored(self):
        r = self.row()
        upd = {"callback_query": {"id": "x", "data": "buy:%d" % r["id"], "from": {"id": 1},
                                  "message": {"chat": {"id": 1}}}}
        client = mock.Mock()
        SV.handle(upd, client, CHAT)
        self.assertEqual(db.get(r["id"])["status"], "pending")
        client.place_bracket.assert_not_called()

    def test_test_mode_never_orders(self):
        client = mock.Mock()
        SV.on_buy(self.row(mode="test"), client)
        client.place_bracket.assert_not_called()

    def test_expired_never_orders(self):
        client = mock.Mock()
        r = self.row(minutes_ago=6)
        self.assertIn("caducado", SV.on_buy(r, client))
        client.place_bracket.assert_not_called()
        self.assertEqual(db.get(r["id"])["status"], "expired")

    def test_expire_pending(self):
        r = self.row(minutes_ago=6)
        SV.expire_pending()
        self.assertEqual(db.get(r["id"])["status"], "expired")

    def test_price_move_requotes(self):
        client = mock.Mock(is_live=False, mode="paper")
        client.snapshots.return_value = {"F": {"latestTrade": {"p": 10.06}, "latestQuote": {"bp": 10.05, "ap": 10.07}}}
        r = self.row(entry=10.0)  # 0,6 % > 0,5 %
        with mock.patch.object(SV.S, "status", return_value={"entries": True}), \
             mock.patch.object(SV.S, "calendar_for"), mock.patch.object(SV.S, "plan_day"), \
             mock.patch.object(SV.guards, "check", return_value=(True, "", {})), \
             mock.patch.object(SV.C, "market_context", return_value={}), \
             mock.patch.object(SV.P, "evaluate", side_effect=P.Reject("ya no pasa")):
            SV.on_buy(r, client)
        client.place_bracket.assert_not_called()
        self.assertEqual(db.get(r["id"])["status"], "requoted")


class Record(unittest.TestCase):
    def test_replay_proposal_not_born_expired(self):
        with mock.patch.object(db, "DB", os.path.join(tempfile.mkdtemp(), "t.db")):
            old = dt.datetime(2026, 12, 2, 10, 15, tzinfo=SV.NY)  # hora del setup histórico
            p = {"created": "2026-12-02T15:15:00Z", "window": "main", "symbol": "APA", "setup": "orb", "entry": 1,
                 "stop": 0.9, "target": 1.2, "qty": 1, "invested": 1, "p_target": .2, "p_stop": .5, "p_neither": .3,
                 "cond_pct": 28, "avg_r": 0, "ev_net": 0, "confidence": "baja", "news_score": 0, "news": [], "order": {}}
            row = db.get(SV.record(p, old, "paper", True))
            self.assertFalse(SV.expired(row))


class Message(unittest.TestCase):
    def test_real_banner(self):
        self.assertEqual(P.header("live"), "🔴 REAL")
        self.assertEqual(P.header("paper"), "PAPER")


if __name__ == "__main__":
    unittest.main()


class AutoBuy(unittest.TestCase):
    """Compra automática «muy obvia» (umbrales confirmados por el usuario el 2026-12-03)."""
    S = {"auto_buy": {"enabled": True, "paper_only": True, "min_conditional_pct": 80, "confidence": "alta",
                      "min_ev_usd": 0.0, "no_negative_news": True, "macro_clear_minutes": 30, "max_per_day": 1}}

    def setUp(self):
        from zoneinfo import ZoneInfo
        self.now = dt.datetime(2026, 12, 2, 10, 15, tzinfo=ZoneInfo("America/New_York"))
        self.p = {"cond_pct": 85.0, "confidence": "alta", "ev_net": 0.3, "news": []}
        self.db = mock.patch.object(db, "auto_today", return_value=0)
        self.db.start()

    def tearDown(self):
        self.db.stop()

    def ok(self, p=None, mkt=None, mode="paper", s=None):
        return SV.auto_ok(p or self.p, mkt or {"macro": []}, self.now, s or self.S, mode)

    def test_obvious_passes(self):
        self.assertEqual(self.ok(), (True, ""))

    def test_never_in_live(self):
        self.assertFalse(self.ok(mode="live")[0])

    def test_thresholds(self):
        self.assertFalse(self.ok(dict(self.p, cond_pct=79.9))[0])
        self.assertFalse(self.ok(dict(self.p, confidence="media"))[0])
        self.assertFalse(self.ok(dict(self.p, ev_net=0.0))[0])
        self.assertFalse(self.ok(dict(self.p, news=[{"sent": "-", "imp": "media", "title": "x"}]))[0])
        self.assertTrue(self.ok(dict(self.p, news=[{"sent": "-", "imp": "baja", "title": "x"}]))[0])

    def test_macro_within_30_min(self):
        ev = lambda m: {"macro": [{"t": (self.now + dt.timedelta(minutes=m)).astimezone(dt.timezone.utc).isoformat(),
                                   "imp": "alta", "name": "CPI"}]}
        self.assertFalse(self.ok(mkt=ev(25))[0])
        self.assertTrue(self.ok(mkt=ev(45))[0])

    def test_one_per_day(self):
        db.auto_today.return_value = 1
        self.assertIn("hoy", self.ok()[1])

    def test_disabled(self):
        self.assertEqual(self.ok(s={"auto_buy": {"enabled": False}}), (False, ""))


class Exits(unittest.TestCase):
    """Fase 7: decisiones de venta (puras)."""
    import exits as E

    def d(self, price=10.5, bar=None, st=None, warning=None, cur_stop=9.5):
        return self.E.decide(10.0, 9.5, cur_stop, 10.2, price, bar, st or {}, warning)

    def test_flatten_first(self):
        self.assertEqual(self.d(st={"flatten": True}, warning="x")[0], "sell")

    def test_negative_news_sells(self):
        self.assertEqual(self.d(warning="Offering")[0], "sell")

    def test_raise_stop_at_1r(self):
        self.assertEqual(self.d(price=10.5)[0], "raise")
        self.assertIsNone(self.d(price=10.5, cur_stop=10.0)[0])   # ya subido
        self.assertIsNone(self.d(price=10.4)[0])

    def test_broken_setup_needs_check(self):
        self.assertEqual(self.d(price=10.1, bar=10.15)[0], "check_broken")
        self.assertIsNone(self.d(price=10.3, bar=10.25)[0])

    def test_message_figures(self):
        m = self.E.money_lines(10.0, 10.4, 2, 9.5, 11.0, 0.02, 1.08)
        self.assertEqual((m["now"], m["to_target"], m["to_stop"]), (0.78, 1.2, -1.8))


class AutoAll(unittest.TestCase):
    def test_mode_all_buys_any_valid_proposal_in_paper_only(self):
        from zoneinfo import ZoneInfo
        now = dt.datetime(2026, 12, 2, 10, 15, tzinfo=ZoneInfo("America/New_York"))
        s = {"auto_buy": {"enabled": True, "paper_only": True, "mode": "all", "max_per_day": None}}
        p = {"cond_pct": 61, "confidence": "baja", "ev_net": 0.01, "news": []}
        with mock.patch.object(db, "auto_today", return_value=2):
            self.assertTrue(SV.auto_ok(p, {}, now, s, "paper", c={"max_trades_per_day": 3})[0])
            self.assertFalse(SV.auto_ok(p, {}, now, s, "live", c={"max_trades_per_day": 3})[0])
        with mock.patch.object(db, "auto_today", return_value=3):
            self.assertFalse(SV.auto_ok(p, {}, now, s, "paper", c={"max_trades_per_day": 3})[0])


class Commands(unittest.TestCase):
    import commands as K

    def client(self):
        m = mock.Mock(); m.mode = "paper"
        m.positions.return_value = []
        m.orders.return_value = []
        m.account.return_value = {"equity": "90.5", "cash": "90.5"}
        return m

    def test_unknown_shows_help(self):
        self.assertIn("/estado", self.K.run("/xyz", self.client())[0])

    def test_config_and_help(self):
        txt = self.K.run("/config", self.client())[0]
        self.assertIn("Pérdida máx.", txt)
        self.assertIn("main 09:45–11:30", txt)

    def test_pause_resume(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(guards, "PAUSE", os.path.join(d, "p.json")):
            self.K.run("/pausa vacaciones", self.client())
            self.assertEqual(guards.paused("2030-01-01")["reason"], "vacaciones")
            self.assertIn("Quitada", self.K.run("/reanudar", self.client())[0])
            self.assertIsNone(guards.read_pause())

    def test_close_all_needs_two_confirmations_in_time(self):
        c = self.client()
        with mock.patch.object(self.K.exits, "sell_all", return_value=("vendido", True)) as sa:
            c.positions.return_value = [{"symbol": "APA"}]
            self.K.run("/cerrar_todo", c)
            self.assertIn("SEGUNDA", self.K.cerrar_todo_cb("ca1", c)[0])
            sa.assert_not_called()
            self.assertIn("vendido", self.K.cerrar_todo_cb("ca2", c)[0])
            sa.assert_called_once_with(c, "APA")
            # sin /cerrar_todo previo, los botones viejos no hacen nada
            self.assertIn("vuelve a escribir", self.K.cerrar_todo_cb("ca2", c)[0])
            self.K.run("/cerrar_todo", c)
            self.assertIn("Cancelado", self.K.cerrar_todo_cb("cax", c)[0])
            self.assertIn("vuelve a escribir", self.K.cerrar_todo_cb("ca1", c)[0])

    def test_news_ticker_validated(self):
        self.assertIn("Uso", self.K.run("/noticias ;rm", self.client())[0])


class Compound(unittest.TestCase):
    K = {"position_pct": 30, "loss_per_trade_pct": 1.111, "daily_loss_pct": 3.333, "weekly_loss_pct": 6.667}

    def test_same_as_original_at_90(self):
        import compound
        n = compound.limits(90, self.K)
        self.assertEqual((n["max_order_usd"], n["max_loss_per_trade_usd"], n["max_daily_loss_usd"], n["max_weekly_loss_usd"]),
                         (27.0, 1.0, 3.0, 6.0))

    def test_grows_and_shrinks(self):
        import compound
        self.assertEqual(compound.limits(180, self.K)["max_loss_per_trade_usd"], 2.0)
        self.assertEqual(compound.limits(45, self.K)["max_order_usd"], 13.5)


class Learn(unittest.TestCase):
    import learn as L

    def test_hypothetical_plan(self):
        self.assertEqual(self.L.hypothetical_plan(10.30, 10.25, 9.95, 2), (10.3, 10.1, 10.7))
        self.assertIsNone(self.L.hypothetical_plan(10.0, 10.25, 9.95, 2))

    def test_walk_target_stop_neither(self):
        b = [(0, 10, 10.2, 9.9, 10.1), (300, 10.1, 10.8, 10.0, 10.7), (600, 10.7, 10.7, 9.0, 9.1)]
        self.assertEqual(self.L.walk(b, 0, 900, 10.0, 9.5, 10.5)[:2], ("objetivo", 10.5))
        self.assertEqual(self.L.walk(b, 0, 900, 10.0, 9.95, 10.5)[:2], ("stop", 9.95))   # misma vela: stop primero
        self.assertEqual(self.L.walk(b, 0, 600, 10.0, 9.0, 11.0)[:2], ("ninguno", 10.7))
        self.assertEqual(self.L.walk(b, 300, 900, 10.0, 9.95, 10.5)[0], "objetivo")      # empieza en la vela de entrada

    def test_metrics(self):
        m = self.L.metrics([2.0, -1.0, -1.0, 2.0, -1.0])
        self.assertEqual((m["n"], m["win_pct"], m["net"], m["pf"], m["max_dd"]), (5, 40.0, 1.0, 4 / 3, -2.0))

    def test_calibration(self):
        rows = [{"cond_pct": 45, "outcome": "objetivo"}, {"cond_pct": 50, "outcome": "stop"},
                {"cond_pct": 55, "outcome": "ninguno"}, {"cond_pct": 10, "outcome": "stop"}]
        cal = self.L.calibration(rows)
        self.assertEqual([(lo, n, real) for lo, hi, n, pred, real in cal], [(0, 1, 0.0), (40, 2, 50.0)])
