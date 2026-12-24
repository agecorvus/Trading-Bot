"""freqtrade-style protections (StoplossGuard, MaxDrawdown, LowProfitPairs) for the crypto bot.

Stateless: always computed from the trade journal (crypto_trades.jsonl), so they survive restarts and are easy to test.
Each rule returns a lock (global or for one coin) with its end time and reason. It only decides whether we may BUY;
sells are never blocked.

Config (bot/crypto.json -> "protections"):
  guard: {n, lookback_min, lock_min}        n losing trades inside the window -> global lock
  drawdown: {pct, lookback_min, lock_min}   cumulative loss (% of capital) inside the window -> global lock
  pair: {n, lookback_min, lock_min}         n trades of one coin with a negative sum -> lock for that coin
"""
import json
import time
from datetime import datetime

DEFAULT = {
    "enabled": True,
    "guard": {"n": 3, "lookback_min": 1440, "lock_min": 240},
    "drawdown": {"pct": 3.0, "lookback_min": 2880, "lock_min": 1440},
    "pair": {"n": 2, "lookback_min": 10080, "lock_min": 4320},
}


def _t(rec):
    try:
        return datetime.fromisoformat(rec["exit_t"]).timestamp()
    except Exception:  # noqa: BLE001
        return None


def read_trades(path):
    out = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                t = _t(r)
                if t is not None and "pnl" in r:
                    out.append((t, r))
    except OSError:
        pass
    return sorted(out, key=lambda x: x[0])


def check(trades, capital, conf=None, now=None):
    """trades: lista (t_salida, registro) ordenada. Devuelve (bloqueo_global|None, {moneda: bloqueo}).
    Un bloqueo es {"until": ts, "why": texto}."""
    cf = dict(DEFAULT)
    cf.update(conf or {})
    if not cf.get("enabled", True):
        return None, {}
    now = time.time() if now is None else now
    glob = None
    pairs = {}

    def lock_global(until, why):
        nonlocal glob
        if until > now and (glob is None or until > glob["until"]):
            glob = {"until": until, "why": why}

    g = cf.get("guard")
    if g:
        rec = [(t, r) for t, r in trades if now - g["lookback_min"] * 60 <= t <= now and r["pnl"] < 0]
        if len(rec) >= g["n"]:
            lock_global(rec[-1][0] + g["lock_min"] * 60,
                        "%d pérdidas en %d h (StoplossGuard)" % (len(rec), g["lookback_min"] // 60))
    d = cf.get("drawdown")
    if d and capital > 0:
        rec = [(t, r) for t, r in trades if now - d["lookback_min"] * 60 <= t <= now]
        cum = peak = worst = 0.0
        for _, r in rec:
            cum += r["pnl"]
            peak = max(peak, cum)
            worst = max(worst, peak - cum)
        if rec and 100 * worst / capital >= d["pct"]:
            lock_global(rec[-1][0] + d["lock_min"] * 60,
                        "caída de %.1f %% del capital en %d h (MaxDrawdown)" % (100 * worst / capital, d["lookback_min"] // 60))
    p = cf.get("pair")
    if p:
        by = {}
        for t, r in trades:
            if now - p["lookback_min"] * 60 <= t <= now:
                by.setdefault(r.get("symbol"), []).append((t, r))
        for sym, rec in by.items():
            if len(rec) >= p["n"] and sum(r["pnl"] for _, r in rec) < 0:
                until = rec[-1][0] + p["lock_min"] * 60
                if until > now:
                    pairs[sym] = {"until": until, "why": "%s: %d operaciones con %.2f $ (LowProfitPairs)" % (
                        sym, len(rec), sum(r["pnl"] for _, r in rec))}
    return glob, pairs
