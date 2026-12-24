"""Estudio 2000 → hoy: cada tipo de inversión (comprar y mantener) frente a estrategias con reglas.
Datos diarios de Yahoo con dividendos reinvertidos (adjclose). Escribe un informe Markdown.
Educativo: resultados pasados, no es una recomendación personal de inversión."""
import datetime as dt
import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bot"))
import context as C  # noqa: E402

ASSETS = [  # (ticker, nombre, tipo)
    ("SPY", "S&P 500 (EE. UU.)", "Acciones"), ("QQQ", "Nasdaq-100 (tecnológicas EE. UU.)", "Acciones"),
    ("^IBEX", "IBEX 35 (España, sin dividendos)", "Acciones"), ("^STOXX50E", "Euro Stoxx 50 (sin dividendos)", "Acciones"),
    ("EFA", "Países desarrollados sin EE. UU.", "Acciones"), ("EEM", "Emergentes", "Acciones"),
    ("VNQ", "Inmobiliario cotizado (REIT)", "Inmobiliario"),
    ("SHY", "Bonos EE. UU. 1–3 años (casi liquidez)", "Bonos"), ("IEF", "Bonos EE. UU. 7–10 años", "Bonos"),
    ("TLT", "Bonos EE. UU. 20+ años", "Bonos"), ("AGG", "Bonos agregados EE. UU.", "Bonos"),
    ("GC=F", "Oro (futuro)", "Materias primas"), ("SI=F", "Plata (futuro)", "Materias primas"), ("DBC", "Materias primas (cesta)", "Materias primas"),
    ("CL=F", "Petróleo (futuro continuo)", "Materias primas"), ("BTC-USD", "Bitcoin", "Cripto"), ("ETH-USD", "Ethereum", "Cripto"),
]


def load(sym):
    p1 = 946684800
    p2 = int(time.time())
    d = json.loads(C.SCAN.yahoo_get("/v8/finance/chart/%s?period1=%d&period2=%d&interval=1d&events=div,split" % (
        sym.replace("^", "%5E").replace("=", "%3D"), p1, p2)))
    r = d["chart"]["result"][0]
    adj = r["indicators"].get("adjclose", [{}])[0].get("adjclose") or r["indicators"]["quote"][0]["close"]
    out = {}
    for t, c in zip(r["timestamp"], adj):
        if c and c > 0:
            out[dt.date.fromtimestamp(t).isoformat()] = c
    return out


# ------------------------------------------------------------------ métricas

def stats(curve):
    """curve: [(fecha, valor)] ordenada."""
    if len(curve) < 2:
        return None
    d0, v0 = curve[0]
    d1, v1 = curve[-1]
    yrs = (dt.date.fromisoformat(d1) - dt.date.fromisoformat(d0)).days / 365.25
    peak, mdd, mdd_date = v0, 0.0, d0
    for d, v in curve:
        peak = max(peak, v)
        dd = v / peak - 1
        if dd < mdd:
            mdd, mdd_date = dd, d
    years = {}
    for d, v in curve:
        years.setdefault(d[:4], []).append(v)
    yr, prev = {}, v0
    for y in sorted(years):
        yr[y] = years[y][-1] / prev - 1
        prev = years[y][-1]
    rets = [curve[i][1] / curve[i - 1][1] - 1 for i in range(1, len(curve))]
    m = sum(rets) / len(rets)
    vol = math.sqrt(sum((x - m) ** 2 for x in rets) / len(rets)) * math.sqrt(252)
    return {"from": d0, "to": d1, "mult": v1 / v0, "cagr": (v1 / v0) ** (1 / yrs) - 1 if yrs > 0 else 0,
            "mdd": mdd, "mdd_date": mdd_date, "vol": vol, "years": yr,
            "neg_years": sum(1 for x in yr.values() if x < 0), "worst": min(yr.values()), "best": max(yr.values())}


# ------------------------------------------------------------------ estrategias (diarias, sin mirar el futuro)

def common(series, start=None):
    days = sorted(set.intersection(*[set(s) for s in series]))
    return [d for d in days if not start or d >= start]


