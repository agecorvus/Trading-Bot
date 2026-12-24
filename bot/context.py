#!/usr/bin/env python3
"""Fase 4: noticias y contexto, para cada valor candidato y para el mercado.

Fuentes (todas gratuitas; cada una con caché para no recargar el equipo):
  - Noticias de Alpaca (prioritaria, una petición para todos los valores)    caché 5 min
  - SEC EDGAR submissions: 8-K (con items), 10-Q, 10-K, Form 4, ofertas      caché 30 min
  - Yahoo Finance RSS por valor (solo candidatos)                            caché 10 min
  - RSS de mercado: Reserva Federal, CNBC, MarketWatch                       caché 15 min
  - Resultados: calendario de Nasdaq (hoy y el siguiente día de mercado)     caché 6 h
  - Macro: BLS y BEA (ICS oficiales), calendario FOMC de la Fed y Nasdaq     caché 12 h
  - Congreso: trader-pelosi (índice del House Clerk + PDFs)                  caché 12 h
  - Mercado: SPY, QQQ, VIX y ETF del sector (Yahoo spark, una petición)      caché 3 min

  python3 bot/context.py F BAC          # contexto de esos valores + mercado
  python3 bot/context.py --market       # solo mercado y calendario
  python3 bot/context.py F --json
"""
import argparse
import datetime as dt
import hashlib
import html
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alpaca as alp  # noqa: E402

NY = ZoneInfo("America/New_York")
MAD = ZoneInfo("Europe/Madrid")
UTC = dt.timezone.utc
CACHE_DIR = os.path.join(ROOT, "trader", "state", "cache")
SETTINGS = os.path.join(ROOT, "bot", "settings.json")
BROWSER = "Mozilla/5.0 (X11; Linux x86_64)"
STATUS = {}  # fuente -> "ok" | "caché" | "error: ..."


