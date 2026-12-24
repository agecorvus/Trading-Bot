"""Simulación cripto (fase 1). Velas de 5 min de Alpaca, comisiones y deslizamiento incluidos.
Paso 1: por moneda y por combinación de parámetros, lista de operaciones posibles.
Paso 2: cartera de 90 $, hasta 3 posiciones de monedas distintas al 30 % del capital,
        con tope de pérdida total de 45 $ (se para al llegar).
Elige los parámetros en la parte A (dic-2024 → mar-2026) y los comprueba en la parte B (abr → dic-2026)."""
import gzip, os, sys, json, itertools, math
from array import array
from datetime import datetime, timezone

DATA = sys.argv[1]
SPLIT = "2026-04-01"
FEE = 0.0025                      # comisión taker de Alpaca cripto, por lado (nivel 1)
MAJOR = set("BTC ETH SOL XRP DOGE LTC BCH ADA AVAX LINK".split())
SPREAD = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "spreads.json")))
def cost(sym):                    # comisión + medio diferencial MEDIDO en Alpaca + 0,05 % de deslizamiento, por lado
    return FEE + SPREAD.get(sym, 1.0) / 200 + 0.0005

def ts(s):
    return int(datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp())

def load(sym):
    t, o, h, l, c, v = (array("d") for _ in range(6))
    with gzip.open(os.path.join(DATA, sym + ".csv.gz"), "rt") as f:
        for line in f:
            p = line.split(",")
            if len(p) < 6: continue
            t.append(ts(p[0])); o.append(float(p[1])); h.append(float(p[2])); l.append(float(p[3])); c.append(float(p[4])); v.append(float(p[5]))
    return t, o, h, l, c, v

def atr(h, l, c, n):
    out = array("d", [0.0]) * len(c); a = 0.0
    for i in range(1, len(c)):
        tr = max(h[i] - l[i], abs(h[i] - c[i-1]), abs(l[i] - c[i-1]))
        a = tr if i == 1 else a + (tr - a) / n
        out[i] = a
    return out

def walk(sym, t, o, h, l, c, i, stop, target, hold):
    """Entra en la apertura de la vela i. Devuelve (t_salida, rendimiento neto, motivo, i_salida)."""
    e = o[i]
    if stop >= e or target <= e: return None
    k = cost(sym); end = min(len(c) - 1, i + hold)
    for j in range(i, end + 1):
        if t[j] - t[i] > hold * 300 + 1: end = j; break   # límite de tiempo real (huecos sin velas)
        if l[j] <= stop:
            px = min(stop, o[j]) if j > i else stop
            return t[j], px / e * (1 - k) / (1 + k) - 1, "stop", j
        if h[j] >= target:
            px = max(target, o[j]) if j > i else target
            return t[j], px / e * (1 - k) / (1 + k) - 1, "objetivo", j
    j = end
    return t[j], c[j] / e * (1 - k) / (1 + k) - 1, "tiempo", j

from collections import deque
def rollmax(h, N):
    out = array("d", [0.0]) * len(h); q = deque()
    for i in range(len(h)):
        out[i] = h[q[0]] if q else 0.0          # máximo de las N velas ANTERIORES a i
        while q and h[q[-1]] <= h[i]: q.pop()
        q.append(i)
        if q[0] <= i - N: q.popleft()
    return out

def signals_breakout(D, A, N, V):
    t, o, h, l, c, v = D; n = len(c); mx = rollmax(h, N)
    ema = c[0]; alpha = 2 / 289; vsum = sum(v[:288]); out = []
    for x in range(n - 1):
        ema += alpha * (c[x] - ema)
        if x >= 288:
            vsum += v[x] - v[x - 288]
            if c[x] > mx[x] > 0 and v[x] > V * vsum / 288 and c[x] > ema and A[x] > 0: out.append(x)
    return out

def signals_dip(D, Dp):
    t, o, h, l, c, v = D
    return [x for x in range(12, len(c) - 1) if t[x] - t[x - 12] <= 3700 and c[x] <= c[x - 12] * (1 - Dp)]

def run(sym, D, sig, plan, H):
    t, o, h, l, c, v = D; out = []; nxt = 0
    for x in sig:
        if x < nxt: continue
        stop, tgt = plan(x)
        r = walk(sym, t, o, h, l, c, x + 1, stop, tgt, H)
        if r: out.append((t[x + 1], r[0], r[1], r[2], sym)); nxt = r[3] + 1
    return out

GRID_B = [dict(N=N, V=V, K=K, R=R, H=H) for N, V, K, R, H in itertools.product((12, 48, 144), (2, 4), (1.5, 3), (1.5, 3), (48, 288))]
GRID_D = [dict(D=D, S=S, T=T, H=H) for D, S, T, H in itertools.product((0.03, 0.04, 0.07, 0.10), (0.03, 0.05, 0.08), (0.02, 0.03, 0.06), (6, 12, 48))]