def buy_hold(px, start=None):
    days = sorted(d for d in px if not start or d >= start)
    return [(d, px[d] / px[days[0]]) for d in days]


def trend(px, cash, n=200, start=None):
    """Dentro si el cierre de AYER > media de n días; si no, en liquidez (SHY; antes de existir, 0 %)."""
    days = sorted(px)
    out, val, inside = [], 1.0, False
    for i, d in enumerate(days):
        if i > 0:
            prev = days[i - 1]
            r = px[d] / px[prev] - 1 if inside else ((cash[d] / cash[prev] - 1) if d in cash and prev in cash else 0.0)
            val *= 1 + r
        if i >= n:
            sma = sum(px[x] for x in days[i - n + 1:i + 1]) / n
            inside = px[d] > sma
        if not start or d >= start:
            out.append((d, val))
    if out:
        v0 = out[0][1]
        out = [(d, v / v0) for d, v in out]
    return out


def rebalanced(weights, series, start=None):
    """Cartera fija con rebalanceo mensual. weights: {sym: w}."""
    days = common([series[s] for s in weights], start)
    hold = {s: weights[s] / series[s][days[0]] for s in weights}
    out, month = [], days[0][:7]
    for d in days:
        val = sum(hold[s] * series[s][d] for s in weights)
        if d[:7] != month:
            month = d[:7]
            hold = {s: val * weights[s] / series[s][d] for s in weights}
        out.append((d, val))
    return out


def momentum(series, universe, cash, lookback=252, start=None):
    """Cada mes: el activo con mejor rentabilidad de 12 meses; si ninguno supera a la liquidez, liquidez."""
    days = common([series[s] for s in universe + [cash]], None)
    out, val, held, month = [], 1.0, cash, None
    for i, d in enumerate(days):
        if i > 0:
            val *= series[held][d] / series[held][days[i - 1]]
        if d[:7] != month and i >= lookback:
            month = d[:7]
            past = days[i - lookback]
            perf = {s: series[s][d] / series[s][past] - 1 for s in universe + [cash]}
            best = max(universe, key=lambda s: perf[s])
            held = best if perf[best] > perf[cash] else cash
        if (not start or d >= start) and i >= lookback:
            out.append((d, val))
    v0 = out[0][1]
    return [(d, v / v0) for d, v in out]


# ------------------------------------------------------------------ informe

def pct(x):
    return ("%+.1f %%" % (x * 100)).replace(".", ",")


def row(name, s):
    return "| %s | %s → %s | %s | ×%s | %s (%s) | %s | %d | %s | %s |" % (
        name, s["from"][:4], s["to"][:4], pct(s["cagr"]), ("%.1f" % s["mult"]).replace(".", ","),
        pct(s["mdd"]), s["mdd_date"][:7], pct(s["vol"])[1:], s["neg_years"], pct(s["worst"]), pct(s["best"]))


HEAD = ("| Inversión | Periodo | Rent. anual | Multiplica | Peor caída (cuándo) | Volatilidad | Años en negativo | Peor año | Mejor año |\n"
        "|---|---|---|---|---|---|---|---|---|")


