"""FASE 8: comandos de Telegram. Solo los atiende service.handle tras comprobar el chat_id.

/estado /posiciones /pausa [motivo] /reanudar /cerrar_todo (doble confirmación) /resumen /informe
/noticias TICKER /config /bots /ayuda
"""
import datetime as dt
import json
import re
import time

import context as C
import db
import exits
import guards
import learn
import multi
import proposals as P
import schedule as S

NY, UTC = C.NY, C.UTC
CONFIRM_SEC = 60
_pending_close = {}   # paso de la confirmación de /cerrar_todo -> hora

HELP = """Comandos:
/estado — modo, mercado, pausa, P&L de hoy, cuenta
/posiciones — posiciones abiertas con stop y objetivo
/pausa [motivo] — deja de comprar (las ventas y stops siguen)
/reanudar — vuelve a comprar
/cerrar_todo — vende todo a mercado (pide confirmación dos veces)
/resumen — lo de hoy
/informe — rentabilidad, comparación con SPY, calibración
/tablas — rentabilidad por hora, día, setup y valor
/noticias TICKER — noticias y contexto de un valor
/config — tus límites actuales
/bots — los 4 bots: activos, pausar o reanudar cada uno"""


def _now():
    return dt.datetime.now(NY)


def _trades(client):
    return guards.realized_trades(client.orders(status="all", nested=True) or [])


def estado(client, started=None):
    s, c = S.load_settings()
    now = _now()
    plan = S.plan_day(now.date(), S.calendar_for(now.date()), s, c)
    st = S.status(now, plan)
    acc = client.account()
    tr = _trades(client)
    day = guards.pnl_since(tr, now.date())
    week = guards.pnl_since(tr, now.date() - dt.timedelta(days=now.weekday()))
    p = guards.paused(now.date().isoformat())
    pos = client.positions() or []
    auto = (s.get("auto_buy") or {}).get("enabled") and client.mode == "paper"
    L = ["📊 ESTADO — %s%s" % (P.header(client.mode), " · opera solo" if auto else " · pide tu pulsación"),
         "Ahora: %s · %s%s" % (S.fmt(now), st["text"], " · entradas abiertas" if st["entries"] else "")]
    if plan["open"]:
        o, cl = plan["session"]
        L.append("Sesión: %s → %s" % (S.fmt(o), S.fmt(cl)))
    L.append("Pausa: %s" % ("SÍ hasta %s (%s)" % (p.get("until") or "que la reanudes", p["reason"]) if p else "no"))
    L.append("P&L realizado: hoy %s $ · semana %s $ (límites −%s / −%s $)" % (
        P.signed(day), P.signed(week), P.money(c["max_daily_loss_usd"]), P.money(s["max_weekly_loss_usd"])))
    L.append("Cuenta: equity %s $ · efectivo %s $ · posiciones %d" % (
        P.money(float(acc["equity"])), P.money(float(acc["cash"])), len(pos)))
    bad = {k: v for k, v in C.STATUS.items() if str(v).startswith("error")}
    L.append("Fuentes con fallo: " + (", ".join(bad) if bad else "ninguna"))
    if started:
        L.append("Servicio en marcha desde %s" % S.fmt(started))
    return "\n".join(L)


def posiciones(client):
    pos = client.positions() or []
    if not pos:
        return "No hay posiciones abiertas."
    rows = {r["symbol"]: r for r in db.open_rows()}
    rate = P.eur_rate()
    L = ["📂 POSICIONES — %s" % P.header(client.mode)]
    for x in pos:
        sym, q = x["symbol"], int(float(x["qty"]))
        buy, now = float(x["avg_entry_price"]), float(x["current_price"])
        pl = float(x.get("unrealized_pl") or (now - buy) * q)
        L.append("%s · %d acc. · compra %s $ · ahora %s $ · %s $ (%s €, %s %%)" % (
            sym, q, P.money(buy), P.money(now), P.signed(round(pl, 2)), P.signed(round(pl / rate, 2)),
            P.signed(round((now / buy - 1) * 100, 2))))
        r = rows.get(sym)
        if r:
            try:
                _, sl, tp = exits.legs(client, r["order_id"])
                L.append("   stop %s $ · objetivo %s $" % (P.money(float(sl["stop_price"])) if sl else "?",
                                                         P.money(float(tp["limit_price"])) if tp else "?"))
            except Exception:  # noqa: BLE001
                pass
        else:
            L.append("   (no la abrió el bot)")
    return "\n".join(L)


def pausa(arg):
    guards.set_pause(None, arg or "pausa manual desde Telegram", manual=True)
    return "⏸ En pausa: no compraré nada hasta /reanudar. Las posiciones abiertas siguen vigiladas (stop, objetivo y cierre)."


def reanudar():
    p = guards.read_pause()
    guards.clear_pause()
    return "▶️ Reanudado." + (" Quitada la pausa: %s." % p["reason"] if p else " No había pausa.")


