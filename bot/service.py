#!/usr/bin/env python3
"""Servicio del bot: propone compras por Telegram y SOLO compra tras tu pulsación.

  python3 bot/service.py                                  # servicio normal (systemd en la fase 8)
  python3 bot/service.py --replay "2026-12-02 10:15"      # un ciclo de prueba a esa hora NY: propuestas
                                                          # marcadas PRUEBA; el botón Comprar no envía nada
  python3 bot/service.py --replay "..." --symbols BEN,F   # solo esos valores

Hilo de escáner: dentro de las ventanas con entradas, cada `cycle_minutes` (al cerrar la vela de 5 min).
Hilo principal: Telegram (getUpdates). Solo se atiende a TELEGRAM_CHAT_ID; lo demás se ignora.
"""
import argparse
import datetime as dt
import json
import logging
import logging.handlers
import os
import sys
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alpaca as alp  # noqa: E402
import context as C  # noqa: E402
import db
import commands  # noqa: E402
import multi  # noqa: E402
import compound  # noqa: E402
import exits  # noqa: E402
import guards  # noqa: E402
import learn  # noqa: E402
import notify  # noqa: E402
import proposals as P  # noqa: E402
import schedule as S  # noqa: E402

ROOT = C.ROOT
NY, UTC = C.NY, C.UTC
EXPIRE_MIN = 5
MAX_MOVE_PCT = 0.5
MAX_EVAL = 8
LOCK = threading.Lock()  # los scripts del repo comparten trader/plan.json, orders.json...
STATE = os.path.join(ROOT, "trader", "state", "telegram.json")

os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
log = logging.getLogger("bot")
log.setLevel(logging.INFO)
_h = logging.handlers.RotatingFileHandler(os.path.join(ROOT, "logs", "bot.log"), maxBytes=1_000_000, backupCount=5)
_h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
log.addHandler(_h)
log.addHandler(logging.StreamHandler(sys.stdout))


def load_cfg():
    s, c = S.load_settings()
    return s, c


def say(text, buttons=None):
    try:
        return notify.send(text, buttons)
    except notify.TelegramError as e:
        log.error("Telegram: %s", e)
        return None


STARTED = None
_alerted = {}      # clave -> última vez avisada (time.time)
_down = {}         # "alpaca" / "telegram" -> desde cuándo (datetime NY)
_bad_sources = set()


def alert(key, text, every_min=30):
    """Aviso de fallo, como mucho uno cada every_min por clave."""
    if time.time() - _alerted.get(key, 0) >= every_min * 60:
        _alerted[key] = time.time()
        say(text)
    log.warning("aviso %s: %s", key, text)


# Recordatorios de una caída que sigue: minutos desde el primer aviso (2 h, 6 h, 24 h); luego callamos.
REMINDERS_MIN = (120, 360, 1440)
_down_notes = {}   # clave -> {"first": time.time del primer aviso, "sent": recordatorios ya enviados}


def alert_down(key, text, now=None):
    """Aviso de una caída continua: uno al caerse y recordatorios espaciados (REMINDERS_MIN).
    Devuelve True si avisó. La recuperación (_down_notes.pop) reinicia el ciclo."""
    now = time.time() if now is None else now
    n = _down_notes.get(key)
    if n is None:
        _down_notes[key] = {"first": now, "sent": 0}
        say(text)
        return True
    log.warning("aviso %s (caída en curso): %s", key, text)
    if n["sent"] < len(REMINDERS_MIN) and now - n["first"] >= REMINDERS_MIN[n["sent"]] * 60:
        n["sent"] += 1
        say(text + " (Sigue así; te lo recuerdo.)")
        return True
    return False


def rotate_logs(limit=1_000_000):
    """Los logs que no son bot.log (systemd/timers los abren en modo append): copia a .1 y vacía al pasar de 1 MB."""
    d = os.path.join(ROOT, "logs")
    for f in os.listdir(d):
        path = os.path.join(d, f)
        if f.endswith(".log") and f != "bot.log" and os.path.getsize(path) > limit:
            with open(path, "rb") as src, open(path + ".1", "wb") as dst:
                dst.write(src.read())
            open(path, "w").close()


