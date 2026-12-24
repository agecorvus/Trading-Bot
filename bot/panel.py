"""Single status panel: the 4 bots at a glance (services, log heartbeat, crypto, protections, regime).
Usage:  python3 bot/panel.py            (text)
        python3 bot/panel.py --json     (for other programs)
The coordinator also uses it to alert when a bot has been silent for too long (`salud()`)."""
import json
import os
import subprocess
import sys
import time
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bot"))
STATE = os.path.join(ROOT, "trader", "state")
LOGS = os.path.join(ROOT, "logs")

# servicio -> (log donde escribe, minutos máximos sin escribir antes de dar la alarma)
BOTS = {
    "trading-bot": ("bot.log", 90),
    "crypto-bot": ("crypto.log", 360),
    "trend-bot": ("trend.log", 1500),        # solo escribe una vez al día
    "coordinator-bot": ("coordinator.log", 1500),
}


def _load(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def servicio_activo(name):
    try:
        r = subprocess.run(["systemctl", "--user", "is-active", name], capture_output=True, text=True, timeout=10)
        return r.stdout.strip()
    except Exception:  # noqa: BLE001
        return "desconocido"


def edad_log(fname):
    p = os.path.join(LOGS, fname)
    try:
        return (time.time() - os.path.getmtime(p)) / 60
    except OSError:
        return None


# service -> (heartbeat name, max minutes without a beat). A beat means the main loop is still turning.
LATIDO = {"crypto-bot": ("crypto", 10), "trend-bot": ("trend", 20), "coordinator-bot": ("coordinator", 20)}


def salud(now=None):
    """Lista de problemas: servicio parado o log mudo más tiempo del normal. Vacía = todo bien."""
    problemas = []
    for name, (log, maxmin) in BOTS.items():
        est = servicio_activo(name)
        if est != "active":
            problemas.append("%s: servicio %s" % (name, est))
            continue
        if name in LATIDO:
            import heartbeat
            hb, lim = LATIDO[name]
            ed = heartbeat.age_min(hb, now)
            if ed is not None:
                if ed > lim:
                    problemas.append("%s: sin latido desde hace %d min (normal < %d): colgado" % (name, ed, lim))
                continue
        ed = edad_log(log)
        if ed is not None and ed > maxmin:
            problemas.append("%s: sin escribir en %s desde hace %d min (normal < %d)" % (name, log, ed, maxmin))
    return problemas


def estado():
    import protections
    out = {"hora": datetime.now().isoformat(timespec="seconds"), "bots": {}}
    for name, (log, maxmin) in BOTS.items():
        ed = edad_log(log)
        out["bots"][name] = {"servicio": servicio_activo(name), "log_hace_min": None if ed is None else round(ed, 1)}
    st = _load(os.path.join(STATE, "crypto_state.json"), {})
    cf = _load(os.path.join(ROOT, "bot", "crypto.json"), {})
    trades = protections.read_trades(os.path.join(STATE, "crypto_trades.jsonl"))
    cap = st.get("capital", 0) + st.get("realized", 0)
    g, p = protections.check(trades, cap, cf.get("protections"))
    wins = sum(1 for _, r in trades if r["pnl"] > 0)
    out["cripto"] = {"capital": round(cap, 2), "realizado": st.get("realized"), "abiertas": sorted(st.get("open", {})),
                     "operaciones": len(trades), "ganadas": wins,
                     "bloqueo_global": g, "monedas_bloqueadas": p, "parada_total": st.get("stopped")}
    reg = (_load(os.path.join(STATE, "regime_cache.json"), {}) or {}).get("v") or {}
    out["regimen_btc"] = reg
    out["tendencia"] = _load(os.path.join(STATE, "trend_state.json"), {}).get("in")
    out["freno_coordinador"] = _load(os.path.join(STATE, "halt.json"))
    out["problemas"] = salud()
    return out


def texto(e):
    L = ["PANEL %s" % e["hora"], ""]
    for n, b in e["bots"].items():
        L.append("  %-16s %-9s log hace %s min" % (n, b["servicio"], b["log_hace_min"]))
    c = e["cripto"]
    L += ["", "CRIPTO  capital %.2f $ · realizado %+.2f $ · %d operaciones (%d ganadas) · abiertas: %s"
          % (c["capital"], c["realizado"] or 0, c["operaciones"], c["ganadas"], ", ".join(c["abiertas"]) or "ninguna")]
    try:
        import metrics, protections
        tr = [r for _, r in protections.read_trades(os.path.join(ROOT, "trader", "state", "crypto_trades.jsonl"))]
        if tr:
            L += ["  " + x for x in metrics.text(metrics.stats(tr, 10000.0)).split("\n")]
    except Exception:  # noqa: BLE001
        pass
    if c["bloqueo_global"]:
        L.append("  ⛔ compras bloqueadas hasta %s: %s" % (datetime.fromtimestamp(c["bloqueo_global"]["until"]).strftime("%d-%m %H:%M"), c["bloqueo_global"]["why"]))
    for s, b in c["monedas_bloqueadas"].items():
        L.append("  ⛔ %s bloqueada hasta %s" % (s, datetime.fromtimestamp(b["until"]).strftime("%d-%m %H:%M")))
    r = e["regimen_btc"] or {}
    if r.get("ratio"):
        L.append("  Régimen: BTC al %.0f %% de su media de 200 días (%s)" % (100 * r["ratio"], "compra caídas" if r["ratio"] >= 1 else "NO compra caídas"))
    dentro = [k for k, v in (e["tendencia"] or {}).items() if v]
    L.append("TENDENCIA  por encima de su media de 200 días: %s" % (", ".join(dentro) or "ninguno (todo en efectivo)"))
    if e["freno_coordinador"]:
        L.append("FRENO del coordinador activo: %s" % e["freno_coordinador"])
    L += ["", "PROBLEMAS: " + ("; ".join(e["problemas"]) if e["problemas"] else "ninguno")]
    return "\n".join(L)


if __name__ == "__main__":
    e = estado()
    print(json.dumps(e, indent=1, ensure_ascii=False, default=str) if "--json" in sys.argv else texto(e))
