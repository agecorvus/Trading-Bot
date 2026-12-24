"""Simulación histórica del bot con sus mismas reglas, sobre velas reales de 5 min de Alpaca (SIP, gratis).

Reproduce: ruptura del rango de apertura de 15 min (primera vela que CIERRA por encima), entrada al cierre de esa
vela, stop en la mitad del rango (redondeado abajo al céntimo), objetivo 2R, ventanas y modo reducido, la MISMA
simulación Monte Carlo de trader-timemachine (60 días previos del propio valor, sin mirar el futuro), umbral de
probabilidad y VE > 0, tamaño por riesgo y tope por posición, 3 posiciones de sectores distintos, 3 operaciones/día,
límites diario/semanal y 3 pérdidas seguidas, interés compuesto diario, y las salidas de la fase 7 (stop a la
compra en +1R, setup roto, cierre a las 15:55).
NO reproduce (no hay histórico fiable gratis): bloqueos por noticias, resultados y datos macro, ni el spread.
Sesgo: usa la lista de valores de HOY (los que han sobrevivido), lo que suele embellecer el resultado.

  python3 bot/backtest.py --from 2021-12-01 --to 2026-12-02 [--replays 2000] [--all]
"""
import argparse
import array
import datetime as dt
import gzip
import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alpaca as A  # noqa: E402
import context as C  # noqa: E402

ROOT = A.ROOT
sys.path.insert(0, os.path.join(ROOT, "trader-timemachine"))
import timemachine as TM  # noqa: E402

NY = C.NY
CACHE = os.path.join(ROOT, "trader", "cache", "bt")
ROTO = 50          # «setup roto»: vender si la simulación da < ROTO % (0 = desactivada); --roto en la línea de órdenes
FEES = 0.02


# ------------------------------------------------------------------ datos

def fetch(client, sym, start, end):
    path = os.path.join(CACHE, "%s_%s_%s_v.json.gz" % (sym, start, end))
    if os.path.exists(path):
        with gzip.open(path, "rt") as fh:
            return json.load(fh)
    out, tok = [], None
    while True:
        p = {"symbols": sym, "timeframe": "5Min", "start": start + "T00:00:00Z", "end": end + "T23:59:00Z",
             "feed": "sip", "limit": 10000, "adjustment": "all"}
        if tok:
            p["page_token"] = tok
        r = client._req("GET", A.DATA_URL + "/v2/stocks/bars", p, timeout=60)
        out += [(b["t"], b["o"], b["h"], b["l"], b["c"], b.get("v", 0)) for b in (r.get("bars") or {}).get(sym, [])]
        tok = r.get("next_page_token")
        if not tok:
            break
        time.sleep(0.35)
    with gzip.open(path, "wt") as fh:
        json.dump(out, fh)
    return out


O, H, LO, CL = 0, 1, 2, 3
NB = TM.SESSION_BARS
RVOL_MIN = float(os.environ.get("RVOL_MIN", "0") or 0)   # study knob: 0 = off (live behaviour)


NAN = float("nan")


class Day:
    """78 velas (o,h,l,c) en un array de doubles: ~2,5 KB por sesión en vez de ~12 KB con tuplas."""
    __slots__ = ("a", "v")

    def __init__(self):
        self.a = array.array("d", [NAN]) * (NB * 4)
        self.v = array.array("d", [0.0]) * NB   # volume per 5-min bar

    def set(self, i, o, h, l, c):
        self.a[4 * i:4 * i + 4] = array.array("d", (o, h, l, c))

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[j] for j in range(*i.indices(NB))]
        v = self.a[4 * i]
        return None if v != v else (v, self.a[4 * i + 1], self.a[4 * i + 2], self.a[4 * i + 3])

    def full(self):
        return all(self.a[4 * i] == self.a[4 * i] for i in range(NB))


