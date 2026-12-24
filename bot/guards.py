"""Reglas de pausa y límites que el repo no trae: pérdida diaria/semanal, pérdidas seguidas,
posiciones abiertas. Fuente de verdad: Alpaca (historial de la cuenta y órdenes bracket)."""
import datetime as dt
import json
import os

from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAUSE = os.path.join(ROOT, "trader", "state", "pause.json")
NY = ZoneInfo("America/New_York")


def read_pause():
    if os.path.exists(PAUSE):
        with open(PAUSE) as fh:
            return json.load(fh)
    return None


def set_pause(until_date, reason, manual=False):
    with open(PAUSE, "w") as fh:
        json.dump({"until": until_date, "reason": reason, "manual": manual,
                   "since": dt.datetime.now(NY).isoformat(timespec="minutes")}, fh)


def clear_pause():
    if os.path.exists(PAUSE):
        os.remove(PAUSE)


def paused(today):
    """La pausa vigente para esa fecha NY (str ISO), o None. Una pausa caducada se borra sola."""
    p = read_pause()
    if not p:
        return None
    if p.get("until") and today >= p["until"]:
        clear_pause()
        return None
    return p


def next_monday(day):
    return day + dt.timedelta(days=7 - day.weekday())


def realized_trades(orders):
    """Operaciones cerradas a partir de órdenes de Alpaca (status=all, nested=true):
    compra bracket ejecutada + la pierna de venta ejecutada (objetivo o stop) o una venta suelta posterior.
    Devuelve [{symbol, qty, buy, sell, pnl, closed_utc}] de la más antigua a la más reciente."""
    out = []
    for o in orders:
        if o.get("side") != "buy" or o.get("order_class") != "bracket" or not o.get("filled_at"):
            continue
        qty = float(o.get("filled_qty") or 0)
        buy = float(o.get("filled_avg_price") or 0)
        legs = [l for l in (o.get("legs") or []) if l.get("filled_at")]
        if not legs or not qty:
            continue
        sold = sum(float(l["filled_qty"]) for l in legs)
        value = sum(float(l["filled_qty"]) * float(l["filled_avg_price"]) for l in legs)
        if sold <= 0:
            continue
        sell = value / sold
        out.append({"symbol": o["symbol"], "qty": sold, "buy": buy, "sell": round(sell, 4),
                    "pnl": round((sell - buy) * sold, 2), "closed_utc": max(l["filled_at"] for l in legs)})
    return sorted(out, key=lambda t: t["closed_utc"])


def consecutive_losses(trades):
    n = 0
    for t in reversed(trades):
        if t["pnl"] < 0:
            n += 1
        else:
            break
    return n


def pnl_since(trades, day):
    """P&L realizado desde esa fecha NY (incluida)."""
    total = 0.0
    for t in trades:
        d = dt.datetime.fromisoformat(t["closed_utc"].replace("Z", "+00:00")).astimezone(NY).date()
        if d >= day:
            total += t["pnl"]
    return round(total, 2)


def check(alp_client, settings, config, today=None):
    """-> (puede_proponer: bool, motivo, info). Activa pausas y devuelve el aviso a enviar en info['notify']."""
    today = today or dt.datetime.now(NY).date()
    info = {"notify": None}
    p = paused(today.isoformat())
    if p:
        return False, "en pausa hasta %s: %s" % (p["until"] or "que la reanudes", p["reason"]), info
    orders = alp_client.orders(status="all", nested=True) if alp_client else []
    trades = realized_trades(orders or [])
    info["trades"] = trades
    day = pnl_since(trades, today)
    week = pnl_since(trades, today - dt.timedelta(days=today.weekday()))
    streak = consecutive_losses([t for t in trades if t["closed_utc"] >= (today - dt.timedelta(days=7)).isoformat()])
    info.update(day_pnl=day, week_pnl=week, streak=streak)
    tomorrow = (today + dt.timedelta(days=1)).isoformat()
    if day <= -abs(config["max_daily_loss_usd"]):
        set_pause(tomorrow, "pérdida diaria %.2f $ (límite %.2f $)" % (day, config["max_daily_loss_usd"]))
        info["notify"] = "⛔ Pausa hasta mañana: la pérdida de hoy (%.2f $) llega al límite diario de %.2f $." % (day, config["max_daily_loss_usd"])
        return False, "límite diario", info
    if week <= -abs(settings["max_weekly_loss_usd"]):
        mon = next_monday(today).isoformat()
        set_pause(mon, "pérdida semanal %.2f $ (límite %.2f $)" % (week, settings["max_weekly_loss_usd"]))
        info["notify"] = "⛔ Pausa hasta el lunes %s: la pérdida de la semana (%.2f $) llega al límite de %.2f $." % (
            mon, week, settings["max_weekly_loss_usd"])
        return False, "límite semanal", info
    if streak >= settings["max_consecutive_losses"]:
        set_pause(tomorrow, "%d operaciones perdedoras seguidas" % streak)
        info["notify"] = "⛔ Pausa hasta el siguiente día de mercado: %d operaciones perdedoras seguidas." % streak
        return False, "pérdidas seguidas", info
    if alp_client:
        pos = alp_client.positions() or []
        open_buys = [o for o in alp_client.orders(status="open", nested=False) or [] if o.get("side") == "buy"]
        info["positions"] = len(pos)
        if len(pos) + len(open_buys) >= settings["max_open_positions"]:
            return False, "ya hay %d posición(es) u orden(es) de compra abiertas (máximo %d)" % (
                len(pos) + len(open_buys), settings["max_open_positions"]), info
    return True, "", info
