import json, urllib.request, urllib.parse, gzip, os, sys, time
SYMS = "BTC ETH SOL XRP DOGE ADA AVAX LINK DOT LTC BCH UNI AAVE SHIB PEPE WIF BONK TRUMP HYPE ONDO RENDER ARB POL LDO GRT CRV SUSHI FIL XTZ BAT YFI SKY".split()
START, END = "2024-12-01T00:00:00Z", "2026-12-03T00:00:00Z"
out = sys.argv[1]
for s in SYMS:
    f = os.path.join(out, s + ".csv.gz")
    if os.path.exists(f): continue
    rows, tok = [], None
    while True:
        p = {"symbols": s + "/USD", "timeframe": "5Min", "start": START, "end": END, "limit": 10000}
        if tok: p["page_token"] = tok
        u = "https://data.alpaca.markets/v1beta3/crypto/us/bars?" + urllib.parse.urlencode(p)
        for i in range(5):
            try:
                d = json.load(urllib.request.urlopen(u, timeout=30)); break
            except Exception as e:
                time.sleep(3 * (i + 1))
        else:
            raise SystemExit("fallo " + s)
        for b in d["bars"].get(s + "/USD", []):
            rows.append("%s,%s,%s,%s,%s,%s,%s" % (b["t"], b["o"], b["h"], b["l"], b["c"], b["v"], b.get("n", 0)))
        tok = d.get("next_page_token")
        if not tok: break
        time.sleep(0.35)
    with gzip.open(f, "wt") as g: g.write("\n".join(rows))
    print(s, len(rows), rows[0][:10] if rows else "-", flush=True)
