"""Coordinador de riesgo: vigila todos los bots y todas las cuentas demo.

- Cada 5 min lee el valor de cada cuenta (principal/acciones, cripto, tendencia) y lo compara con el del inicio del día.
- Si la suma de todas las cuentas pierde en el día ≥ freno_dia_pct, pone el freno hasta mañana:
  pausa las compras de acciones (pausa de guards) y escribe trader/state/halt.json, que respetan cripto y tendencia.
  Vender, stops y cierres siguen funcionando siempre.
- Si algún servicio de bot está caído, avisa (una vez por hora como mucho).
- Cada día a las 22:30 (Madrid) manda un único resumen con todo junto.
No envía órdenes. Estado en trader/state/coordinator.json."""
import json, os, subprocess, sys, time, traceback
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alpaca, guards, notify, lessons, panel, heartbeat, watchdog

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(ROOT, "trader", "state", "coordinator.json")
HALT = os.path.join(ROOT, "trader", "state", "halt.json")
CRYPTO_STATE = os.path.join(ROOT, "trader", "state", "crypto_state.json")
LOG = os.path.join(ROOT, "logs", "coordinator.log")
MAD = ZoneInfo("Europe/Madrid"); NY = ZoneInfo("America/New_York")
SERVICES = ["trading-bot", "crypto-bot", "trend-bot", "coordinator-bot"]
CONF = {"freno_dia_pct": 5.0, "resumen_hora": (22, 30)}
TAG = "🧭 COORDINADOR"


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


def accounts():
    """{nombre: cliente} de las cuentas que existen."""
    out = {"acciones (90 $)": alpaca.Alpaca()}
    for name, pref in (("cripto", "CRYPTO"), ("tendencia", "TREND")):
        c = alpaca.paper_client(pref)
        if c:
            out[name] = c
    return out


def service_down():
    down = []
    for s in SERVICES:
        if not os.path.exists(os.path.expanduser("~/.config/systemd/user/%s.service" % s)):
            continue
        r = subprocess.run(["systemctl", "--user", "is-active", s + ".service"], capture_output=True, text=True)
        if r.stdout.strip() != "active":
            down.append(s)
    return down


def day_loss_pct(eq, start):
    tot, tot0 = sum(eq.values()), sum(start.get(k, v) for k, v in eq.items())
    return 100 * (tot / tot0 - 1) if tot0 else 0.0


