#!/usr/bin/env python3
"""Fase 5: horario de trabajo. Todo en America/New_York; se muestra también en Europe/Madrid.

Días de mercado y horas de cierre: calendario de Alpaca (festivos y medias jornadas incluidos).
Ventanas: bot/settings.json -> schedule.windows. Límites del config (no_entries_before,
no_entries_after, flat_by) se aplican además, y manda el más restrictivo.

  python3 bot/schedule.py                    # hoy: ventanas y estado actual
  python3 bot/schedule.py --date 2026-11-27  # un día concreto (media jornada)
  python3 bot/schedule.py --now "2026-12-03 11:45"   # estado a esa hora de NY
"""
import argparse
import datetime as dt
import json
import os
import sys
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NY = ZoneInfo("America/New_York")
MAD = ZoneInfo("Europe/Madrid")
REGULAR_CLOSE = dt.time(16, 0)
ANCHOR = dt.time(12, 0)  # a partir de aquí las horas se anclan al cierre


def hm(s):
    return dt.datetime.strptime(s, "%H:%M").time()


def load_settings():
    with open(os.path.join(ROOT, "bot", "settings.json")) as fh:
        s = json.load(fh)
    with open(os.path.join(ROOT, "trader", "config.json")) as fh:
        c = json.load(fh)
    return s, c


def plan_day(day, cal, settings, config):
    """Plan de un día (pura, sin red).
    day: date; cal: entrada del calendario de Alpaca {"date","open","close"} o None si no hay mercado.
    Devuelve {"open": bool, "reason", "segments": [{name, label, start, end, entries}], "limits": {...}}
    con datetimes aware en NY."""
    if not cal or cal.get("date") != day.isoformat():
        return {"open": False, "reason": "mercado cerrado (fin de semana o festivo según Alpaca)", "segments": [], "limits": {}}
    at = lambda t: dt.datetime.combine(day, t, NY)
    o, c = at(hm(cal["open"])), at(hm(cal["close"]))
    shift = at(REGULAR_CLOSE) - c  # 0 en día normal, 3 h en media jornada (13:00)

    def moved(t):
        """Lo de la mañana (antes de ANCHOR) va con la apertura; lo de la tarde se adelanta
        lo mismo que el cierre (media jornada 13:00: 15:30 -> 12:30, 15:55 -> 12:55)."""
        x = at(hm(t))
        return x - shift if x.time() >= ANCHOR else x

    first_entry = max(moved(config.get("no_entries_before") or "09:30"), o)
    last_entry = min(moved(config.get("no_entries_after") or "16:00"), c)
    flat_by = min(moved(config.get("flat_by") or "16:00"), c)
    segs = []
    prev_end = o
    for w in settings["schedule"]["windows"]:
        s, e = max(moved(w["from"]), o, prev_end), min(moved(w["to"]), c)
        if moved(w["to"]) <= o or e <= s:
            continue
        prev_end = e
        if e <= s:
            continue
        entries = bool(w["entries"])
        if entries:  # recorta a los límites del config
            if e > last_entry:
                if last_entry > s:
                    segs.append({"name": w["name"], "label": w["label"], "start": s, "end": last_entry, "entries": True})
                segs.append({"name": w["name"] + "_noentry", "label": w["label"] + " (sin entradas nuevas: pasado no_entries_after)",
                             "start": max(s, last_entry), "end": e, "entries": False})
                continue
            if s < first_entry:
                segs.append({"name": w["name"] + "_noentry", "label": w["label"] + " (sin entradas: antes de no_entries_before)",
                             "start": s, "end": min(first_entry, e), "entries": False})
                s = min(first_entry, e)
                if e <= s:
                    continue
        segs.append({"name": w["name"], "label": w["label"], "start": s, "end": e, "entries": entries})
    return {"open": True, "early_close": shift > dt.timedelta(0), "session": (o, c), "segments": segs,
            "limits": {"first_entry": first_entry, "last_entry": last_entry, "flat_by": flat_by},
            "reason": "media jornada (cierre %s NY)" % cal["close"] if shift else "sesión normal"}


def status(now, plan):
    """Qué toca hacer ahora. now: datetime aware. Devuelve dict con phase, entries, mode, flatten."""
    if not plan["open"]:
        return {"phase": "closed", "entries": False, "mode": None, "flatten": False, "text": plan["reason"]}
    o, c = plan["session"]
    lim = plan["limits"]
    if now < o:
        return {"phase": "premarket", "entries": False, "mode": None, "flatten": False, "text": "antes de la apertura"}
    if now >= c:
        return {"phase": "after", "entries": False, "mode": None, "flatten": False, "text": "mercado cerrado por hoy"}
    seg = next((s for s in plan["segments"] if s["start"] <= now < s["end"]), None)
    base = (seg or {}).get("name", "gap").replace("_noentry", "")
    entries = bool(seg and seg["entries"] and lim["first_entry"] <= now < lim["last_entry"])
    return {"phase": base, "entries": entries, "mode": "reduced" if base == "reduced" and entries else ("normal" if entries else None),
            "observe_range": base == "observe", "propose_close": base == "closing" or now >= lim["flat_by"],
            "flatten": now >= lim["flat_by"], "text": seg["label"] if seg else "fuera de ventana"}


def fmt(t):
    return "%s NY (%s Madrid)" % (t.astimezone(NY).strftime("%H:%M"), t.astimezone(MAD).strftime("%H:%M"))


def render(day, plan):
    L = ["%s %s: %s" % (day.strftime("%a"), day.isoformat(), plan["reason"])]
    if not plan["open"]:
        return "\n".join(L)
    o, c = plan["session"]
    L.append("Sesión %s → %s" % (fmt(o), fmt(c)))
    for s in plan["segments"]:
        L.append("  %s – %s  %s %s" % (fmt(s["start"]), fmt(s["end"]), "🟢" if s["entries"] else "⚪", s["label"]))
    lim = plan["limits"]
    L.append("Límites: primera entrada %s · última entrada %s · cerrar todo %s" % (
        fmt(lim["first_entry"]), fmt(lim["last_entry"]), fmt(lim["flat_by"])))
    return "\n".join(L)


def calendar_for(day):
    sys.path.insert(0, os.path.join(ROOT, "bot"))
    import context  # caché del calendario de Alpaca
    a = context.alp.Alpaca()
    cal = context.cached("alpaca_cal_day_" + day.isoformat(), 86400,
                         lambda: a.calendar(day.isoformat(), day.isoformat()), "Alpaca calendario") or []
    return cal[0] if cal else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    ap.add_argument("--now", help='"YYYY-MM-DD HH:MM" en hora de Nueva York')
    a = ap.parse_args()
    now = dt.datetime.strptime(a.now, "%Y-%m-%d %H:%M").replace(tzinfo=NY) if a.now else dt.datetime.now(NY)
    day = dt.date.fromisoformat(a.date) if a.date else now.date()
    s, c = load_settings()
    plan = plan_day(day, calendar_for(day), s, c)
    print(render(day, plan))
    if not a.date or a.now:
        st = status(now, plan)
        print("Ahora %s: %s → %s" % (fmt(now), st["phase"], "SE PUEDEN PROPONER ENTRADAS" + (
            " (modo reducido)" if st["mode"] == "reduced" else "") if st["entries"] else "sin entradas (" + st["text"] + ")"))


if __name__ == "__main__":
    main()