def health(client):
    """Cada 5 min: ¿responde Alpaca? ¿alguna fuente de datos falla? Avisa al caer y al volver."""
    now = ny_now()
    try:
        client.clock()
        if "alpaca" in _down:
            say("✅ Alpaca vuelve a responder (caído desde %s)." % S.fmt(_down.pop("alpaca")))
            _down_notes.pop("alpaca", None)
    except alp.AlpacaError as e:
        _down.setdefault("alpaca", now)
        alert_down("alpaca", "⚠️ Sin conexión con Alpaca desde %s: %s. No compro hasta que vuelva; "
              "los stops y objetivos ya están en Alpaca." % (S.fmt(_down["alpaca"]), str(e)[:120]))
    rotate_logs()
    bad = {k for k, v in C.STATUS.items() if str(v).startswith("error")}
    for k in sorted(bad - _bad_sources):
        say("⚠️ Falla la fuente de datos «%s»: %s. Uso la última copia guardada si la hay." % (k, C.STATUS[k][7:120]))
    for k in sorted(_bad_sources - bad):
        say("✅ La fuente «%s» vuelve a funcionar." % k)
    _bad_sources.clear()
    _bad_sources.update(bad)


def ny_now():
    return dt.datetime.now(NY)


# ------------------------------------------------------------------ ciclo de propuestas

def scan_hits(now, symbols=None):
    args = ["orb", "--json", "--no-write", "--now", now.strftime("%Y-%m-%d %H:%M")]
    args += ["--symbols", ",".join(symbols)] if symbols else ["--universe", os.path.join(ROOT, "trader", "universe.txt")]
    try:
        doc = P.run_json("trader-scanner", "scan.py", *args, ok=(0, 1))
    except P.Reject as e:
        log.info("escáner: %s", e)
        return []
    return doc.get("hits", [])