def cerrar_todo_1():
    _pending_close.clear()
    _pending_close["step1"] = time.time()
    return ("⚠️ ¿Vender TODAS las posiciones a mercado y cancelar las órdenes pendientes?",
            [[("Sí, cerrar todo", "ca1:0"), ("Cancelar", "cax:0")]])


def cerrar_todo_cb(kind, client):
    if kind == "cax":
        _pending_close.clear()
        return "Cancelado: no se vende nada.", None
    if kind == "ca1":
        if time.time() - _pending_close.get("step1", 0) > CONFIRM_SEC:
            return "Ha pasado más de 1 min: vuelve a escribir /cerrar_todo.", None
        _pending_close["step2"] = time.time()
        return ("⚠️⚠️ SEGUNDA CONFIRMACIÓN — %s: se vende todo ahora mismo." % P.header(client.mode),
                [[("🛑 SÍ, VENDER TODO", "ca2:0"), ("Cancelar", "cax:0")]])
    if kind == "ca2":
        if time.time() - _pending_close.get("step2", 0) > CONFIRM_SEC:
            return "Ha pasado más de 1 min: vuelve a escribir /cerrar_todo.", None
        _pending_close.clear()
        syms = sorted({x["symbol"] for x in client.positions() or []} |
                      {o["symbol"] for o in client.orders(status="open", nested=False) or []})
        if not syms:
            return "No había posiciones ni órdenes abiertas.", None
        out = [exits.sell_all(client, s)[0] for s in syms]
        return "🛑 CERRAR TODO:\n" + "\n".join(out), None
    return "?", None


def resumen(client):
    now = _now()
    day = now.date().isoformat()
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM proposals WHERE created_ny LIKE ? AND mode!='test'", (day + "%",))]
    cnt = {}
    for r in rows:
        cnt[r["status"]] = cnt.get(r["status"], 0) + 1
    closed = [r for r in rows if r["exit_utc"] and r["pnl_usd"] is not None]
    tr = _trades(client)
    L = ["📝 RESUMEN %s — %s" % (day, P.header(client.mode)),
         "Propuestas: %d (%s)" % (len(rows), ", ".join("%s %d" % kv for kv in sorted(cnt.items())) or "ninguna"),
         "P&L realizado hoy: %s $" % P.signed(guards.pnl_since(tr, now.date()))]
    for r in closed:
        L.append("  %s: %s $ (%s)" % (r["symbol"], P.signed(r["pnl_usd"]), r["exit_reason"]))
    pos = client.positions() or []
    if pos:
        L.append("Abiertas: " + ", ".join("%s %s $" % (x["symbol"], P.signed(round(float(x["unrealized_pl"]), 2))) for x in pos))
    return "\n".join(L)


def informe(client):
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM proposals WHERE mode!='test'")]
    done = [r for r in rows if r["pnl_usd"] is not None]
    acc = client.account()
    L = ["📈 INFORME — %s" % P.header(client.mode),
         "Propuestas registradas: %d · compradas: %d · cerradas: %d" % (
             len(rows), sum(1 for r in rows if r["order_id"]), len(done))]
    if done:
        wins = [r for r in done if r["pnl_usd"] > 0]
        tot = sum(r["pnl_usd"] for r in done)
        hit = sum(1 for r in done if r["exit_reason"] == "objetivo")
        pred = sum(r["cond_pct"] or 0 for r in done) / len(done)
        L += ["Ganadoras: %d de %d (%d %%) · P&L total %s $ · medio %s $" % (
                  len(wins), len(done), round(100 * len(wins) / len(done)), P.signed(round(tot, 2)), P.signed(round(tot / len(done), 2))),
              "Calibración: la simulación daba de media %d %% de llegar al objetivo; real %d %% (%d de %d)" % (
                  round(pred), round(100 * hit / len(done)), hit, len(done))]
    else:
        L.append("Aún no hay operaciones cerradas para medir.")
    L.append("Cuenta: equity %s $ (empezó con ~90 $)" % P.money(float(acc["equity"])))
    return "\n".join(L)


def noticias(arg):
    sym = (arg or "").strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z.\-]{0,6}", sym):
        return "Uso: /noticias TICKER (p. ej. /noticias AAPL)"
    s, _ = S.load_settings()
    mkt = C.market_context(12)
    c = C.symbol_context([sym], mkt, s["news"]["news_hours"])[sym]
    L = ["📰 %s · sector %s · puntuación %+d" % (sym, c["sector"] or "n/d", c["score"])]
    if c["earnings"]:
        L.append("📅 Resultados: " + "; ".join("%s %s" % (e["date"], e["when"]) for e in c["earnings"]))
    if c["block"]:
        L.append("⛔ " + c["block"])
    if c["warning"]:
        L.append("⚠️ " + c["warning"][:110])
    if c["insider"]["buy"] or c["insider"]["sell"]:
        L.append("Directivos: compran %s $, venden %s $" % (format(c["insider"]["buy"], ","), format(c["insider"]["sell"], ",")))
    for x in c["congress"][:3]:
        L.append("Congreso: %s %s (%s, %s)" % (x["member"], x["type"], x["amount"], x["traded"]))
    for n in c["news"][:6]:
        L.append("[%s|%s] %s (%s)" % (n["sent"], n["imp"], n["title"][:100], n["source"]))
    if not c["news"]:
        L.append("Sin noticias en las últimas %d h." % s["news"]["news_hours"])
    return "\n".join(L)


