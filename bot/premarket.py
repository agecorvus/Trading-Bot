#!/usr/bin/env python3
"""Resumen previo a la apertura: sesión del día (NY y Madrid), calendario macro, resultados,
noticias de mercado y valores a vigilar (escáner diario sobre la lista). Solo días de mercado.

  python3 bot/premarket.py            # genera y envía (Telegram, o logs/outbox.log si aún no está)
  python3 bot/premarket.py --print    # solo lo muestra
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import context as C  # noqa: E402
import notify  # noqa: E402
import schedule as S  # noqa: E402

ROOT = C.ROOT
LABEL = {"breakout_20d": "ruptura máx. 20 d", "bull_flag": "bandera alcista", "reclaim_ma20": "recupera media 20",
         "oversold": "sobreventa", "oversold_bounce": "rebote de sobreventa"}


def daily_scan():
    r = subprocess.run([sys.executable, os.path.join(ROOT, "trader-scanner", "scan.py"), "daily",
                        "--universe", os.path.join(ROOT, "trader", "universe.txt"), "--no-write", "--json"],
                       capture_output=True, text=True, timeout=300, cwd=ROOT)
    if r.returncode not in (0, 1) or not r.stdout.strip().startswith("{"):
        raise RuntimeError((r.stderr or r.stdout).strip()[:200] or "sin salida")
    return json.loads(r.stdout)


def build(today=None):
    today = today or dt.datetime.now(C.NY).date()
    s, c = S.load_settings()
    cal = S.calendar_for(today)
    plan = S.plan_day(today, cal, s, c)
    if not plan["open"]:
        return None
    mode = "PAPER" if C.alp.Alpaca().mode == "paper" else "🔴 REAL"
    mkt = C.market_context(12)
    L = ["🌅 RESUMEN PREVIO A LA APERTURA — %s · %s" % (mode, today.strftime("%a %d/%m/%Y")), ""]
    o, cl = plan["session"]
    L.append("Sesión: %s → %s%s" % (S.fmt(o), S.fmt(cl), "  ⚠️ MEDIA JORNADA" if plan["early_close"] else ""))
    lim = plan["limits"]
    L.append("Entradas: %s → %s · cerrar todo: %s" % (S.fmt(lim["first_entry"]), S.fmt(lim["last_entry"]), S.fmt(lim["flat_by"])))
    for seg in plan["segments"]:
        L.append("  %s %s–%s NY (%s–%s Madrid) %s" % ("🟢" if seg["entries"] else "⚪", seg["start"].strftime("%H:%M"),
                 seg["end"].strftime("%H:%M"), seg["start"].astimezone(S.MAD).strftime("%H:%M"),
                 seg["end"].astimezone(S.MAD).strftime("%H:%M"), seg["label"]))
    st = mkt["state"]
    pct = lambda k: ("%+.2f %%" % st[k]["pct"]) if st.get(k, {}).get("pct") is not None else "n/d"
    L += ["", "Mercado (último cierre): SPY %s · QQQ %s · VIX %s (%s)" % (
        pct("SPY"), pct("QQQ"), (st.get("^VIX") or {}).get("price") or "n/d", mkt["regime"])]
    todays = [e for e in mkt["macro"] if C.parse_iso(e["t"]).astimezone(C.NY).date() == today]
    L += ["", "📅 Calendario macro de hoy:"]
    L += ["  %s %s%s" % (C.both(e["t"]), e["name"], "  ⛔ bloqueo ±%d min" % s["news"]["macro_block_minutes"] if e["imp"] == "alta" else "")
          for e in todays] or ["  Sin datos de alto impacto."]
    universe = {}
    p = os.path.join(ROOT, "trader", "state", "universe.json")
    if os.path.exists(p):
        with open(p) as fh:
            universe = json.load(fh).get("symbols", {})
    earn = C.earnings(mkt["days"])
    mine = sorted((sym, e) for sym, e in earn.items() if sym in universe)
    L += ["", "💼 Resultados de valores de tu lista (no se proponen%s):" % ("" if not s["news"]["allow_earnings"] else ": PERMITIDO")]
    L += ["  %s: %s" % (sym, "; ".join("%s %s" % (x["date"], x["when"]) for x in e)) for sym, e in mine] or ["  Ninguno hoy ni el próximo día."]
    L += ["", "📰 Noticias de mercado:"]
    L += ["  [%s] %s (%s)" % (n["sent"], n["title"][:120], n["source"]) for n in mkt["news"][:5]] or ["  Sin novedades."]
    L += ["", "👀 Valores a vigilar (escáner diario sobre %d valores):" % len(universe)]
    try:
        scan = daily_scan()
        hits = [h for h in scan["hits"] if h["symbol"] not in earn][:10]
        L += ["  %-5s %7.2f $  %s · RSI %s" % (h["symbol"], h["price"], ", ".join(LABEL.get(x, x) for x in h["setups"]),
                                               h.get("rsi")) for h in hits] or ["  Ninguno encaja hoy con un patrón."]
        L.append("  (cierres hasta %s; un patrón no es una recomendación de compra)" % scan.get("as_of", "?"))
    except Exception as e:  # noqa: BLE001
        L.append("  ⚠️ El escáner diario falló: %s" % e)
    bad = [k for k, v in C.STATUS.items() if str(v).startswith("error")]
    if bad:
        L += ["", "⚠️ Fuentes con fallo: " + ", ".join(bad)]
    L += ["", "Fuera de las ventanas 🟢 no habrá propuestas. Toda compra o venta necesita tu pulsación."]
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--print", action="store_true")
    ap.add_argument("--date")
    a = ap.parse_args()
    text = build(dt.date.fromisoformat(a.date) if a.date else None)
    if text is None:
        print("Hoy no hay mercado: no se envía resumen.")
        return 0
    if a.print:
        print(text)
    else:
        print("Enviado por: %s" % notify.send(text))
    return 0


if __name__ == "__main__":
    sys.exit(main())
