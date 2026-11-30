"""Persistencia: velas, señales, trades manuales, alertas enviadas y clave/valor.

* Si existe ``DATABASE_URL`` (Postgres: Supabase, Neon, etc.) se usa esa base, que
  sobrevive a reinicios y la comparten el dashboard y el worker.
* Si no, SQLite local en ``BTCDASH_DB_PATH`` (por defecto ``data/btcdash.sqlite``).

El SQL es el subconjunto común de SQLite >= 3.24 y Postgres (ON CONFLICT, BIGINT,
DOUBLE PRECISION). Los parámetros se escriben con ``?`` y se traducen a ``%s``.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

import pandas as pd

from ..config import get_secret
from .provider import OHLCV_COLUMNS

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS candles (
        symbol TEXT NOT NULL, tf TEXT NOT NULL, ts BIGINT NOT NULL,
        open DOUBLE PRECISION, high DOUBLE PRECISION, low DOUBLE PRECISION,
        close DOUBLE PRECISION, volume DOUBLE PRECISION,
        PRIMARY KEY (symbol, tf, ts))""",
    """CREATE TABLE IF NOT EXISTS signals (
        id TEXT PRIMARY KEY, created_ms BIGINT, symbol TEXT, tf TEXT, strategy TEXT,
        direction TEXT, bar_ms BIGINT, entry DOUBLE PRECISION, sl DOUBLE PRECISION,
        tp DOUBLE PRECISION, rr_net DOUBLE PRECISION, score INTEGER, status TEXT,
        exit_price DOUBLE PRECISION, exit_ms BIGINT, r_multiple DOUBLE PRECISION,
        source TEXT, reasons TEXT)""",
    "CREATE INDEX IF NOT EXISTS idx_signals_status ON signals (status)",
    """CREATE TABLE IF NOT EXISTS trades (
        id TEXT PRIMARY KEY, opened_ms BIGINT, symbol TEXT, direction TEXT,
        entry DOUBLE PRECISION, sl DOUBLE PRECISION, tp DOUBLE PRECISION,
        qty DOUBLE PRECISION, leverage DOUBLE PRECISION, strategy TEXT, notes TEXT,
        status TEXT, exit_price DOUBLE PRECISION, closed_ms BIGINT,
        pnl_usd DOUBLE PRECISION, r_multiple DOUBLE PRECISION)""",
    """CREATE TABLE IF NOT EXISTS alerts (
        key TEXT PRIMARY KEY, sent_ms BIGINT, kind TEXT, channels TEXT, message TEXT)""",
    """CREATE TABLE IF NOT EXISTS kv (
        key TEXT PRIMARY KEY, value TEXT, updated_ms BIGINT)""",
]

SIGNAL_COLUMNS = ["id", "created_ms", "symbol", "tf", "strategy", "direction", "bar_ms", "entry", "sl", "tp",
                  "rr_net", "score", "status", "exit_price", "exit_ms", "r_multiple", "source", "reasons"]
TRADE_COLUMNS = ["id", "opened_ms", "symbol", "direction", "entry", "sl", "tp", "qty", "leverage", "strategy",
                 "notes", "status", "exit_price", "closed_ms", "pnl_usd", "r_multiple"]


def _now_ms() -> int:
    return int(time.time() * 1000)