def cycle(now, client, test=False, symbols=None, force=False):
    s, c = load_cfg()
    if test and force:  # SOLO pruebas: deja pasar cualquier setup para ver el mensaje y los botones
        s["min_target_first_pct"] = 0
        s["schedule"]["reduced_mode"]["min_conditional_pct"] = 0
        s["require_positive_net_ev"] = False
    plan = S.plan_day(now.date(), S.calendar_for(now.date()), s, c)
    st = S.status(now, plan)
    if not st["entries"]:
        log.info("%s: sin entradas (%s)", now.strftime("%H:%M"), st["text"])
        return 0
    ok, why, info = guards.check(client, s, c, now.date())
    if info.get("notify"):
        say(info["notify"])
    if not ok:
        log.info("no se proponen compras: %s", why)
        return 0
    mkt = C.market_context(12)
    if mkt["block"]:
        log.info("bloqueo macro: %s", mkt["block"]["name"])
        return 0
    t0 = time.time()
    hits = scan_hits(now, symbols)
    recent = db.recent_symbols(60) if not test else set()
    fresh = [h for h in hits if (now - P.hit_time(now.date(), h["at"])).total_seconds() <= 10 * 60]
    # diversificación: nada que ya tengamos y, si one_per_sector, ningún sector repetido
    held = held_symbols(client)
    used = {C.sector_of(x)[0] for x in held} - {""}
    slots = s["max_open_positions"] - len(held)
    sector = lambda sym: C.sector_of(sym)[0]
    # un setup ya evaluado (mismo valor y misma vela de ruptura) no se vuelve a evaluar ni a registrar
    seen = {(r["symbol"], r["trigger_at"]) for r in db.rows(
        "SELECT symbol, trigger_at FROM candidates WHERE day=? AND mode=?", (now.date().isoformat(), "test" if test else client.mode))}
    fresh = [h for h in fresh if (h["symbol"], h.get("at")) not in seen]
    cands = [h for h in fresh if h["symbol"] not in recent and h["symbol"] not in held
             and not (s.get("one_per_sector", True) and sector(h["symbol"]) in used)][:MAX_EVAL]
    log.info("%s: %d rupturas, %d recientes, %d a evaluar (%.0f s de escáner)", now.strftime("%H:%M"), len(hits), len(fresh), len(cands), time.time() - t0)
    sent = 0
    for h in cands:
        if slots <= 0:
            break
        if s.get("one_per_sector", True) and sector(h["symbol"]) in used:
            continue
        with LOCK:
            try:
                p = P.evaluate(h, now, st, mkt, s, c, client, price_override=h["price"] if test else None)
            except P.Reject as e:
                log.info("  %s descartado: %s", h["symbol"], e)
                _learn(h, now, st, "test" if test else client.mode, "descartado", str(e), e.data, None, c)
                continue
            except Exception:  # noqa: BLE001
                log.error("  %s error:\n%s", h["symbol"], traceback.format_exc())
                continue
        pid = record(p, now, client.mode, test)
        _learn(h, now, st, "test" if test else client.mode, "propuesta", "",
               {"cond": p["cond_pct"], "plan": p["plan"], "p_target": p["p_target"], "p_stop": p["p_stop"]}, pid, c)
        go, why_not = auto_ok(p, mkt, now, s, client.mode, test, c)
        if go:
            db.update(pid, auto=1)
            text = on_buy(db.get(pid), client, auto=True)
            log.info("  %s #%d COMPRA AUTOMÁTICA -> %s", p["symbol"], pid, text)
            if text == FALLBACK:  # el precio se movió: recalcula con el precio de ahora y lo intenta una vez más
                db.update(pid, status="requoted", decided_utc=db.now_utc(), note="auto: precio movido")
                try:
                    with LOCK:
                        q = P.evaluate(p["hit"], ny_now(), st, mkt, s, c, client, ignore_fresh=True)
                except P.Reject as e:
                    log.info("  %s recalculada: ya no pasa (%s)", p["symbol"], e)
                    continue
                pid2 = record(q, now, client.mode, test, parent=pid)
                db.update(pid2, auto=1)
                text = on_buy(db.get(pid2), client, auto=True)
                log.info("  %s #%d COMPRA AUTOMÁTICA (recalculada) -> %s", q["symbol"], pid2, text)
                if text == FALLBACK:
                    db.update(pid2, status="requoted", decided_utc=db.now_utc(), note="auto: precio movido otra vez")
                    continue
            sent += 1
            used.add(sector(p["symbol"])) if sector(p["symbol"]) else None
            slots -= 1
            continue
        elif why_not:
            log.info("  %s no es automática: %s", p["symbol"], why_not)
        msg_id = say(P.buy_message(p, client.mode, EXPIRE_MIN, test), buttons(pid))
        db.update(pid, message_id=msg_id if isinstance(msg_id, int) else None)
        log.info("  %s PROPUESTO #%d (%.0f %%, VE %.2f $)", p["symbol"], pid, p["cond_pct"], p["ev_net"])
        sent += 1
        used.add(sector(p["symbol"])) if sector(p["symbol"]) else None
        slots -= 1
    return sent


FALLBACK = "auto: se pregunta"


def auto_ok(p, mkt, now, s, mode, test=False, c=None):
    """¿Compra «muy obvia»? -> (True, '') o (False, motivo). Umbrales confirmados por el usuario en
    settings.json → auto_buy. Nunca en REAL mientras paper_only sea true."""
    a = s.get("auto_buy") or {}
    if not a.get("enabled"):
        return False, ""
    if mode != "paper" and a.get("paper_only", True):
        return False, "solo en PAPER"
    limit = a.get("max_per_day") or (c or {}).get("max_trades_per_day", 1)
    if a.get("mode") == "all":  # ya pasó todos los filtros normales: en PAPER se compra sin preguntar
        if not test and db.auto_today(now.date().isoformat()) >= limit:
            return False, "ya hubo %d compra(s) automática(s) hoy" % limit
        return True, ""
    if p["cond_pct"] < a["min_conditional_pct"]:
        return False, "prob. %.0f %% < %s %%" % (p["cond_pct"], a["min_conditional_pct"])
    if p["confidence"] != a["confidence"]:
        return False, "confianza %s" % p["confidence"]
    if p["ev_net"] <= a["min_ev_usd"]:
        return False, "VE %.2f $" % p["ev_net"]
    if a.get("no_negative_news", True) and any(x["sent"] == "-" and x["imp"] in ("alta", "media") for x in p["news"]):
        return False, "noticia negativa"
    now_u = now.astimezone(UTC)
    mins = a["macro_clear_minutes"]
    for e in mkt.get("macro") or []:
        d = (C.parse_iso(e["t"]) - now_u).total_seconds() / 60
        if e["imp"] == "alta" and -mins <= d <= mins:
            return False, "dato macro cerca: %s" % e["name"]
    if not test and db.auto_today(now.date().isoformat()) >= limit:
        return False, "ya hubo %d compra(s) automática(s) hoy" % limit
    return True, ""


