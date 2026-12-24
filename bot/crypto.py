"""Bot de cripto — SOLO cuenta demo (paper). Opera solo, 24/7, sin preguntar.

Estrategia «rebote» (elegida con la simulación de 2 años, ver bóveda «Simulación cripto»):
  cada 5 min, si una moneda ha caído ≥ caida_pct en la última hora (12 velas de 5 min),
  compra en la apertura siguiente y vende al llegar al objetivo, al stop o al acabar el tiempo.
Reglas del usuario: 90 $ de capital propio de la cripto, hasta 3 monedas distintas a la vez,
30 % del capital de la cripto en cada una, y se para si la pérdida total llega a 45 $.
Alpaca no admite órdenes bracket en cripto: las salidas las vigila este proceso cada 20 s.
Estado en trader/state/crypto_state.json y operaciones en trader/state/crypto_trades.jsonl."""
import json, os, sys, time, traceback, urllib.parse, urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alpaca, notify, lessons, protections, cexits, heartbeat

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONF = os.path.join(ROOT, "bot", "crypto.json")
STATE = os.path.join(ROOT, "trader", "state", "crypto_state.json")
TRADES = os.path.join(ROOT, "trader", "state", "crypto_trades.jsonl")
LOG = os.path.join(ROOT, "logs", "crypto.log")
HALT = os.path.join(ROOT, "trader", "state", "halt.json")
NY = ZoneInfo("America/New_York")
DATA = "https://data.alpaca.markets/v1beta3/crypto/us"
TAG = "🪙 CRIPTO DEMO"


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


def get(url, params):
    u = url + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(u, timeout=20) as r:
        return json.load(r)


