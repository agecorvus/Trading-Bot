"""FASE 7: vigila las posiciones abiertas y decide cuándo vender o subir el stop.

Motivos (en este orden):
  1. se acerca el cierre (flat_by)            -> vender todo
  2. noticia negativa importante nueva        -> vender todo
  3. ha subido breakeven_at_r R y el stop sigue por debajo de la compra -> subir el stop a la compra
  4. setup roto: la última vela de 5 min cerró por debajo del máximo del rango de apertura
     Y la simulación desde el precio actual da < 50 % de llegar antes al objetivo que al stop -> vender todo
El objetivo y el stop los ejecuta Alpaca solo (bracket); aquí se detecta y se avisa con el resultado.

PAPER (auto_sell.enabled): lo hace solo y avisa. REAL: propone con botones
[💰 Vender todo] [➗ Vender la mitad] [⬆️ Subir stop] [⏳ Mantener] y no hace nada sin pulsación.
"""
import datetime as dt
import json
import logging
import os
import time

from zoneinfo import ZoneInfo

import alpaca as alp
import context as C
import db
import notify
import proposals as P

log = logging.getLogger("bot")
NY = ZoneInfo("America/New_York")
UTC = dt.timezone.utc
DONE = set()          # (id, acción) ya hecha o propuesta: no se repite
BARS = {}             # sym -> (ts de la vela, cierre)


def say(text, buttons=None):
    try:
        return notify.send(text, buttons)
    except notify.TelegramError as e:
        log.error("Telegram: %s", e)


# ------------------------------------------------------------------ decisiones (puras, con tests)

def decide(entry, stop0, cur_stop, or_high, price, bar_close, st, warning, breakeven_r=1.0):
    """-> (acción, motivo). acción: 'sell' | 'raise' | 'check_broken' | None."""
    if st.get("flatten"):
        return "sell", "se acerca el cierre: hay que estar fuera a la hora límite"
    if warning:
        return "sell", "noticia negativa importante: " + warning[:100]
    r = entry - stop0
    if r > 0 and price >= entry + breakeven_r * r and cur_stop < entry:
        return "raise", "ha subido %sR (%s $): el stop sube al precio de compra para no perder" % (
            P.money(breakeven_r)[:-1], P.money(price))
    if bar_close is not None and or_high and bar_close < or_high:
        return "check_broken", "la vela de 5 min cerró en %s $, por debajo del máximo del rango (%s $)" % (
            P.money(bar_close), P.money(or_high))
    return None, ""


def money_lines(buy, price, qty, stop, target, fees, rate):
    now_pnl = round((price - buy) * qty - fees, 2)
    return {"now": now_pnl, "now_eur": round(now_pnl / rate, 2), "now_pct": round((price / buy - 1) * 100, 2),
            "to_target": round((target - price) * qty, 2), "to_stop": round((stop - price) * qty, 2)}


def sell_message(sym, qty, buy, price, stop, target, fees, rate, reason, sims, mode, auto, news=None, test=False):
    m = money_lines(buy, price, qty, stop, target, fees, rate)
    head = ("🧪 PRUEBA · " if test else "") + ("🔴 VENTA AUTOMÁTICA — %s" if auto else "🔴 PROPUESTA DE VENTA — %s") % P.header(mode)
    L = [head,
         "%s · %d acc. · compra %s $ · ahora %s $" % (sym, qty, P.money(buy), P.money(price)),
         "💰 %s ahora: %s $ (%s €, %s %%)" % ("Vendido" if auto else "Si vendo", P.signed(m["now"]), P.signed(m["now_eur"]), P.signed(m["now_pct"])),
         "📈 Si esperaba al objetivo (%s $): %s $ más" % (P.money(target), P.signed(m["to_target"])),
         "📉 Si saltaba el stop (%s $): %s $ respecto a ahora" % (P.money(stop), P.signed(m["to_stop"]))]
    if sims:
        L.append("Prob. desde aquí: objetivo %d %% · stop %d %% · ninguno %d %%" % tuple(round(x) for x in sims))
    L.append("Motivo: " + reason)
    if news:
        L.append("📰 " + news[:90])
    return "\n".join(L)


