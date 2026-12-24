#!/usr/bin/env python3
"""Lista de valores del bot: S&P 500 + Nasdaq-100 filtrados por precio y volumen medio.

Escribe trader/universe.txt (SYMBOL|Nombre|Sector), que lee trader-scanner, y
trader/state/universe.json con los números de cada valor. Caché: las listas de
índices se descargan como mucho una vez por semana.

  python3 bot/universe.py            # reconstruye la lista
  python3 bot/universe.py --time-scan  # además mide una pasada del escáner ORB
"""
import argparse
import html.parser
import importlib.util
import json
import os
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "trader", "state", "index_members.json")
OUT_TXT = os.path.join(ROOT, "trader", "universe.txt")
OUT_JSON = os.path.join(ROOT, "trader", "state", "universe.json")
SETTINGS = os.path.join(ROOT, "bot", "settings.json")
WIKI = {
    "sp500": "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
}
NASDAQ100_API = "https://api.nasdaq.com/api/quote/list-type/nasdaq100"
UA = "trading-bot/1.0 (personal, non-commercial)"
CACHE_DAYS = 7


def load_scan():
    path = os.path.join(ROOT, "trader-scanner", "scan.py")
    spec = importlib.util.spec_from_file_location("trader_scan", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Tables(html.parser.HTMLParser):
    """Every top-level <table> as a list of rows of cell texts."""

    def __init__(self):
        super().__init__()
        self.tables, self._t, self._row, self._cell = [], None, None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            self._t = []
        elif self._t is not None and tag == "tr":
            self._row = []
        elif self._row is not None and tag in ("td", "th"):
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self._t.append(self._row)
            self._row = None
        elif tag == "table" and self._t is not None:
            self.tables.append(self._t)
            self._t = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def members(index):
    if index == "nasdaq100":
        req = urllib.request.Request(NASDAQ100_API, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            rows = json.loads(r.read())["data"]["data"]["rows"]
        return {x["symbol"].upper().replace("/", "."): {"name": x.get("companyName", ""), "sector": x.get("sector", "")}
                for x in rows}
    req = urllib.request.Request(WIKI[index], headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        page = r.read().decode("utf-8", "replace")
    p = Tables()
    p.feed(page)
    for t in p.tables:
        head = [h.lower() for h in t[0]]
        col = next((i for i, h in enumerate(head) if h in ("symbol", "ticker")), None)
        if col is None:
            continue
        name = next((i for i, h in enumerate(head) if h in ("security", "company")), None)
        sector = next((i for i, h in enumerate(head) if "gics sector" in h or h == "icb industry[14]" or "industry" in h), None)
        out = {}
        for row in t[1:]:
            if len(row) <= col:
                continue
            sym = row[col].strip().upper()
            if sym and sym.replace(".", "").isalpha():
                out[sym] = {"name": row[name] if name is not None and name < len(row) else "",
                            "sector": row[sector] if sector is not None and sector < len(row) else ""}
        if len(out) > 90:
            return out
    raise RuntimeError("no encuentro la tabla de componentes en " + WIKI[index])


def index_members(indexes):
    if os.path.exists(CACHE) and time.time() - os.path.getmtime(CACHE) < CACHE_DAYS * 86400:
        with open(CACHE) as fh:
            doc = json.load(fh)
        if all(i in doc for i in indexes):
            return doc, True
    doc = {i: members(i) for i in indexes}
    with open(CACHE, "w") as fh:
        json.dump(doc, fh)
    return doc, False


def build(settings):
    u = settings["universe"]
    scan = load_scan()
    t0 = time.time()
    doc, cached = index_members(u["indexes"])
    allsyms = {}
    for idx in u["indexes"]:
        for s, info in doc[idx].items():
            allsyms.setdefault(s, dict(info, indexes=[]))["indexes"].append(idx)
            if not allsyms[s]["sector"] and info.get("sector"):
                allsyms[s]["sector"] = info["sector"]
    t1 = time.time()
    days = int(u.get("avg_volume_days", 20))
    data, failed = scan.fetch_spark(sorted(allsyms), "3mo", "1d", scan.PAUSE)
    t2 = time.time()
    keep, rows = [], {}
    in_band = []
    for s, ser in data.items():
        price = ser["meta"].get("regularMarketPrice")
        if price is not None and u["min_price"] <= price <= u["max_price"]:
            in_band.append(s)
            rows[s] = {"price": price}
    # Etapa 2: media real de volumen con el gráfico diario v8 (una petición por valor en rango)
    for k, s in enumerate(sorted(in_band)):
        if k:
            time.sleep(scan.PAUSE)
        try:
            ser = scan.parse_chart(scan.yahoo_get(scan.chart_path(s, "1mo", "1d")))
        except Exception as e:  # noqa: BLE001 - un valor sin datos no para la lista
            failed[s] = str(e)
            continue
        vols = [v for v in (ser["v"] or []) if v][-days:]
        rows[s]["avg_volume"] = round(sum(vols) / len(vols)) if vols else None
        rows[s]["vol_source"] = "media %dd" % len(vols)
        if rows[s]["avg_volume"] and rows[s]["avg_volume"] >= u["min_avg_volume"]:
            keep.append(s)
    t3 = time.time()
    keep.sort(key=lambda s: -(rows[s]["price"] * rows[s]["avg_volume"]))
    with open(OUT_TXT, "w") as fh:
        for s in keep:
            fh.write("%s|%s|%s\n" % (s, allsyms[s]["name"], allsyms[s]["sector"]))
    out = {"built": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "indexes_cached": cached,
           "candidates": len(allsyms), "fetched": len(data), "failed": failed, "kept": len(keep),
           "in_price_band": len(in_band),
           "seconds": {"index_lists": round(t1 - t0, 1), "prices": round(t2 - t1, 1), "volumes": round(t3 - t2, 1)},
           "symbols": {s: dict(rows[s], **allsyms[s]) for s in keep}}
    with open(OUT_JSON, "w") as fh:
        json.dump(out, fh, indent=1)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--time-scan", metavar="NY_TIME", help='mide una pasada ORB, p. ej. "2026-12-02 10:15"')
    a = ap.parse_args()
    with open(SETTINGS) as fh:
        settings = json.load(fh)
    r = build(settings)
    vol_src = {v["vol_source"] for v in r["symbols"].values()}
    print("Lista: %d candidatos (S&P 500 + Nasdaq-100), %d con datos, %d fallidos -> %d valores "
          "entre %s y %s $ con volumen >= %s (%s)." % (
              r["candidates"], r["fetched"], len(r["failed"]), r["kept"],
              settings["universe"]["min_price"], settings["universe"]["max_price"],
              format(settings["universe"]["min_avg_volume"], ","), ", ".join(sorted(vol_src))))
    print("En rango de precio: %d. Tiempo: listas %ss%s, precios %ss, volúmenes %ss." % (
        r["in_price_band"], r["seconds"]["index_lists"], " (caché)" if r["indexes_cached"] else "",
        r["seconds"]["prices"], r["seconds"]["volumes"]))
    if a.time_scan:
        t = time.time()
        rc = os.system('cd %s && python3 trader-scanner/scan.py orb --universe trader/universe.txt '
                       '--now "%s" --no-write --show 5' % (ROOT, a.time_scan.replace('"', "")))
        print("Pasada del escáner ORB: %.1f s (código %d)." % (time.time() - t, rc >> 8))


if __name__ == "__main__":
    sys.exit(main())
