#!/usr/bin/env python3
"""Cliente mínimo de Alpaca (biblioteca estándar). PAPER por defecto.

Dinero real SOLO si se cumplen las tres a la vez:
  1. LIVE=true en ~/trading-bot/.env
  2. "paper": false en trader/config.json
  3. ALPACA_LIVE_KEY_ID y ALPACA_LIVE_SECRET_KEY rellenas en .env
Si falta cualquiera, usa paper; y si LIVE=true pero falta otra, se niega a arrancar.

Las claves se leen de .env y nunca se imprimen ni se registran.

  python3 bot/alpaca.py check      # conexión, cuenta, reloj, calendario, cotización, noticias
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV = os.path.join(ROOT, ".env")
CONFIG = os.path.join(ROOT, "trader", "config.json")
RETRIES = 3     # attempts for GET requests
BACKOFF = 2.0   # seconds, multiplied by the attempt number
PAPER_URL = "https://paper-api.alpaca.markets"
LIVE_URL = "https://api.alpaca.markets"
DATA_URL = "https://data.alpaca.markets"


class AlpacaError(Exception):
    pass


def load_env(path=ENV):
    env = {}
    if os.path.exists(path):
        if os.stat(path).st_mode & 0o077:
            raise AlpacaError(".env tiene permisos abiertos: chmod 600 %s" % path)
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def mode(env=None, config=None):
    """('paper'|'live', base_url, key, secret). Lanza AlpacaError si LIVE está a medias."""
    env = load_env() if env is None else env
    if config is None:
        with open(CONFIG) as fh:
            config = json.load(fh)
    live_flag = env.get("LIVE", "false").lower() == "true"
    if live_flag:
        missing = []
        if config.get("paper", True) is not False:
            missing.append('"paper": false en trader/config.json')
        if not (env.get("ALPACA_LIVE_KEY_ID") and env.get("ALPACA_LIVE_SECRET_KEY")):
            missing.append("claves LIVE en .env")
        if missing:
            raise AlpacaError("LIVE=true pero falta: " + ", ".join(missing) + ". No arranco.")
        return "live", LIVE_URL, env["ALPACA_LIVE_KEY_ID"], env["ALPACA_LIVE_SECRET_KEY"]
    key, sec = env.get("ALPACA_PAPER_KEY_ID"), env.get("ALPACA_PAPER_SECRET_KEY")
    if not (key and sec):
        raise AlpacaError("faltan ALPACA_PAPER_KEY_ID / ALPACA_PAPER_SECRET_KEY en .env")
    return "paper", PAPER_URL, key, sec


class Alpaca:
    def __init__(self, env=None, config=None):
        self.mode, self.base, self._key, self._secret = mode(env, config)

    @property
    def is_live(self):
        return self.mode == "live"

    def _req(self, method, url, params=None, body=None, timeout=20):
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "APCA-API-KEY-ID": self._key, "APCA-API-SECRET-KEY": self._secret,
            "Accept": "application/json", "Content-Type": "application/json"})
        # Reads (GET) are retried with backoff on network errors, 429 and 5xx. Orders (POST/PATCH/DELETE) are never
        # retried automatically: a retry could duplicate an order whose first attempt actually went through.
        tries = RETRIES if method == "GET" else 1
        for i in range(tries):
            last = i == tries - 1
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    txt = r.read().decode()
                    return json.loads(txt) if txt else None
            except urllib.error.HTTPError as e:
                if not last and (e.code == 429 or e.code >= 500):
                    time.sleep(BACKOFF * (i + 1)); continue
                msg = e.read().decode("utf-8", "replace")[:300]
                raise AlpacaError("Alpaca %s %s -> HTTP %d: %s" % (method, url.split("?")[0].replace(self.base, ""), e.code, msg))
            except (urllib.error.URLError, OSError) as e:
                if not last:
                    time.sleep(BACKOFF * (i + 1)); continue
                raise AlpacaError("sin conexión con Alpaca: %s" % getattr(e, "reason", e))

    # --- cuenta y mercado
    def account(self):
        return self._req("GET", self.base + "/v2/account")

    def clock(self):
        return self._req("GET", self.base + "/v2/clock")

    def calendar(self, start, end):
        return self._req("GET", self.base + "/v2/calendar", {"start": start, "end": end})

    def positions(self):
        return self._req("GET", self.base + "/v2/positions")

    def orders(self, status="open", nested=True, limit=200, after=None):
        p = {"status": status, "nested": str(nested).lower(), "limit": limit, "direction": "desc"}
        if after:
            p["after"] = after
        return self._req("GET", self.base + "/v2/orders", p)

    def order(self, order_id, nested=True):
        return self._req("GET", self.base + "/v2/orders/" + order_id, {"nested": str(nested).lower()})

    def activities(self, kind="FEE", **params):
        return self._req("GET", self.base + "/v2/account/activities/" + kind, params or None)

    # --- datos (plan gratuito: feed IEX)
    def snapshots(self, symbols, feed="iex"):
        return self._req("GET", DATA_URL + "/v2/stocks/snapshots", {"symbols": ",".join(symbols), "feed": feed})

    def news(self, symbols=None, limit=10, **params):
        p = {"limit": limit}
        if symbols:
            p["symbols"] = ",".join(symbols)
        p.update(params)
        return self._req("GET", DATA_URL + "/v1beta1/news", p)

    # --- órdenes: solo las llama el servicio tras la pulsación del usuario en Telegram
    def place_bracket(self, symbol, qty, take_profit, stop_loss, client_order_id, limit_price=None):
        if int(qty) != float(qty) or int(qty) <= 0:
            raise AlpacaError("una bracket necesita acciones enteras > 0")
        body = {"symbol": symbol, "side": "buy", "qty": str(int(qty)), "time_in_force": "day",
                "order_class": "bracket", "type": "limit" if limit_price else "market",
                "take_profit": {"limit_price": "%.2f" % take_profit},
                "stop_loss": {"stop_price": "%.2f" % stop_loss},
                "client_order_id": client_order_id}
        if limit_price:
            body["limit_price"] = "%.2f" % limit_price
        return self._req("POST", self.base + "/v2/orders", body=body)

    def replace_order(self, order_id, **fields):
        """PATCH de una orden abierta (p. ej. stop_price de la pierna stop de una bracket)."""
        body = {k: ("%.2f" % v if isinstance(v, float) else str(v)) for k, v in fields.items()}
        return self._req("PATCH", self.base + "/v2/orders/" + order_id, body=body)

    def place_oco(self, symbol, qty, take_profit, stop_loss, client_order_id):
        """Venta OCO (objetivo + stop) para lo que quede tras vender una parte."""
        body = {"symbol": symbol, "side": "sell", "qty": str(int(qty)), "time_in_force": "day",
                "order_class": "oco", "type": "limit",
                "take_profit": {"limit_price": "%.2f" % take_profit},
                "stop_loss": {"stop_price": "%.2f" % stop_loss}, "client_order_id": client_order_id}
        return self._req("POST", self.base + "/v2/orders", body=body)

    def cancel_order(self, order_id):
        return self._req("DELETE", self.base + "/v2/orders/" + order_id)

    def close_position(self, symbol, qty=None):
        return self._req("DELETE", self.base + "/v2/positions/" + symbol, {"qty": str(qty)} if qty else None)


def spread_pct(snapshot):
    """Spread en % del precio medio desde un snapshot, o None si la cotización no sirve
    (fuera de horario IEX suele dar venta 0 o una horquilla absurda)."""
    q = (snapshot or {}).get("latestQuote") or {}
    bp, ap = q.get("bp") or 0, q.get("ap") or 0
    if bp <= 0 or ap <= 0 or ap < bp:
        return None
    return (ap - bp) / ((ap + bp) / 2) * 100


def check():
    import datetime
    ok = True
    a = Alpaca()
    print("Modo: %s (%s)" % (a.mode.upper(), a.base))
    acc = a.account()
    print("Cuenta %s: estado %s, efectivo %s $, equity %s $, poder de compra %s $, multiplicador %s, "
          "bloqueos: trading=%s cuenta=%s" % (
              acc.get("account_number"), acc.get("status"), acc.get("cash"), acc.get("equity"),
              acc.get("buying_power"), acc.get("multiplier"), acc.get("trading_blocked"), acc.get("account_blocked")))
    c = a.clock()
    print("Reloj Alpaca: %s, mercado %s, próxima apertura %s, próximo cierre %s" % (
        c.get("timestamp"), "ABIERTO" if c.get("is_open") else "cerrado", c.get("next_open"), c.get("next_close")))
    today = datetime.date.today()
    cal = a.calendar(today.isoformat(), (today + datetime.timedelta(days=40)).isoformat())
    short = [d for d in cal if d.get("close") != "16:00"]
    print("Calendario: %d sesiones en 40 días; jornadas cortas: %s" % (
        len(cal), ", ".join("%s (cierre %s)" % (d["date"], d["close"]) for d in short) or "ninguna"))
    try:
        snap = a.snapshots(["SPY", "F"])
        for s, v in snap.items():
            q = v.get("latestQuote") or {}
            bp, ap = q.get("bp"), q.get("ap")
            spread = (ap - bp) / ((ap + bp) / 2) * 100 if bp and ap else None
            print("Cotización IEX %s: compra %s / venta %s (spread %s), último %s" % (
                s, bp, ap, "%.3f %%" % spread if spread is not None else "n/d", (v.get("latestTrade") or {}).get("p")))
    except AlpacaError as e:
        ok = False
        print("Cotizaciones: FALLO %s" % e)
    try:
        n = a.news(["AAPL"], limit=3)
        arts = n.get("news", [])
        print("Noticias Alpaca: OK, %d artículos (fuente: %s)" % (
            len(arts), ", ".join(sorted({x.get("source", "?") for x in arts})) or "-"))
    except AlpacaError as e:
        ok = False
        print("Noticias Alpaca: FALLO %s" % e)
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "check":
        try:
            sys.exit(check())
        except AlpacaError as e:
            print("ERROR: %s" % e)
            sys.exit(2)
    print(__doc__)


def paper_client(prefix, env=None):
    """Cliente de una cuenta DEMO aparte (claves <PREFIX>_PAPER_KEY_ID / _SECRET_KEY en .env), o None si no hay claves.
    Siempre paper, aunque LIVE esté activo para la cuenta principal."""
    env = load_env() if env is None else env
    k, s = env.get(prefix + "_PAPER_KEY_ID"), env.get(prefix + "_PAPER_SECRET_KEY")
    if not (k and s):
        return None
    c = Alpaca.__new__(Alpaca)
    c.mode, c.base, c._key, c._secret = "paper", PAPER_URL, k, s
    return c
