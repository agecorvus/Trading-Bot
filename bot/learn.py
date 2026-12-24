"""FASE 9: registro de TODOS los setups, qué habría pasado, rentabilidad, tablas y calibración.

  python3 bot/learn.py resolve [--day YYYY-MM-DD]   # calcula el resultado de los setups pendientes
  python3 bot/learn.py informe | tablas | diario [--day D] | semanal
"""
import datetime as dt
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import context as C  # noqa: E402
import db  # noqa: E402
import proposals as P  # noqa: E402
import schedule as S  # noqa: E402

NY, UTC = C.NY, C.UTC
WD = {"Mon": "lunes", "Tue": "martes", "Wed": "miércoles", "Thu": "jueves", "Fri": "viernes"}


# ------------------------------------------------------------------ registro

def hypothetical_plan(price, or_high, or_low, rr):
    """El mismo plan que usa el bot (stop en la mitad del rango, objetivo rr·R) para setups descartados antes."""
    stop = math.floor((or_high + or_low) / 2 * 100) / 100
    if stop >= price:
        return None
    return round(price, 2), stop, round(price + rr * (price - stop), 2)


def record(h, now, window, mode, decision, reason, data=None, pid=None, config=None):
    data = data or {}
    plan = data.get("plan")
    if plan:
        e, s, t = plan["entry"], plan["stop"], plan["target"]
        flat = plan.get("flat_by")
    else:
        hp = hypothetical_plan(h["price"], h["or_high"], h["or_low"], float((config or {}).get("min_reward_risk", 2)))
        e, s, t = hp if hp else (h["price"], None, None)
        flat = (config or {}).get("flat_by", "15:55")
    try:
        sector = C.sector_of(h["symbol"])[0]
    except Exception:  # noqa: BLE001
        sector = ""
    return db.insert_candidate({
        "created_utc": db.now_utc(), "day": now.date().isoformat(), "time_ny": now.strftime("%H:%M"),
        "weekday": now.strftime("%a"), "window": window, "mode": mode, "symbol": h["symbol"], "sector": sector,
        "setup": "orb", "trigger_at": h.get("at"), "price": h["price"], "or_high": h["or_high"], "or_low": h["or_low"],
        "entry": e, "stop": s, "target": t, "cond_pct": data.get("cond"), "p_target": data.get("p_target"),
        "p_stop": data.get("p_stop"), "decision": decision, "reason": (reason or "")[:200], "proposal_id": pid,
        "flat_by": flat or "15:55", "resolved": 0 if s else 1, "outcome": None if s else "sin plan"})


# ------------------------------------------------------------------ qué habría pasado

def walk(bars, start_ts, end_ts, entry, stop, target):
    """bars: [(t_inicio, o, h, l, c)] de 5 min. Desde la vela que empieza en start_ts hasta la que termina en end_ts.
    Si una vela toca stop y objetivo, cuenta el stop (conservador). -> (outcome, exit_price, t)."""
    last = None
    for t, o, hi, lo, c in bars:
        if t < start_ts or t + 300 > end_ts or None in (hi, lo, c):
            continue
        if lo <= stop:
            return "stop", stop, t
        if hi >= target:
            return "objetivo", target, t
        last = (c, t)
    if last is None:
        return None, None, None
    return "ninguno", last[0], last[1]


def bars_for(sym, rng="5d"):
    ser = C.SCAN.parse_chart(C.SCAN.yahoo_get(C.SCAN.chart_path(sym, rng, "5m")))
    return list(zip(ser["t"], ser["o"] or [None] * len(ser["t"]), ser["h"], ser["l"], ser["c"]))


