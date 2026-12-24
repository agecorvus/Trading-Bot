"""Interés compuesto (aprobado por el usuario 2026-12-03): una vez al día, antes de abrir, el presupuesto y los
límites se recalculan sobre el saldo real (equity) de Alpaca. Si el bot gana, opera algo más grande; si pierde,
más pequeño. Sin apalancamiento: todo sale del saldo propio. Las proporciones son las de la config original
(1 $ / 3 $ / 6 $ de pérdida sobre 90 $, 30 % por posición).

  python3 bot/compound.py          # muestra lo que pondría
  python3 bot/compound.py --write  # lo aplica (lo hace el servicio cada día a las 08:00 NY)
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(ROOT, "trader", "config.json")
SETTINGS = os.path.join(ROOT, "bot", "settings.json")


def limits(equity, k):
    """Valores nuevos a partir del saldo. Pura (tests)."""
    e = float(equity)
    pos = round(e * k["position_pct"] / 100, 2)
    return {"budget": round(e, 2), "max_order_usd": pos,
            "max_loss_per_trade_usd": round(e * k["loss_per_trade_pct"] / 100, 2),
            "max_daily_loss_usd": round(e * k["daily_loss_pct"] / 100, 2),
            "max_weekly_loss_usd": round(e * k["weekly_loss_pct"] / 100, 2),
            "universe_max_price": max(5.0, round(pos, 2))}


def apply(client, write=True):
    with open(SETTINGS) as fh:
        s = json.load(fh)
    k = s.get("compounding") or {}
    if not k.get("enabled"):
        return None
    eq = float(client.account()["equity"])
    new = limits(eq, k)
    if write:
        with open(CONFIG) as fh:
            c = json.load(fh)
        for key in ("budget", "max_order_usd", "max_loss_per_trade_usd", "max_daily_loss_usd"):
            c[key] = new[key]
        c["max_position_pct"] = k["position_pct"]
        tmp = CONFIG + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(c, fh, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, CONFIG)
        s["max_weekly_loss_usd"] = new["max_weekly_loss_usd"]
        s["universe"]["max_price"] = new["universe_max_price"]
        with open(SETTINGS + ".tmp", "w") as fh:
            json.dump(s, fh, ensure_ascii=False, indent=2)
        os.replace(SETTINGS + ".tmp", SETTINGS)
    return new


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import alpaca
    print(json.dumps(apply(alpaca.Alpaca(), write="--write" in sys.argv), indent=1))
