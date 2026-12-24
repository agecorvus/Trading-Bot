"""Sim2: ¿ayudan filtro de régimen, salidas trailing/breakeven/ROI decreciente y protecciones (estilo freqtrade)?
Mismas velas y costes que sim.py. Reglas del bot: caída>=7 % en 1 h, +6 %/-5 %, 4 h, 10 % del capital, 8 huecos,
cooldown 240 min, máx. 2 compras por vela. Período con régimen disponible: 2025-06-20 -> 2026-12-03.
Parte A = hasta 2026-03-31 (se elige), parte B = desde 2026-04-01 (se comprueba)."""
import sys, os, json, bisect, itertools
sys.argv = [sys.argv[0], os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"), "/dev/null"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sim

DATA = sys.argv[1]
T_START = sim.ts("2025-06-20T00:00:00"); T_SPLIT = sim.ts("2026-04-01T00:00:00"); T_END = sim.ts("2026-12-03T00:00:00")
HOLD = 48          # velas de 5 min = 4 h
DROP = 0.07

def sma_ratio(D, W=57600):
    t, c = D[0], D[4]; out_t = []; out_r = []; s = 0.0
    for i in range(len(c)):
        s += c[i]
        if i >= W:
            s -= c[i - W]
        if i >= W - 1:
            out_t.append(t[i]); out_r.append(c[i] / (s / W))
    return out_t, out_r

def walk(sym, D, i, ex):
    """Entra en la apertura de i. ex = dict(S, T, BE_at, BE_lock, TR_at, TR, roi=[(min, pct)...])."""
    t, o, h, l, c, v = D; e = o[i]; k = sim.cost(sym)
    stop = e * (1 - ex["S"]); peak = e; end = min(len(c) - 1, i + HOLD)
    roi = ex.get("roi") or [(0, ex["T"])]
    for j in range(i, end + 1):
        age = (t[j] - t[i]) / 60
        if t[j] - t[i] > HOLD * 300 + 1:
            end = j; break
        tgt = e * (1 + [p for m, p in roi if m <= age][-1])
        if l[j] <= stop:
            px = min(stop, o[j]) if j > i else stop
            why = "stop" if stop <= e * (1 - ex["S"]) + 1e-12 else ("trailing" if stop > e * (1 + ex.get("BE_lock", 0.006)) + 1e-12 else "breakeven")
            return t[j], px / e * (1 - k) / (1 + k) - 1, why, j
        if h[j] >= tgt:
            px = max(tgt, o[j]) if j > i else tgt
            return t[j], px / e * (1 - k) / (1 + k) - 1, "objetivo", j
        peak = max(peak, h[j]); gain = peak / e - 1
        if ex.get("BE_at") and gain >= ex["BE_at"]:
            stop = max(stop, e * (1 + ex.get("BE_lock", 0.006)))
        if ex.get("TR_at") and gain >= ex["TR_at"]:
            stop = max(stop, peak * (1 - ex["TR"]))
    j = end
    return t[j], c[j] / e * (1 - k) / (1 + k) - 1, "tiempo", j

def trades_for(sym, D, sig, ex):
    out = []; nxt = 0; t = D[0]
    for x in sig:
        if x < nxt:
            continue
        r = walk(sym, D, x + 1, ex)
        if r:
            out.append((t[x + 1], r[0], r[1], r[2], sym, D[4][x] / D[4][x - 12] - 1)); nxt = r[3] + 1
    return out

def portfolio(trades, t0, t1, regime=None, prot=None, budget=10000.0, slots=8, pct=0.10, cooldown=240 * 60, per_scan=2):
    """regime: función t->ratio o None; prot: dict con reglas estilo freqtrade."""
    trades = sorted((x for x in trades if t0 <= x[0] < t1), key=lambda x: (x[0], x[5]))
    eq = budget; peak_eq = eq; open_ = []; log = []; closed = []; last_exit = {}; mdd = 0; per = {}
    for et, xt, ret, why, sym, ch in trades:
        for p in sorted([p for p in open_ if p[0] <= et]):
            open_.remove(p); eq += p[1] * p[2]; closed.append((p[0], p[2], p[3]))
            last_exit[p[3]] = p[0]; peak_eq = max(peak_eq, eq); mdd = max(mdd, (peak_eq - eq) / peak_eq)
        if len(open_) >= slots or any(p[3] == sym for p in open_):
            continue
        if et - last_exit.get(sym, -1e12) < cooldown:
            continue
        if per.get(et, 0) >= per_scan:
            continue
        if regime is not None:
            r = regime(et)
            if r is not None and r < 1.0:
                continue
        if prot:
            locked = False
            g = prot.get("guard")
            if g:
                recent = [x for x in closed if et - g["look"] <= x[0] <= et and x[1] < 0]
                if len(recent) >= g["n"] and et < max(x[0] for x in recent) + g["lock"]:
                    locked = True
            m = prot.get("dd")
            if m and not locked:
                rec = [x for x in closed if et - m["look"] <= x[0] <= et]
                cum = 0; pk = 0; ddv = 0
                for x in sorted(rec):
                    cum += x[1] * pct * 100; pk = max(pk, cum); ddv = max(ddv, pk - cum)    # en % del capital aprox.
                if ddv >= m["pct"] and et < rec[-1][0] + m["lock"]:
                    locked = True
            lp = prot.get("pair")
            if lp and not locked:
                rec = [x for x in closed if x[2] == sym and et - lp["look"] <= x[0] <= et]
                if len(rec) >= lp["n"] and sum(x[1] for x in rec) < 0 and et < rec[-1][0] + lp["lock"]:
                    locked = True
            if locked:
                continue
        per[et] = per.get(et, 0) + 1
        size = eq * pct
        open_.append((xt, size, ret, sym)); log.append((et, sym, ret, why))
    for p in sorted(open_):
        eq += p[1] * p[2]; peak_eq = max(peak_eq, eq); mdd = max(mdd, (peak_eq - eq) / peak_eq)
    n = len(log); w = sum(1 for x in log if x[2] > 0)
    why = {}
    for x in log:
        a = why.setdefault(x[3], [0, 0.0]); a[0] += 1; a[1] += x[2]
    return dict(n=n, pnl=round(eq - budget, 1), win=round(100 * w / n, 1) if n else 0, mdd=round(100 * mdd, 1),
                avg=round(100 * sum(x[2] for x in log) / n, 3) if n else 0,
                why={k: (v[0], round(100 * v[1] / v[0], 2)) for k, v in why.items()})

def main():
    syms = sorted(f[:-7] for f in os.listdir(DATA) if f.endswith(".csv.gz"))
    data = {}
    for s in syms:
        D = sim.load(s)
        if len(D[0]) >= 1000:
            data[s] = D
    bt, br = sma_ratio(data["BTC"])
    def regime(t):
        k = bisect.bisect_right(bt, t) - 1
        return br[k] if k >= 0 else None
    # señales (caída >= 7 % en 1 h) solo dentro del período
    sigs = {}
    for s, D in data.items():
        t = D[0]
        sigs[s] = [x for x in sim.signals_dip(D, DROP) if T_START - 3600 <= t[x] < T_END]
    base = dict(S=0.05, T=0.06)
    exits = {
        "fijas (actual)": base,
        "BE+trail 2/3/1.5": dict(base, BE_at=0.02, TR_at=0.03, TR=0.015),
        "trail 3/1.5": dict(base, TR_at=0.03, TR=0.015),
        "trail 2/1": dict(base, TR_at=0.02, TR=0.01),
        "roi 6→4→2.5": dict(base, roi=[(0, 0.06), (120, 0.04), (180, 0.025)]),
        "roi+BE+trail": dict(base, roi=[(0, 0.06), (120, 0.04), (180, 0.025)], BE_at=0.02, TR_at=0.03, TR=0.015),
        "roi+trail 2/1": dict(base, roi=[(0, 0.06), (120, 0.04), (180, 0.025)], TR_at=0.02, TR=0.01),
    }
    trades = {}
    for name, ex in exits.items():
        tr = []
        for s, D in data.items():
            tr += trades_for(s, D, sigs[s], ex)
        trades[name] = tr
    prots = {
        "sin": None,
        "guard 3/24h→4h": dict(guard=dict(n=3, look=86400, lock=4 * 3600)),
        "guard 3/24h→12h+dd": dict(guard=dict(n=3, look=86400, lock=12 * 3600), dd=dict(pct=3.0, look=2 * 86400, lock=24 * 3600)),
        "guard+dd+pair": dict(guard=dict(n=3, look=86400, lock=12 * 3600), dd=dict(pct=3.0, look=2 * 86400, lock=24 * 3600),
                              pair=dict(n=2, look=7 * 86400, lock=3 * 86400)),
    }
    rows = []
    for en, tr in trades.items():
        for rg in (False, True):
            for pn, pr in prots.items():
                a = portfolio(tr, T_START, T_SPLIT, regime if rg else None, pr)
                b = portfolio(tr, T_SPLIT, T_END, regime if rg else None, pr)
                rows.append(dict(exit=en, regime=rg, prot=pn, A=a, B=b))
    json.dump(rows, open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sim2.json"), "w"), indent=1)
    print("BTC ratio ahora: %.3f ; en %% del tiempo con ratio>=1 en el período: %.0f %%" % (
        br[-1], 100 * sum(1 for t, r in zip(bt, br) if T_START <= t < T_END and r >= 1) / max(1, sum(1 for t in bt if T_START <= t < T_END))))
    print("%-18s %-6s %-20s | A: pnl n win%% mdd | B: pnl n win%% mdd" % ("salidas", "regim", "protecciones"))
    for r in rows:
        a, b = r["A"], r["B"]
        print("%-18s %-6s %-20s | %8.1f %4d %5.1f %5.1f | %8.1f %4d %5.1f %5.1f" % (
            r["exit"], "sí" if r["regime"] else "no", r["prot"], a["pnl"], a["n"], a["win"], a["mdd"], b["pnl"], b["n"], b["win"], b["mdd"]))

if __name__ == "__main__":
    main()