# ------------------------------------------------------------------ datos

def last_bar_close(sym, now):
    """Cierre de la última vela de 5 min ya terminada (Yahoo), cacheado por vela."""
    ts_now = now.timestamp()
    got = BARS.get(sym)
    if got and ts_now - got[0] < 600:
        return got[1]
    ser = C.SCAN.parse_chart(C.SCAN.yahoo_get(C.SCAN.chart_path(sym, "1d", "5m")))
    best = None
    for t, c in zip(ser["t"], ser["c"]):
        if c is not None and t + 300 <= ts_now:
            best = (t, c)
    if best:
        BARS[sym] = (best[0] + 300, best[1])
        return best[1]
    return None


def simulate(sym, price, stop, target, now, flat_by, lock):
    """Probabilidades (objetivo, stop, ninguno) en % desde el precio actual hasta flat_by."""
    bar = now.astimezone(NY).replace(second=0, microsecond=0)
    bar -= dt.timedelta(minutes=bar.minute % 5)
    with lock:
        P.run("trader-timemachine", "timemachine.py", "run", "--symbol", sym, "--date", bar.date().isoformat(),
              "--entry", "%.2f" % price, "--stop", "%.2f" % stop, "--target", "%.2f" % target,
              "--entry-time", bar.strftime("%I:%M %p").lstrip("0"), "--until", flat_by, "--write",
              "--now", bar.strftime("%Y-%m-%d %H:%M"))
        with open(os.path.join(P.ROOT, "trader", "timemachine.json")) as fh:
            mc = json.load(fh)["mc"]
    return mc["p_target"] * 100, mc["p_stop"] * 100, mc["p_neither"] * 100  # timemachine da fracciones


def legs(client, order_id):
    o = client.order(order_id)
    ls = o.get("legs") or []
    stop = next((l for l in ls if l.get("type") in ("stop", "stop_limit")), None)
    tp = next((l for l in ls if l.get("type") == "limit"), None)
    return o, stop, tp


# ------------------------------------------------------------------ acciones en Alpaca

def cancel_symbol_orders(client, sym):
    errs = []
    for o in client.orders(status="open", nested=False) or []:
        if o.get("symbol") == sym:
            try:
                client.cancel_order(o["id"])
            except alp.AlpacaError as e:
                errs.append(str(e)[:80])
    return errs


def sell_all(client, sym):
    """Cancela stop/objetivo pendientes y vende a mercado. -> (texto, ok)."""
    errs = cancel_symbol_orders(client, sym)
    time.sleep(1.5)
    pos = [x for x in client.positions() or [] if x.get("symbol") == sym]
    if not pos:
        return "%s: no había posición; órdenes pendientes canceladas." % sym, True
    try:
        client.close_position(sym)
    except alp.AlpacaError as e:
        return "No pude vender %s: %s. Revísalo en Alpaca. %s" % (sym, e, "; ".join(errs)), False
    return "%s: venta a mercado enviada (%s acciones)." % (sym, pos[0].get("qty")), True


def sell_half(client, row, cur_stop, target):
    sym = row["symbol"]
    pos = [x for x in client.positions() or [] if x.get("symbol") == sym]
    if not pos:
        return "%s: no hay posición." % sym, True
    qty = int(float(pos[0]["qty"]))
    half = qty // 2
    if half < 1:
        return sell_all(client, sym)
    cancel_symbol_orders(client, sym)
    time.sleep(1.5)
    try:
        client.close_position(sym, half)
        time.sleep(1.5)
        client.place_oco(sym, qty - half, target, cur_stop, "bot-%d-oco-%d" % (row["id"], int(time.time())))
    except alp.AlpacaError as e:
        return "Fallo al vender la mitad de %s: %s. ¡Revisa que el resto tenga stop en Alpaca!" % (sym, e), False
    return "%s: vendidas %d; las otras %d siguen con stop %s $ y objetivo %s $." % (
        sym, half, qty - half, P.money(cur_stop), P.money(target)), True


