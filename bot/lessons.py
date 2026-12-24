"""Aprendizaje de errores para TODOS los bots (cripto, tendencia, acciones). Solo propone: nunca cambia parámetros sola.

  python3 bot/lessons.py revision      # informe semanal de lo que pierde y qué ajustar (se guarda y se imprime)
  python3 bot/lessons.py regimen       # régimen actual de BTC (precio / media de 200 días)

Qué hace:
- regimen(): BTC contra su media de 200 días (datos gratis de Alpaca, caché 6 h). Lo usa el bot de cripto como filtro.
- log_blocked(): guarda las señales que el filtro descartó, para comprobar después qué habría pasado (aprender del filtro).
- revision(): agrupa las operaciones por motivo de salida, caída de entrada y régimen, marca salidas sospechosas
  (objetivo con pérdida = precio falso) y rachas en un mismo minuto, y escribe propuestas en trader/state/lessons-FECHA.md.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ST = os.path.join(ROOT, "trader", "state")
TRADES = os.path.join(ST, "crypto_trades.jsonl")
TREND_TRADES = os.path.join(ST, "trend_trades.jsonl")
BLOCKED = os.path.join(ST, "crypto_blocked.jsonl")
CACHE = os.path.join(ST, "regime_cache.json")
DATA = "https://data.alpaca.markets/v1beta3/crypto/us/bars"


def _get(params):
    url = DATA + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(urllib.request.Request(url, headers={"accept": "application/json"}), timeout=20) as r:
        return json.load(r)


def _read(path):
    if not os.path.exists(path):
        return []
    out = []
    with open(path) as f:
        for line in f:
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def append(path, rec):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(rec) + "\n")


# ------------------------------------------------------------------ régimen

def regimen(ttl=6 * 3600):
    """-> {"ratio": precio/media200 de BTC, "price", "ma200", "t"} o None si no hay datos. Caché 6 h."""
    try:
        with open(CACHE) as f:
            c = json.load(f)
        if time.time() - c["at"] < ttl:
            return c["v"]
    except (OSError, ValueError, KeyError):
        pass
    try:
        start = (datetime.now(timezone.utc) - timedelta(days=260)).strftime("%Y-%m-%dT00:00:00Z")
        d = _get({"symbols": "BTC/USD", "timeframe": "1Day", "start": start, "limit": 1000})
        cl = [b["c"] for b in d["bars"]["BTC/USD"]]
        if len(cl) < 200:
            return None
        v = {"ratio": round(cl[-1] / (sum(cl[-200:]) / 200), 4), "price": cl[-1], "ma200": round(sum(cl[-200:]) / 200, 2),
             "t": datetime.now().isoformat(timespec="seconds")}
        os.makedirs(ST, exist_ok=True)
        with open(CACHE, "w") as f:
            json.dump({"at": time.time(), "v": v}, f)
        return v
    except Exception:  # noqa: BLE001  -- sin datos no se bloquea nada
        return None


ALL_CACHE = os.path.join(ST, "regime_all_cache.json")


def regimen_all(symbols, ttl=240):
    """-> {SYM: price/200-day-average} for every coin with >= 200 daily bars (newer coins are simply missing).
    One request for all symbols; cached `ttl` seconds. {} when there is no data (nothing gets blocked then)."""
    try:
        with open(ALL_CACHE) as f:
            c = json.load(f)
        if time.time() - c["at"] < ttl and set(symbols) <= set(c.get("asked", [])):
            return c["v"]
    except (OSError, ValueError, KeyError):
        pass
    try:
        start = (datetime.now(timezone.utc) - timedelta(days=260)).strftime("%Y-%m-%dT00:00:00Z")
        out, tok = {}, None
        while True:
            p = {"symbols": ",".join(x + "/USD" for x in symbols), "timeframe": "1Day", "start": start, "limit": 10000}
            if tok:
                p["page_token"] = tok
            d = _get(p)
            for k, bars in (d.get("bars") or {}).items():
                out.setdefault(k.split("/")[0], []).extend(b["c"] for b in bars)
            tok = d.get("next_page_token")
            if not tok:
                break
        v = {k: round(cl[-1] / (sum(cl[-200:]) / 200), 4) for k, cl in out.items() if len(cl) >= 200}
        os.makedirs(ST, exist_ok=True)
        with open(ALL_CACHE, "w") as f:
            json.dump({"at": time.time(), "v": v, "asked": list(symbols)}, f)
        return v
    except Exception:  # noqa: BLE001
        return {}


def log_blocked(sym, drop_pct, price, why):
    append(BLOCKED, {"t": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "symbol": sym,
                     "drop": round(drop_pct, 2), "price": price, "why": why})


def resolve_blocked(hours=4):
    """Para cada señal bloqueada con más de `hours` h: precio final y si habría tocado +6 % / −5 % (con las velas de 5 min)."""
    res = []
    for b in _read(BLOCKED):
        t0 = datetime.strptime(b["t"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - t0 < timedelta(hours=hours, minutes=10):
            continue
        try:
            d = _get({"symbols": b["symbol"] + "/USD", "timeframe": "5Min", "start": b["t"],
                      "end": (t0 + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 1000})
            bars = d["bars"][b["symbol"] + "/USD"]
        except Exception:  # noqa: BLE001
            continue
        out, pnl = "tiempo", None
        for x in bars:
            if x["l"] <= b["price"] * 0.95:
                out, pnl = "stop", -5.0; break
            if x["h"] >= b["price"] * 1.06:
                out, pnl = "objetivo", 6.0; break
        if pnl is None and bars:
            pnl = 100 * (bars[-1]["c"] / b["price"] - 1)
        if pnl is not None:
            res.append(dict(b, outcome=out, pct=round(pnl - 0.5, 2)))     # −0,5 % de comisiones ida y vuelta
    return res


# ------------------------------------------------------------------ revisión

def _stats(rows):
    n = len(rows); w = sum(1 for r in rows if r["pnl"] > 0)
    return "%d op · %d ganadas · %+.2f $" % (n, w, sum(r["pnl"] for r in rows))


def revision(write=True):
    L = ["# Revisión de lecciones — %s" % datetime.now().strftime("%Y-%m-%d"), ""]
    props = []
    t = _read(TRADES)
    L.append("## Cripto (%d operaciones, %s)" % (len(t), _stats(t) if t else "sin datos"))
    if t:
        try:
            import metrics
            L += ["", "Métricas (¿hay ventaja real?):", "    " + metrics.text(metrics.stats(t, 10000.0)).replace("\n", "\n    "), ""]
        except Exception as e:  # noqa: BLE001
            L.append("(métricas no disponibles: %s)" % e)
        for key, name in (("why", "motivo de salida"),):
            g = defaultdict(list)
            for r in t:
                g[r[key]].append(r)
            L.append("- Por %s: " % name + " · ".join("%s → %s" % (k, _stats(v)) for k, v in sorted(g.items())))
        g = defaultdict(list)
        for r in t:
            d = abs(r.get("drop", 0))
            g["caída <9 %" if d < 9 else "caída 9-15 %" if d < 15 else "caída ≥15 %"].append(r)
        L.append("- Por caída de entrada: " + " · ".join("%s → %s" % (k, _stats(v)) for k, v in sorted(g.items())))
        g = defaultdict(list)
        for r in t:
            g[("régimen " + ("bajista" if r["regime"] < 1 else "alcista")) if r.get("regime") else "régimen sin dato"].append(r)
        L.append("- Por régimen BTC: " + " · ".join("%s → %s" % (k, _stats(v)) for k, v in sorted(g.items())))
        fake = [r for r in t if r["why"] == "objetivo" and r["pnl"] < 0]
        if fake:
            L.append("- ⚠️ %d salidas «objetivo» con PÉRDIDA (%s): el bot vendió por un precio falso de una operación suelta."
                     % (len(fake), ", ".join("%s %s" % (r["symbol"], r["t"][:10]) for r in fake)))
            props.append("Comprobar que `confirm_exit` (bid real) está activo; revisar si siguen apareciendo.")
        bursts = defaultdict(list)
        for r in t:
            bursts[r["t"][:16]].append(r)
        big = {k: v for k, v in bursts.items() if len(v) >= 3}
        if big:
            L.append("- ⚠️ Compras en racha (misma caída de todo el mercado): " + " · ".join(
                "%s ×%d (%+.2f $)" % (k, len(v), sum(r["pnl"] for r in v)) for k, v in big.items()))
            props.append("Mantener `max_new_per_scan` (límite de compras nuevas por revisión) para no entrar en bloque.")
        timeout = [r for r in t if r["why"] == "tiempo"]
        if len(timeout) >= 5 and sum(r["pnl"] for r in timeout) < 0:
            props.append("%d salidas por tiempo suman %+.2f $: la mayoría son caídas que no rebotan. Valorar bajar `hold_minutes` o endurecer el filtro."
                         % (len(timeout), sum(r["pnl"] for r in timeout)))
    bl = resolve_blocked()
    if bl:
        good = [x for x in bl if x["pct"] > 0]
        L.append("- Filtro de régimen: %d señales bloqueadas con resultado conocido; habrían dado %+.1f %% de media (%d ganadoras)."
                 % (len(bl), sum(x["pct"] for x in bl) / len(bl), len(good)))
        if len(bl) >= 10 and sum(x["pct"] for x in bl) / len(bl) > 0.5:
            props.append("El filtro está bloqueando señales que habrían ganado de media: valorar relajarlo.")
        elif len(bl) >= 10:
            props.append("El filtro bloquea señales que habrían perdido de media: se queda.")
    else:
        L.append("- Filtro de régimen: aún sin señales bloqueadas con resultado.")
    r = regimen()
    if r:
        L.append("- BTC ahora: %.0f vs media200 %.0f (%+.1f %%)." % (r["price"], r["ma200"], 100 * (r["ratio"] - 1)))
    tt = _read(TREND_TRADES)
    L += ["", "## Tendencia (%d cambios registrados)" % len(tt)]
    for x in tt[-10:]:
        L.append("- %s %s %s a %.2f (%+.1f %% sobre la media200)" % (x["t"][:10], x["action"], x["symbol"], x["price"], x.get("vs_ma_pct", 0)))
    if len(tt) >= 6:
        whip = sum(1 for a, b in zip(tt, tt[1:]) if a["symbol"] == b["symbol"] and a["action"] != b["action"]
                   and (datetime.fromisoformat(b["t"]) - datetime.fromisoformat(a["t"])).days <= 10)
        if whip >= 3:
            props.append("Tendencia: %d vaivenes (compra y venta de la misma cosa en ≤10 días). Valorar exigir 2 cierres seguidos o una banda del ±1 % sobre la media." % whip)
    L += ["", "## Acciones", "- Ya aprende con `bot/learn.py` (informe y tablas por setup). Ver `python3 bot/learn.py semanal`.",
          "", "## Propuestas (no se aplican solas; decide el usuario)"]
    L += ["- " + p for p in props] or ["- Ninguna por ahora."]
    txt = "\n".join(L)
    if write:
        os.makedirs(ST, exist_ok=True)
        with open(os.path.join(ST, "lessons-%s.md" % datetime.now().strftime("%Y-%m-%d")), "w") as f:
            f.write(txt + "\n")
    return txt


if __name__ == "__main__":
    if sys.argv[1:] == ["regimen"]:
        print(regimen(ttl=0))
    else:
        print(revision())
