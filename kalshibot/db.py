"""SQLite store: every run, market snapshot, decision (and why), trade, settlement and review."""
import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, ts TEXT, mode TEXT, rule_version TEXT, duration_s REAL,
    n_events INTEGER, n_snapshots INTEGER, n_candidates INTEGER, n_trades INTEGER,
    month_spent REAL, warnings TEXT
);
CREATE TABLE IF NOT EXISTS snapshots (          -- one row per market per run (stored when changed)
    id INTEGER PRIMARY KEY, run_id INTEGER, ts TEXT, event TEXT, ticker TEXT, series TEXT,
    station TEXT, kind TEXT, strike_type TEXT, floor REAL, cap REAL, label TEXT, lead_h REAL,
    model_p REAL, yes_bid REAL, yes_ask REAL, no_ask REAL, yes_ask_size REAL, no_ask_size REAL,
    event_volume REAL, observed REAL, obs_driven INTEGER, center REAL, divergence REAL
);
CREATE INDEX IF NOT EXISTS snap_event ON snapshots(event);
CREATE INDEX IF NOT EXISTS snap_ticker ON snapshots(ticker, id);
CREATE TABLE IF NOT EXISTS forecasts (          -- the model's reasoning for one event in one run
    run_id INTEGER, ts TEXT, event TEXT, station TEXT, kind TEXT, center REAL, observed REAL,
    obs_driven INTEGER, notes TEXT, PRIMARY KEY (run_id, event)
);
CREATE TABLE IF NOT EXISTS decisions (          -- every candidate considered, traded or not, and why
    id INTEGER PRIMARY KEY, run_id INTEGER, ts TEXT, strategy TEXT, event TEXT, ticker TEXT,
    side TEXT, price REAL, model_p REAL, adj_p REAL, edge REAL, action TEXT, reason TEXT
);
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY, run_id INTEGER, ts TEXT, mode TEXT, strategy TEXT, rule_version TEXT,
    ticker TEXT, event TEXT, series TEXT, label TEXT, side TEXT, price REAL, count INTEGER, cost REAL,
    model_p REAL, adj_p REAL, edge REAL, lead_h REAL, reason TEXT, context TEXT,
    order_id TEXT, status TEXT, result TEXT, payout REAL, pnl REAL, settled_ts TEXT
);
CREATE TABLE IF NOT EXISTS settlements (
    ticker TEXT PRIMARY KEY, event TEXT, series TEXT, result TEXT, value REAL, settled_ts TEXT
);
CREATE TABLE IF NOT EXISTS biases (
    ts TEXT, station TEXT, kind TEXT, source TEXT, truth TEXT, value REAL, n INTEGER,
    PRIMARY KEY (ts, station, kind, source)
);
CREATE TABLE IF NOT EXISTS arb_scans (
    id INTEGER PRIMARY KEY, ts TEXT, duration_s REAL, n_events INTEGER, n_brackets INTEGER,
    best_yes_margin REAL, best_yes_event TEXT, best_no_margin REAL, best_no_event TEXT,
    n_opportunities INTEGER, opportunities TEXT
);
CREATE TABLE IF NOT EXISTS backtests (
    id INTEGER PRIMARY KEY, ts TEXT, variant TEXT, params TEXT, is_current INTEGER,
    n_trades INTEGER, wins INTEGER, staked REAL, pnl REAL, roi REAL, avg_return REAL
);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY, ts TEXT, gate_passed INTEGER, summary TEXT, advice TEXT
);
"""


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.con = sqlite3.connect(path)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(SCHEMA)
        self._migrate()

    def _migrate(self):
        """Add columns introduced after a database was created."""
        for table, col, typ in (("snapshots", "divergence", "REAL"),):
            cols = {r[1] for r in self.con.execute(f"PRAGMA table_info({table})")}
            if col not in cols:
                self.con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        self.con.commit()

    def insert(self, table: str, row: dict) -> int:
        row = {k: (json.dumps(v, default=str) if isinstance(v, (dict, list)) else v) for k, v in row.items()}
        cols = ",".join(row)
        cur = self.con.execute(f"INSERT OR REPLACE INTO {table} ({cols}) VALUES ({','.join('?' * len(row))})",
                               list(row.values()))
        self.con.commit()
        return cur.lastrowid

    def insert_many(self, table: str, rows: list[dict]) -> None:
        if not rows:
            return
        cols = list(rows[0])
        self.con.executemany(f"INSERT OR REPLACE INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                             [[r[c] for c in cols] for r in rows])
        self.con.commit()

    def update(self, table: str, key: str, value, fields: dict) -> None:
        sets = ",".join(f"{k}=?" for k in fields)
        self.con.execute(f"UPDATE {table} SET {sets} WHERE {key}=?", [*fields.values(), value])
        self.con.commit()

    def q(self, sql: str, args=()) -> list[sqlite3.Row]:
        return self.con.execute(sql, args).fetchall()

    def one(self, sql: str, args=()):
        r = self.con.execute(sql, args).fetchone()
        return r[0] if r else None

    def prune(self, keep_days: int = 120) -> None:
        """Bound the file size: old raw snapshots/decisions go; trades, settlements and reviews stay."""
        cutoff = f"-{keep_days} days"
        self.con.execute("DELETE FROM snapshots WHERE ts < datetime('now', ?)", (cutoff,))
        self.con.execute("DELETE FROM decisions WHERE ts < datetime('now', ?)", (cutoff,))
        self.con.execute("DELETE FROM forecasts WHERE ts < datetime('now', ?)", (cutoff,))
        self.con.execute("DELETE FROM settlements WHERE settled_ts < datetime('now', ?) AND ticker NOT IN "
                         "(SELECT ticker FROM trades)", (f"-{keep_days + 30} days",))
        self.con.execute("DELETE FROM backtests WHERE ts NOT IN (SELECT DISTINCT ts FROM backtests ORDER BY ts DESC LIMIT 30)")
        self.con.execute("DELETE FROM arb_scans WHERE ts < datetime('now', ?)", (cutoff,))
        self.con.commit()
        self.con.execute("VACUUM")

    # --- convenience ---
    def spent(self, mode: str, since_iso: str, event: str | None = None) -> float:
        sql = "SELECT COALESCE(SUM(cost),0) FROM trades WHERE mode=? AND ts>=? AND status!='cancelled'"
        args = [mode, since_iso]
        if event:
            sql += " AND event=?"
            args.append(event)
        return round(self.one(sql, args), 2)

    def open_tickers(self, mode: str) -> set:
        return {r[0] for r in self.q("SELECT ticker FROM trades WHERE mode=? AND status='open'", (mode,))}

    def last_snapshots(self) -> dict:
        """Latest stored snapshot per ticker, for change detection."""
        rows = self.q("""SELECT s.ticker, s.model_p, s.yes_ask, s.no_ask FROM snapshots s
                         JOIN (SELECT ticker, MAX(id) mid FROM snapshots GROUP BY ticker) l ON s.id = l.mid""")
        return {r["ticker"]: (r["model_p"], r["yes_ask"], r["no_ask"]) for r in rows}
