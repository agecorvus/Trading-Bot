"""Bot de tendencia — SOLO demo (paper), cuenta propia (claves TREND_PAPER_* en .env).

Regla del «Estudio de inversiones 2000-hoy» (bóveda): cada activo se tiene mientras su cierre está por
encima de su media de 200 días; si cae por debajo, esa parte pasa a liquidez. Nasdaq-100 con este filtro:
+8,9 %/año y caída máx. −31 % (sin filtro −83 %); S&P 500 +7,6 % y −21 % (sin filtro −55 %).
Cartera: partes iguales de QQQ, SPY, GLD (oro) y BTC. Se mira una vez al día, a las 15:45 de Nueva York
(días de bolsa), con los cierres diarios de Alpaca. Solo opera cuando cambia la señal de un activo.
Sin claves propias funciona en modo «solo señales»: avisa por Telegram y no envía órdenes.
Antes de comprar respeta el freno del coordinador (trader/state/halt.json)."""
import json, os, sys, time, traceback, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alpaca, notify, lessons, heartbeat

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(ROOT, "trader", "state", "trend_state.json")
LOG = os.path.join(ROOT, "logs", "trend.log")
HALT = os.path.join(ROOT, "trader", "state", "halt.json")
NY = ZoneInfo("America/New_York")
ASSETS = {"QQQ": "stock", "SPY": "stock", "GLD": "stock", "BTC/USD": "crypto"}
SMA = 200
RUN_AT = (15, 45)
TAG = "📈 TENDENCIA DEMO"


def log(msg):
    line = "%s %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def say(text):
    try:
        notify.send("%s\n%s" % (TAG, text))
    except Exception as e:
        log("telegram falló: %s" % e)


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def halted():
    h = load(HALT, None)
    return h if h and h.get("until", "") >= datetime.now(NY).strftime("%Y-%m-%d") else None