def resolve(now=None):
    """Resuelve los setups con plan cuyo día ya pasó de su flat_by. -> nº resueltos."""
    now = now or dt.datetime.now(NY)
    pend = db.rows("SELECT * FROM candidates WHERE resolved=0")
    cache, n = {}, 0
    for r in pend:
        day = dt.date.fromisoformat(r["day"])
        end = dt.datetime.combine(day, dt.time.fromisoformat(r["flat_by"]), NY)
        if now < end:
            continue
        if (now.date() - day).days > 50:
            db.rows("UPDATE candidates SET resolved=1, outcome='sin datos' WHERE id=?", (r["id"],))
            continue
        if r["symbol"] not in cache:
            try:
                cache[r["symbol"]] = bars_for(r["symbol"], "5d" if (now.date() - day).days < 5 else "1mo")
            except Exception:  # noqa: BLE001
                cache[r["symbol"]] = None
        bars = cache[r["symbol"]]
        if not bars:
            continue
        start = dt.datetime.combine(day, dt.time.fromisoformat(r["time_ny"]), NY).timestamp()
        out, px, t = walk(bars, start, end.timestamp(), r["entry"], r["stop"], r["target"])
        if not out:
            continue
        rm = round((px - r["entry"]) / (r["entry"] - r["stop"]), 3)
        with db.conn() as c:
            c.execute("UPDATE candidates SET outcome=?, exit_price=?, exit_time=?, r_mult=?, resolved=1 WHERE id=?",
                      (out, px, dt.datetime.fromtimestamp(t, NY).strftime("%H:%M"), rm, r["id"]))
        n += 1
    return n


# ------------------------------------------------------------------ métricas

def metrics(pnls):
    n = len(pnls)
    if not n:
        return None
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x <= 0]
    peak = cum = dd = 0.0
    for x in pnls:
        cum += x
        peak = max(peak, cum)
        dd = min(dd, cum - peak)
    gl = -sum(losses)
    return {"n": n, "win_pct": 100.0 * len(wins) / n, "avg_win": sum(wins) / len(wins) if wins else 0.0,
            "avg_loss": sum(losses) / len(losses) if losses else 0.0, "net": sum(pnls),
            "pf": (sum(wins) / gl) if gl > 0 else (float("inf") if wins else 0.0), "max_dd": dd}


def real_trades(since=None):
    q = "SELECT * FROM proposals WHERE mode!='test' AND pnl_usd IS NOT NULL"
    args = ()
    if since:
        q += " AND created_ny >= ?"
        args = (since,)
    return db.rows(q + " ORDER BY exit_utc", args)


def hypo(since=None, until=None):
    q = "SELECT * FROM candidates WHERE mode!='test' AND r_mult IS NOT NULL"
    args = []
    if since:
        q += " AND day >= ?"
        args.append(since)
    if until:
        q += " AND day <= ?"
        args.append(until)
    return db.rows(q + " ORDER BY day, time_ny", args)


def risk_usd():
    _, c = S.load_settings()
    return float(c["max_loss_per_trade_usd"])


def spy_change(since_day):
    """% de SPY desde el cierre anterior a since_day hasta el último cierre (Yahoo diario)."""
    ser = C.SCAN.parse_chart(C.SCAN.yahoo_get(C.SCAN.chart_path("SPY", "6mo", "1d")))
    pts = [(dt.datetime.fromtimestamp(t, NY).date(), c) for t, c in zip(ser["t"], ser["c"]) if c]
    before = [c for d, c in pts if d < since_day]
    if not before or not pts:
        return None
    return (pts[-1][1] / before[-1] - 1) * 100


def fmt_m(m, rate):
    if not m:
        return "sin operaciones cerradas"
    pf = "∞" if m["pf"] == float("inf") else ("%.2f" % m["pf"]).replace(".", ",")
    return ("%d operaciones · aciertos %d %% · ganancia media %s $ · pérdida media %s $\n"
            "Neto %s $ (%s €) · factor de beneficio %s · máxima caída %s $") % (
        m["n"], round(m["win_pct"]), P.signed(round(m["avg_win"], 2)), P.signed(round(m["avg_loss"], 2)),
        P.signed(round(m["net"], 2)), P.signed(round(m["net"] / rate, 2)), pf, P.signed(round(m["max_dd"], 2)))


