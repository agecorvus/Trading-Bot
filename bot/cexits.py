"""Salidas dinámicas del bot de cripto (ideas de freqtrade: breakeven, trailing stop, ROI decreciente).

Función pura: dado la posición y el precio actual calcula el stop y el objetivo vigentes.
Config (bot/crypto.json -> "exits"), todo opcional; sin "exits" se comporta como siempre (stop y objetivo fijos):
  breakeven_at_pct, breakeven_lock_pct   al subir X % el stop sube a entrada + Y % (cubre comisiones)
  trail_at_pct, trail_pct                al subir X % el stop sigue al máximo a Y % por debajo
  roi                                    [[minutos, objetivo %], ...] el objetivo baja con el tiempo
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