def raise_stop(client, stop_leg, new_stop):
    try:
        client.replace_order(stop_leg["id"], stop_price=float(new_stop))
    except alp.AlpacaError as e:
        return "No pude subir el stop: %s" % e, False
    return "Stop subido a %s $." % P.money(new_stop), True


# ------------------------------------------------------------------ salidas ya ocurridas

def record_exit(client, row):
    """La posición ya no está: busca el precio de venta, guarda el resultado y avisa. -> True si registró."""
    sym, buy = row["symbol"], row["fill_price"]
    o, stop_leg, tp_leg = legs(client, row["order_id"])
    if not buy and o.get("filled_avg_price"):
        buy = float(o["filled_avg_price"])
    if not buy:  # la compra no llegó a ejecutarse
        if o.get("status") in ("canceled", "expired", "rejected"):
            db.update(row["id"], status="failed", note="orden %s" % o["status"], exit_utc=db.now_utc())
        return False
    qty = int(float(o.get("filled_qty") or row["qty"]))
    fills = [l for l in (stop_leg, tp_leg) if l and l.get("filled_at")]
    reason = "objetivo" if tp_leg in fills else "stop" if stop_leg in fills else None
    if not fills:
        since = o.get("filled_at")
        fills = [x for x in client.orders(status="closed", nested=False, after=since) or []
                 if x.get("symbol") == sym and x.get("side") == "sell" and x.get("filled_at")]
        reason = "venta"
    if not fills:
        return False
    sold = sum(float(f["filled_qty"]) for f in fills)
    px = sum(float(f["filled_qty"]) * float(f["filled_avg_price"]) for f in fills) / sold
    pnl = round((px - buy) * sold, 2)
    when = max(f["filled_at"] for f in fills)
    db.update(row["id"], status="filled", fill_price=buy, exit_price=round(px, 4), exit_utc=when,
              exit_reason=reason, pnl_usd=pnl)
    rate = P.eur_rate()
    icon = {"objetivo": "🎯 OBJETIVO ALCANZADO", "stop": "🛑 SALTÓ EL STOP", "venta": "💰 POSICIÓN CERRADA"}[reason]
    say("%s — %s\n%s · %d acc. · compra %s $ · venta %s $\nResultado: %s $ (%s €, %s %%)" % (
        icon, P.header(client.mode), sym, int(sold), P.money(buy), P.money(px), P.signed(pnl),
        P.signed(round(pnl / rate, 2)), P.signed(round((px / buy - 1) * 100, 2))))
    log.info("#%d %s cerrada por %s: %.2f $", row["id"], sym, reason, pnl)
    return True


# ------------------------------------------------------------------ bucle

