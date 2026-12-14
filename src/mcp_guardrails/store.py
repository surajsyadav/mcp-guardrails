"""SQLite storage for API keys and the audit log."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

KEY_PREFIX = "mcpg_"
MAX_RESULT_CHARS = 200_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS api_keys (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    key_hash    TEXT NOT NULL UNIQUE,
    groups      TEXT NOT NULL,
    created_at  REAL NOT NULL,
    expires_at  REAL,
    revoked_at  REAL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL NOT NULL,
    key_id      TEXT,
    key_name    TEXT,
    tool        TEXT NOT NULL,
    arguments   TEXT NOT NULL,
    outcome     TEXT NOT NULL,
    detail      TEXT,
    result      TEXT,
    duration_ms REAL
);
CREATE INDEX IF NOT EXISTS audit_by_key ON audit_log (key_id, ts);
"""


@dataclass(frozen=True)
class Principal:
    """The caller behind a valid API key."""

    key_id: str
    name: str
    groups: frozenset[str]


def hash_key(plaintext: str) -> str:
    """Hash an API key for storage.

    Keys are 256-bit random tokens, so a fast hash is enough: there is nothing to brute-force,
    unlike a human-chosen password. Only this hash is stored.
    """
    return hashlib.sha256(plaintext.encode()).hexdigest()


class Store:
    """API keys and the audit log, in one SQLite file."""

    def __init__(self, path: str | Path = ":memory:", clock: Callable[[], float] = time.time) -> None:
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._clock = clock
        with self._lock:
            self._db.executescript(SCHEMA)

    # API keys

    def create_key(self, name: str, groups: Iterable[str], days: float | None = 30) -> tuple[str, str]:
        """Create a key and return ``(key_id, plaintext)``.

        The plaintext is not stored, so it can't be shown again. ``days=None`` or ``0`` means the
        key never expires.
        """
        clean = sorted({g.strip() for g in groups if g and g.strip()})
        plaintext = KEY_PREFIX + secrets.token_urlsafe(32)
        key_id = "key_" + secrets.token_hex(4)
        now = self._clock()
        expires_at = now + days * 86_400 if days else None
        with self._lock:
            self._db.execute(
                "INSERT INTO api_keys (id, name, key_hash, groups, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
                (key_id, name, hash_key(plaintext), ",".join(clean), now, expires_at),
            )
        return key_id, plaintext

    def verify(self, plaintext: str | None) -> Principal | None:
        """Return the principal for a valid key, or ``None`` if it's missing, unknown, expired or revoked."""
        if not plaintext or not plaintext.startswith(KEY_PREFIX):
            return None
        with self._lock:
            row = self._db.execute("SELECT * FROM api_keys WHERE key_hash = ?", (hash_key(plaintext),)).fetchone()
        if row is None or row["revoked_at"] is not None:
            return None
        if row["expires_at"] is not None and row["expires_at"] <= self._clock():
            return None
        groups = frozenset(g for g in row["groups"].split(",") if g)
        return Principal(key_id=row["id"], name=row["name"], groups=groups)

    def revoke(self, key_id: str) -> bool:
        """Revoke a key. Returns ``False`` if it doesn't exist or was already revoked."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE api_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (self._clock(), key_id)
            )
        return cur.rowcount == 1

    def list_keys(self) -> list[dict[str, Any]]:
        """All keys, without their hashes."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id, name, groups, created_at, expires_at, revoked_at FROM api_keys ORDER BY created_at"
            ).fetchall()
        return [dict(r) for r in rows]

    # Audit log

    def record(
        self,
        *,
        principal: Principal | None,
        tool: str,
        arguments: Any,
        outcome: str,
        detail: str | None = None,
        result: Any = None,
        duration_ms: float | None = None,
    ) -> None:
        """Write one audit entry. ``outcome`` is ``ok``, ``denied`` or ``error``."""
        args_json = json.dumps(arguments, default=str, ensure_ascii=False)[:2_000]
        result_json = None
        if result is not None:
            result_json = json.dumps(result, default=str, ensure_ascii=False)
            if len(result_json) > MAX_RESULT_CHARS:
                result_json, detail = None, (detail or "") + " (result too large to keep)"
        with self._lock:
            self._db.execute(
                "INSERT INTO audit_log (ts, key_id, key_name, tool, arguments, outcome, detail, result, duration_ms)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self._clock(),
                    principal.key_id if principal else None,
                    principal.name if principal else None,
                    tool,
                    args_json,
                    outcome,
                    detail,
                    result_json,
                    duration_ms,
                ),
            )

    def recent_results(self, key_id: str, since: float, exclude_tools: Iterable[str] = ()) -> list[Any]:
        """Results of this key's successful tool calls since ``since``, oldest first."""
        excluded = list(exclude_tools)
        sql = "SELECT tool, result FROM audit_log WHERE key_id = ? AND outcome = 'ok' AND ts >= ? AND result IS NOT NULL"
        with self._lock:
            rows = self._db.execute(sql + " ORDER BY id", (key_id, since)).fetchall()
        return [json.loads(r["result"]) for r in rows if r["tool"] not in excluded]

    def audit_tail(self, limit: int = 20) -> list[dict[str, Any]]:
        """The latest audit entries, newest first, without stored results."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id, ts, key_id, key_name, tool, arguments, outcome, detail, duration_ms"
                " FROM audit_log ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
