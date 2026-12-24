"""Fase 6: de un setup del escáner a una propuesta de compra con números concretos.

Orden de filtros (los baratos primero; la simulación de 5 s solo a los que sobreviven):
  frescura del setup -> bloqueos de noticias/resultados/macro -> cotización y spread (Alpaca IEX)
  -> plan (trader-exit) -> tamaño (trader-budget) -> riesgo (trader-risk) -> 10.000 réplicas
  (trader-timemachine) -> probabilidad condicional, valor esperado neto y modo reducido.
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import context as C  # noqa: E402

ROOT = C.ROOT
NY, MAD, UTC = C.NY, C.MAD, C.UTC
PY = sys.executable
SETUP_ES = {"orb": "ruptura del rango de apertura (15 min)"}


class Reject(Exception):
    """Un setup que no pasa un filtro. El texto dice por qué; data guarda lo calculado hasta ese punto (fase 9)."""

    def __init__(self, msg, **data):
        super().__init__(msg)
        self.data = data


def run(folder, script, *args, ok=(0,)):
    r = subprocess.run([PY, os.path.join(ROOT, folder, script)] + list(args), capture_output=True, text=True,
                       timeout=180, cwd=ROOT)
    if r.returncode not in ok:
        raise Reject("%s: %s" % (script, (r.stdout.strip().splitlines() or r.stderr.strip().splitlines() or ["error"])[-1][:160]))
    return r.stdout


def run_json(folder, script, *args, ok=(0,)):
    out = run(folder, script, *args, ok=ok)
    i = out.find("{")
    if i < 0:
        raise Reject("%s no devolvió JSON" % script)
    return json.loads(out[i:])


def write_json(rel, doc):
    path = os.path.join(ROOT, rel)
    with open(path + ".tmp", "w") as fh:
        json.dump(doc, fh, indent=1)
    os.replace(path + ".tmp", path)


# ------------------------------------------------------------------ datos auxiliares

def eur_rate():
    """USD por 1 EUR, del BCE (una vez al día)."""
    def fetch():
        x = C.http("https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml").decode()
        return float(re.search(r"currency='USD' rate='([0-9.]+)'", x).group(1))
    return C.cached("ecb_usd", 6 * 3600, fetch, "BCE cambio") or 1.08


def atr_5m(sym, n=14):
    """ATR de 14 velas de 5 min de las últimas sesiones (Yahoo), para el peor caso realista."""
    def fetch():
        ser = C.SCAN.parse_chart(C.SCAN.yahoo_get(C.SCAN.chart_path(sym, "5d", "5m")))
        h, l, c = ser["h"] or [], ser["l"] or [], ser["c"]
        trs, prev = [], None
        for hi, lo, cl in zip(h, l, c):
            if None in (hi, lo, cl):
                continue
            trs.append(max(hi - lo, abs(hi - prev), abs(lo - prev)) if prev is not None else hi - lo)
            prev = cl
        return sum(trs[-n:]) / len(trs[-n:]) if trs else None
    return C.cached("atr5m_" + sym, 600, fetch, "Yahoo ATR")


def quote(client, sym):
    snap = client.snapshots([sym]).get(sym) or {}
    trade = (snap.get("latestTrade") or {}).get("p")
    return trade, C.alp.spread_pct(snap), snap


def hit_time(day, at):
    """'9:50 AM' -> datetime NY."""
    return dt.datetime.combine(day, dt.datetime.strptime(at.replace(" ", ""), "%I:%M%p").time(), NY)


# ------------------------------------------------------------------ evaluación

def evaluate(hit, now, status, mkt, settings, config, client, price_override=None, ignore_fresh=False):
    """hit: una entrada de `scan.py orb --json`. Devuelve el dict de la propuesta o lanza Reject."""
    sym = hit["symbol"]
    day = now.astimezone(NY).date()
    nowtxt = now.astimezone(NY).strftime("%Y-%m-%d %H:%M")
    # 1) frescura: la vela que disparó cerró hace como mucho 2 velas
    t_hit = hit_time(day, hit["at"])
    if not ignore_fresh and (now - t_hit).total_seconds() > 10 * 60:
        raise Reject("setup viejo (disparó a las %s NY)" % hit["at"])
    # 2) noticias, resultados, macro
    ctx = C.symbol_context([sym], mkt, settings["news"]["news_hours"])[sym]
    if ctx["block"]:
        raise Reject(ctx["block"])
    if ctx["warning"] and settings["news"].get("negative_high_blocks", True):
        raise Reject("noticia negativa importante: " + ctx["warning"][:90])
    reduced = status.get("mode") == "reduced"
    rm = settings["schedule"]["reduced_mode"]
    if reduced and ctx["score"] < rm["min_news_score"]:
        raise Reject("modo reducido: puntuación de noticias %+d < %+d" % (ctx["score"], rm["min_news_score"]))
    # 3) cotización y spread (Alpaca IEX)
    price, spread, _ = quote(client, sym)
    if price_override:  # prueba con precio histórico: la cotización IEX de ahora no vale para medir el spread
        price, spread = price_override, None
    if not price:
        raise Reject("sin cotización de Alpaca")
    max_sp = settings["universe"]["max_spread_pct"]
    if spread is None and not price_override:
        raise Reject("cotización IEX incompleta: no se puede medir el spread")
    if spread is not None and spread > max_sp:
        raise Reject("spread %.3f %% > %.2f %%" % (spread, max_sp))
    # 4) plan: entrada = precio actual; stop en la mitad del rango; objetivo = R mínimo del config
    tr = "%gR" % float(config["min_reward_risk"])
    plan = run_json("trader-exit", "exit.py", "plan", "--symbol", sym, "--entry", "%.2f" % price,
                    "--or-high", str(hit["or_high"]), "--or-low", str(hit["or_low"]), "--target", tr,
                    "--now", nowtxt, "--write", "--json")
    # 5) tamaño y 6) riesgo, con el precio fresco
    write_json("trader/prices.json", {"as_of": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "prices": {sym: price}})
    sz = run_json("trader-budget", "size.py", "--write", "--json", "--now", nowtxt, ok=(0, 1))
    order = (sz.get("orders") or [None])[0]
    if not order:
        raise Reject("tamaño: " + (sz.get("sizing", {}).get("refusal") or "0 acciones"))
    rk = run_json("trader-risk", "check.py", "--json", "--now", nowtxt, ok=(0, 1))
    res = rk["results"][0]
    if res["verdict"] != "PASS":
        raise Reject("riesgo: " + "; ".join(res["reasons"])[:160])
    # 7) simulación (10.000 réplicas hasta el flat_by)
    run("trader-timemachine", "timemachine.py", "run", "--symbol", sym, "--date", day.isoformat(),
        "--entry", "%.2f" % plan["entry"], "--stop", "%.2f" % plan["stop"], "--target", "%.2f" % plan["target"],
        "--entry-time", hit["at"], "--until", plan["flat_by"], "--write", "--now", nowtxt)
    with open(os.path.join(ROOT, "trader", "timemachine.json")) as fh:
        tm = json.load(fh)
    mc, hist = tm["mc"], tm["history"]
    pt, ps, pn = mc["p_target"], mc["p_stop"], mc["p_neither"]
    cond = 100.0 * pt / (pt + ps) if pt + ps else 0.0
    need = rm["min_conditional_pct"] if reduced else settings["min_target_first_pct"]
    if cond < need:
        raise Reject("probabilidad condicional %.0f %% < %d %%%s" % (cond, need, " (modo reducido)" if reduced else ""),
                     cond=cond, plan=plan, p_target=pt, p_stop=ps)
    # 8) dinero
    qty = int(order["qty"])
    entry, stop, target = plan["entry"], plan["stop"], plan["target"]
    fees = float(settings["fees"]["per_trade_estimate_usd"])
    fx = float(settings["fx"]["conversion_cost_pct"]) / 100
    rate = eur_rate()
    gain = round(qty * (target - entry) - fees, 2)
    loss = round(qty * (entry - stop) + fees, 2)
    atr = atr_5m(sym) or entry * 0.005
    worst = round(qty * (entry - (stop - atr)) + fees, 2)
    ev = round(mc["avg_R"] * qty * (entry - stop) - fees, 2)
    ev_net = round(ev * (1 - fx) if ev > 0 else ev, 2)
    if settings.get("require_positive_net_ev", True) and ev_net <= 0:
        raise Reject("valor esperado neto %.2f $ ≤ 0" % ev_net, cond=cond, plan=plan, p_target=pt, p_stop=ps)
    budget = float(config["budget"])
    # 9) confianza
    hit_side = hist.get("target", 0) + hist.get("stop", 0)
    hist_share = hist["target"] / hit_side if hit_side else 0
    breakeven = 1 / (1 + float(config["min_reward_risk"]))
    against = []
    if mkt["bias"] == "en contra":
        against.append("el mercado (SPY) va en contra")
    if (ctx.get("sector_state") or {}).get("trend") == "baja":
        against.append("su sector cae")
    if (mkt["state"].get("^VIX") or {}).get("price", 0) and mkt["state"]["^VIX"]["price"] > 25:
        against.append("VIX alto")
    if hit_side and hist_share < breakeven:
        against.append("en el histórico real la regla gana menos de lo necesario (%.0f %% < %.0f %%)" % (hist_share * 100, breakeven * 100))
    if ctx["score"] < 0:
        against.append("noticias con saldo negativo")
    if not against and cond >= 70:
        conf, why = "alta", "simulación clara (%.0f %%), histórico a favor y mercado acompañando" % cond
    elif len(against) >= 2 or (hit_side and hist_share < breakeven):
        conf, why = "baja", "; ".join(against)
    else:
        conf, why = "media", against[0] if against else "pasa los filtros, pero sin margen amplio (%.0f %%)" % cond
    universe = {}
    up = os.path.join(ROOT, "trader", "state", "universe.json")
    if os.path.exists(up):
        with open(up) as fh:
            universe = json.load(fh).get("symbols", {})
    info = universe.get(sym, {})
    upcoming = [e for e in mkt["macro"] if C.parse_iso(e["t"]) > now and C.parse_iso(e["t"]).astimezone(NY).date() == day]
    return {
        "symbol": sym, "name": info.get("name", ""), "sector": ctx["sector"] or info.get("sector", ""),
        "setup": "orb", "setup_es": SETUP_ES["orb"], "window": status.get("phase"), "reduced": reduced,
        "hit": hit, "trigger_price": hit["price"], "price": price, "spread": spread,
        "entry": entry, "stop": stop, "target": target, "qty": qty, "invested": round(qty * entry, 2),
        "gain": gain, "loss": loss, "worst": worst, "atr": round(atr, 3), "fees": fees, "fx_pct": fx * 100, "rate": rate,
        "gain_eur": round(gain / rate * (1 - fx), 2), "loss_eur": round(loss / rate, 2), "invested_eur": round(qty * entry / rate, 2),
        "gain_pct": round(100 * gain / budget, 2), "loss_pct": round(100 * loss / budget, 2),
        "p_target": pt, "p_stop": ps, "p_neither": pn, "cond_pct": round(cond, 1), "avg_r": mc["avg_R"],
        "ev": ev, "ev_net": ev_net, "rr": plan["reward_risk"], "seed": mc["seed"],
        "history": {k: hist.get(k) for k in ("sessions", "triggered", "target", "stop", "close", "avg_R")},
        "verdict": tm.get("verdict"), "verdict_notes": tm.get("verdict_notes"),
        "p5": mc.get("p5_close"), "p95": mc.get("p95_close"),
        "news": ctx["news"][:8], "news_score": ctx["score"], "insider": ctx["insider"], "congress": ctx["congress"][:3],
        "sector_etf": ctx["sector_etf"], "sector_state": ctx["sector_state"],
        "market": {"bias": mkt["bias"], "regime": mkt["regime"],
                   "spy": (mkt["state"].get("SPY") or {}).get("pct"), "qqq": (mkt["state"].get("QQQ") or {}).get("pct"),
                   "vix": (mkt["state"].get("^VIX") or {}).get("price")},
        "upcoming": upcoming, "confidence": conf, "confidence_why": why,
        "order": order, "risk": res, "plan": plan, "flat_by": plan["flat_by"],
        "created": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


# ------------------------------------------------------------------ mensajes

def money(x):
    return ("%.2f" % x).replace(".", ",")


def signed(x):
    return ("+" if x >= 0 else "−") + money(abs(x))


def header(mode):
    return "🔴 REAL" if mode == "live" else "PAPER"


def news_lines(p, n=4):
    rows = sorted(p["news"], key=lambda x: {"alta": 0, "media": 1, "baja": 2}[x["imp"]])[:n]
    sign = {"+": "(+)", "-": "(−)", "=": "(=)"}
    return ["  %s %s" % (sign[x["sent"]], x["title"][:100]) for x in rows] or ["  Sin noticias relevantes en 24 h."]


def full_message(p, mode, expires_min=5, test=False):
    """La plantilla completa del usuario (va en Más detalle)."""
    m = p["market"]
    sec = p.get("sector_state") or {}
    ev_line = "%s $ (neto de comisiones y cambio: %s $)" % (signed(p["ev"]), signed(p["ev_net"]))
    up = ", ".join("%s %s" % (C.both(e["t"]), e["name"]) for e in p["upcoming"][:3]) or "ninguno de alto impacto hoy"
    pct = lambda v: ("%+.2f %%" % v).replace(".", ",") if v is not None else "n/d"
    lines = [
        ("🧪 PRUEBA (simulación, no se puede comprar)\n" if test else "") +
        "🟢 PROPUESTA DE COMPRA — %s%s" % (header(mode), " · modo reducido" if p["reduced"] else ""),
        "Valor: %s (%s, %s) · Setup: %s" % (p["symbol"], p["name"] or "—", p["sector"] or "—", p["setup_es"]),
        "Precio actual %s $ / entrada propuesta %s $ (disparó a %s $ a las %s NY)" % (
            money(p["price"]), money(p["entry"]), money(p["trigger_price"]), p["hit"]["at"]),
        "Cantidad: %d %s · invertido %s $ (%s €)" % (p["qty"], "acción" if p["qty"] == 1 else "acciones", money(p["invested"]), money(p["invested_eur"])),
        "✅ SI SALE BIEN (llega al objetivo %s $): %s $ / %s € / %s %% de la cuenta" % (
            money(p["target"]), signed(p["gain"]), signed(p["gain_eur"]), signed(p["gain_pct"])),
        "❌ SI SALE MAL (salta el stop %s $): −%s $ / −%s € / −%s %% de la cuenta" % (
            money(p["stop"]), money(p["loss"]), money(p["loss_eur"]), money(p["loss_pct"])),
        "⚠️ Peor caso realista (hueco o deslizamiento de 1 ATR de 5 min = %s $): −%s $" % (money(p["atr"]), money(p["worst"])),
        "Probabilidad (simulación, semilla %d): objetivo primero %s %% · stop primero %s %% · sin tocar ninguno al cierre %s %%" % (
            p["seed"], money(100 * p["p_target"])[:-1], money(100 * p["p_stop"])[:-1], money(100 * p["p_neither"])[:-1]),
        "  → de las que tocan uno de los dos, el objetivo llega antes en el %s %%" % money(p["cond_pct"])[:-1],
        "Valor esperado por operación: %s" % ev_line,
        "Ratio beneficio/riesgo: %s:1" % money(p["rr"])[:-1],
        "Comisiones y coste de cambio €/$ ya descontados (tasas ≈ %s $; cambio %s %% al pasar a €; 1 € = %s $)" % (
            money(p["fees"]), money(p["fx_pct"])[:-1], ("%.4f" % p["rate"]).replace(".", ",")),
        "Noticias clave:",
    ] + news_lines(p) + [
        "Contexto: SPY %s (%s) · QQQ %s · VIX %s · sector %s %s · próximos eventos: %s" % (
            pct(m["spy"]), m["bias"], pct(m["qqq"]), money(m["vix"]) if m["vix"] else "n/d",
            p["sector_etf"] or "n/d", pct(sec.get("pct")), up),
        "Confianza del bot: %s — %s" % (p["confidence"], p["confidence_why"]),
        "Caduca en: %d min" % expires_min,
    ]
    return "\n".join(lines)


def buy_message(p, mode, expires_min=5, test=False):
    """Mensaje corto: decidir de un vistazo. El detalle completo va en 🔍 Más detalle."""
    bad = [x for x in p["news"] if x["sent"] == "-" and x["imp"] in ("alta", "media")][:1]
    lines = [
        ("🧪 PRUEBA · " if test else "") + "🟢 ¿COMPRAR %s? — %s%s" % (p["symbol"], header(mode), " · reducido" if p["reduced"] else ""),
        "%d %s a %s $ = %s $ (%s €)" % (p["qty"], "acción" if p["qty"] == 1 else "acciones", money(p["entry"]),
                                         money(p["invested"]), money(p["invested_eur"])),
        "✅ %s $ (%s %%)  ·  ❌ −%s $ (−%s %%)" % (signed(p["gain"]), signed(p["gain_pct"]), money(p["loss"]), money(p["loss_pct"])),
        "Prob. %s %% · VE %s $ · confianza %s" % (money(p["cond_pct"])[:-1], signed(p["ev_net"]), p["confidence"]),
    ]
    if bad:
        lines.append("⚠️ " + bad[0]["title"][:80])
    lines.append("Caduca en %d min" % expires_min)
    return "\n".join(lines)


def auto_message(p, mode, test=False):
    """Aviso de compra automática: mismas cifras que la propuesta corta, sin pregunta ni caducidad."""
    body = buy_message(p, mode, 0, test).split("\n")[1:-1]
    head = ("🧪 PRUEBA · " if test else "") + "🤖 COMPRA AUTOMÁTICA %s — %s" % (p["symbol"], header(mode))
    tail = "Stop y objetivo puestos en Alpaca. Pulsa 🛑 Cerrar ya para vender a mercado." if not test else \
        "Prueba: no se ha enviado ninguna orden."
    return "\n".join([head] + body + [tail])


def detail_message(p, mode="paper"):
    h = p["history"]
    L = [full_message(p, mode).replace("\nCaduca en: 5 min", ""), "",
         "🔍 DETALLE %s" % p["symbol"],
         "Plan: entrada %s · stop %s (%s) · objetivo %s (%sR) · cerrar a las %s NY" % (
             money(p["entry"]), money(p["stop"]), p["plan"].get("stop_label", ""), money(p["target"]),
             money(p["plan"].get("target_r", 0))[:-1], p["flat_by"]),
         "Rango de apertura: %s – %s · spread IEX: %s" % (money(p["hit"]["or_low"]), money(p["hit"]["or_high"]),
                                                       ("%.3f %%" % p["spread"]) if p["spread"] is not None else "n/d"),
         "Simulación: R medio %+.3f · precio al cierre: 90 %% entre %s y %s $" % (p["avg_r"], money(p["p5"] or 0), money(p["p95"] or 0)),
         "Histórico real (%s sesiones): disparó %s veces → %s objetivo, %s stop, %s ninguno. R medio %s" % (
             h["sessions"], h["triggered"], h["target"], h["stop"], h["close"], h["avg_R"]),
         "Veredicto: %s" % p.get("verdict")]
    L += ["  %s" % x for x in (p.get("verdict_notes") or [])]
    L.append("Riesgo (trader-risk): %s" % " · ".join(p["risk"].get("info", [])[:3]))
    if p["insider"].get("buy") or p["insider"].get("sell"):
        L.append("Directivos (Form 4): compran %s $, venden %s $" % (format(p["insider"]["buy"], ","), format(p["insider"]["sell"], ",")))
    for c in p["congress"]:
        L.append("Congreso: %s %s (%s, %s)" % (c["member"], c["type"], c["amount"], c["traded"]))
    L.append("Todas las noticias (puntuación %+d):" % p["news_score"])
    for x in p["news"]:
        L.append("  [%s|%s] %s — %s %s" % (x["sent"], x["imp"], x["title"][:110], x["source"], x.get("link") or ""))
    L.append("Orden que se enviará: %s" % json.dumps({k: v for k, v in p["order"].items() if k not in ("why", "plan")}))
    return "\n".join(L)