def bars(symbols, minutes=90):
    """Últimas velas de 5 min de varias monedas (datos gratis de Alpaca, sin claves)."""
    start = datetime.fromtimestamp(time.time() - minutes * 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out, tok = {}, None
    while True:
        p = {"symbols": ",".join(s + "/USD" for s in symbols), "timeframe": "5Min", "start": start, "limit": 10000}
        if tok:
            p["page_token"] = tok
        d = get(DATA + "/bars", p)
        for k, v in d.get("bars", {}).items():
            out.setdefault(k.split("/")[0], []).extend(v)
        tok = d.get("next_page_token")
        if not tok:
            return out


def last_prices(symbols):
    d = get(DATA + "/latest/trades", {"symbols": ",".join(s + "/USD" for s in symbols)})
    return {k.split("/")[0]: float(v["p"]) for k, v in d.get("trades", {}).items()}


def ts(s):
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()


def signal(b, drop):
    """b: velas de una moneda (antiguas → nuevas). Señal si el precio ha caído ≥ drop en 1 h.
    Contra datos erróneos (picos de una sola vela, vistos el 04-12 en TRUMP, GRT y DOGE):
    - referencia de hace 1 h = mediana de 3 velas seguidas, no una sola;
    - precio actual = el mayor de las 2 últimas velas cerradas (un mínimo falso aislado no cuenta)."""
    now = time.time()
    closed = [x for x in b if ts(x["t"]) + 300 <= now]
    if len(closed) < 14:
        return None
    last = closed[-1]; ref3 = closed[-14:-11]
    if ts(last["t"]) - ts(ref3[0]["t"]) > 4000 or now - ts(last["t"]) > 600:
        return None
    ref = sorted(x["c"] for x in ref3)[1]
    cur = max(closed[-1]["c"], closed[-2]["c"])
    ch = cur / ref - 1
    return (ch, last["t"]) if ch <= -drop else None


def equity(st):
    return st["capital"] + st["realized"]


class Bot:
    def __init__(self):
        self.c = alpaca.Alpaca()
        if self.c.is_live:
            raise SystemExit("El bot de cripto solo funciona en la cuenta DEMO (paper). LIVE está activo: no arranco.")
        env = alpaca.load_env()
        self.separate = bool(env.get("CRYPTO_PAPER_KEY_ID") and env.get("CRYPTO_PAPER_SECRET_KEY"))
        if self.separate:                       # cuenta demo propia para la cripto (p. ej. 10.000 $); siempre paper
            self.c.base, self.c._key, self.c._secret = alpaca.PAPER_URL, env["CRYPTO_PAPER_KEY_ID"], env["CRYPTO_PAPER_SECRET_KEY"]
        self.conf = load(CONF, None)
        if not self.conf:
            raise SystemExit("falta bot/crypto.json")
        acct = self.c.account()
        st = load(STATE, None)
        if st and st.get("account") not in (None, acct["id"]):
            os.replace(STATE, STATE.replace(".json", "-%s.json" % st["account"][:8]))   # se archiva la cuenta anterior
            st = None
        if not st:
            cap = float(acct["equity"]) if self.separate else float(self.conf["capital"])
            st = {"capital": cap, "realized": 0.0, "open": {}, "seen": {}, "stopped": None,
                  "started": datetime.now().isoformat(timespec="seconds")}
        st["account"] = acct["id"]
        self.st = st; save(STATE, st)

    # --- órdenes
    def wait_fill(self, oid, secs=30):
        for _ in range(secs):
            o = self.c.order(oid, nested=False)
            if o["status"] == "filled":
                return o
            if o["status"] in ("canceled", "expired", "rejected"):
                return None
            time.sleep(1)
        try:
            self.c.cancel_order(oid)
        except alpaca.AlpacaError:
            pass
        return None

    def buy(self, sym, ch):
        cf = self.conf; st = self.st
        size = round(equity(st) * cf["position_pct"] / 100, 2)
        if size < 1:
            return
        body = {"symbol": sym + "/USD", "side": "buy", "type": "market", "time_in_force": "gtc",
                "notional": "%.2f" % size, "client_order_id": "cr-%s-%d" % (sym, time.time())}
        o = self.c._req("POST", self.c.base + "/v2/orders", body=body)
        f = self.wait_fill(o["id"])
        if not f:
            log("compra %s no ejecutada" % sym); return
        px = float(f["filled_avg_price"]); qty = float(f["filled_qty"])
        size = round(px * qty, 2)                  # coste REAL ejecutado (el 05-12 SUSHI pidió 981 $ y solo se ejecutaron 447 $)
        pos = {"qty": qty, "entry": px, "cost": size, "stop": px * (1 - cf["stop_pct"] / 100),
               "target": px * (1 + cf["target_pct"] / 100), "until": time.time() + cf["hold_minutes"] * 60,
               "t": datetime.now().isoformat(timespec="seconds"), "drop": round(100 * ch, 2),
               "regime": (lessons.regimen() or {}).get("ratio"),
               "t0": time.time(), "peak": px, "trough": px}
        st["open"][sym] = pos; save(STATE, st)
        log("COMPRA %s %.6g @ %.6g (%.2f $) tras caer %.1f %%" % (sym, qty, px, size, -100 * ch))
        say("🟢 Compro %s por %.2f $ a %s (ha caído %.1f %% en 1 h).\nObjetivo %s (+%s %%) · stop %s (−%s %%) · máx. %d min.\nCapital cripto: %.2f $"
            % (sym, size, fmt(px), -100 * ch, fmt(pos["target"]), cf["target_pct"], fmt(pos["stop"]), cf["stop_pct"], cf["hold_minutes"], equity(st)))

    def sell(self, sym, why, price_now):
        st = self.st; pos = st["open"][sym]; price_now0 = price_now
        try:
            p = self.c._req("GET", self.c.base + "/v2/positions/" + sym + "USD")
            qty = p["qty_available"] if "qty_available" in p else p["qty"]
        except alpaca.AlpacaError:
            qty = None
        if qty is None or float(qty) <= 0:
            log("sin posición en Alpaca para %s; la doy por cerrada" % sym)
            proceeds = pos["qty"] * price_now * (1 - self.conf["fee_pct"] / 100)
        else:
            body = {"symbol": sym + "/USD", "side": "sell", "type": "market", "time_in_force": "gtc",
                    "qty": str(qty), "client_order_id": "cv-%s-%d" % (sym, time.time())}
            o = self.c._req("POST", self.c.base + "/v2/orders", body=body)
            f = self.wait_fill(o["id"])
            if not f:
                log("venta %s no ejecutada; reintento en la siguiente vuelta" % sym); return
            proceeds = float(f["filled_qty"]) * float(f["filled_avg_price"]) * (1 - self.conf["fee_pct"] / 100)
            price_now = float(f["filled_avg_price"])
        pnl = round(proceeds - pos["cost"], 2)
        st["realized"] = round(st["realized"] + pnl, 2)
        del st["open"][sym]
        st.setdefault("last_exit", {})[sym] = time.time()   # espera antes de volver a comprar esta moneda
        e0 = pos["entry"]
        rec = dict(pos, symbol=sym, mfe=round(100 * (pos.get("peak", e0) / e0 - 1), 2), mae=round(100 * (pos.get("trough", e0) / e0 - 1), 2),
                   trigger=price_now0, exit=price_now, exit_t=datetime.now().isoformat(timespec="seconds"), why=why, pnl=pnl)
        with open(TRADES, "a") as f:
            f.write(json.dumps(rec) + "\n")
        icon = "✅" if pnl > 0 else "🔻"
        log("VENTA %s (%s) @ %.6g  P&L %.2f $  total %.2f $" % (sym, why, price_now, pnl, st["realized"]))
        say("%s Vendo %s (%s) a %s: %+.2f $ (%+.1f %%).\nTotal cripto: %+.2f $ · capital %.2f $"
            % (icon, sym, why, fmt(price_now), pnl, 100 * pnl / pos["cost"], st["realized"], equity(st)))
        if st["realized"] <= -st["capital"] * self.conf["max_total_loss_pct"] / 100 and not st["stopped"]:
            st["stopped"] = datetime.now().isoformat(timespec="seconds")
            say("⛔ Se ha llegado a la pérdida máxima total (%.2f $). El bot de cripto deja de comprar." % st["realized"])
        save(STATE, st)

    # --- prueba de fondeo (prop firm): solo cuenta, no cambia cómo opera el bot
    def challenge(self, cur):
        r = self.conf.get("challenge")
        if not r:
            return
        st = self.st; day = datetime.now().strftime("%Y-%m-%d")
        ch = st.get("ch")
        if not ch or ch.get("restart"):
            n = (ch or {}).get("attempt", 0) + 1
            ch = st["ch"] = {"attempt": n, "start": round(cur, 2), "since": day, "day": day, "day_start": round(cur, 2),
                             "worst_day_pct": 0.0, "days": 1, "history": (ch or {}).get("history", [])}
            save(STATE, st)
        if day != ch["day"]:
            say("📋 Prueba de fondeo, intento %d, día %d: %+.2f %% (objetivo +%s %%). Peor día %.2f %% (límite −%s %%)."
                % (ch["attempt"], ch["days"], 100 * (cur / ch["start"] - 1), r["target_pct"], ch["worst_day_pct"], r["daily_loss_pct"]))
            ch.update(day=day, day_start=round(cur, 2), days=ch["days"] + 1); save(STATE, st)
        dpct = 100 * (cur / ch["day_start"] - 1); tpct = 100 * (cur / ch["start"] - 1)
        ch["worst_day_pct"] = round(min(ch["worst_day_pct"], dpct), 2)
        res = None
        if dpct <= -r["daily_loss_pct"]:
            res = "SUSPENDIDA: pérdida del día %.2f %% (límite −%s %%)" % (dpct, r["daily_loss_pct"])
        elif tpct <= -r["total_loss_pct"]:
            res = "SUSPENDIDA: pérdida total %.2f %% (límite −%s %%)" % (tpct, r["total_loss_pct"])
        elif tpct >= r["target_pct"]:
            res = "APROBADA: %+.2f %% en %d días" % (tpct, ch["days"])
        if res:
            ch["history"].append({"attempt": ch["attempt"], "since": ch["since"], "until": day, "result": res})
            ch["restart"] = True; save(STATE, st)
            log("prueba de fondeo intento %d: %s" % (ch["attempt"], res))
            say(("🏆 " if res.startswith("APROBADA") else "❌ ") + "Prueba de fondeo, intento %d: %s.\nEmpieza el intento %d desde %.2f $."
                % (ch["attempt"], res, ch["attempt"] + 1, cur))

    # --- bucles
    def check_exits(self):
        if not self.st["open"]:
            self.challenge(equity(self.st))
            return
        px = last_prices(list(self.st["open"]))
        self.challenge(equity(self.st) + sum(pos["qty"] * px.get(s, pos["entry"]) * (1 - self.conf["fee_pct"] / 100) - pos["cost"]
                                             for s, pos in self.st["open"].items()))
        for sym, pos in list(self.st["open"].items()):
            p = px.get(sym)
            if p is None:
                continue
            stop, target, peak, swhy = cexits.levels(pos, p, time.time(), self.conf)
            if peak > pos.get("peak", 0) or p < pos.get("trough", p + 1):       # máximo y mínimo de cada operación: diario para aprender
                pos["peak"] = peak; pos["trough"] = min(pos.get("trough", p), p); save(STATE, self.st)
            if (p >= target or p <= stop) and not self.confirm_exit(sym, p):
                continue
            if p <= stop:
                self.sell(sym, swhy, p)
            elif p >= target:
                self.sell(sym, "objetivo", p)
            elif time.time() >= pos["until"]:
                self.sell(sym, "tiempo", p)

    def confirm_exit(self, sym, p):
        """Lección 20-12 (ONDO «objetivo» vendido con pérdida): el último precio puede ser una operación suelta falsa.
        Solo se vende por objetivo/stop si el bid real está a menos de 1 % de ese precio. Si no hay dato, se vende igual."""
        try:
            q = get(DATA + "/latest/quotes", {"symbols": sym + "/USD"})["quotes"][sym + "/USD"]
            bid = float(q["bp"])
        except Exception:  # noqa: BLE001
            return True
        if bid > 0 and abs(bid / p - 1) > self.conf.get("confirm_exit_pct", 1) / 100:
            log("salida %s NO confirmada: último %.6g pero bid %.6g (¿precio falso?)" % (sym, p, bid))
            return False
        return True

    def scan(self):
        st, cf = self.st, self.conf
        if st["stopped"] or len(st["open"]) >= cf["max_positions"]:
            return
        if os.path.exists(os.path.join(ROOT, "trader", "state", "pause_cripto.json")):   # pausa desde /bots
            return
        h = load(HALT, None)                       # freno del coordinador de riesgo (hasta una fecha de NY)
        if h and h.get("until", "") >= datetime.now(timezone.utc).astimezone(NY).strftime("%Y-%m-%d"):
            return
        b = bars(cf["symbols"])
        sig = []
        for sym, rows in b.items():
            if sym in st["open"]:
                continue
            if time.time() - st.get("last_exit", {}).get(sym, 0) < cf.get("cooldown_minutes", 60) * 60:
                continue                           # no recomprar la misma moneda justo después de vender (05-12: SUSHI ×3 en 10 min)
            s = signal(rows, cf["drop_pct"] / 100)
            if s and st["seen"].get(sym) != s[1]:
                sig.append((s[0], sym, s[1]))
        glob, pairs = protections.check(protections.read_trades(TRADES), equity(st), cf.get("protections"))
        if glob and st.get("lock_notified") != int(glob["until"]):
            st["lock_notified"] = int(glob["until"]); save(STATE, st)
            log("PROTECCIÓN: sin compras hasta %s · %s" % (datetime.fromtimestamp(glob["until"]).strftime("%d-%m %H:%M"), glob["why"]))
            say("⛔ Protección: el bot de cripto no compra hasta %s.\nMotivo: %s." % (datetime.fromtimestamp(glob["until"]).strftime("%d-%m %H:%M"), glob["why"]))
        rf = cf.get("regime_filter") or {}
        reg = lessons.regimen() if rf.get("enabled") and sig else None
        breadth = lessons.regimen_all(cf.get("symbols", [])) if rf.get("enabled") and sig else {}
        bought = 0
        for ch, sym, t in sorted(sig):              # primero la que más ha caído
            if len(st["open"]) >= cf["max_positions"] or bought >= cf.get("max_new_per_scan", 2):
                break
            st["seen"][sym] = t; save(STATE, st)
            own = (breadth or {}).get(sym)         # the coin's own price / 200-day average (None: too little history)
            if own is not None and own < rf.get("min_ratio", 1.0) and rf.get("per_coin", True):
                log("señal %s (%.1f %%) descartada: la moneda está al %.0f %% de su propia media200" % (sym, -100 * ch, 100 * own))
                lessons.log_blocked(sym, -100 * ch, (last_prices([sym]) or {}).get(sym), "moneda %.3f" % own)
                continue
            if reg and reg["ratio"] < rf.get("min_ratio", 1.0):
                # lección 04-12…21-12: las 18 compras fueron con BTC bajo su media de 200 días y todas sumaron pérdida
                log("señal %s (%.1f %%) descartada por régimen: BTC %.0f %% de su media200" % (sym, -100 * ch, 100 * reg["ratio"]))
                lessons.log_blocked(sym, -100 * ch, (last_prices([sym]) or {}).get(sym), "regimen %.3f" % reg["ratio"])
                continue
            lock = glob or pairs.get(sym)
            if lock:
                log("señal %s (%.1f %%) descartada por protección: %s" % (sym, -100 * ch, lock["why"]))
                lessons.log_blocked(sym, -100 * ch, (last_prices([sym]) or {}).get(sym), "proteccion")
                continue
            bought += 1
            try:
                self.buy(sym, ch)
            except alpaca.AlpacaError as e:
                log("error al comprar %s: %s" % (sym, e)); say("⚠️ No he podido comprar %s: %s" % (sym, str(e)[:200]))

    def run(self):
        log("cuenta: %s · capital %.2f $" % ("demo propia de cripto" if self.separate else "demo principal", self.st["capital"]))
        log("arranca: %d monedas, caída %s %%, objetivo +%s %%, stop −%s %%, %d min, capital %.2f $"
            % (len(self.conf["symbols"]), self.conf["drop_pct"], self.conf["target_pct"], self.conf["stop_pct"],
               self.conf["hold_minutes"], equity(self.st)))
        last_scan = 0
        while True:
            heartbeat.beat("crypto")
            try:
                self.check_exits()
                slot = int(time.time() // 300)
                if slot != last_scan and time.time() % 300 >= 15:   # 15 s después del cierre de cada vela de 5 min
                    last_scan = slot
                    self.scan()
            except Exception as e:
                log("error: %s\n%s" % (e, traceback.format_exc()[-800:]))
                time.sleep(30)
            time.sleep(20)


def fmt(x):
    return ("%.6g" % x) if x < 1 else ("%.4f" % x if x < 100 else "%.2f" % x)


if __name__ == "__main__":
    if sys.argv[1:] == ["estado"]:
        st = load(STATE, {})
        print(json.dumps(st, indent=1))
    else:
        Bot().run()