class Coordinator:
    def __init__(self):
        self.st = load(STATE, {"day": None, "start": {}, "summary_sent": None, "down_alert": 0, "halted": None})

    def equities(self):
        eq = {}
        for name, c in accounts().items():
            try:
                eq[name] = float(c.account()["equity"])
            except alpaca.AlpacaError as e:
                log("%s: %s" % (name, e))
        return eq

    def halt(self, pct, eq, account=None):
        tomorrow = (datetime.now(NY) + timedelta(days=1)).strftime("%Y-%m-%d")
        reason = "coordinador: pérdida del día %.2f %% %s" % (pct, "en la cuenta " + account if account else "entre todas las cuentas")
        save(HALT, {"until": tomorrow, "reason": reason, "since": datetime.now().isoformat(timespec="seconds")})
        if not guards.read_pause():
            guards.set_pause(tomorrow, reason)
        self.st["halted"] = datetime.now(MAD).strftime("%Y-%m-%d")
        say("⛔ Freno: %s se pierde %.2f %% hoy (límite −%s %%). Nadie compra hasta mañana; ventas y stops siguen.\n%s"
            % ("en la cuenta " + account if account else "entre todas las cuentas", pct, CONF["freno_dia_pct"], "\n".join("· %s: %.2f $" % kv for kv in eq.items())))
        log("FRENO %.2f %%" % pct)

    def summary(self, eq):
        st = self.st; L = []
        for k, v in eq.items():
            s0 = st["start"].get(k, v)
            L.append("· %s: %.2f $ (%+.2f $ hoy)" % (k, v, v - s0))
        cs = load(CRYPTO_STATE, {})
        ch = cs.get("ch")
        if ch:
            L.append("· prueba de fondeo cripto: intento %d, %+.2f %% (objetivo +10 %%)" % (ch["attempt"], 0 if not cs else 100 * ((cs["capital"] + cs["realized"]) / ch["start"] - 1)))
        down = service_down()
        L.append("· bots: " + ("todos activos" if not down else "CAÍDOS: " + ", ".join(down)))
        say("Resumen del día %s\n%s\nTotal: %.2f $ (%+.2f %% hoy)" % (datetime.now(MAD).strftime("%d/%m"), "\n".join(L), sum(eq.values()), day_loss_pct(eq, st["start"])))

    def watch_regime(self):
        """Every tick (5 min): refresh BTC vs its 200-day average and warn when the crypto filter flips."""
        r = lessons.regimen(ttl=240)
        if not r:
            return
        ok = r["ratio"] >= 1.0
        try:
            syms = json.load(open(os.path.join(ROOT, "bot", "crypto.json"))).get("symbols", [])
            br = lessons.regimen_all(syms, ttl=240)
            self.st["breadth"] = "%d/%d monedas sobre su media200" % (sum(1 for x in br.values() if x >= 1), len(br))
        except Exception:  # noqa: BLE001
            pass
        prev = self.st.get("regime_ok")
        self.st["regime_ok"] = ok
        if prev is not None and prev != ok:
            say("📈 Régimen BTC: %s (precio %.0f, media200 %.0f, %.0f %%). %s" % (
                "ALCISTA" if ok else "BAJISTA", r["price"], r["ma200"], 100 * r["ratio"],
                "El bot de cripto vuelve a poder comprar caídas." if ok else "El bot de cripto deja de comprar caídas."))

    def tick(self):
        try:
            self.watch_regime()
        except Exception as e:  # noqa: BLE001  -- information only: never block the brake
            log("regimen: %s" % e)
        st = self.st; now = datetime.now(MAD); today = now.strftime("%Y-%m-%d")
        eq = self.equities()
        if not eq:
            return
        if st["day"] != today:                      # nuevo día: el valor de ahora es la referencia
            st.update(day=today, start=eq, halted=None)
        for k, v in eq.items():
            st["start"].setdefault(k, v)            # cuenta nueva durante el día
        pct = day_loss_pct(eq, st["start"])
        worst = min(((100 * (v / st["start"][k] - 1), k) for k, v in eq.items() if st["start"].get(k)), default=(0.0, None))
        if st.get("halted") != today:
            if pct <= -CONF["freno_dia_pct"]:
                self.halt(pct, eq)
            elif worst[0] <= -CONF["freno_dia_pct"]:
                self.halt(worst[0], eq, worst[1])
        if (now.hour, now.minute) >= CONF["resumen_hora"] and st.get("summary_sent") != today:
            self.summary(eq); st["summary_sent"] = today
        if now.weekday() == 5 and (now.hour, now.minute) >= (22, 35) and st.get("lessons_sent") != today:
            st["lessons_sent"] = today                  # revisión semanal de lecciones: solo propone, no cambia nada
            try:
                say("📚 Revisión semanal de lecciones\n" + lessons.revision())
            except Exception as e:  # noqa: BLE001
                log("lecciones: %s" % e)
        down = service_down()
        if down and time.time() - st.get("down_alert", 0) > 3600:
            say("⚠️ Bot caído: %s. systemd lo reintenta cada 30 s; si sigue así, revisa logs/." % ", ".join(down))
            st["down_alert"] = time.time()
        try:                                        # bot stopped, or alive in systemd but hung (no heartbeat)
            problemas = [x for x in panel.salud() if not x.startswith("coordinator-bot")]
        except Exception as e:  # noqa: BLE001
            problemas = []; log("salud: %s" % e)
        if problemas:
            acciones = watchdog.fix(problemas, st)
            log("vigilante: %s" % "; ".join(acciones))
            if time.time() - st.get("mute_alert", 0) > 3600:
                say("🛠 Vigilante: " + "\n".join(acciones))
                st["mute_alert"] = time.time()
        save(STATE, st)

    def run(self):
        log("arranca: cuentas %s" % ", ".join(accounts()))
        while True:
            heartbeat.beat("coordinator")
            try:
                self.tick()
            except Exception as e:
                log("error: %s\n%s" % (e, traceback.format_exc()[-800:]))
            time.sleep(300)


if __name__ == "__main__":
    if sys.argv[1:] == ["resumen"]:
        c = Coordinator(); c.summary(c.equities())
    else:
        Coordinator().run()
