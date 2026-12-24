"""Position sizing helpers (ideas from QuantConnect Lean's risk-parity model and PyPortfolioOpt). Pure functions.

    inverse_vol_weights({"AAA": 0.02, "BBB": 0.01})  -> weights that sum to 1, calmer assets get more
    capped(weights, cap)                              -> no asset above `cap` (rest redistributed)
    risk_size(capital, risk_pct, entry, stop)         -> units so that hitting the stop loses `risk_pct` of capital
Not wired into the live bots: they are building blocks to test with the backtester before use.
"""


def inverse_vol_weights(vols):
    inv = {k: 1.0 / v for k, v in vols.items() if v and v > 0}
    tot = sum(inv.values())
    return {k: v / tot for k, v in inv.items()} if tot else {}


def capped(weights, cap):
    w = dict(weights)
    if cap * len(w) < 1 - 1e-9:
        raise ValueError("cap too small for this number of assets")
    for _ in range(len(w)):
        over = {k for k, v in w.items() if v > cap + 1e-12}
        if not over:
            break
        extra = sum(w[k] - cap for k in over)
        for k in over:
            w[k] = cap
        free = {k: v for k, v in w.items() if k not in over}
        tot = sum(free.values())
        for k in free:
            w[k] += extra * (free[k] / tot if tot else 1 / len(free))
    return w


def risk_size(capital, risk_pct, entry, stop):
    per_unit = abs(entry - stop)
    return (capital * risk_pct / 100.0) / per_unit if per_unit else 0.0
