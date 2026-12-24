"""Registro en SQLite de todas las propuestas (aprobadas, rechazadas, caducadas...). La fase 9 lo amplía."""
import datetime as dt
import json
import os
import sqlite3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "trader", "state", "bot.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS proposals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_utc TEXT NOT NULL, created_ny TEXT, weekday TEXT, window TEXT,
  kind TEXT DEFAULT 'buy', mode TEXT, symbol TEXT, setup TEXT,
  entry REAL, stop REAL, target REAL, qty INTEGER, invested REAL,
  p_target REAL, p_stop REAL, p_neither REAL, cond_pct REAL, avg_r REAL, ev_usd REAL,
  confidence TEXT, news_score INTEGER, news_json TEXT, context_json TEXT, order_json TEXT,
  status TEXT NOT NULL DEFAULT 'pending',   -- pending/approved/rejected/expired/requoted/failed/filled
  decided_utc TEXT, message_id INTEGER, order_id TEXT, fill_price REAL, fill_utc TEXT,
  exit_price REAL, exit_utc TEXT, exit_reason TEXT, pnl_usd REAL, note TEXT, parent_id INTEGER
);
CREATE INDEX IF NOT EXISTS ix_prop_status ON proposals(status);
CREATE TABLE IF NOT EXISTS candidates (   -- fase 9: TODO setup evaluado, se compre o no
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_utc TEXT, day TEXT, time_ny TEXT, weekday TEXT, window TEXT, mode TEXT,
  symbol TEXT, sector TEXT, setup TEXT, trigger_at TEXT, price REAL, or_high REAL, or_low REAL,
  entry REAL, stop REAL, target REAL, cond_pct REAL, p_target REAL, p_stop REAL,
  decision TEXT,           -- propuesta / descartado
  reason TEXT, proposal_id INTEGER, flat_by TEXT,
  outcome TEXT, exit_price REAL, exit_time TEXT, r_mult REAL, resolved INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_cand_day ON candidates(day);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, utc TEXT, kind TEXT, text TEXT
);
"""


def conn():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    cols = {r[1] for r in c.execute("PRAGMA table_info(proposals)")}
    if "auto" not in cols:  # 2026-12-03: compras automáticas
        c.execute("ALTER TABLE proposals ADD COLUMN auto INTEGER DEFAULT 0")
    return c


def now_utc():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def insert(p):
    cols = [k for k in p if k != "id"]
    vals = [json.dumps(p[k], ensure_ascii=False, default=str) if isinstance(p[k], (dict, list)) else p[k] for k in cols]
    with conn() as c:
        cur = c.execute("INSERT INTO proposals (%s) VALUES (%s)" % (",".join(cols), ",".join("?" * len(cols))), vals)
        return cur.lastrowid


def update(pid, **kw):
    if not kw:
        return
    vals = [json.dumps(v, ensure_ascii=False, default=str) if isinstance(v, (dict, list)) else v for v in kw.values()]
    with conn() as c:
        c.execute("UPDATE proposals SET %s WHERE id=?" % ",".join("%s=?" % k for k in kw), vals + [pid])


def get(pid):
    with conn() as c:
        r = c.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
    return dict(r) if r else None


def pending():
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM proposals WHERE status='pending'")]


def recent_symbols(minutes=60):
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with conn() as c:
        return {r[0] for r in c.execute("SELECT symbol FROM proposals WHERE created_utc>=?", (since,))}


def log(kind, text):
    with conn() as c:
        c.execute("INSERT INTO events (utc, kind, text) VALUES (?,?,?)", (now_utc(), kind, text))


def auto_today(day):
    """Compras automáticas reales (no pruebas) enviadas ese día NY ('YYYY-MM-DD')."""
    with conn() as c:
        return c.execute("SELECT COUNT(*) FROM proposals WHERE auto=1 AND mode!='test' AND created_ny LIKE ? "
                         "AND status IN ('approved','filled')", (day + "%",)).fetchone()[0]


def open_rows():
    """Compras reales (no pruebas) con orden en Alpaca y sin salida registrada."""
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM proposals WHERE kind='buy' AND mode!='test' AND status IN ('approved','filled') "
            "AND order_id IS NOT NULL AND exit_utc IS NULL ORDER BY id")]


def insert_candidate(row):
    cols = list(row)
    with conn() as c:
        return c.execute("INSERT INTO candidates (%s) VALUES (%s)" % (",".join(cols), ",".join("?" * len(cols))),
                         [row[k] for k in cols]).lastrowid


def rows(sql, args=()):
    with conn() as c:
        return [dict(r) for r in c.execute(sql, args)]
