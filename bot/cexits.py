"""Dynamic exits for the crypto bot (freqtrade ideas: breakeven, trailing stop, decaying ROI).

Pure function: given the position and the current price it returns the stop and target in force.
Config (bot/crypto.json -> "exits"), all optional; without "exits" it behaves as before (fixed stop and target):
  breakeven_at_pct, breakeven_lock_pct   after a rise of X % the stop moves to entry + Y % (covers fees)
  trail_at_pct, trail_pct                after a rise of X % the stop follows the peak at Y % below it
  roi                                    [[minutes, target %], ...] the target decays with time
"""


def levels(pos, price, now, conf):
    """Devuelve (stop, objetivo, máximo, motivo_del_stop)."""
    ex = (conf or {}).get("exits") or {}
    e = pos["entry"]
    peak = max(pos.get("peak", e), price)
    gain = 100 * (peak / e - 1)
    stop, why = pos["stop"], "stop"
    if ex.get("breakeven_at_pct") and gain >= ex["breakeven_at_pct"]:
        s = e * (1 + ex.get("breakeven_lock_pct", 0.6) / 100)
        if s > stop:
            stop, why = s, "breakeven"
    if ex.get("trail_at_pct") and gain >= ex["trail_at_pct"]:
        s = peak * (1 - ex.get("trail_pct", 1.5) / 100)
        if s > stop:
            stop, why = s, "trailing"
    target = pos["target"]
    if ex.get("roi"):
        age = (now - pos.get("t0", now)) / 60
        pct = [p for m, p in ex["roi"] if m <= age]
        if pct:
            target = e * (1 + pct[-1] / 100)
    return stop, target, peak, why