def calibration(rows):
    """Por tramos de probabilidad prevista: prevista media vs. real (objetivo antes que stop)."""
    out = []
    for lo in range(0, 100, 20):
        b = [r for r in rows if r["cond_pct"] is not None and lo <= r["cond_pct"] < lo + 20 and r["outcome"] in ("objetivo", "stop")]
        if b:
            pred = sum(r["cond_pct"] for r in b) / len(b)
            real = 100.0 * sum(1 for r in b if r["outcome"] == "objetivo") / len(b)
            out.append((lo, lo + 20, len(b), pred, real))
    return out


def table(rows, key, label, risk):
    groups = {}
    for r in rows:
        groups.setdefault(key(r), []).append(r)
    L = ["%s:" % label]
    for k in sorted(groups, key=lambda x: str(x)):
        g = groups[k]
        hit = sum(1 for r in g if r["r_mult"] > 0)
        avg_r = sum(r["r_mult"] for r in g) / len(g)
        L.append("  %s · %d · aciertos %d %% · %sR medio · %s $" % (
            k, len(g), round(100 * hit / len(g)), P.signed(round(avg_r, 2)), P.signed(round(avg_r * risk * len(g), 2))))
    return L


# ------------------------------------------------------------------ textos

def informe(client=None):
    rate = P.eur_rate()
    tr = real_trades()
    m = metrics([r["pnl_usd"] for r in tr])
    H = hypo()
    risk = risk_usd()
    L = ["📈 INFORME — %s" % P.header(client.mode if client else "paper"), "Operaciones reales: " + fmt_m(m, rate)]
    if tr:
        first = dt.date.fromisoformat(tr[0]["created_ny"][:10])
        try:
            spy = spy_change(first)
        except Exception:  # noqa: BLE001
            spy = None
        if spy is not None:
            _, c = S.load_settings()
            L.append("Comprar y mantener SPY desde %s: %s %% (≈ %s $ con %s $)" % (
                first.isoformat(), P.signed(round(spy, 2)), P.signed(round(float(c["budget"]) * spy / 100, 2)), P.money(c["budget"])))
    if H:
        hm = metrics([r["r_mult"] * risk - 0.02 for r in H])
        L.append("Si hubiera comprado TODOS los setups (%d, a %s $ de riesgo): neto %s $ · aciertos %d %%" % (
            hm["n"], P.money(risk), P.signed(round(hm["net"], 2)), round(hm["win_pct"])))
        bought = [r for r in H if r["decision"] == "propuesta"]
        skipped = [r for r in H if r["decision"] != "propuesta"]
        if bought and skipped:
            L.append("  Los que el bot eligió: %sR medio · los que descartó: %sR medio" % (
                P.signed(round(sum(r["r_mult"] for r in bought) / len(bought), 2)),
                P.signed(round(sum(r["r_mult"] for r in skipped) / len(skipped), 2))))
    cal = calibration(H)
    if cal:
        L.append("Calibración (¿se cumplen las probabilidades?):")
        for lo, hi, n, pred, real in cal:
            L.append("  prevista %d–%d %% (media %d %%) → real %d %% en %d casos" % (lo, hi, round(pred), round(real), n))
    else:
        L.append("Calibración: aún sin datos.")
    if not tr and not H:
        L.append("Aún no hay datos: se llenará con cada día de mercado.")
    return "\n".join(L)


