"""SQLite persistence and background generation for LLM search terms (Suchbegriffe).

The search-term expansion (German 1-3-word Cookidoo queries derived from the taste
profile, favorites/banned examples and the virtual pantry) runs on a cron and is
re-generated in the background only when the underlying data actually changes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import datetime, timezone
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

_LOGGER = logging.getLogger(__name__)

SCHEMA_VERSION = 1

TABLE_SEARCH_TERMS = "search_terms"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class SearchTermsSqliteStorage:
    """Non-blocking SQLite storage manager for cached LLM search terms."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

    @property
    def db_path(self) -> str:
        return self._db_path

    def _get_connection(self) -> sqlite3.Connection:
        if self._conn is None:
            if self._db_path != ":memory:":
                Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(
                self._db_path,
                check_same_thread=False,
                timeout=30.0,
            )
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA foreign_keys = ON;")
            if self._db_path != ":memory:":
                with contextlib.suppress(Exception):
                    self._conn.execute("PRAGMA journal_mode = WAL;")
            self._ensure_schema()
        return self._conn

    def _ensure_schema(self) -> None:
        conn = self._conn
        assert conn is not None
        conn.execute(
            "CREATE TABLE IF NOT EXISTS search_terms ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "queries TEXT NOT NULL, "
            "signature TEXT NOT NULL, "
            "created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL"
            ");"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_search_terms_signature "
            "ON search_terms (signature);"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS search_terms_meta ("
            "key TEXT PRIMARY KEY, "
            "value TEXT NOT NULL"
            ");"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS search_terms_sync_state ("
            "key TEXT PRIMARY KEY, "
            "value TEXT NOT NULL"
            ");"
        )
        conn.commit()

    async def _async_run(self, func: Callable[..., Any], *args: Any) -> Any:
        return await asyncio.to_thread(func, *args)

    # Synchronous helpers (executed in executor thread)
    def _read_queries_sync(self) -> list[str] | None:
        conn = self._get_connection()
        row = conn.execute(
            "SELECT queries FROM search_terms ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row["queries"])
        except (TypeError, json.JSONDecodeError):
            return None
        if not isinstance(data, list):
            return None
        cleaned = [str(q).strip() for q in data if str(q).strip()]
        return cleaned or None

    def _read_signature_sync(self) -> str | None:
        conn = self._get_connection()
        row = conn.execute(
            "SELECT signature FROM search_terms ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return str(row["signature"]) if row is not None else None

    def _read_meta_sync(self, key: str) -> str | None:
        conn = self._get_connection()
        row = conn.execute(
            "SELECT value FROM search_terms_sync_state WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT value FROM search_terms_meta WHERE key = ?", (key,)
            ).fetchone()
        return str(row["value"]) if row is not None else None

    def _write_queries_sync(self, queries: list[str], signature: str) -> None:
        conn = self._get_connection()
        with self._lock:
            now = _utc_now_iso()
            conn.execute(
                "INSERT INTO search_terms (queries, signature, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (json.dumps(queries, ensure_ascii=False), signature, now, now),
            )
            conn.execute(
                "UPDATE search_terms SET updated_at = ? WHERE id = (SELECT id FROM search_terms ORDER BY id DESC LIMIT 1)",
                (now,),
            )
            conn.commit()

    def _delete_other_rows_sync(self, keep_id: int | None = None) -> None:
        conn = self._get_connection()
        with self._lock:
            if keep_id is None:
                conn.execute("DELETE FROM search_terms")
            else:
                conn.execute("DELETE FROM search_terms WHERE id != ?", (keep_id,))
            conn.commit()

    def _set_meta_sync(self, key: str, value: str) -> None:
        conn = self._get_connection()
        with self._lock:
            conn.execute(
                "INSERT INTO search_terms_sync_state (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            conn.commit()

    def _clear_sync_state_sync(self) -> None:
        conn = self._get_connection()
        with self._lock:
            conn.execute("DELETE FROM search_terms_sync_state")
            conn.commit()

    def _prune_old_rows_sync(self, keep: int = 20) -> None:
        conn = self._get_connection()
        with self._lock:
            rows = conn.execute(
                "SELECT id FROM search_terms ORDER BY id DESC LIMIT ?", (keep,)
            ).fetchall()
            if not rows:
                return
            ids = [str(r["id"]) for r in rows]
            placeholders = ",".join("?" for _ in rows)
            conn.execute(
                f"DELETE FROM search_terms WHERE id NOT IN ({placeholders})", ids
            )
            conn.commit()

    # Async public API (non-blocking)
    async def async_get_queries(self) -> list[str] | None:
        """Return the most recent cached query list, or None if absent."""
        try:
            return await self._async_run(self._read_queries_sync)
        except Exception as err:
            _LOGGER.debug("Failed to read search terms: %s", err)
            return None

    async def async_get_signature(self) -> str | None:
        """Return the signature of the most recent cached query list."""
        try:
            return await self._async_run(self._read_signature_sync)
        except Exception as err:
            _LOGGER.debug("Failed to read search terms signature: %s", err)
            return None

    async def async_get_meta(self, key: str) -> str | None:
        try:
            return await self._async_run(self._read_meta_sync, key)
        except Exception as err:
            _LOGGER.debug("Failed to read meta %s: %s", key, err)
            return None

    async def async_set_queries(self, queries: list[str], signature: str) -> None:
        """Persist a new query list; keeps the latest few rows (newest first)."""
        try:
            def _run() -> None:
                self._write_queries_sync(queries, signature)
                self._prune_old_rows_sync(keep=20)
            await self._async_run(_run)
        except Exception as err:
            _LOGGER.debug("Failed to persist search terms: %s", err)

    async def async_set_meta(self, key: str, value: str) -> None:
        try:
            await self._async_run(self._set_meta_sync, key, value)
        except Exception as err:
            _LOGGER.debug("Failed to persist meta %s: %s", key, err)

    async def async_clear(self) -> None:
        try:
            await self._async_run(self._clear_sync_state_sync)
        except Exception as err:
            _LOGGER.debug("Failed to clear search terms sync state: %s", err)

    def close(self) -> None:
        if self._conn is not None:
            with contextlib.suppress(Exception):
                self._conn.close()
            self._conn = None