def _load(folder, name):
    spec = importlib.util.spec_from_file_location("trader_" + name, os.path.join(ROOT, folder, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


NEWS = _load("trader-news", "news")
SCAN = _load("trader-scanner", "scan")

SECTOR_ETF = {
    "information technology": "XLK", "technology": "XLK", "health care": "XLV", "financials": "XLF",
    "consumer discretionary": "XLY", "consumer staples": "XLP", "energy": "XLE", "industrials": "XLI",
    "materials": "XLB", "utilities": "XLU", "real estate": "XLRE", "communication services": "XLC",
}


# ------------------------------------------------------------------ utilidades

def settings():
    with open(SETTINGS) as fh:
        return json.load(fh)


def sec_ua():
    env = alp.load_env()
    ua = env.get("SEC_USER_AGENT") or os.environ.get("SEC_USER_AGENT")
    if not ua:
        with open(os.path.join(ROOT, "trader", "config.json")) as fh:
            ua = json.load(fh).get("sec_user_agent")
    return ua


def http(url, ua=BROWSER, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*", "Accept-Encoding": "identity"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def cached(key, ttl, fn, source=None):
    """Valor de caché si tiene menos de ttl segundos; si la fuente falla, el último válido."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, re.sub(r"[^A-Za-z0-9_.-]", "_", key) + ".json")
    old = None
    if os.path.exists(path):
        with open(path) as fh:
            old = json.load(fh)
        if time.time() - old["ts"] < ttl:
            STATUS.setdefault(source or key, "caché")
            return old["v"]
    try:
        v = fn()
    except Exception as e:  # noqa: BLE001 - una fuente caída no para el resto
        STATUS[source or key] = "error: %s" % str(e)[:120]
        return old["v"] if old else None
    with open(path + ".tmp", "w") as fh:
        json.dump({"ts": time.time(), "v": v}, fh)
    os.replace(path + ".tmp", path)
    STATUS[source or key] = "ok"
    return v


def iso(t):
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def both(t):
    """'10:15 NY (16:15 Madrid)'"""
    t = parse_iso(t) if isinstance(t, str) else t
    return "%s NY (%s Madrid)" % (t.astimezone(NY).strftime("%H:%M"), t.astimezone(MAD).strftime("%H:%M"))


# ------------------------------------------------------------------ clasificación

HIGH = [
    r"\bearnings\b", r"\bresults\b", r"\bguidance\b", r"\boutlook\b", r"\bFDA\b", r"\bacquir", r"\bmerger\b",
    r"\bbuyout\b", r"\btakeover\b", r"\boffering\b", r"\bbankrupt", r"\bchapter 11\b", r"\bhalt", r"\bdelist",
    r"\bSEC (charges|probe|investigation)\b", r"\bfraud\b", r"\brecall", r"\bCEO\b.*\b(resign|steps down|ousted|fired)",
    r"\brestat", r"\bdividend (cut|suspend)", r"\bdowngrade", r"\bupgrade", r"\bdata breach\b|\bcyber",
]
MEDIUM = [
    r"\banalyst", r"\bprice target\b", r"\blawsuit\b|\bsues\b|\bsued\b", r"\bbuyback\b|\brepurchase\b",
    r"\bdividend\b", r"\bcontract\b", r"\bpartnership\b", r"\blayoff", r"\bjob cuts\b", r"\bstrike\b",
    r"\binsider\b", r"\bstake\b", r"\btariff", r"\bFed\b|\bFOMC\b|\bPowell\b|\binflation\b|\bCPI\b|\bjobs report\b",
]
POS = [
    r"\bbeat", r"\btops\b", r"\bpops?\b", r"\bblowout\b", r"\bsurge", r"\bsoar", r"\bjump", r"\brall", r"\bgain", r"\brais(es|ed) (guidance|outlook|forecast|dividend)",
    r"\bupgrade", r"\brecord\b", r"\bstrong\b", r"\bapprov", r"\bwins?\b", r"\bbuyback\b|\brepurchase\b",
    r"\bprice target (raised|hike)", r"\bhigher\b", r"\bbullish\b", r"\bexpan", r"\bpartnership\b", r"\bcontract\b",
]
NEG = [
    r"\bmiss", r"\bplunge", r"\btumble", r"\bslump", r"\bsink", r"\bfall", r"\bdrop", r"\bcut(s)? (guidance|outlook|forecast)",
    r"\bdowngrade", r"\bweak", r"\blawsuit\b|\bsues\b|\bsued\b", r"\bprobe\b|\binvestigation\b", r"\bfraud\b",
    r"\brecall", r"\bbankrupt", r"\blayoff|\bjob cuts\b", r"\bdelist", r"\bhalt", r"\boffering\b", r"\bdilut",
    r"\bresign|\bsteps down\b", r"\bwarn", r"\blower\b", r"\bbearish\b", r"\bloss(es)?\b", r"\bdecline",
]
_HIGH, _MED, _POS, _NEG = [[re.compile(p, re.I) for p in g] for g in (HIGH, MEDIUM, POS, NEG)]


def classify(title, summary=""):
    text = "%s. %s" % (title, summary[:300])
    imp = "alta" if any(p.search(text) for p in _HIGH) else "media" if any(p.search(text) for p in _MED) else "baja"
    pos = sum(1 for p in _POS if p.search(title)) + 0.5 * sum(1 for p in _POS if p.search(summary[:300]))
    neg = sum(1 for p in _NEG if p.search(title)) + 0.5 * sum(1 for p in _NEG if p.search(summary[:300]))
    sent = "+" if pos > neg else "-" if neg > pos else "="
    return sent, imp


def norm_title(t):
    words = re.sub(r"[^a-z0-9 ]", " ", (t or "").lower()).split()
    stop = {"the", "a", "an", "to", "of", "in", "on", "for", "and", "as", "at", "is", "its", "with", "by", "inc", "corp"}
    return " ".join(w for w in words if w not in stop)[:80]


COMMON = set("stock stocks shares share market says said after over amid with from will what this that their about could would than more report reports".split())


def stem(w):
    for suf in ("ing", "ed", "es", "s"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[:-len(suf)]
    return w


def keywords(t, skip=()):
    return {stem(w) for w in norm_title(t).split()
            if (len(w) >= 4 or w.isdigit()) and w not in COMMON and stem(w) not in skip}


def same_story(a, b):
    """Dos titulares del mismo valor con >= 2 palabras clave en común (sin contar el nombre de la empresa)."""
    skip = {stem(w) for s in set(a.get("symbols") or []) | set(b.get("symbols") or []) for w in norm_title(s).split()}
    skip |= {stem(w) for w in a.get("_company", ())}
    return len(keywords(a["title"], skip) & keywords(b["title"], skip)) >= 2


def dedupe(items):
    """Una entrada por historia. Gana la fuente prioritaria (SEC > Alpaca/Fed > Yahoo > resto);
    las repeticiones solo suben el contador 'n'."""
    prio = {"SEC": 0, "Alpaca": 1, "Fed": 1, "Yahoo": 2}
    items = sorted(items, key=lambda x: prio.get(x["source"].split("/")[0], 3))
    out = []
    for it in items:
        dup = next((o for o in out if (it.get("link") and it.get("link") == o.get("link"))
                    or norm_title(it["title"]) == norm_title(o["title"]) or same_story(it, o)), None)
        if dup:
            dup["n"] = dup.get("n", 1) + 1
            order = {"baja": 0, "media": 1, "alta": 2}
            if order[it["imp"]] > order[dup["imp"]]:
                dup["imp"] = it["imp"]
            if dup["sent"] == "=" and it["sent"] != "=":
                dup["sent"] = it["sent"]
            continue
        out.append(dict(it))
    return sorted(out, key=lambda x: x["time"] or "", reverse=True)


def item(source, title, link, t, summary="", symbols=(), sent=None, imp=None):
    s, i = classify(title, summary)
    return {"source": source, "title": html.unescape(title or "").strip(), "link": link, "time": t,
            "summary": html.unescape(re.sub(r"<[^>]+>", " ", summary or ""))[:400].strip(),
            "symbols": list(symbols), "sent": sent or s, "imp": imp or i}


# ------------------------------------------------------------------ titulares

def alpaca_news(symbols, hours):
    a = alp.Alpaca()
    start = iso(dt.datetime.now(UTC) - dt.timedelta(hours=hours))
    key = "alpaca_news_" + hashlib.md5((",".join(sorted(symbols)) + start[:15]).encode()).hexdigest()[:10]

    def fetch():
        p = {"start": start, "sort": "desc"}
        if symbols:
            p["symbols"] = ",".join(symbols)
        return a._req("GET", alp.DATA_URL + "/v1beta1/news", dict(p, limit=50)).get("news", [])
    arts = cached(key, 300, fetch, "Alpaca noticias") or []
    return [item("Alpaca/" + (x.get("source") or "?"), x.get("headline"), x.get("url"), x.get("created_at"),
                 x.get("summary") or "", x.get("symbols") or []) for x in arts]


def company_words(sym):
    p = os.path.join(ROOT, "trader", "state", "universe.json")
    name = ""
    if os.path.exists(p):
        with open(p) as fh:
            name = json.load(fh).get("symbols", {}).get(sym, {}).get("name", "")
    name = re.sub(r"\b(Inc|Corp|Corporation|Company|Co|Ltd|plc|Holdings|Group|Common Stock|Class [A-C])\b\.?", "", name, flags=re.I)
    words = [w for w in re.findall(r"[A-Za-z&']+", name) if len(w) > 2][:2]
    pats = [r"\b%s\b" % re.escape(sym)]
    if words:
        pats.append(r"\b%s\b" % re.escape(" ".join(words)))
        pats.append(r"\b%s\b" % re.escape(words[0]))
    return re.compile("|".join(pats), re.I)


def yahoo_news(sym, hours):
    def fetch():
        data = http(NEWS.YAHOO.format(ticker=sym) if "{ticker}" in NEWS.YAHOO else NEWS.YAHOO % sym)
        return [dict(x, time=iso(x["time"]) if x["time"] else None) for x in NEWS.parse_rss(data, sym)]
    rows = cached("yahoo_rss_" + sym, 600, fetch, "Yahoo RSS") or []
    since = dt.datetime.now(UTC) - dt.timedelta(hours=hours)
    about = company_words(sym)
    return [item("Yahoo", x["title"], x["link"], x["time"], x.get("summary", ""), [sym])
            for x in rows if x["time"] and parse_iso(x["time"]) >= since and about.search(x["title"] or "")]


MARKET_RSS = {
    "Fed": "https://www.federalreserve.gov/feeds/press_all.xml",
    "CNBC": "https://www.cnbc.com/id/100003114/device/rss/rss.html",
    "MarketWatch": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
}


def market_rss(hours):
    out = []
    since = dt.datetime.now(UTC) - dt.timedelta(hours=hours)
    for name, url in MARKET_RSS.items():
        def fetch(url=url):
            root = ET.fromstring(http(url))
            rows = []
            for it in root.iter("item"):
                t = NEWS.parse_time(NEWS._text(it, "pubDate"))
                rows.append({"title": NEWS._text(it, "title"), "link": NEWS._text(it, "link"),
                             "summary": NEWS._text(it, "description"), "time": iso(t) if t else None})
            return rows
        for x in cached("rss_" + name, 900, fetch, "RSS " + name) or []:
            if x["time"] and parse_iso(x["time"]) >= since:
                out.append(item(name, x["title"], x["link"], x["time"], x["summary"]))
    return out


# ------------------------------------------------------------------ SEC

SEC_FORMS = {"8-K": "hecho relevante", "8-K/A": "hecho relevante (corr.)", "10-Q": "informe trimestral",
             "10-K": "informe anual", "4": "compra/venta de directivo", "S-1": "registro de oferta",
             "S-3": "registro de emisión (shelf)", "S-3ASR": "registro de emisión (shelf)", "424B2": "folleto de oferta",
             "424B3": "folleto de oferta", "424B4": "folleto de oferta", "424B5": "folleto de oferta",
             "424B7": "folleto de oferta", "SC 13D": "participación >5 %", "SC 13G": "participación >5 %",
             "SCHEDULE 13D": "participación >5 %", "SCHEDULE 13G": "participación >5 %"}


def cik_of(sym):
    m = cached("sec_tickers", 7 * 86400, lambda: {
        v["ticker"].upper().replace("-", "."): str(v["cik_str"]).zfill(10)
        for v in json.loads(http(NEWS.TICKERS_URL, sec_ua())).values()}, "SEC tickers")
    return (m or {}).get(sym.upper())


def form4_direction(cik, acc, doc):
    """Compras (P) y ventas (S) de un Form 4, en $; None si no se puede leer."""
    xml_doc = doc.split("/")[-1]
    url = "https://www.sec.gov/Archives/edgar/data/%d/%s/%s" % (int(cik), acc.replace("-", ""), xml_doc)

    def fetch():
        root = ET.fromstring(http(url, sec_ua()))
        buy = sell = 0.0
        who = (root.findtext(".//reportingOwner/reportingOwnerId/rptOwnerName") or "").strip()
        for t in root.iter("nonDerivativeTransaction"):
            code = (t.findtext(".//transactionCoding/transactionCode") or "").strip()
            sh = float(t.findtext(".//transactionShares/value") or 0)
            px = float(t.findtext(".//transactionPricePerShare/value") or 0)
            if code == "P":
                buy += sh * px
            elif code == "S":
                sell += sh * px
        return {"who": who, "buy": round(buy), "sell": round(sell)}
    return cached("form4_" + acc, 30 * 86400, fetch, "SEC Form 4")


def sec_filings(sym, days=3):
    cik = cik_of(sym)
    if not cik:
        return [], {"buy": 0, "sell": 0, "n": 0}
    sub = cached("sec_sub_" + cik, 1800, lambda: json.loads(http(
        "https://data.sec.gov/submissions/CIK%s.json" % cik, sec_ua()))["filings"]["recent"], "SEC EDGAR")
    if not sub:
        return [], {"buy": 0, "sell": 0, "n": 0}
    since = (dt.datetime.now(NY) - dt.timedelta(days=days)).date().isoformat()
    out, ins = [], {"buy": 0, "sell": 0, "n": 0}
    n4 = 0
    for i, form in enumerate(sub["form"]):
        if sub["filingDate"][i] < since:
            break
        if form not in SEC_FORMS:
            continue
        acc, doc = sub["accessionNumber"][i], sub["primaryDocument"][i]
        t = sub.get("acceptanceDateTime", [None] * len(sub["form"]))[i] or sub["filingDate"][i] + "T00:00:00Z"
        t = t if t.endswith("Z") else t[:19] + "Z"
        link = "https://www.sec.gov/Archives/edgar/data/%d/%s/%s" % (int(cik), acc.replace("-", ""), doc)
        if form == "4":
            if n4 >= 6:  # tope para no cargar el equipo
                continue
            n4 += 1
            d = form4_direction(cik, acc, doc)
            if d:
                ins["buy"] += d["buy"]
                ins["sell"] += d["sell"]
                ins["n"] += 1
            continue
        items = [x for x in (sub.get("items", [""] * len(sub["form"]))[i] or "").split(",") if x]
        what = ", ".join(NEWS.ITEMS_8K.get(x, x) for x in items if x != "9.01")
        title = "%s %s%s" % (form, SEC_FORMS[form], (": " + what) if what else "")
        equity_offer = form.startswith(("S-1", "424B3", "424B4", "424B5", "424B7"))  # colocación real
        if form.startswith("S-3"):  # registro "shelf": rutinario, no es una venta de acciones en sí
            out.append(item("SEC", "%s registro de emisión (shelf)" % form, link, t, symbols=[sym], sent="=", imp="media"))
            continue
        if form == "424B2":  # deuda/notas estructuradas (los bancos las emiten a diario), no acciones
            title, imp, sent = "424B2 folleto de deuda/notas estructuradas", "baja", "="
            out.append(item("SEC", title, link, t, symbols=[sym], sent=sent, imp=imp))
            continue
        imp = "alta" if (set(items) & NEWS.IMPORTANT_ITEMS or equity_offer or form in ("10-Q", "10-K")) else "media"
        sent = "-" if equity_offer or set(items) & {"1.03", "2.04", "2.06", "3.01", "4.02", "1.05"} else "="
        out.append(item("SEC", title, link, t, symbols=[sym], sent=sent, imp=imp))
    if ins["buy"] or ins["sell"]:
        net = ins["buy"] - ins["sell"]
        out.append(item("SEC", "Form 4 (%d en %d días): directivos compran %s $ y venden %s $" % (
            ins["n"], days, format(ins["buy"], ","), format(ins["sell"], ",")), None,
            dt.datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), symbols=[sym],
            sent="+" if net > 0 else "-" if net < 0 else "=", imp="media" if abs(net) > 1e6 else "baja"))
    return out, ins


# ------------------------------------------------------------------ calendarios

def trading_days(n=2):
    a = alp.Alpaca()
    today = dt.datetime.now(NY).date()
    cal = cached("alpaca_cal_" + today.isoformat(), 86400, lambda: a.calendar(
        today.isoformat(), (today + dt.timedelta(days=10)).isoformat()), "Alpaca calendario") or []
    return [d["date"] for d in cal[:n]], {d["date"]: d for d in cal}


def earnings(days):
    out = {}
    for d in days:
        rows = cached("earn_" + d, 6 * 3600, lambda d=d: json.loads(http(
            "https://api.nasdaq.com/api/calendar/earnings?date=" + d))["data"].get("rows") or [], "Nasdaq resultados") or []
        for r in rows:
            when = {"time-pre-market": "antes de la apertura", "time-after-hours": "tras el cierre"}.get(
                r.get("time"), "hora no confirmada")
            out.setdefault(r["symbol"].upper(), []).append({"date": d, "when": when, "eps_est": r.get("epsForecast")})
    return out


HIGH_MACRO = [
    (r"Employment Situation", "Empleo (NFP)"), (r"^Consumer Price Index", "IPC (CPI)"),
    (r"^Producer Price Index", "IPP (PPI)"), (r"Job Openings and Labor Turnover", "JOLTS"),
    (r"^GDP", "PIB"), (r"Personal Income and Outlays", "Renta y gasto personal (PCE)"),
]
NASDAQ_MEDIUM = [
    (r"^Retail Sales", "Ventas minoristas"), (r"^ISM Manufacturing PMI$", "ISM manufacturero"),
    (r"^ISM Non-Manufacturing PMI$|^ISM Services PMI$", "ISM servicios"), (r"^Initial Jobless Claims$", "Peticiones de paro"),
    (r"Michigan Consumer Sentiment$", "Confianza consumidor Michigan"), (r"^Fed Chair Powell Speaks$", "Discurso de Powell"),
    (r"^Crude Oil Inventories$", "Inventarios de crudo"), (r"^Core PCE Price Index \(MoM\)$", "PCE subyacente"),
]


def _ics_events(url, ua):
    text = http(url, ua).decode("utf-8", "replace").replace("\r\n ", "").replace("\r\n", "\n")
    out = []
    for ev in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S):
        m = re.search(r"^DTSTART(;TZID=[^:]+)?:(\d{8}T\d{6})(Z?)", ev, re.M)
        s = re.search(r"^SUMMARY:(.*)$", ev, re.M)
        if not (m and s):
            continue
        t = dt.datetime.strptime(m.group(2), "%Y%m%dT%H%M%S")
        t = t.replace(tzinfo=UTC) if m.group(3) == "Z" else t.replace(tzinfo=NY)
        out.append({"t": iso(t), "summary": s.group(1).replace("\\,", ",")})
    return out


def fomc_events():
    page = http("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm").decode("utf-8", "replace")
    out = []
    for year in (dt.date.today().year, dt.date.today().year + 1):
        i = page.find("%d FOMC Meetings" % year)
        if i < 0:
            continue
        j = page.find("%d FOMC Meetings" % (year - 1), i)
        txt = " ".join(re.sub(r"<[^>]+>", " ", page[i:j if j > i else i + 40000]).split())
        for mon, d1, d2 in re.findall(r"(January|February|March|April|May|June|July|August|September|October|November|December)"
                                      r"(?:/[A-Z][a-z]+)? (\d+)-(\d+)", txt):
            day = dt.datetime.strptime("%s %s %d 14:00" % (mon, d2, year), "%B %d %Y %H:%M").replace(tzinfo=NY)
            out.append({"t": iso(day), "summary": "FOMC: decisión de tipos (rueda de prensa 14:30 NY)"})
        for d in re.findall(r"Released ([A-Z][a-z]+ \d+, \d{4})", txt):
            day = dt.datetime.strptime(d + " 14:00", "%B %d, %Y %H:%M").replace(tzinfo=NY)
            out.append({"t": iso(day), "summary": "FOMC: actas"})
    return out


def macro_events(days):
    """Eventos de EE. UU. en esos días (fechas NY): [{t, name, imp, source}]."""
    out = []
    bls = cached("ics_bls", 12 * 3600, lambda: _ics_events("https://www.bls.gov/schedule/news_release/bls.ics", sec_ua()), "BLS calendario") or []
    bea = cached("ics_bea", 12 * 3600, lambda: _ics_events(
        "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics", BROWSER), "BEA calendario") or []
    fed = cached("fomc", 12 * 3600, fomc_events, "Fed FOMC") or []
    for src, evs in (("BLS", bls), ("BEA", bea), ("Fed", fed)):
        for e in evs:
            d = parse_iso(e["t"]).astimezone(NY).date().isoformat()
            if d not in days:
                continue
            name = e["summary"] if src == "Fed" else next((n for p, n in HIGH_MACRO if re.search(p, e["summary"])), None)
            if name:
                out.append({"t": e["t"], "name": name, "imp": "alta", "source": src})
    # Nasdaq: eventos secundarios. Su API devuelve el día anterior al pedido: se pide D+1.
    for d in days:
        q = (dt.date.fromisoformat(d) + dt.timedelta(days=1)).isoformat()
        rows = cached("econ_" + d, 6 * 3600, lambda q=q: json.loads(http(
            "https://api.nasdaq.com/api/calendar/economicevents?date=" + q))["data"].get("rows") or [], "Nasdaq macro") or []
        for r in rows:
            if r.get("country") != "United States" or not re.match(r"^\d\d:\d\d$", r.get("gmt", "")):
                continue
            name = next((n for p, n in NASDAQ_MEDIUM if re.search(p, r["eventName"])), None)
            if name:
                t = dt.datetime.strptime(d + " " + r["gmt"], "%Y-%m-%d %H:%M").replace(tzinfo=NY)
                out.append({"t": iso(t), "name": name, "imp": "alta" if "Powell" in name or "Ventas" in name or "ISM" in name else "media",
                            "source": "Nasdaq"})
    uniq = {}
    for e in out:
        uniq.setdefault((e["t"], e["name"]), e)
    return sorted(uniq.values(), key=lambda e: e["t"])


def macro_block(events, now=None, minutes=None):
    """El evento de importancia alta que bloquea propuestas ahora (±minutes), o None."""
    now = now or dt.datetime.now(UTC)
    minutes = settings()["news"]["macro_block_minutes"] if minutes is None else minutes
    for e in events:
        if e["imp"] == "alta" and abs((parse_iso(e["t"]) - now).total_seconds()) <= minutes * 60:
            return e
    return None


# ------------------------------------------------------------------ Congreso

CONGRESS_DB = os.path.join(ROOT, "trader", "state", "congress_rows.json")
CONGRESS_KEEP_DAYS = 60


def congress_rows(doc):
    """Filas con ticker de la salida de `ptr.py new --read --json`."""
    rows = []
    for r in (doc or {}).get("reports", []) if isinstance(doc, dict) else []:
        rep = r.get("report") or {}
        f = r.get("filing") or {}
        for x in rep.get("rows") or []:
            if x.get("ticker"):
                rows.append({"ticker": x["ticker"].upper(), "member": rep.get("name") or f.get("name"),
                             "owner": x.get("owner_name"), "type": x.get("type_name") or x.get("type"),
                             "amount": x.get("amount"), "traded": x.get("date"),
                             "filed": rep.get("filed") or f.get("filed"), "option": bool(x.get("option")),
                             "doc": rep.get("doc_id") or f.get("doc_id"), "url": f.get("url") or r.get("url")})
    return rows


def congress():
    """Operaciones declaradas por congresistas en los últimos 60 días (trader-pelosi).
    Consulta lo nuevo cada 12 h y lo acumula; borra PDFs de más de 60 días."""
    def fetch():
        r = subprocess.run([sys.executable, os.path.join(ROOT, "trader-pelosi", "ptr.py"), "new", "--read", "--json",
                            "--state", os.path.join(ROOT, "trader", "state", "congress.json"),
                            "--pdf-dir", os.path.join(ROOT, "trader", "state", "ptr-pdfs")],
                           capture_output=True, text=True, timeout=600, cwd=ROOT)
        if r.returncode not in (0, 1):  # 1 = nada nuevo
            raise RuntimeError((r.stderr or r.stdout).strip()[:200])
        doc = json.loads(r.stdout) if r.stdout.strip().startswith("{") else {}
        old = []
        if os.path.exists(CONGRESS_DB):
            with open(CONGRESS_DB) as fh:
                old = json.load(fh)
        cut = (dt.date.today() - dt.timedelta(days=CONGRESS_KEEP_DAYS)).isoformat()
        seen, rows = set(), []
        for x in congress_rows(doc) + old:
            k = (x["doc"], x["ticker"], x["type"], x["traded"], x["amount"])
            if k not in seen and (x["filed"] or "") >= cut:
                seen.add(k)
                rows.append(x)
        with open(CONGRESS_DB, "w") as fh:
            json.dump(rows, fh)
        pdir = os.path.join(ROOT, "trader", "state", "ptr-pdfs")
        for fn in os.listdir(pdir) if os.path.isdir(pdir) else []:
            fp = os.path.join(pdir, fn)
            if time.time() - os.path.getmtime(fp) > CONGRESS_KEEP_DAYS * 86400:
                os.remove(fp)
        return len(rows)
    cached("congress_check", 12 * 3600, fetch, "Congreso (PTR)")
    if os.path.exists(CONGRESS_DB):
        with open(CONGRESS_DB) as fh:
            return json.load(fh)
    return []


# ------------------------------------------------------------------ mercado

def market_state(extra=()):
    syms = ["SPY", "QQQ", "^VIX"] + [s for s in extra if s not in ("SPY", "QQQ", "^VIX")]

    def fetch():
        data, _ = SCAN.fetch_spark(syms, "1d", "5m", 0)
        out = {}
        for s, ser in data.items():
            m = ser["meta"]
            price, prev = m.get("regularMarketPrice"), m.get("chartPreviousClose")
            closes = [c for c in ser["c"] if c is not None]
            out[s] = {"price": price, "prev": prev, "pct": round((price / prev - 1) * 100, 2) if price and prev else None,
                      "first": closes[0] if closes else None}
        return out
    st = cached("market_" + "_".join(sorted(syms)), 180, fetch, "Yahoo mercado") or {}
    for s, v in st.items():
        v["trend"] = "sube" if (v["pct"] or 0) > 0.25 else "baja" if (v["pct"] or 0) < -0.25 else "plano"
    return st


def sector_of(sym):
    p = os.path.join(ROOT, "trader", "state", "universe.json")
    if os.path.exists(p):
        with open(p) as fh:
            info = json.load(fh).get("symbols", {}).get(sym, {})
        return info.get("sector") or "", SECTOR_ETF.get((info.get("sector") or "").lower())
    return "", None


# ------------------------------------------------------------------ ensamblado

MARKETY = re.compile(r"\b(stocks?|shares?|market|wall street|s&p|dow|nasdaq|earnings|fed|fomc|powell|rates?|inflation|"
                     r"cpi|jobs|payrolls|economy|recession|treasur|yields?|oil|tariffs?|guidance|forecast|ipo)\b", re.I)


def market_context(hours=12):
    days, cal = trading_days(2)
    ev = macro_events(days)
    st = market_state()
    news = [n for n in dedupe(alpaca_news(["SPY", "QQQ"], hours) + market_rss(hours))
            if n["imp"] != "baja" and MARKETY.search(n["title"])]
    news.sort(key=lambda n: (n["imp"] != "alta", -(parse_iso(n["time"]).timestamp() if n["time"] else 0)))
    spy, vix = st.get("SPY", {}), st.get("^VIX", {})
    v = vix.get("price")
    regime = ("VIX alto (>25): mercado nervioso" if v and v > 25 else "VIX elevado (20-25)" if v and v > 20
              else "VIX tranquilo (<20)" if v else "VIX n/d")
    return {"days": days, "calendar": {d: cal.get(d) for d in days}, "macro": ev, "block": macro_block(ev),
            "state": st, "regime": regime, "news": news[:15],
            "bias": "a favor" if spy.get("trend") == "sube" else "en contra" if spy.get("trend") == "baja" else "neutral"}


def symbol_context(syms, mkt, hours=24, allow_earnings=None):
    if allow_earnings is None:
        allow_earnings = settings()["news"]["allow_earnings"]
    syms = [s.upper() for s in syms]
    earn = earnings(mkt["days"])
    a_news = alpaca_news(syms, hours)
    cong = congress()
    sectors = {s: sector_of(s) for s in syms}
    st = market_state([e for _, e in sectors.values() if e])
    out = {}
    for s in syms:
        sec, ins = sec_filings(s)
        cw = {w.lower() for w in re.findall(r"[A-Za-z]+", company_words(s).pattern)}
        news = dedupe([dict(n, _company=cw) for n in [n for n in a_news if s in n["symbols"]] + yahoo_news(s, hours) + sec])
        score = sum((1 if n["sent"] == "+" else -1 if n["sent"] == "-" else 0) * {"alta": 3, "media": 2, "baja": 1}[n["imp"]]
                    for n in news)
        sector, etf = sectors[s]
        e = earn.get(s)
        block = None
        if e and not allow_earnings:
            block = "presenta resultados %s (%s)" % (e[0]["date"], e[0]["when"])
        elif mkt.get("block"):
            block = "dato macro: %s a las %s" % (mkt["block"]["name"], both(mkt["block"]["t"]))
        strong_neg = [n for n in news if n["sent"] == "-" and n["imp"] == "alta"]
        out[s] = {"news": news[:12], "score": score, "insider": ins, "earnings": e, "sector": sector,
                  "sector_etf": etf, "sector_state": st.get(etf) if etf else None,
                  "congress": [c for c in cong if c["ticker"] == s], "block": block,
                  "warning": strong_neg[0]["title"] if strong_neg else None}
    return out


def render(mkt, syms_ctx):
    L = []
    st = mkt["state"]
    f = lambda k: ("%s %+.2f %%" % (k.replace("^", ""), st[k]["pct"])) if st.get(k, {}).get("pct") is not None else k + " n/d"
    L.append("MERCADO: %s · %s · %s · %s · el mercado va %s" % (f("SPY"), f("QQQ"), f("^VIX"), mkt["regime"], mkt["bias"]))
    for d in mkt["days"]:
        c = mkt["calendar"].get(d) or {}
        L.append("Sesión %s: %s–%s NY%s" % (d, c.get("open"), c.get("close"), "  ⚠️ media jornada" if c.get("close") not in (None, "16:00") else ""))
    if mkt["macro"]:
        L.append("CALENDARIO MACRO:")
        for e in mkt["macro"]:
            t = parse_iso(e["t"])
            L.append("  %s %s %s [%s, %s]" % (t.astimezone(NY).strftime("%a %d"), both(t), e["name"], e["imp"], e["source"]))
    if mkt["block"]:
        L.append("⛔ BLOQUEO AHORA: %s (±15 min)" % mkt["block"]["name"])
    L.append("NOTICIAS DE MERCADO:")
    for n in mkt["news"][:6]:
        L.append("  [%s|%s] %s (%s)" % (n["sent"], n["imp"], n["title"][:110], n["source"]))
    for s, c in syms_ctx.items():
        L.append("")
        ss = c["sector_state"]
        L.append("%s · sector %s%s · puntuación noticias %+d" % (
            s, c["sector"] or "n/d", (" (%s %+.2f %%)" % (c["sector_etf"], ss["pct"])) if ss and ss.get("pct") is not None else "", c["score"]))
        if c["earnings"]:
            L.append("  📅 Resultados: " + "; ".join("%s %s" % (e["date"], e["when"]) for e in c["earnings"]))
        if c["block"]:
            L.append("  ⛔ NO PROPONER: " + c["block"])
        if c["warning"]:
            L.append("  ⚠️ Noticia negativa importante: " + c["warning"][:110])
        if c["insider"]["buy"] or c["insider"]["sell"]:
            L.append("  Directivos (Form 4): compran %s $, venden %s $" % (format(c["insider"]["buy"], ","), format(c["insider"]["sell"], ",")))
        for x in c["congress"][:3]:
            L.append("  Congreso: %s %s %s (%s, operado %s, declarado %s)" % (x["member"], x["type"], x["ticker"], x["amount"], x["traded"], x["filed"]))
        for n in c["news"][:5]:
            L.append("  [%s|%s] %s (%s%s)" % (n["sent"], n["imp"], n["title"][:110], n["source"],
                                              ", ×%d" % n["n"] if n.get("n", 1) > 1 else ""))
        if not c["news"]:
            L.append("  Sin noticias en las últimas 24 h.")
    L.append("")
    L.append("Fuentes: " + ", ".join("%s=%s" % (k, v) for k, v in sorted(STATUS.items())))
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("symbols", nargs="*")
    ap.add_argument("--market", action="store_true")
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--allow-earnings", action="store_true", default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    mkt = market_context(min(a.hours, 12))
    sc = {} if a.market else symbol_context(a.symbols, mkt, a.hours, a.allow_earnings) if a.symbols else {}
    if a.json:
        print(json.dumps({"market": mkt, "symbols": sc, "sources": STATUS}, indent=1, ensure_ascii=False, default=str))
    else:
        print(render(mkt, sc))
        print("Tiempo: %.1f s" % (time.time() - t0))


if __name__ == "__main__":
    main()