def config_text(client):
    s, c = S.load_settings()
    ab, asl = s.get("auto_buy") or {}, s.get("auto_sell") or {}
    w = s["schedule"]["windows"]
    win = " · ".join("%s %s–%s%s" % (x["name"], x["from"], x["to"], "" if x["entries"] else " (sin entradas)") for x in w)
    return "\n".join([
        "⚙️ CONFIG — %s" % P.header(client.mode),
        "Presupuesto %s $ · colchón %s %% · máx. por posición %s %% · orden %s–%s $" % (
            c["budget"], c["cash_buffer_pct"], c["max_position_pct"], c["min_order_usd"], c["max_order_usd"]),
        "Pérdida máx.: %s $/operación · %s $/día · %s $/semana · %d pérdidas seguidas" % (
            P.money(c["max_loss_per_trade_usd"]), P.money(c["max_daily_loss_usd"]), P.money(s["max_weekly_loss_usd"]),
            s["max_consecutive_losses"]),
        "Operaciones/día %d · posiciones a la vez %d · R:R mín. %g · stop obligatorio" % (
            c["max_trades_per_day"], s["max_open_positions"], c["min_reward_risk"]),
        "Probabilidad mín. %s %% (modo reducido %s %%) · VE neto > 0" % (
            s["min_target_first_pct"], s["schedule"]["reduced_mode"]["min_conditional_pct"]),
        "Entradas %s–%s NY · fuera antes de %s NY" % (c["no_entries_before"], c["no_entries_after"], c["flat_by"]),
        "Ventanas: " + win,
        "Automático (solo PAPER): compras %s · ventas %s" % (
            {"all": "sí, todas las válidas", "obvious": "solo las muy claras"}.get(ab.get("mode", "obvious")) if ab.get("enabled") else "no", "sí" if asl.get("enabled") else "no"),
        "Para cambiar algo, dímelo en Claude (no se cambia desde Telegram)."])


def _plain(text):
    """Minúsculas, sin tildes ni signos, para reconocer frases sueltas."""
    import re, unicodedata
    t = unicodedata.normalize("NFD", (text or "").lower())
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9ñ ]+", " ", t).split()


# Frases libres -> comando. Solo cosas de lectura: nada que compre, venda o cambie algo.
_FREE = (
    ("/posiciones", ("posiciones", "posicion", "que tengo", "que llevo", "que hay abierto", "abiertas")),
    ("/resumen", ("resumen", "como ha ido", "como fue el dia")),
    ("/estado", ("y ahora", "ahora", "estado", "como va", "como vas", "como esta", "que tal", "que pasa",
                 "que hay", "todo bien", "novedades", "sigues", "estas ahi", "hola", "status")),
)


def free_text_command(text):
    """'Y ahora?' -> '/estado'. None si no se reconoce (solo para mensajes sin '/')."""
    t = (text or "").strip()
    if not t or t.startswith("/"):
        return None
    words = " ".join(_plain(t))
    if not words or len(words.split()) > 6:
        return None
    padded = " " + words + " "
    for cmd, keys in _FREE:
        if any(" " + k + " " in padded for k in keys):
            return cmd
    return None


def run(text, client, started=None):
    """-> (texto, botones|None)."""
    free = free_text_command(text)
    if free:
        text = free
    cmd, _, arg = (text or "").strip().partition(" ")
    cmd = cmd.split("@")[0].lower()
    if cmd in ("/start", "/ayuda", "/help"):
        return HELP, None
    if cmd == "/estado":
        return estado(client, started) + "\n\n" + multi.estado_extra(), None
    if cmd == "/posiciones":
        return "📊 Acciones: " + posiciones(client) + "\n\n" + multi.posiciones_extra(), None
    if cmd == "/bots":
        return multi.panel()
    if cmd == "/pausa":
        return pausa(arg.strip()), None
    if cmd == "/reanudar":
        return reanudar(), None
    if cmd == "/cerrar_todo":
        return cerrar_todo_1()
    if cmd == "/resumen":
        return resumen(client), None
    if cmd == "/informe":
        return learn.informe(client), None
    if cmd == "/tablas":
        return learn.tablas(), None
    if cmd == "/noticias":
        return noticias(arg), None
    if cmd == "/config":
        return config_text(client), None
    return "No entiendo «%s».\n\n%s" % (text[:40], HELP), None