def get(url, params, c):
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params),
                                 headers={"APCA-API-KEY-ID": c._key, "APCA-API-SECRET-KEY": c._secret})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def closes(sym, kind, c):
    """Cierres diarios (antiguo → nuevo) de unos 300 días naturales, más el precio actual como último dato."""
    start = (datetime.now(timezone.utc) - timedelta(days=430)).strftime("%Y-%m-%d")
    if kind == "crypto":
        d = get("https://data.alpaca.markets/v1beta3/crypto/us/bars", {"symbols": sym, "timeframe": "1Day", "start": start, "limit": 1000}, c)
        bars = d["bars"].get(sym, [])
        last = get("https://data.alpaca.markets/v1beta3/crypto/us/latest/trades", {"symbols": sym}, c)["trades"][sym]["p"]
    else:
        end = (datetime.now(timezone.utc) - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
        d = get("https://data.alpaca.markets/v2/stocks/%s/bars" % sym,
                {"timeframe": "1Day", "start": start, "end": end, "adjustment": "all", "feed": "sip", "limit": 1000}, c)
        bars = d.get("bars") or []
        last = get("https://data.alpaca.markets/v2/stocks/%s/trades/latest" % sym, {"feed": "iex"}, c)["trade"]["p"]
    today = datetime.now(NY).strftime("%Y-%m-%d")
    cl = [b["c"] for b in bars if b["t"][:10] < today]       # cierres de días ya terminados
    return cl + [float(last)]


def signal(cl):
    """(en_tendencia, precio, media200) o None si faltan datos."""
    if len(cl) < SMA:
        return None
    m = sum(cl[-SMA:]) / SMA
    return cl[-1] > m, cl[-1], m


class Bot:
    def __init__(self):
        self.c = alpaca.paper_client("TREND")
        self.data = self.c or alpaca.Alpaca()                 # para leer datos basta con cualquier clave
        self.st = load(STATE, {"in": {}, "last_run": None})

    def trading_day(self):
        d = datetime.now(NY).strftime("%Y-%m-%d")
        cal = self.data.calendar(d, d)
        return bool(cal) and cal[0]["date"] == d

    def run_once(self, force=False):
        st = self.st; lines = []; changes = []
        for sym, kind in ASSETS.items():
            try:
                sg = signal(closes(sym, kind, self.data))
            except Exception as e:
                lines.append("%s: sin datos (%s)" % (sym, str(e)[:80])); continue
            if not sg:
                lines.append("%s: pocos datos" % sym); continue
            up, px, m = sg
            was = st["in"].get(sym)
            lines.append("%s %s %.2f vs media200 %.2f (%+.1f %%)" % ("🟢" if up else "⚪", sym, px, m, 100 * (px / m - 1)))
            if was is None or was != up or force:
                changes.append((sym, kind, up, px))
                if was is not None and was != up:
                    lessons.append(lessons.TREND_TRADES, {"t": datetime.now().isoformat(timespec="seconds"), "symbol": sym,
                                                          "action": "compra" if up else "venta", "price": px, "vs_ma_pct": round(100 * (px / m - 1), 2)})
            st["in"][sym] = up
        if self.c:
            self.rebalance(changes)
        elif changes:
            say("Solo señales (sin cuenta propia todavía):\n" + "\n".join(
                "%s %s" % ("COMPRAR/mantener" if up else "VENDER/fuera", s) for s, k, up, px in changes))
        st["last_run"] = datetime.now(NY).strftime("%Y-%m-%d")
        save(STATE, st)
        log(" · ".join(lines))
        return lines

    def rebalance(self, changes):
        if not changes:
            return
        a = self.c.account(); eq = float(a["equity"]); slice_ = eq / len(ASSETS)
        pos = {p["symbol"]: p for p in self.c.positions()}
        h = halted() or (load(os.path.join(ROOT, "trader", "state", "pause_tendencia.json"), None) and {"reason": "pausa desde /bots"})
        msgs = []
        for sym, kind, up, px in changes:
            key = sym.replace("/", "")
            have = float(pos[key]["market_value"]) if key in pos else 0.0
            try:
                if not up and key in pos:
                    self.c.close_position(key)
                    msgs.append("🔻 Vendo %s (%.0f $): ha caído bajo su media de 200 días." % (sym, have))
                elif up and have < slice_ * 0.9:
                    if h:
                        msgs.append("⏸ No compro %s: freno del coordinador (%s)." % (sym, h.get("reason"))); continue
                    amt = round(slice_ - have, 2)
                    if amt < 10:
                        continue
                    body = {"symbol": sym, "side": "buy", "type": "market", "notional": "%.2f" % amt,
                            "time_in_force": "gtc" if kind == "crypto" else "day", "client_order_id": "tr-%s-%d" % (key, time.time())}
                    self.c._req("POST", self.c.base + "/v2/orders", body=body)
                    msgs.append("🟢 Compro %s por %.0f $: está por encima de su media de 200 días." % (sym, amt))
            except alpaca.AlpacaError as e:
                msgs.append("⚠️ %s: %s" % (sym, str(e)[:150]))
        if msgs:
            say("\n".join(msgs) + "\nCuenta tendencia: %.2f $" % eq)

    def run(self):
        log("arranca (%s)" % ("cuenta propia" if self.c else "solo señales, sin claves TREND"))
        while True:
            heartbeat.beat("trend")
            try:
                now = datetime.now(NY); today = now.strftime("%Y-%m-%d")
                if (now.hour, now.minute) >= RUN_AT and now.hour < 16 and self.st.get("last_run") != today and self.trading_day():
                    self.run_once()
            except Exception as e:
                log("error: %s\n%s" % (e, traceback.format_exc()[-800:]))
            time.sleep(60)


if __name__ == "__main__":
    if sys.argv[1:] == ["ahora"]:            # mirar las señales ya (sin operar si no hay cambios)
        print("\n".join(Bot().run_once()))
    else:
        Bot().run()