class Store:
    def __init__(self, url: str | None = None, sqlite_path: str | None = None):
        self._lock = threading.RLock()
        url = url if url is not None else get_secret("DATABASE_URL")
        if url:
            import psycopg  # import diferido: solo con Postgres

            self.backend = "postgres"
            self.location = url.split("@")[-1].split("?")[0]  # sin credenciales
            self.conn = psycopg.connect(url, autocommit=True)
        else:
            path = sqlite_path or os.environ.get("BTCDASH_DB_PATH", "data/btcdash.sqlite")
            if path != ":memory:":
                Path(path).parent.mkdir(parents=True, exist_ok=True)
            self.backend = "sqlite"
            self.location = path
            self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            self.conn.execute("PRAGMA journal_mode=WAL")
        for stmt in SCHEMA:
            self._exec(stmt)

    # -- bajo nivel ----------------------------------------------------------
    def _sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.backend == "postgres" else sql

    def _exec(self, sql: str, params=()):
        with self._lock:
            cur = self.conn.cursor()
            cur.execute(self._sql(sql), params)
            return cur

    def _many(self, sql: str, rows):
        rows = list(rows)
        if not rows:
            return
        with self._lock:
            cur = self.conn.cursor()
            if self.backend == "sqlite":
                cur.execute("BEGIN")
                cur.executemany(sql, rows)
                cur.execute("COMMIT")
            else:
                cur.executemany(self._sql(sql), rows)

    def _query(self, sql: str, params=()) -> list:
        cur = self._exec(sql, params)
        return cur.fetchall()

    def close(self):
        with self._lock:
            self.conn.close()

    # -- velas ---------------------------------------------------------------
    def upsert_candles(self, symbol: str, tf: str, rows: list) -> int:
        clean = [(symbol, tf, int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5] or 0))
                 for r in rows if r and r[0] is not None and r[4] is not None]
        self._many(
            "INSERT INTO candles (symbol, tf, ts, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT (symbol, tf, ts) DO UPDATE SET open=excluded.open, high=excluded.high, "
            "low=excluded.low, close=excluded.close, volume=excluded.volume",
            clean,
        )
        return len(clean)

    def candle_range(self, symbol: str, tf: str):
        row = self._query("SELECT MIN(ts), MAX(ts), COUNT(*) FROM candles WHERE symbol=? AND tf=?", (symbol, tf))[0]
        if not row or row[0] is None:
            return None
        return int(row[0]), int(row[1]), int(row[2])

    def load_candles(self, symbol: str, tf: str, start_ms: int | None = None, end_ms: int | None = None) -> pd.DataFrame:
        sql = "SELECT ts, open, high, low, close, volume FROM candles WHERE symbol=? AND tf=?"
        params: list = [symbol, tf]
        if start_ms is not None:
            sql += " AND ts >= ?"
            params.append(int(start_ms))
        if end_ms is not None:
            sql += " AND ts <= ?"
            params.append(int(end_ms))
        sql += " ORDER BY ts"
        rows = self._query(sql, tuple(params))
        df = pd.DataFrame(rows, columns=OHLCV_COLUMNS)
        if not df.empty:
            df["ts"] = df["ts"].astype("int64")
            for c in OHLCV_COLUMNS[1:]:
                df[c] = df[c].astype(float)
        return df

    def prune_candles(self, symbol: str, tf: str, keep_from_ms: int) -> None:
        self._exec("DELETE FROM candles WHERE symbol=? AND tf=? AND ts < ?", (symbol, tf, int(keep_from_ms)))

    # -- señales -------------------------------------------------------------
    def add_signal(self, sig: dict) -> str:
        row = {c: sig.get(c) for c in SIGNAL_COLUMNS}
        row["id"] = row["id"] or uuid.uuid4().hex[:12]
        row["created_ms"] = row["created_ms"] or _now_ms()
        row["status"] = row["status"] or "OPEN"
        if isinstance(row["reasons"], (list, dict)):
            row["reasons"] = json.dumps(row["reasons"], ensure_ascii=False)
        cols = ", ".join(SIGNAL_COLUMNS)
        marks = ", ".join("?" for _ in SIGNAL_COLUMNS)
        self._exec(f"INSERT INTO signals ({cols}) VALUES ({marks}) ON CONFLICT (id) DO NOTHING",
                   tuple(row[c] for c in SIGNAL_COLUMNS))
        return row["id"]

    def update_signal(self, sig_id: str, **values) -> None:
        values = {k: v for k, v in values.items() if k in SIGNAL_COLUMNS and k != "id"}
        if not values:
            return
        sets = ", ".join(f"{k}=?" for k in values)
        self._exec(f"UPDATE signals SET {sets} WHERE id=?", (*values.values(), sig_id))

    def signals(self, status: str | None = None, since_ms: int | None = None, limit: int = 2000) -> pd.DataFrame:
        sql = f"SELECT {', '.join(SIGNAL_COLUMNS)} FROM signals WHERE 1=1"
        params: list = []
        if status:
            sql += " AND status=?"
            params.append(status)
        if since_ms is not None:
            sql += " AND bar_ms >= ?"
            params.append(int(since_ms))
        sql += " ORDER BY bar_ms DESC LIMIT ?"
        params.append(int(limit))
        return pd.DataFrame(self._query(sql, tuple(params)), columns=SIGNAL_COLUMNS)

    def signal_exists(self, sig_id: str) -> bool:
        return bool(self._query("SELECT 1 FROM signals WHERE id=?", (sig_id,)))

    # -- trades manuales -----------------------------------------------------
    def add_trade(self, trade: dict) -> str:
        row = {c: trade.get(c) for c in TRADE_COLUMNS}
        row["id"] = row["id"] or uuid.uuid4().hex[:12]
        row["opened_ms"] = row["opened_ms"] or _now_ms()
        row["status"] = row["status"] or "OPEN"
        cols = ", ".join(TRADE_COLUMNS)
        marks = ", ".join("?" for _ in TRADE_COLUMNS)
        self._exec(f"INSERT INTO trades ({cols}) VALUES ({marks})", tuple(row[c] for c in TRADE_COLUMNS))
        return row["id"]

    def update_trade(self, trade_id: str, **values) -> None:
        values = {k: v for k, v in values.items() if k in TRADE_COLUMNS and k != "id"}
        if values:
            sets = ", ".join(f"{k}=?" for k in values)
            self._exec(f"UPDATE trades SET {sets} WHERE id=?", (*values.values(), trade_id))

    def delete_trade(self, trade_id: str) -> None:
        self._exec("DELETE FROM trades WHERE id=?", (trade_id,))

    def trades(self, limit: int = 1000) -> pd.DataFrame:
        rows = self._query(f"SELECT {', '.join(TRADE_COLUMNS)} FROM trades ORDER BY opened_ms DESC LIMIT ?", (int(limit),))
        return pd.DataFrame(rows, columns=TRADE_COLUMNS)

    # -- alertas (deduplicación) --------------------------------------------
    def claim_alert(self, key: str, kind: str, message: str) -> bool:
        """Reserva la clave de alerta. True si es nueva (hay que enviarla)."""
        cur = self._exec("INSERT INTO alerts (key, sent_ms, kind, channels, message) VALUES (?,?,?,?,?) "
                         "ON CONFLICT (key) DO NOTHING", (key, _now_ms(), kind, "", message[:2000]))
        return (cur.rowcount or 0) > 0

    def set_alert_channels(self, key: str, channels: str) -> None:
        self._exec("UPDATE alerts SET channels=? WHERE key=?", (channels, key))

    def release_alert(self, key: str) -> None:
        self._exec("DELETE FROM alerts WHERE key=?", (key,))

    def alerts(self, limit: int = 300) -> pd.DataFrame:
        rows = self._query("SELECT key, sent_ms, kind, channels, message FROM alerts ORDER BY sent_ms DESC LIMIT ?",
                           (int(limit),))
        return pd.DataFrame(rows, columns=["key", "sent_ms", "kind", "channels", "message"])

    # -- clave / valor -------------------------------------------------------
    def kv_set(self, key: str, value) -> None:
        self._exec("INSERT INTO kv (key, value, updated_ms) VALUES (?,?,?) ON CONFLICT (key) DO UPDATE "
                   "SET value=excluded.value, updated_ms=excluded.updated_ms",
                   (key, json.dumps(value, ensure_ascii=False, default=str), _now_ms()))

    def kv_get(self, key: str, default=None):
        rows = self._query("SELECT value FROM kv WHERE key=?", (key,))
        if not rows:
            return default
        try:
            return json.loads(rows[0][0])
        except Exception:
            return default