def _learn(h, now, st, mode, decision, reason, data, pid, c):
    try:
        learn.record(h, now, st.get("phase"), mode, decision, reason, data, pid, c)
    except Exception:  # noqa: BLE001
        log.error("registro de candidato:\n%s", traceback.format_exc())


def reports(client, now):
    """22:15 Madrid en días de mercado: resolver setups + resumen diario. Sábado 10:00 Madrid: semanal."""
    mad = now.astimezone(S.MAD)
    hm = mad.strftime("%H:%M")
    if hm == "22:15":
        s, c = load_cfg()
        plan = S.plan_day(now.date(), S.calendar_for(now.date()), s, c)
        if plan["open"]:
            n = learn.resolve()
            log.info("fase 9: %d setups resueltos", n)
            say(learn.diario(now.date(), client))
    if mad.weekday() == 5 and hm == "10:00":
        learn.resolve()
        say(learn.semanal(client))


def held_symbols(client):
    """Símbolos ocupados: posiciones, órdenes de compra abiertas y propuestas pendientes de tu respuesta."""
    pos = {x["symbol"] for x in client.positions() or []}
    buys = {o["symbol"] for o in client.orders(status="open", nested=False) or [] if o.get("side") == "buy"}
    return pos | buys | {r["symbol"] for r in db.pending() if r["mode"] != "test"}


def buttons(pid):
    return [[("✅ Comprar", "buy:%d" % pid), ("❌ Rechazar", "rej:%d" % pid), ("🔍 Más detalle", "det:%d" % pid)]]


def record(p, now, mode, test, parent=None):
    return db.insert({
        # la caducidad cuenta desde el envío real (en pruebas `now` es una hora pasada)
        "created_utc": db.now_utc(), "created_ny": now.strftime("%Y-%m-%d %H:%M"), "weekday": now.strftime("%a"),
        "window": p["window"], "kind": "buy", "mode": "test" if test else mode, "symbol": p["symbol"], "setup": p["setup"],
        "entry": p["entry"], "stop": p["stop"], "target": p["target"], "qty": p["qty"], "invested": p["invested"],
        "p_target": p["p_target"], "p_stop": p["p_stop"], "p_neither": p["p_neither"], "cond_pct": p["cond_pct"],
        "avg_r": p["avg_r"], "ev_usd": p["ev_net"], "confidence": p["confidence"], "news_score": p["news_score"],
        "news_json": p["news"], "context_json": p, "order_json": p["order"], "status": "pending", "parent_id": parent})