def main(out_path):
    S = {}
    for sym, name, kind in ASSETS:
        try:
            S[sym] = load(sym)
        except Exception as e:  # noqa: BLE001
            print("fallo", sym, e)
        time.sleep(0.5)
    today = dt.date.today().isoformat()
    L = ["# Estudio de inversiones 2000 → %s" % today, "",
         "Datos diarios de Yahoo Finance con dividendos reinvertidos (salvo índices marcados «sin dividendos»), en dólares. "
         "Cada activo empieza el primer día con datos (2000 o su lanzamiento). Sin comisiones ni impuestos. "
         "**Son resultados pasados: no garantizan nada y no son una recomendación personal de inversión.**", "",
         "## 1. Comprar y mantener: cada tipo de inversión", "", HEAD]
    res = {}
    for sym, name, kind in ASSETS:
        if sym in S:
            st = stats(buy_hold(S[sym]))
            res[sym] = st
            L.append(row("%s · %s" % (name, kind), st))
    L += ["", "«Multiplica»: cuántas veces se multiplicó el dinero (×2 = lo duplicó). «Peor caída»: la mayor bajada desde un máximo.", ""]
    # estrategias
    L += ["## 2. Estrategias con reglas (como hace el bot, pero con datos diarios)", "", HEAD]
    strat = []
    strat.append(("S&P 500 comprar y mantener", buy_hold(S["SPY"])))
    strat.append(("S&P 500 con filtro de tendencia (media 200 días → liquidez)", trend(S["SPY"], S["SHY"])))
    strat.append(("Nasdaq-100 comprar y mantener", buy_hold(S["QQQ"])))
    strat.append(("Nasdaq-100 con filtro de tendencia", trend(S["QQQ"], S["SHY"])))
    strat.append(("60/40: 60 % S&P 500 + 40 % bonos 7–10 años", rebalanced({"SPY": .6, "IEF": .4}, S)))
    strat.append(("Cartera permanente: 25 % acciones/bonos largos/oro/liquidez", rebalanced({"SPY": .25, "TLT": .25, "GC=F": .25, "SHY": .25}, S)))
    strat.append(("Rotación por momentum (EE. UU./desarrollados/emergentes/bonos/oro)",
                  momentum(S, ["SPY", "EFA", "EEM", "TLT", "GC=F"], "SHY")))
    for name, curve in strat:
        L.append(row(name, stats(curve)))
    # comparación en el mismo periodo
    start = "2007-01-03"
    L += ["", "### Mismo periodo para todas (2007 → hoy), para comparar justo", "", HEAD]
    for name, curve in [("S&P 500 comprar y mantener", buy_hold(S["SPY"], start)),
                        ("S&P 500 + tendencia", trend(S["SPY"], S["SHY"], start=start)),
                        ("Nasdaq-100 comprar y mantener", buy_hold(S["QQQ"], start)),
                        ("Nasdaq-100 + tendencia", trend(S["QQQ"], S["SHY"], start=start)),
                        ("60/40", rebalanced({"SPY": .6, "IEF": .4}, S, start)),
                        ("Cartera permanente", rebalanced({"SPY": .25, "TLT": .25, "GC=F": .25, "SHY": .25}, S, start)),
                        ("Rotación por momentum", momentum(S, ["SPY", "EFA", "EEM", "TLT", "GC=F"], "SHY", start=start)),
                        ("Oro", buy_hold(S["GC=F"], start)), ("Bonos 7–10 años", buy_hold(S["IEF"], start))]:
        L.append(row(name, stats(curve)))
    # años
    L += ["", "## 3. Año a año (comprar y mantener)", ""]
    cols = ["SPY", "QQQ", "^IBEX", "EEM", "IEF", "TLT", "GC=F", "SI=F", "VNQ", "BTC-USD", "ETH-USD"]
    L.append("| Año | " + " | ".join(cols) + " |")
    L.append("|---" * (len(cols) + 1) + "|")
    years = sorted({y for s in cols if s in res for y in res[s]["years"]})
    for y in years:
        L.append("| %s | " % y + " | ".join(pct(res[s]["years"][y]) if s in res and y in res[s]["years"] else "—" for s in cols) + " |")
    L += ["", "## 4. Crisis", ""]
    for name, a, b in [("Burbuja puntocom", "2000-03-24", "2002-10-09"), ("Crisis financiera", "2007-10-09", "2009-03-09"),
                       ("COVID", "2020-02-19", "2020-03-23"), ("Inflación 2022", "2022-01-03", "2022-10-12"), ("Cripto 2021-22", "2021-11-08", "2022-11-21")]:
        parts = []
        for s in ["SPY", "QQQ", "IEF", "TLT", "GC=F", "SI=F", "BTC-USD"]:
            px = S.get(s, {})
            da = min((d for d in px if d >= a), default=None)
            db_ = max((d for d in px if d <= b), default=None)
            if da and db_ and da < db_:
                parts.append("%s %s" % (s, pct(px[db_] / px[da] - 1)))
        L.append("- **%s** (%s → %s): %s" % (name, a, b, " · ".join(parts)))
    with open(out_path, "w") as fh:
        fh.write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/estudio.md")