def tablas():
    H = hypo()
    if not H:
        return "📊 TABLAS: aún sin setups resueltos."
    risk = risk_usd()
    L = ["📊 RENTABILIDAD POR GRUPOS (todos los setups, %s $ de riesgo cada uno)" % P.money(risk)]
    L += table(H, lambda r: "%s:00" % r["time_ny"][:2], "Franja horaria (NY)", risk)
    L += table(H, lambda r: r["window"] or "?", "Ventana", risk)
    L += table(H, lambda r: WD.get(r["weekday"], r["weekday"]), "Día de la semana", risk)
    L += table(H, lambda r: r["setup"], "Setup", risk)
    top = sorted({r["symbol"] for r in H}, key=lambda s: -sum(1 for r in H if r["symbol"] == s))[:12]
    L += table([r for r in H if r["symbol"] in top], lambda r: r["symbol"], "Valor (los 12 más frecuentes)", risk)
    return "\n".join(L)


def diario(day=None, client=None):
    day = day or dt.datetime.now(NY).date()
    d = day.isoformat()
    rate = P.eur_rate()
    tr = [r for r in real_trades() if (r["created_ny"] or "").startswith(d)]
    H = hypo(d, d)
    allc = db.rows("SELECT * FROM candidates WHERE mode!='test' AND day=?", (d,))
    L = ["🌙 RESUMEN DEL DÍA %s — %s" % (d, P.header(client.mode if client else "paper"))]
    if tr:
        for r in tr:
            L.append("%s: compra %s $ → venta %s $ (%s) = %s $" % (r["symbol"], P.money(r["fill_price"]), P.money(r["exit_price"]),
                                                                 r["exit_reason"], P.signed(r["pnl_usd"])))
        net = sum(r["pnl_usd"] for r in tr)
        L.append("Neto del día: %s $ (%s €)" % (P.signed(round(net, 2)), P.signed(round(net / rate, 2))))
    else:
        L.append("Hoy no se ha operado.")
    L.append("Setups vistos: %d · comprados/propuestos: %d" % (len(allc), sum(1 for r in allc if r["decision"] == "propuesta")))
    if H:
        risk = risk_usd()
        tot = sum(r["r_mult"] * risk - 0.02 for r in H)
        L.append("Si hubiera comprado todos (%d): %s $" % (len(H), P.signed(round(tot, 2))))
        reasons = {}
        for r in allc:
            if r["decision"] != "propuesta":
                k = (r["reason"] or "").split(" ")[0]
                reasons[k] = reasons.get(k, 0) + 1
        if reasons:
            L.append("Motivos de descarte: " + ", ".join("%s %d" % kv for kv in sorted(reasons.items(), key=lambda x: -x[1])[:4]))
    if client:
        try:
            acc = client.account()
            L.append("Saldo: %s $" % P.money(float(acc["equity"])))
        except Exception:  # noqa: BLE001
            pass
    return "\n".join(L)


def semanal(client=None):
    today = dt.datetime.now(NY).date()
    mon = today - dt.timedelta(days=today.weekday())
    rate = P.eur_rate()
    tr = real_trades(mon.isoformat())
    H = hypo(mon.isoformat())
    L = ["🗓 RESUMEN SEMANAL desde %s — %s" % (mon.isoformat(), P.header(client.mode if client else "paper")),
         "Operaciones reales: " + fmt_m(metrics([r["pnl_usd"] for r in tr]), rate)]
    if H:
        risk = risk_usd()
        L.append("Todos los setups de la semana (%d): %s $" % (len(H), P.signed(round(sum(r["r_mult"] * risk - 0.02 for r in H), 2))))
    try:
        spy = spy_change(mon)
        if spy is not None:
            L.append("SPY en la semana: %s %%" % P.signed(round(spy, 2)))
    except Exception:  # noqa: BLE001
        pass
    L += ["", informe(client), "", tablas()]
    return "\n".join(L)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["resolve", "informe", "tablas", "diario", "semanal"])
    ap.add_argument("--day")
    a = ap.parse_args()
    if a.cmd == "resolve":
        print("resueltos:", resolve())
    elif a.cmd == "diario":
        print(diario(dt.date.fromisoformat(a.day) if a.day else None))
    else:
        print({"informe": informe, "tablas": tablas, "semanal": semanal}[a.cmd]())
