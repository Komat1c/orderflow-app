"""SQLite state store (standard library, works on Android).

Holds trades (as JSON documents) and small key-value state such as the kill switch and
daily statistics. Every engine state change is written immediately, so a restart (or the
phone killing the app) loses nothing that reconciliation cannot rebuild.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from orderflow.execution.models import ManagedTrade, TradeState

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    trade_id   TEXT PRIMARY KEY,
    symbol     TEXT NOT NULL,
    state      TEXT NOT NULL,
    created_ts TEXT NOT NULL,
    closed_ts  TEXT,
    doc        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS trades_state ON trades (state);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class StateStore:
    def __init__(self, path: str | Path) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    def save_trade(self, t: ManagedTrade) -> None:
        self._db.execute(
            "INSERT INTO trades (trade_id, symbol, state, created_ts, closed_ts, doc) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(trade_id) DO UPDATE SET state=excluded.state, "
            "closed_ts=excluded.closed_ts, doc=excluded.doc",
            (
                t.trade_id,
                t.symbol,
                t.state.value,
                t.created_ts.isoformat(),
                t.closed_ts.isoformat() if t.closed_ts else None,
                json.dumps(t.to_dict()),
            ),
        )
        self._db.commit()

    def active_trades(self) -> list[ManagedTrade]:
        rows = self._db.execute(
            "SELECT doc FROM trades WHERE state IN (?, ?) ORDER BY created_ts",
            (TradeState.PENDING_ENTRY.value, TradeState.OPEN.value),
        ).fetchall()
        return [ManagedTrade.from_dict(json.loads(r[0])) for r in rows]

    def trades_since(self, ts: datetime) -> list[ManagedTrade]:
        rows = self._db.execute(
            "SELECT doc FROM trades WHERE created_ts >= ? ORDER BY created_ts", (ts.isoformat(),)
        ).fetchall()
        return [ManagedTrade.from_dict(json.loads(r[0])) for r in rows]

    def get(self, key: str, default: Any = None) -> Any:
        row = self._db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return default if row is None else json.loads(row[0])

    def put(self, key: str, value: Any) -> None:
        self._db.execute(
            "INSERT INTO kv (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )
        self._db.commit()
