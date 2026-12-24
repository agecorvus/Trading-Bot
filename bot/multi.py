"""Vista y control de los otros bots (cripto y tendencia) desde Telegram, para /estado, /posiciones y /bots.
La pausa de cada bot solo para las COMPRAS; las ventas, stops y cierres siguen."""
import json, os, subprocess, time, urllib.parse, urllib.request
from datetime import datetime

import alpaca
import guards

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ST = os.path.join(ROOT, "trader", "state")
BOTS = {"acciones": "trading-bot", "cripto": "crypto-bot", "tendencia": "trend-bot", "coordinador": "coordinator-bot"}


def _load(name, default=None):
    try:
        with open(os.path.join(ST, name)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def pause_file(bot):
    return os.path.join(ST, "pause_%s.json" % bot)


def bot_paused(bot):
    """Pausa manual de cripto o tendencia (desde /bots)."""
    try:
        with open(pause_file(bot)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def set_bot_pause(bot, on):
    if bot == "acciones":
        if on:
            guards.set_pause(None, "pausa desde /bots", manual=True)
        else:
            guards.clear_pause()
        return
    if on:
        with open(pause_file(bot), "w") as f:
            json.dump({"since": datetime.now().isoformat(timespec="seconds"), "reason": "pausa desde /bots"}, f)
    elif os.path.exists(pause_file(bot)):
        os.remove(pause_file(bot))


def active(service):
    r = subprocess.run(["systemctl", "--user", "is-active", service + ".service"], capture_output=True, text=True)
    return r.stdout.strip() == "active"


def _prices(symbols):
    if not symbols:
        return {}
    u = "https://data.alpaca.markets/v1beta3/crypto/us/latest/trades?" + urllib.parse.urlencode({"symbols": ",".join(s + "/USD" for s in symbols)})
    with urllib.request.urlopen(u, timeout=15) as r:
        return {k.split("/")[0]: float(v["p"]) for k, v in json.load(r).get("trades", {}).items()}


def crypto_lines(detail=False):
    st = _load("crypto_state.json", {})
    if not st:
        return ["🪙 Cripto: sin datos todavía."]
    eq = st["capital"] + st["realized"]
    L = ["🪙 Cripto (demo %.0f $): realizado %+.2f $ · capital %.2f $ · abiertas %d%s%s" % (
        st["capital"], st["realized"], eq, len(st["open"]),
        " · ⏸ en pausa" if bot_paused("cripto") else "", " · ⛔ parado por pérdida máx." if st.get("stopped") else "")]
    ch = st.get("ch")
    if ch:
        L.append("   Prueba de fondeo intento %d: %+.2f %% (objetivo +10 %%) · peor día %.2f %%" % (
            ch["attempt"], 100 * (eq / ch["start"] - 1), ch["worst_day_pct"]))
    if detail and st["open"]:
        try:
            px = _prices(list(st["open"]))
        except Exception:  # noqa: BLE001
            px = {}
        for sym, p in st["open"].items():
            now = px.get(sym, p["entry"])
            L.append("   %s · %.0f $ · compra %.6g · ahora %.6g (%+.2f %%) · stop %.6g · objetivo %.6g" % (
                sym, p["cost"], p["entry"], now, 100 * (now / p["entry"] - 1), p["stop"], p["target"]))
    return L


def trend_lines(detail=False):
    c = alpaca.paper_client("TREND")
    st = _load("trend_state.json", {})
    sig = " ".join("%s%s" % ("🟢" if up else "⚪", s.split("/")[0]) for s, up in (st.get("in") or {}).items()) or "sin revisar aún"
    if not c:
        return ["📈 Tendencia: solo señales (sin cuenta) · %s" % sig]
    try:
        a = c.account(); pos = c.positions() or []
    except alpaca.AlpacaError as e:
        return ["📈 Tendencia: error al leer la cuenta (%s)" % str(e)[:80]]
    L = ["📈 Tendencia (demo): %.2f $ · invertido %.0f $ · liquidez %.0f $%s" % (
        float(a["equity"]), sum(float(p["market_value"]) for p in pos), float(a["cash"]),
        " · ⏸ en pausa" if bot_paused("tendencia") else ""), "   Señales: %s · revisa a las 15:45 NY" % sig]
    if detail:
        for p in pos:
            L.append("   %s · %.0f $ · %+.2f $ (%+.2f %%)" % (p["symbol"], float(p["market_value"]),
                                                          float(p["unrealized_pl"]), 100 * float(p["unrealized_plpc"])))
    return L


def coordinator_lines():
    h = _load("halt.json")
    on = h and h.get("until", "") >= datetime.now().strftime("%Y-%m-%d")
    return ["🧭 Coordinador: " + ("⛔ FRENO hasta %s (%s)" % (h["until"], h["reason"]) if on else "sin freno")]


def estado_extra():
    out = []
    for f in (crypto_lines, trend_lines):
        try:
            out += f()
        except Exception as e:  # noqa: BLE001
            out.append("⚠️ %s: %s" % (f.__name__, str(e)[:100]))
    return "\n".join(out + coordinator_lines())


def posiciones_extra():
    out = []
    for f in (crypto_lines, trend_lines):
        try:
            out += f(detail=True)
        except Exception as e:  # noqa: BLE001
            out.append("⚠️ %s: %s" % (f.__name__, str(e)[:100]))
    return "\n".join(out)


def panel():
    """(texto, botones) de /bots."""
    L = ["🤖 BOTS — pausar solo para las compras; ventas y stops siguen"]
    rows = []
    for name, svc in BOTS.items():
        up = active(svc)
        if name == "coordinador":
            L.append("%s %s" % ("🟢" if up else "🔴", name)); continue
        p = bool(guards.read_pause()) if name == "acciones" else bool(bot_paused(name))
        L.append("%s %s%s" % ("🟢" if up else "🔴", name, " · ⏸ en pausa" if p else " · comprando"))
        rows.append([("▶️ Reanudar " + name, "br:" + name) if p else ("⏸ Pausar " + name, "bp:" + name)])
    return "\n".join(L), rows


def on_button(kind, bot):
    if bot not in BOTS or bot == "coordinador":
        return "Bot desconocido."
    set_bot_pause(bot, kind == "bp")
    return ("⏸ %s en pausa: no compra hasta que lo reanudes." if kind == "bp" else "▶️ %s reanudado.") % bot.capitalize()