def sessions_of(raw):
    """-> {date: Day} solo sesión regular."""
    days = {}
    for t, o, h, l, c, vol in raw:
        u = dt.datetime.fromisoformat(t.replace("Z", "+00:00"))
        loc = u.astimezone(NY)
        mins = loc.hour * 60 + loc.minute - TM.OPEN_MIN
        if mins < 0 or mins >= NB * 5 or mins % 5:
            continue
        d = loc.date().isoformat()
        if d not in days:
            days[d] = Day()
        days[d].set(mins // 5, o, h, l, c)
        days[d].v[mins // 5] = vol
    return days


# ------------------------------------------------------------------ piezas

def rvol(days, day, k, n=20):
    """Relative volume of bar k: its volume / mean volume of the same slot over the previous n sessions (None if unknown)."""
    prev = [days[d].v[k] for d in sorted(days) if d < day][-n:]
    prev = [x for x in prev if x > 0]
    if len(prev) < 5 or days[day].v[k] <= 0:
        return None
    return days[day].v[k] / (sum(prev) / len(prev))


def pool_for(days, day, cache):
    """El pool de trader-timemachine (build_pool) con las sesiones completas de los 60 días naturales previos."""
    if day in cache:
        return cache[day]
    lo = (dt.date.fromisoformat(day) - dt.timedelta(days=60)).isoformat()
    sess = [days[d] for d in sorted(days) if lo <= d < day and days[d].full()]
    pool = None
    if len(sess) >= TM.MIN_SESSIONS:
        pool = [[] for _ in range(NB)]
        for D in sess:
            for i in range(1, NB):
                pc = D[i - 1][CL]
                pool[i].append((D[i][O] / pc, D[i][H] / pc, D[i][LO] / pc, D[i][CL] / pc))
    cache[day] = pool
    return pool


def mc(pool, entry, stop, target, k, last, replays):
    r = TM.simulate(pool, entry, stop, target, k, last, replays)
    pt, ps = r["p_target"], r["p_stop"]
    return (100.0 * pt / (pt + ps) if pt + ps else 0.0), r["avg_R"]


MC_CACHE = os.path.join(CACHE, "mc_cache.json")
_W = {}


def _init(start, to):
    os.nice(19)
    _W.update(start=start, to=to, sym=None)


def _job(args):
    sym, day, k, last, entry, stop, target, replays = args
    if _W["sym"] != sym:  # cada núcleo carga solo el valor que calcula
        _W.update(sym=sym, data=sessions_of(fetch(None, sym, _W["start"], _W["to"])), pools={})
    pools = _W["pools"]
    pool = pool_for(_W["data"], day, pools)
    if len(pools) > 3:  # memoria: solo el día en curso
        for d in list(pools)[:-2]:
            pools.pop(d)
    if not pool:
        return args, None
    return args, mc(pool, entry, stop, target, k, last, replays)


def mc_batch(start, to, jobs, replays, log):
    """Calcula en paralelo (2 núcleos, prioridad mínima) las probabilidades que faltan en la caché."""
    import multiprocessing as mp
    cache = {}
    if os.path.exists(MC_CACHE):
        with open(MC_CACHE) as fh:
            cache = json.load(fh)
    key = lambda j: "%s|%s|%d|%d|%.2f|%.2f|%.2f|%d" % j
    todo = [j for j in jobs if key(j) not in cache]
    log("  probabilidades: %d setups, %d ya calculados, %d por calcular" % (len(jobs), len(jobs) - len(todo), len(todo)))
    if todo:
        todo.sort(key=lambda j: (j[0], j[1]))
        t0 = time.time()
        # «spawn»: los procesos de cálculo arrancan limpios (sin copiar los datos del proceso principal)
        with mp.get_context("spawn").Pool(2, initializer=_init, initargs=(start, to)) as pool:
            for i, (j, r) in enumerate(pool.imap(_job, todo, chunksize=20)):
                cache[key(j)] = r
                if i % 500 == 499:
                    with open(MC_CACHE, "w") as fh:
                        json.dump(cache, fh)
                    log("    %d/%d (%.0f min, quedan ~%.0f min)" % (i + 1, len(todo), (time.time() - t0) / 60,
                                                                     (time.time() - t0) / (i + 1) * (len(todo) - i - 1) / 60))
        with open(MC_CACHE, "w") as fh:
            json.dump(cache, fh)
    return {key(j): cache[key(j)] for j in jobs}, key


def window_of(slot_end_min, settings):
    hm = "%02d:%02d" % divmod(slot_end_min, 60)
    for w in settings["schedule"]["windows"]:
        if w["from"] <= hm < w["to"]:
            return w
    return None


def limits(equity, k):
    e = float(equity)
    return {"budget": e, "cap": e * k["position_pct"] / 100, "risk": e * k["loss_per_trade_pct"] / 100,
            "day": e * k["daily_loss_pct"] / 100, "week": e * k["weekly_loss_pct"] / 100}


# ------------------------------------------------------------------ motor

def run(frm, to, replays=2000, take_all=False, log=print):
    with open(os.path.join(ROOT, "bot", "settings.json")) as fh:
        S = json.load(fh)
    with open(os.path.join(ROOT, "trader", "config.json")) as fh:
        Cfg = json.load(fh)
    K = S["compounding"]
    rr = float(Cfg["min_reward_risk"])
    flat = Cfg["flat_by"]
    first_in, last_in = Cfg["no_entries_before"], Cfg["no_entries_after"]
    need_n, need_r = S["min_target_first_pct"], S["schedule"]["reduced_mode"]["min_conditional_pct"]
    uni = [l.split("|") for l in open(os.path.join(ROOT, "trader", "universe.txt")).read().splitlines() if l]
    sector = {u[0]: u[2] for u in uni}
    client = A.Alpaca()
    start = (dt.date.fromisoformat(frm) - dt.timedelta(days=75)).isoformat()
    data = {}
    for i, sym in enumerate(sector):
        try:
            data[sym] = sessions_of(fetch(client, sym, start, to))
        except A.AlpacaError as e:
            log("  %s sin datos: %s" % (sym, e))
        log("  datos %d/%d %s: %d sesiones" % (i + 1, len(sector), sym, len(data.get(sym, {}))))
    alldays = sorted({d for v in data.values() for d in v if frm <= d <= to})
    day_setups, jobs = {}, []
    for day in alldays:
        end_min = TM.EARLY_MIN if day in TM.NYSE_EARLY_CLOSE else TM.CLOSE_MIN
        flat_min = min(int(flat[:2]) * 60 + int(flat[3:]), end_min - 5)
        last = (flat_min - TM.OPEN_MIN) // 5 - 1
        last_entry = min(int(last_in[:2]) * 60 + int(last_in[3:]), end_min - 30)
        lst = []
        for sym, days in data.items():
            D = days.get(day)
            if not D or None in (D[0], D[1], D[2]):
                continue
            oh = max(D[i][H] for i in range(3))
            ol = min(D[i][LO] for i in range(3))
            for k in range(3, last):
                b = D[k]
                if not b:
                    continue
                end = TM.OPEN_MIN + 5 * (k + 1)
                if end > last_entry:
                    break
                if b[CL] > oh:
                    rv = rvol(days, day, k)
                    if RVOL_MIN and (rv is None or rv < RVOL_MIN):
                        break      # first breakout lacks volume: no trade today in this name
                    stop = math.floor((oh + ol) / 2 * 100) / 100
                    w = window_of(end, S)
                    if stop < b[CL] and w and w["entries"] and end >= int(first_in[:2]) * 60 + int(first_in[3:]):
                        target = round(b[CL] + rr * (b[CL] - stop), 2)
                        lst.append((end, sym, k, b[CL], stop, target, oh, w["name"], last))
                        jobs.append((sym, day, k, last, b[CL], stop, target, replays))
                    break
        day_setups[day] = sorted(lst)
    probs, pkey = mc_batch(start, to, jobs, replays, log)
    pools = {s: {} for s in data}
    equity = 90.0
    trades, cands, curve = [], [], []
    pause_until = None
    week_pnl, week_id, streak = 0.0, None, 0
    t0 = time.time()
    for di, day in enumerate(alldays):
        wk = dt.date.fromisoformat(day).isocalendar()[:2]
        if wk != week_id:
            week_id, week_pnl = wk, 0.0
            if pause_until == "monday":
                pause_until = None
        L = limits(equity, K)
        early = day in TM.NYSE_EARLY_CLOSE
        end_min = TM.EARLY_MIN if early else TM.CLOSE_MIN
        flat_min = min(int(flat[:2]) * 60 + int(flat[3:]), end_min - 5)
        last = (flat_min - TM.OPEN_MIN) // 5 - 1
        last_entry = min(int(last_in[:2]) * 60 + int(last_in[3:]), end_min - 30)
        last = (min(int(flat[:2]) * 60 + int(flat[3:]), (TM.EARLY_MIN if day in TM.NYSE_EARLY_CLOSE else TM.CLOSE_MIN) - 5)
                - TM.OPEN_MIN) // 5 - 1
        open_pos, day_pnl, n_today = [], 0.0, 0
        stopped_day = pause_until is not None and (pause_until == "monday" or pause_until > day)
        if pause_until and pause_until != "monday" and pause_until <= day:
            pause_until, stopped_day = None, False
        events = []
        for end, sym, k, entry, stop, target, oh, wname, _ in day_setups[day]:
            r = probs.get(pkey((sym, day, k, last, entry, stop, target, replays)))
            if not r:
                continue
            cond, avg_r = r
            qty = min(int(L["risk"] // (entry - stop)), int(L["cap"] // entry))
            ev = avg_r * qty * (entry - stop) - FEES
            need = need_r if wname == "reduced" else need_n
            ok = take_all or (cond >= need and qty >= 1 and ev > 0)
            cands.append({"day": day, "sym": sym, "time": "%02d:%02d" % divmod(end, 60), "cond": cond, "ok": ok})
            events.append((end, sym, k, entry, stop, target, oh, qty, ok, cond))
        # 2) entradas y salidas en orden temporal, barra a barra
        for end, sym, k, entry, stop0, target, oh, qty, ok, cond in events:
            if not ok or stopped_day:
                continue
            open_pos = [p for p in open_pos if p["exit_slot"] >= k]
            if len(open_pos) >= S["max_open_positions"] or n_today >= Cfg["max_trades_per_day"]:
                continue
            if S.get("one_per_sector", True) and sector[sym] in {sector[p["sym"]] for p in open_pos}:
                continue
            if qty < 1:
                qty = 1 if take_all and entry <= L["cap"] else 0
                if qty < 1:
                    continue
            # recorrer el resto del día
            D = data[sym][day]
            stop, why, px, xs = stop0, "cierre", None, last
            r = entry - stop0
            for j in range(k + 1, last + 1):
                b = D[j]
                if not b:
                    continue
                if b[LO] <= stop:
                    px, why, xs = min(stop, b[O]), ("stop" if stop < entry else "stop a la compra"), j
                    break
                if b[H] >= target:
                    px, why, xs = max(target, b[O]), "objetivo", j
                    break
                if stop < entry and b[H] >= entry + r:
                    stop = entry
                if b[CL] < oh and j < last:
                    pool = pool_for(data[sym], day, pools[sym])
                    c2, _ = mc(pool, b[CL], stop, target, j, last, max(500, replays // 4))
                    if ROTO and c2 < ROTO:
                        px, why, xs = b[CL], "setup roto", j
                        break
            if px is None:
                lb = next(x for x in reversed(D[:last + 1]) if x)
                px, xs = lb[CL], last
            pnl = round((px - entry) * qty - FEES, 2)
            # los límites de pérdida del día se comprueban con lo ya cerrado antes de esta entrada
            closed_before = sum(p["pnl"] for p in open_pos if p["exit_slot"] < k)
            if day_pnl + closed_before <= -L["day"]:
                stopped_day = True
                continue
            pos = {"sym": sym, "exit_slot": xs, "pnl": pnl}
            open_pos.append(pos)
            n_today += 1
            day_pnl += pnl
            trades.append({"day": day, "sym": sym, "sector": sector[sym], "time": "%02d:%02d" % divmod(end, 60),
                           "window": window_of(end, S)["name"], "entry": entry, "stop": stop0, "target": target,
                           "qty": qty, "exit": round(px, 2), "why": why, "pnl": pnl, "cond": round(cond, 1),
                           "r": round((px - entry) / r, 2), "equity_before": round(equity, 2)})
            streak = streak + 1 if pnl < 0 else 0
        equity = round(equity + day_pnl, 2)
        week_pnl += day_pnl
        curve.append((day, equity))
        if day_pnl <= -L["day"] or streak >= S["max_consecutive_losses"]:
            pause_until = alldays[di + 1] if di + 1 < len(alldays) else None
            streak = 0 if streak >= S["max_consecutive_losses"] else streak
        if week_pnl <= -L["week"]:
            pause_until = "monday"
        if di % 50 == 0:
            log("  %s · %d operaciones · saldo %.2f $ · %.0f s" % (day, len(trades), equity, time.time() - t0))
    return {"from": frm, "to": to, "trades": trades, "cands": cands, "curve": curve, "equity": equity,
            "days": len(alldays), "symbols": len(data)}


# ------------------------------------------------------------------ informe

def spy(client, frm, to):
    r = client._req("GET", A.DATA_URL + "/v2/stocks/bars", {"symbols": "SPY", "timeframe": "1Day", "start": frm,
                                                            "end": to, "feed": "sip", "adjustment": "all", "limit": 10000})
    b = r["bars"]["SPY"]
    return (b[-1]["c"] / b[0]["o"] - 1) * 100


def summary(res, label):
    import learn
    tr = res["trades"]
    m = learn.metrics([t["pnl"] for t in tr])
    L = ["== %s (%s → %s, %d sesiones, %d valores) ==" % (label, res["from"], res["to"], res["days"], res["symbols"])]
    n_c = len(res["cands"])
    L.append("Setups vistos: %d · pasan el filtro: %d (%.1f %%)" % (n_c, sum(1 for c in res["cands"] if c["ok"]),
                                                                    100.0 * sum(1 for c in res["cands"] if c["ok"]) / n_c if n_c else 0))
    if not m:
        L.append("Ninguna operación.")
        return "\n".join(L)
    pf = "inf" if m["pf"] == float("inf") else "%.2f" % m["pf"]
    L.append("Operaciones %d (%.1f/semana) · aciertos %.0f %% · media +%.2f / %.2f $ · neto %+.2f $ · FB %s · caída máx. %.2f $"
             % (m["n"], m["n"] / max(1, res["days"] / 5), m["win_pct"], m["avg_win"], m["avg_loss"], m["net"], pf, m["max_dd"]))
    L.append("Saldo: 90,00 $ → %.2f $ (%+.1f %%)" % (res["equity"], (res["equity"] / 90 - 1) * 100))
    by = {}
    for t in tr:
        by.setdefault(t["why"], []).append(t["pnl"])
    L.append("Salidas: " + ", ".join("%s %d (%+.2f $)" % (k, len(v), sum(v)) for k, v in sorted(by.items())))
    yrs = {}
    for t in tr:
        yrs.setdefault(t["day"][:4], []).append(t["pnl"])
    if len(yrs) > 1:
        L.append("Por año: " + " · ".join("%s %d op. %+.2f $" % (y, len(v), sum(v)) for y, v in sorted(yrs.items())))
    cal = {}
    for t in tr:
        if t["why"] in ("objetivo", "stop"):
            b = int(t["cond"] // 10 * 10)
            cal.setdefault(b, []).append(t["why"] == "objetivo")
    if cal:
        L.append("Calibración (prevista → real objetivo antes que stop): " + " · ".join(
            "%d–%d %% → %.0f %% (%d)" % (b, b + 10, 100.0 * sum(v) / len(v), len(v)) for b, v in sorted(cal.items())))
    return "\n".join(L)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="frm", required=True)
    ap.add_argument("--to", required=True)
    ap.add_argument("--replays", type=int, default=2000)
    ap.add_argument("--all", action="store_true", help="comprar todos los setups (sin filtro de probabilidad)")
    ap.add_argument("--out")
    ap.add_argument("--roto", type=float, default=50, help="umbral de «setup roto» en %% (0 = sin esa salida)")
    a = ap.parse_args()
    ROTO = a.roto
    res = run(a.frm, a.to, a.replays, a.all)
    if a.out:
        with open(a.out, "w") as fh:
            json.dump(res, fh)
    print(summary(res, "TODOS LOS SETUPS" if a.all else "BOT"))
    try:
        print("SPY comprar y mantener: %+.1f %%" % spy(A.Alpaca(), a.frm, a.to))
    except Exception as e:  # noqa: BLE001
        print("SPY: n/d (%s)" % e)