def portfolio(trades, t0, t1, budget=90.0, slots=3, pct=0.333, maxloss=90.0):
    trades = sorted(x for x in trades if t0 <= x[0] < t1)
    eq = budget; open_ = []; log = []; peak = eq; mdd = 0; stopped = None
    for et, xt, ret, why, sym in trades:
        for p in [p for p in open_ if p[0] <= et]:
            eq += p[1] * p[2]; open_.remove(p)
            peak = max(peak, eq); mdd = max(mdd, (peak - eq) / peak)
            if budget - eq >= maxloss and not stopped: stopped = p[0]
        if stopped: break
        if len(open_) >= slots or any(p[3] == sym for p in open_): continue
        size = eq * pct
        open_.append((xt, size, ret, sym)); log.append((et, xt, sym, size, ret, why))
    for p in sorted(open_):
        eq += p[1] * p[2]; peak = max(peak, eq); mdd = max(mdd, (peak - eq) / peak)
    wins = [x for x in log if x[4] > 0]
    return dict(n=len(log), eq=round(eq, 2), pnl=round(eq - budget, 2), win=round(100 * len(wins) / len(log), 1) if log else 0,
                mdd=round(100 * mdd, 1), stopped=stopped, avg=round(100 * sum(x[4] for x in log) / len(log), 3) if log else 0), log

if __name__ == "__main__":
    syms = sorted(f[:-7] for f in os.listdir(DATA) if f.endswith(".csv.gz"))
    tsplit = ts(SPLIT + "T00:00:00"); T0 = ts("2024-12-01T00:00:00"); T1 = ts("2026-12-03T00:00:00")
    allB = [[] for _ in GRID_B]; allD = [[] for _ in GRID_D]; cover = {}; bh = {}
    for s in syms:
        D = load(s)
        if len(D[0]) < 1000: cover[s] = len(D[0]); continue
        cover[s] = len(D[0]); bh[s] = (D[4][-1] / D[1][0] - 1, D[0][0])
        A = atr(D[2], D[3], D[4], 48); o = D[1]
        sigB = {(N, V): signals_breakout(D, A, N, V) for N in (12, 48, 144) for V in (2, 4)}
        sigD = {Dp: signals_dip(D, Dp) for Dp in (0.03, 0.04, 0.07, 0.10)}
        for g, P in enumerate(GRID_B):
            K, R = P["K"], P["R"]
            def plan(x, K=K, R=R):
                e = o[x + 1]; st = e - K * A[x]; return st, e + R * (e - st)
            allB[g] += run(s, D, sigB[(P["N"], P["V"])], plan, P["H"])
        for g, P in enumerate(GRID_D):
            S, T = P["S"], P["T"]
            allD[g] += run(s, D, sigD[P["D"]], lambda x, S=S, T=T: (o[x + 1] * (1 - S), o[x + 1] * (1 + T)), P["H"])
        del D; print("  ", s, cover[s], file=sys.stderr, flush=True)
    res = []
    for name, grid, alls in (("rotura", GRID_B, allB), ("rebote", GRID_D, allD)):
        for P, tr in zip(grid, alls):
            a, _ = portfolio(tr, T0, tsplit); b, _ = portfolio(tr, tsplit, T1); f, _ = portfolio(tr, T0, T1)
            res.append(dict(estrategia=name, params=P, A=a, B=b, total=f, ntr=len(tr)))
    json.dump(dict(cover=cover, bh=bh, res=res), open(sys.argv[2], "w"), default=str)
    best = sorted(res, key=lambda r: r["A"]["pnl"], reverse=True)[:8]
    for r in best: print(r["estrategia"], r["params"], "A", r["A"], "B", r["B"])
    # guardar la lista de operaciones de la mejor de cada estrategia (elegida solo con la parte A)
    for name, grid, alls in (("rotura", GRID_B, allB), ("rebote", GRID_D, allD)):
        k = max(range(len(grid)), key=lambda g: portfolio(alls[g], T0, tsplit)[0]["pnl"])
        _, log = portfolio(alls[k], T0, T1)
        with open(sys.argv[2] + "." + name + ".csv", "w") as f:
            f.write("entrada_utc,salida_utc,moneda,tamano_usd,rend_neto_pct,motivo\n")
            for et, xt, s, size, ret, why in log:
                f.write("%s,%s,%s,%.2f,%.3f,%s\n" % (datetime.fromtimestamp(et, timezone.utc).isoformat(), datetime.fromtimestamp(xt, timezone.utc).isoformat(), s, size, 100 * ret, why))