def scheduler(client, stop_evt):
    s, _ = load_cfg()
    every = int(s["schedule"]["cycle_minutes"])
    done = set()
    while not stop_evt.is_set():
        now = ny_now()
        slot = (now.date(), now.hour, now.minute // every)
        # al cerrar cada vela de 5 min, con 40 s de margen para que Yahoo la publique
        # interés compuesto: una vez al día antes de abrir (los límites del día no cambian a mitad de sesión)
        cslot = ("compound", now.date())
        comp_at = (s.get("compounding") or {}).get("at_ny", "08:00")
        if cslot not in done and comp_at <= now.strftime("%H:%M") < "09:00":
                done.add(cslot)
                try:
                    new = compound.apply(client)
                    if new:
                        log.info("interés compuesto: %s", new)
                        say("📈 Saldo %s $ → hoy: hasta %s $ por posición, pérdida máx. %s $/operación y %s $/día." % (
                            P.money(new["budget"]), P.money(new["max_order_usd"]),
                            P.money(new["max_loss_per_trade_usd"]), P.money(new["max_daily_loss_usd"])))
                except Exception:  # noqa: BLE001
                    log.error("interés compuesto:\n%s", traceback.format_exc())
                    alert("compound", "⚠️ No pude recalcular el presupuesto con el saldo; uso el de ayer.")
        # fase 7: posiciones abiertas, una vez por minuto mientras el mercado está abierto
        if len(done) > 3000:  # no crecer sin fin: basta con lo de hoy
            done = {k for k in done if now.date() in k}
        mslot = ("pos", now.date(), now.hour, now.minute)  # distinto de los slots de 5 min
        if now.second >= 20 and mslot not in done:
            done.add(mslot)
            try:
                s_, c_ = load_cfg()
                st_ = S.status(now, S.plan_day(now.date(), S.calendar_for(now.date()), s_, c_))
                if st_["phase"] not in ("closed", "premarket", "after"):
                    exits.monitor(now, client, s_, st_, LOCK)
            except Exception:  # noqa: BLE001
                log.error("vigilancia de posiciones:\n%s", traceback.format_exc())
                alert("monitor", "⚠️ Error vigilando posiciones: %s" % traceback.format_exc().strip().splitlines()[-1][:200])
            try:
                reports(client, now)
            except Exception:  # noqa: BLE001
                log.error("informes:\n%s", traceback.format_exc())
                alert("reports", "⚠️ Falló el resumen automático: %s" % traceback.format_exc().strip().splitlines()[-1][:200])
            if now.minute % 5 == 2:
                try:
                    health(client)
                except Exception:  # noqa: BLE001
                    log.error("health:\n%s", traceback.format_exc())
        if now.minute % every == 0 and now.second >= 40 and slot not in done:
            done.add(slot)
            try:
                cycle(now.replace(second=0, microsecond=0), client)
            except Exception:  # noqa: BLE001
                log.error("ciclo:\n%s", traceback.format_exc())
                say("⚠️ Error en el ciclo de propuestas: %s" % traceback.format_exc().strip().splitlines()[-1][:200])
        stop_evt.wait(5)


# ------------------------------------------------------------------ botones

def expired(row, now=None):
    now = now or dt.datetime.now(UTC)
    return now - C.parse_iso(row["created_utc"]) > dt.timedelta(minutes=EXPIRE_MIN)


def close_message(row, label):
    if row.get("message_id"):
        try:
            p = json.loads(row["context_json"])
            notify.edit(row["message_id"], P.buy_message(p, row["mode"] if row["mode"] != "test" else "paper", EXPIRE_MIN,
                                                         row["mode"] == "test") + "\n\n" + label)
        except Exception as e:  # noqa: BLE001
            log.warning("no pude editar el mensaje #%s: %s", row["id"], e)


def expire_pending():
    for row in db.pending():
        if expired(row):
            db.update(row["id"], status="expired", decided_utc=db.now_utc())
            close_message(row, "⌛ CADUCADA sin respuesta")
            say("⌛ La propuesta de compra de %s (#%d) ha caducado: no se ha enviado ninguna orden." % (row["symbol"], row["id"]))
            log.info("#%d caducada", row["id"])


def ticket(*args):
    return P.run("trader-broker", "ticket.py", *args, ok=(0, 1))


def on_buy(row, client, auto=False):
    """auto=True: compra «muy obvia» sin pulsación (solo desde cycle). Si el precio se ha movido
    devuelve FALLBACK y el ciclo envía la propuesta normal con botones."""
    pid = row["id"]
    if row["status"] != "pending":
        return "Esta propuesta ya no está activa (%s)." % row["status"]
    if expired(row):
        db.update(pid, status="expired", decided_utc=db.now_utc())
        close_message(row, "⌛ CADUCADA")
        return "Ha caducado: no se envía nada."
    p = json.loads(row["context_json"])
    if row["mode"] == "test" and auto:
        db.update(pid, status="approved", decided_utc=db.now_utc(), note="prueba automática: sin orden")
        mid = say(P.auto_message(p, "paper", test=True), auto_buttons(pid))
        db.update(pid, message_id=mid if isinstance(mid, int) else None)
        return "Prueba automática: sin orden."
    if row["mode"] == "test":
        db.update(pid, status="approved", decided_utc=db.now_utc(), note="prueba: sin orden")
        close_message(row, "🧪 Pulsado COMPRAR en una PRUEBA: no se ha enviado ninguna orden.")
        return "Prueba: no se envía ninguna orden."
    s, c = load_cfg()
    now = ny_now()
    st = S.status(now, S.plan_day(now.date(), S.calendar_for(now.date()), s, c))
    if not st["entries"]:
        db.update(pid, status="rejected", decided_utc=db.now_utc(), note="fuera de ventana al pulsar")
        close_message(row, "⛔ Fuera de la ventana de entradas: no se compra.")
        return "Fuera de la ventana de entradas."
    ok, why, _ = guards.check(client, s, c, now.date())
    if not ok:
        db.update(pid, status="rejected", decided_utc=db.now_utc(), note=why)
        close_message(row, "⛔ No se compra: %s" % why)
        return "No se compra: %s" % why
    price, spread, _ = P.quote(client, p["symbol"])
    if not price:
        return "Sin cotización de Alpaca ahora mismo: vuelve a pulsar en unos segundos."
    move = abs(price / p["entry"] - 1) * 100
    with LOCK:
        if move > MAX_MOVE_PCT:
            if auto:
                return FALLBACK
            return requote(row, p, price, move, client, st)
        # recalcula tamaño y riesgo con el precio fresco y registra tu "sí" en el log del repo
        P.write_json("trader/plan.json", p["plan"])
        P.write_json("trader/prices.json", {"as_of": dt.datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                            "prices": {p["symbol"]: price}})
        nowtxt = now.strftime("%Y-%m-%d %H:%M")
        try:
            sz = P.run_json("trader-budget", "size.py", "--write", "--json", "--now", nowtxt, ok=(0, 1))
            order = (sz.get("orders") or [None])[0]
            rk = P.run_json("trader-risk", "check.py", "--json", "--now", nowtxt, ok=(0, 1))
        except P.Reject as e:
            return fail(row, "no se pudo recalcular: %s" % e)
        if not order or rk["results"][0]["verdict"] != "PASS" or int(order["qty"]) != int(p["qty"]):
            if auto:
                return FALLBACK
            return requote(row, p, price, move, client, st)
        ticket("approve", "--index", "1", "--reply", "auto (regla aprobada por el usuario)" if auto else "yes", "--now", nowtxt)
        try:
            o = client.place_bracket(p["symbol"], int(order["qty"]), float(order["take_profit_limit_price"]),
                                     float(order["stop_loss_stop_price"]), "bot-%d-%d" % (pid, int(time.time())))
        except alp.AlpacaError as e:
            ticket("result", "--index", "1", "--status", "failed", "--note", str(e)[:150], "--now", nowtxt)
            return fail(row, "Alpaca rechazó la orden: %s" % e)
    db.update(pid, status="approved", decided_utc=db.now_utc(), order_id=o["id"], note="compra automática" if auto else None)
    if not auto:
        close_message(row, "✅ APROBADA por ti. Orden bracket enviada a Alpaca.")
    threading.Thread(target=confirm_fill, args=(pid, o["id"], p, client, auto), daemon=True).start()
    return "Orden enviada. Te confirmo el precio de ejecución."


def confirm_fill(pid, order_id, p, client, auto=False):
    o = {}
    for _ in range(30):
        time.sleep(2)
        try:
            o = client.order(order_id)
        except alp.AlpacaError as e:
            log.warning("consulta de orden: %s", e)
            continue
        if o.get("status") == "filled":
            fp, q = float(o["filled_avg_price"]), int(float(o["filled_qty"]))
            db.update(pid, status="filled", fill_price=fp, fill_utc=o.get("filled_at"))
            with LOCK:
                ticket("result", "--index", "1", "--status", "placed", "--broker-id", order_id,
                       "--filled-qty", str(q), "--filled-price", "%.2f" % fp)
            slip = (fp - p["entry"]) * q
            if auto:
                mid = say(P.auto_message(dict(p, entry=fp), client.mode) + "\n(propuesta %s $, diferencia %s $)" % (
                    P.money(p["entry"]), P.signed(slip)), auto_buttons(pid))
                db.update(pid, message_id=mid if isinstance(mid, int) else None)
                return
            say("✅ COMPRA EJECUTADA — %s %d %s a %s $ (propuesta %s $, diferencia %s $).\n"
                "Stop %s $ y objetivo %s $ ya están en Alpaca. Cerrar como tarde a las %s NY." % (
                    "🔴 REAL" if client.is_live else "PAPER", q, p["symbol"], P.money(fp), P.money(p["entry"]),
                    P.signed(slip), P.money(p["stop"]), P.money(p["target"]), p["flat_by"]))
            return
        if o.get("status") in ("rejected", "canceled", "expired"):
            db.update(pid, status="failed", note="orden %s" % o["status"])
            say("⚠️ Alpaca dejó la orden de %s como %s: no hay posición." % (p["symbol"], o["status"]))
            return
    say("⏳ La orden de %s sigue sin ejecutarse tras 60 s (estado %s). La vigilo; puedes verla en Alpaca." % (
        p["symbol"], o.get("status", "?")))


def fail(row, text):
    db.update(row["id"], status="failed", decided_utc=db.now_utc(), note=text[:300])
    close_message(row, "⚠️ " + text)
    say("⚠️ %s" % text)
    log.error("#%d %s", row["id"], text)
    return text[:190]


def requote(row, p, price, move, client, st):
    """El precio se ha movido > 0,5 % (o cambió el tamaño): recalcula y vuelve a preguntar."""
    db.update(row["id"], status="requoted", decided_utc=db.now_utc(), note="precio %.2f (%.2f %%)" % (price, move))
    close_message(row, "↻ El precio se movió %.2f %% (%s $): recalculo y te pregunto de nuevo." % (move, P.money(price)))
    now = ny_now()
    s, c = load_cfg()
    try:
        q = P.evaluate(p["hit"], now, st, C.market_context(12), s, c, client, ignore_fresh=True)
    except P.Reject as e:
        say("↻ %s: con el precio nuevo (%s $) ya no pasa los filtros: %s. No se compra." % (p["symbol"], P.money(price), e))
        return "Recalculada: ya no pasa los filtros."
    pid = record(q, now, client.mode, False, parent=row["id"])
    mid = say(P.buy_message(q, client.mode, EXPIRE_MIN), buttons(pid))
    db.update(pid, message_id=mid if isinstance(mid, int) else None)
    return "Precio movido: te he enviado la propuesta recalculada."


def auto_buttons(pid):
    return [[("🛑 Cerrar ya", "close:%d" % pid), ("🔍 Más detalle", "det:%d" % pid)]]


def on_close(row, client):
    """🛑 Cerrar ya: cancela stop/objetivo pendientes y vende a mercado lo que haya."""
    if row["mode"] == "test":
        return "Prueba: no hay posición que cerrar."
    text, ok = exits.sell_all(client, row["symbol"])
    db.update(row["id"], note=((row.get("note") or "") + " · cerrada por ti").strip(" ·"))
    say(("🛑 " if ok else "⚠️ ") + text)
    return text


def on_reject(row):
    if row["status"] != "pending":
        return "Ya no está activa."
    db.update(row["id"], status="rejected", decided_utc=db.now_utc())
    close_message(row, "❌ RECHAZADA por ti.")
    return "Rechazada."


def handle(update, client, chat_id):
    cq = update.get("callback_query")
    msg = update.get("message")
    who = (cq or msg or {}).get("from", {}).get("id")
    chat = ((cq or {}).get("message") or msg or {}).get("chat", {}).get("id")
    if str(who) != str(chat_id) or str(chat) != str(chat_id):
        log.warning("ignorado: mensaje de un chat no autorizado (%s)", chat)
        return
    if msg:
        try:
            text, kb = commands.run(msg.get("text") or "", client, STARTED)
        except Exception:  # noqa: BLE001
            log.error("comando:\n%s", traceback.format_exc())
            text, kb = "⚠️ Error: " + traceback.format_exc().strip().splitlines()[-1][:200], None
        say(text, kb)
        log.info("comando %s", (msg.get("text") or "")[:40])
        return
    kind, _, sid = (cq.get("data") or "").partition(":")
    if kind in ("bp", "br"):
        notify.answer(cq["id"])
        say(multi.on_button(kind, sid))
        text, kb = multi.panel()
        say(text, kb)
        log.info("botón %s %s", kind, sid)
        return
    if kind in ("ca1", "ca2", "cax"):
        notify.answer(cq["id"])
        text, kb = commands.cerrar_todo_cb(kind, client)
        say(text, kb)
        log.info("cerrar_todo %s -> %s", kind, text.splitlines()[0])
        return
    row = db.get(int(sid)) if sid.isdigit() else None
    if not row:
        notify.answer(cq["id"], "Propuesta desconocida.")
        return
    if kind == "det":
        notify.answer(cq["id"])
        say(P.detail_message(json.loads(row["context_json"]), row["mode"] if row["mode"] != "test" else "paper"))
        log.info("botón det #%s -> detalle enviado", sid)
        return
    notify.answer(cq["id"], "Procesando…")
    try:
        text = (on_buy(row, client) if kind == "buy" else on_reject(row) if kind == "rej"
                else on_close(row, client) if kind == "close"
                else exits.on_button(kind, row, client) if kind in ("sall", "shalf", "sraise", "shold") else "?")
    except Exception:  # noqa: BLE001
        log.error("botón %s:\n%s", kind, traceback.format_exc())
        text = "Error: " + traceback.format_exc().strip().splitlines()[-1][:150]
        say("⚠️ " + text)
    log.info("botón %s #%s -> %s", kind, sid, text)


def poll_loop(client, stop_evt, until=None):
    _, chat_id = notify.creds()
    offset = 0
    if os.path.exists(STATE):
        with open(STATE) as fh:
            offset = json.load(fh).get("offset", 0)
    while not stop_evt.is_set() and (until is None or time.time() < until):
        try:
            ups = notify.updates(offset, timeout=20)
        except notify.TelegramError as e:
            log.warning("%s", e)
            _down.setdefault("telegram", ny_now())
            stop_evt.wait(15)
            continue
        if "telegram" in _down:
            since = _down.pop("telegram")
            if (ny_now() - since).total_seconds() > 120:
                say("⚠️ Estuve sin conexión desde %s hasta %s. Revisa /posiciones." % (S.fmt(since), S.fmt(ny_now())))
        for u in ups:
            offset = u["update_id"] + 1
            with open(STATE, "w") as fh:
                json.dump({"offset": offset}, fh)
            handle(u, client, chat_id)
        expire_pending()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--replay", help='"YYYY-MM-DD HH:MM" hora de NY: un ciclo de PRUEBA')
    ap.add_argument("--symbols")
    ap.add_argument("--listen", type=int, default=7, help="minutos atendiendo botones tras la prueba")
    ap.add_argument("--force", action="store_true", help="solo con --replay: ignora probabilidad y VE para ver el mensaje")
    a = ap.parse_args()
    client = alp.Alpaca()
    stop_evt = threading.Event()
    if a.replay:
        now = dt.datetime.strptime(a.replay, "%Y-%m-%d %H:%M").replace(tzinfo=NY)
        n = cycle(now, client, test=True, symbols=a.symbols.split(",") if a.symbols else None, force=a.force)
        log.info("prueba: %d propuesta(s) enviada(s)", n)
        if n:
            poll_loop(client, stop_evt, until=time.time() + 60 * a.listen)
        return
    global STARTED
    STARTED = ny_now()
    log.info("servicio arrancado en modo %s", client.mode.upper())
    try:
        notify.api("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in (
            ("estado", "modo, mercado, pausa y P&L"), ("posiciones", "posiciones abiertas"),
            ("pausa", "dejar de comprar"), ("reanudar", "volver a comprar"),
            ("cerrar_todo", "vender todo (doble confirmación)"), ("resumen", "lo de hoy"),
            ("informe", "rentabilidad y calibración"), ("tablas", "por hora, día, setup y valor"), ("noticias", "noticias de un valor: /noticias AAPL"),
            ("config", "mis límites"), ("bots", "los 4 bots: pausar/reanudar"), ("ayuda", "lista de comandos"))]})
    except notify.TelegramError as e:
        log.warning("setMyCommands: %s", e)
    say("🤖 BotTrading en marcha — %s. %s" % (
        "🔴 REAL" if client.is_live else "PAPER",
        "Propuestas dentro de las ventanas; nada se compra sin tu pulsación." if client.is_live else
        "Opera solo (compra, sube el stop y vende) dentro de las ventanas y te avisa de cada operación."))
    threading.Thread(target=scheduler, args=(client, stop_evt), daemon=True).start()
    try:
        poll_loop(client, stop_evt)
    except KeyboardInterrupt:
        stop_evt.set()


if __name__ == "__main__":
    main()