def monitor(now, client, settings, st, lock, mkt_fn=None):
    rows = db.open_rows()
    if not rows:
        return
    a = settings.get("auto_sell") or {}
    auto = bool(a.get("enabled")) and (client.mode == "paper" or not a.get("paper_only", True))
    positions = {x["symbol"]: x for x in client.positions() or []}
    mkt = None
    for row in rows:
        sym = row["symbol"]
        p = json.loads(row["context_json"])
        if sym not in positions:
            if row["status"] == "filled" or now.astimezone(UTC) - C.parse_iso(row["created_utc"]) > dt.timedelta(minutes=2):
                record_exit(client, row)
            continue
        pos = positions[sym]
        price, qty = float(pos["current_price"]), int(float(pos["qty"]))
        buy = row["fill_price"] or float(pos["avg_entry_price"])
        if not row["fill_price"]:  # la confirmación de 60 s no la vio: se registra ahora
            db.update(row["id"], status="filled", fill_price=buy)
        _, stop_leg, tp_leg = legs(client, row["order_id"])
        cur_stop = float(stop_leg["stop_price"]) if stop_leg and stop_leg.get("stop_price") else p["stop"]
        target = float(tp_leg["limit_price"]) if tp_leg and tp_leg.get("limit_price") else p["target"]
        warning = None
        if now.minute % 5 == 0:  # noticias cada 5 min
            mkt = mkt or (mkt_fn() if mkt_fn else C.market_context(12))
            warning = C.symbol_context([sym], mkt, settings["news"]["news_hours"])[sym].get("warning")
        try:
            bar = last_bar_close(sym, now)
        except Exception as e:  # noqa: BLE001
            log.warning("vela %s: %s", sym, e)
            bar = None
        action, reason = decide(buy, p["stop"], cur_stop, p["hit"].get("or_high"), price, bar, st, warning,
                                a.get("breakeven_at_r", 1.0))
        sims = None
        if action == "check_broken":
            key = (row["id"], "broken", BARS.get(sym, (0,))[0])
            if key in DONE:
                continue
            DONE.add(key)
            sims = simulate(sym, price, cur_stop, target, now, p["flat_by"], lock)
            cond = sims[0] / (sims[0] + sims[1]) * 100 if sims[0] + sims[1] else 0
            log.info("%s setup en duda: condicional %.0f %%", sym, cond)
            if cond >= 50:
                continue
            action, reason = "sell", "setup roto: %s y la simulación da solo %.0f %% de llegar antes al objetivo" % (reason, cond)
        if not action or (row["id"], action) in DONE:
            continue
        DONE.add((row["id"], action))
        if sims is None and action == "sell" and not st.get("flatten"):
            try:
                sims = simulate(sym, price, cur_stop, target, now, p["flat_by"], lock)
            except Exception as e:  # noqa: BLE001
                log.warning("simulación %s: %s", sym, e)
        fees, rate = p.get("fees", 0.02), P.eur_rate()
        if action == "raise":
            if auto:
                txt, ok = raise_stop(client, stop_leg, buy)
                say("⬆️ STOP SUBIDO — %s\n%s · %d acc. · compra %s $ · ahora %s $\n%s Motivo: %s" % (
                    P.header(client.mode), sym, qty, P.money(buy), P.money(price), txt, reason))
            else:
                say(sell_message(sym, qty, buy, price, cur_stop, target, fees, rate, reason, sims, client.mode, False),
                    sell_buttons(row["id"]))
            continue
        msg = sell_message(sym, qty, buy, price, cur_stop, target, fees, rate, reason, sims, client.mode, auto,
                           warning)
        if auto:
            txt, ok = sell_all(client, sym)
            say(msg + "\n" + ("✅ " if ok else "⚠️ ") + txt)
            log.info("#%d %s VENTA AUTOMÁTICA: %s -> %s", row["id"], sym, reason, txt)
        else:
            say(msg, sell_buttons(row["id"]))
            log.info("#%d %s propuesta de venta: %s", row["id"], sym, reason)


def sell_buttons(rid):
    return [[("💰 Vender todo", "sall:%d" % rid), ("➗ Vender la mitad", "shalf:%d" % rid)],
            [("⬆️ Subir stop", "sraise:%d" % rid), ("⏳ Mantener", "shold:%d" % rid)]]


def on_button(kind, row, client):
    """Botones de la propuesta de venta (modo REAL o auto_sell desactivado)."""
    if row["mode"] == "test":
        return "Prueba: no se envía ninguna orden."
    sym, p = row["symbol"], json.loads(row["context_json"])
    if kind == "shold":
        return "Se mantiene %s." % sym
    if kind == "sall":
        txt, _ = sell_all(client, sym)
    else:
        _, stop_leg, tp_leg = legs(client, row["order_id"])
        cur_stop = float(stop_leg["stop_price"]) if stop_leg else p["stop"]
        target = float(tp_leg["limit_price"]) if tp_leg else p["target"]
        if kind == "shalf":
            txt, _ = sell_half(client, row, cur_stop, target)
        elif kind == "sraise":
            buy = row["fill_price"] or p["entry"]
            txt, _ = raise_stop(client, stop_leg, max(cur_stop, buy)) if stop_leg else ("No hay stop que subir.", False)
        else:
            return "?"
    say(txt)
    return txt
