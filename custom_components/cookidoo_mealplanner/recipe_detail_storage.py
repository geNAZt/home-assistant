"""SQLite-backed recipe detail cache with JSON migration."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

_LOGGER = logging.getLogger(__name__)

SCHEMA_VERSION = 1
_MIGRATED_KEY = "json_migrated"
_CHUNK_SIZE = 200
_ID_CHUNK_SIZE = 500
_PENDING_TOUCH_FLUSH_THRESHOLD = 1000

_MISSING = object()


class RecipeDetailSqliteCache(Mapping[str, dict[str, Any]]):
    """SQLite persistence for recipe details; SQLite is the single source of truth."""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        hass: Any | None = None,
    ) -> None:
        """Initialize SQLite recipe detail cache with path and optional Home Assistant instance."""
        self._db_path = str(db_path)
        self._is_memory = self._db_path == ":memory:"
        self._hass = hass
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._initialized = False
        self._pending_lru_touches: dict[str, int] = {}
        self._count: int = 0
        self._translated_count: int = 0
        self._next_lru_seq: int = 1
        self._current_created_seq: int = 0

    @property
    def db_path(self) -> str:
        """Return path to SQLite database file."""
        return self._db_path

    @property
    def translated_count(self) -> int:
        """Return O(1) count of German-translated recipes in the cache."""
        return self._translated_count

    def _get_connection(self) -> sqlite3.Connection:
        if self._conn is None:
            if not self._is_memory:
                Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(
                self._db_path,
                check_same_thread=False,
                timeout=30.0,
            )
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA foreign_keys = ON")
            if not self._is_memory:
                self._conn.execute("PRAGMA journal_mode = WAL")
                self._conn.execute("PRAGMA synchronous = NORMAL")
            if not self._initialized:
                self._ensure_schema_locked(self._conn)
            else:
                self._refresh_counters_locked(self._conn)
        return self._conn

    def _ensure_schema_locked(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS metadata ("
            "key TEXT PRIMARY KEY, "
            "value TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS recipe_details ("
            "recipe_id TEXT PRIMARY KEY, "
            "lru_seq INTEGER NOT NULL, "
            "translated_to TEXT, "
            "data_json TEXT NOT NULL, "
            "created_seq INTEGER NOT NULL DEFAULT 0)"
        )
        columns = {row[1] for row in conn.execute("PRAGMA table_info(recipe_details)")}
        if "created_seq" not in columns:
            conn.execute(
                "ALTER TABLE recipe_details ADD COLUMN created_seq INTEGER NOT NULL DEFAULT 0"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_recipe_details_lru_seq "
            "ON recipe_details (lru_seq)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_recipe_details_translated_to "
            "ON recipe_details (translated_to)"
        )
        conn.commit()
        self._initialized = True
        self._refresh_counters_locked(conn)

    def _refresh_counters_locked(self, conn: sqlite3.Connection) -> None:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt, "
            "SUM(CASE WHEN translated_to = 'de' THEN 1 ELSE 0 END) AS translated "
            "FROM recipe_details"
        ).fetchone()
        self._count = int(row["cnt"] or 0)
        self._translated_count = int(row["translated"] or 0)
        seq_row = conn.execute("SELECT COALESCE(MAX(lru_seq), 0) + 1 AS next_seq FROM recipe_details").fetchone()
        self._next_lru_seq = int(seq_row["next_seq"] or 1)
        created_row = conn.execute("SELECT COALESCE(MAX(created_seq), 0) AS max_created FROM recipe_details").fetchone()
        self._current_created_seq = int(created_row["max_created"] or 0)

    @property
    def current_created_seq(self) -> int:
        """Return the highest created_seq assigned so far (snapshot isolation watermark)."""
        with self._lock:
            self._get_connection()
            return self._current_created_seq

    async def _async_run(self, func: Callable[..., Any], *args: Any) -> Any:
        """Run blocking SQLite operation safely inside the executor pool."""
        if self._hass is not None and callable(getattr(self._hass, "async_add_executor_job", None)):
            return await self._hass.async_add_executor_job(func, *args)
        return await asyncio.to_thread(func, *args)

    def init_db(self) -> None:
        """Initialize SQLite schema synchronously."""
        with self._lock:
            self._get_connection()

    async def async_init(self) -> None:
        """Initialize SQLite schema (tables, indexes) asynchronously."""
        await self._async_run(self.init_db)

    def _flush_pending_touches_locked(self, conn: sqlite3.Connection) -> None:
        if not self._pending_lru_touches:
            return
        with conn:
            conn.executemany(
                "UPDATE recipe_details SET lru_seq = ? WHERE recipe_id = ?",
                [(seq, rid) for rid, seq in self._pending_lru_touches.items()],
            )
        self._pending_lru_touches.clear()

    def flush(self) -> None:
        """Flush pending LRU touch updates to SQLite."""
        with self._lock:
            if self._conn is not None and self._pending_lru_touches:
                self._flush_pending_touches_locked(self._conn)

    async def async_flush(self) -> None:
        """Flush pending LRU touch updates asynchronously."""
        await self._async_run(self.flush)

    def close(self) -> None:
        """Flush pending touches and close the SQLite connection."""
        with self._lock:
            if self._conn is not None:
                with contextlib.suppress(Exception):
                    self._flush_pending_touches_locked(self._conn)
                with contextlib.suppress(Exception):
                    self._conn.close()
            self._conn = None
            self._initialized = False

    async def async_close(self) -> None:
        """Flush pending touches and close the SQLite connection asynchronously."""
        await self._async_run(self.close)

    def _record_touch_locked(self, rid: str) -> None:
        seq = self._next_lru_seq
        self._next_lru_seq += 1
        self._pending_lru_touches[rid] = seq
        if len(self._pending_lru_touches) >= _PENDING_TOUCH_FLUSH_THRESHOLD and self._conn is not None:
            self._flush_pending_touches_locked(self._conn)

    def get(
        self,
        recipe_id: str,
        default: Any = None,
        *,
        touch: bool = False,
        max_created_seq: int | None = None,
    ) -> Any:
        """Return cached recipe detail dict for recipe_id (or default).

        When max_created_seq is given, rows created after that snapshot are
        treated as absent (snapshot isolation).
        """
        rid = str(recipe_id)
        with self._lock:
            conn = self._get_connection()
            row = conn.execute(
                "SELECT data_json, created_seq FROM recipe_details WHERE recipe_id = ?", (rid,)
            ).fetchone()
            if row is None:
                return default
            if max_created_seq is not None and int(row["created_seq"] or 0) > max_created_seq:
                return default
            try:
                entry = json.loads(row["data_json"])
            except (json.JSONDecodeError, TypeError):
                return default
            if not isinstance(entry, dict):
                return default
            if touch:
                self._record_touch_locked(rid)
            return dict(entry)

    def __getitem__(self, recipe_id: str) -> dict[str, Any]:
        result = self.get(recipe_id, _MISSING)
        if result is _MISSING:
            raise KeyError(recipe_id)
        return result

    def contains(self, recipe_id: object, *, max_created_seq: int | None = None) -> bool:
        """Return True if recipe_id exists, optionally bounded by a created_seq snapshot."""
        if not isinstance(recipe_id, str) and not recipe_id:
            return False
        rid = str(recipe_id)
        with self._lock:
            conn = self._get_connection()
            if max_created_seq is not None:
                row = conn.execute(
                    "SELECT 1 FROM recipe_details WHERE recipe_id = ? AND created_seq <= ? LIMIT 1",
                    (rid, max_created_seq),
                ).fetchone()
                return row is not None
            row = conn.execute(
                "SELECT 1 FROM recipe_details WHERE recipe_id = ? LIMIT 1", (rid,)
            ).fetchone()
            return row is not None

    def __contains__(self, recipe_id: object) -> bool:
        return self.contains(recipe_id)

    def __len__(self) -> int:
        with self._lock:
            if not self._initialized:
                self._get_connection()
            return self._count

    def put(self, recipe: dict[str, Any], *, max_size: int) -> tuple[bool, list[str]]:
        """Insert or update a recipe detail; evict oldest entries beyond max_size."""
        rid = str(recipe.get("recipe_id") or "")
        if not rid:
            return (False, [])
        entry = dict(recipe)
        translated_to = entry.get("translated_to")
        translated_str = str(translated_to) if translated_to is not None else None
        data_json = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            conn = self._get_connection()
            prev = conn.execute(
                "SELECT translated_to FROM recipe_details WHERE recipe_id = ?", (rid,)
            ).fetchone()
            had_prev = prev is not None
            seq = self._next_lru_seq
            self._next_lru_seq += 1
            self._pending_lru_touches.pop(rid, None)
            if not had_prev:
                self._current_created_seq += 1
            created_seq = self._current_created_seq
            with conn:
                if had_prev:
                    conn.execute(
                        "INSERT INTO recipe_details "
                        "(recipe_id, lru_seq, translated_to, data_json, created_seq) "
                        "VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT(recipe_id) DO UPDATE SET "
                        "lru_seq=excluded.lru_seq, "
                        "translated_to=excluded.translated_to, "
                        "data_json=excluded.data_json",
                        (rid, seq, translated_str, data_json, created_seq),
                    )
                else:
                    conn.execute(
                        "INSERT INTO recipe_details "
                        "(recipe_id, lru_seq, translated_to, data_json, created_seq) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (rid, seq, translated_str, data_json, created_seq),
                    )
            if not had_prev:
                self._count += 1
            if had_prev and prev["translated_to"] == "de":
                self._translated_count -= 1
            if translated_str == "de":
                self._translated_count += 1

            evicted_rids: list[str] = []
            if max_size > 0 and self._count > max_size:
                self._flush_pending_touches_locked(conn)
                excess = self._count - max_size
                rows = conn.execute(
                    "SELECT recipe_id, translated_to FROM recipe_details "
                    "ORDER BY lru_seq ASC LIMIT ?",
                    (excess,),
                ).fetchall()
                to_delete = [row["recipe_id"] for row in rows]
                for i in range(0, len(to_delete), 400):
                    chunk = to_delete[i : i + 400]
                    placeholders = ",".join("?" for _ in chunk)
                    with conn:
                        conn.execute(
                            f"DELETE FROM recipe_details WHERE recipe_id IN ({placeholders})",
                            chunk,
                        )
                for row in rows:
                    evicted = row["recipe_id"]
                    self._count -= 1
                    if row["translated_to"] == "de":
                        self._translated_count -= 1
                    self._pending_lru_touches.pop(evicted, None)
                    evicted_rids.append(evicted)
            return (had_prev, evicted_rids)

    def clear(self) -> None:
        """Delete all recipe details and reset caches and counters."""
        with self._lock:
            conn = self._get_connection()
            with conn:
                conn.execute("DELETE FROM recipe_details")
            self._pending_lru_touches.clear()
            self._count = 0
            self._translated_count = 0
            self._next_lru_seq = 1
            self._current_created_seq = 0

    def iter_keys(self, *, max_created_seq: int | None = None) -> Iterator[str]:
        """Yield recipe ids, optionally bounded by a created_seq snapshot."""
        conn = self._get_connection()
        with self._lock:
            if self._pending_lru_touches:
                self._flush_pending_touches_locked(conn)
        last_seq = -1
        while True:
            with self._lock:
                if max_created_seq is not None:
                    rows = conn.execute(
                        "SELECT recipe_id, lru_seq FROM recipe_details "
                        "WHERE lru_seq > ? AND created_seq <= ? "
                        "ORDER BY lru_seq ASC LIMIT ?",
                        (last_seq, max_created_seq, _ID_CHUNK_SIZE),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT recipe_id, lru_seq FROM recipe_details "
                        "WHERE lru_seq > ? ORDER BY lru_seq ASC LIMIT ?",
                        (last_seq, _ID_CHUNK_SIZE),
                    ).fetchall()
            if not rows:
                return
            for row in rows:
                last_seq = row["lru_seq"]
                yield row["recipe_id"]

    def __iter__(self) -> Iterator[str]:
        return self.iter_keys()

    def __reversed__(self) -> Iterator[str]:
        conn = self._get_connection()
        with self._lock:
            if self._pending_lru_touches:
                self._flush_pending_touches_locked(conn)
        last_seq = sys.maxsize
        while True:
            with self._lock:
                rows = conn.execute(
                    "SELECT recipe_id, lru_seq FROM recipe_details "
                    "WHERE lru_seq < ? ORDER BY lru_seq DESC LIMIT ?",
                    (last_seq, _CHUNK_SIZE),
                ).fetchall()
            if not rows:
                return
            for row in rows:
                last_seq = row["lru_seq"]
                yield row["recipe_id"]

    def iter_items(self, *, max_created_seq: int | None = None) -> Iterator[tuple[str, dict[str, Any]]]:
        """Yield (recipe_id, entry) pairs in LRU order, streamed in chunks."""
        conn = self._get_connection()
        with self._lock:
            if self._pending_lru_touches:
                self._flush_pending_touches_locked(conn)
        last_seq = -1
        while True:
            with self._lock:
                if max_created_seq is not None:
                    rows = conn.execute(
                        "SELECT recipe_id, lru_seq, data_json FROM recipe_details "
                        "WHERE lru_seq > ? AND created_seq <= ? "
                        "ORDER BY lru_seq ASC LIMIT ?",
                        (last_seq, max_created_seq, _CHUNK_SIZE),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT recipe_id, lru_seq, data_json FROM recipe_details "
                        "WHERE lru_seq > ? ORDER BY lru_seq ASC LIMIT ?",
                        (last_seq, _CHUNK_SIZE),
                    ).fetchall()
            if not rows:
                return
            for row in rows:
                last_seq = row["lru_seq"]
                try:
                    entry = json.loads(row["data_json"])
                except (json.JSONDecodeError, TypeError):
                    continue
                if isinstance(entry, dict):
                    yield row["recipe_id"], entry

    def iter_values(self, *, max_created_seq: int | None = None) -> Iterator[dict[str, Any]]:
        """Yield recipe detail entries in LRU order, streamed in chunks."""
        for _rid, entry in self.iter_items(max_created_seq=max_created_seq):
            yield entry

    def keys(self):  # type: ignore[override]
        """Return a streaming keys view."""
        return _KeysView(self)

    def items(self):  # type: ignore[override]
        """Return a streaming items view."""
        return _ItemsView(self)

    def values(self):  # type: ignore[override]
        """Return a streaming values view."""
        return _ValuesView(self)

    def collect_tags(self) -> set[str]:
        """Collect all non-empty category/collection/tag strings from cached recipes."""
        tag_set: set[str] = set()
        for rec in self.iter_values():
            for value in (rec.get("categories") or []):
                if value:
                    tag_set.add(str(value).strip())
            for value in (rec.get("collections") or []):
                if value:
                    tag_set.add(str(value).strip())
            tags = rec.get("tags")
            if isinstance(tags, list):
                for value in tags:
                    if value:
                        tag_set.add(str(value).strip())
        return tag_set

    def is_json_migrated(self) -> bool:
        """Return True if the legacy JSON payload has been migrated."""
        with self._lock:
            conn = self._get_connection()
            row = conn.execute(
                "SELECT value FROM metadata WHERE key = ?", (_MIGRATED_KEY,)
            ).fetchone()
            return row is not None and row["value"] == "true"

    def mark_json_migrated(self) -> None:
        """Mark the legacy JSON payload as migrated."""
        with self._lock:
            conn = self._get_connection()
            with conn:
                conn.execute(
                    "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, 'true')",
                    (_MIGRATED_KEY,),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)",
                    ("schema_version", str(SCHEMA_VERSION)),
                )

    def migrate_from_json_payload(self, payload: dict[str, Any] | None, *, max_size: int) -> int:
        """Migrate a legacy JSON payload into SQLite; returns number of rows migrated."""
        with self._lock:
            conn = self._get_connection()
            if self.is_json_migrated():
                return 0
            items = payload.get("items") if isinstance(payload, dict) else None
            order = payload.get("order") if isinstance(payload, dict) else None
            items = items if isinstance(items, dict) else {}
            order = order if isinstance(order, list) else []

            entries: list[tuple[str, dict[str, Any]]] = []
            seen: set[str] = set()
            for rid in order:
                rid_str = str(rid or "")
                if not rid_str or rid_str in seen:
                    continue
                entry = items.get(rid_str)
                if not isinstance(entry, dict):
                    continue
                seen.add(rid_str)
                entries.append((rid_str, entry))
            for rid_str, entry in items.items():
                rid_key = str(rid_str or "")
                if not rid_key or rid_key in seen or not isinstance(entry, dict):
                    continue
                seen.add(rid_key)
                entries.append((rid_key, entry))

            if max_size > 0 and len(entries) > max_size:
                entries = entries[-max_size:]

            rows: list[tuple[str, int, str | None, str, int]] = []
            seq = self._next_lru_seq
            created_seq = seq
            for rid_str, entry in entries:
                translated_to = entry.get("translated_to")
                translated_str = str(translated_to) if translated_to is not None else None
                data_json = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
                rows.append((rid_str, seq, translated_str, data_json, created_seq))
                seq += 1
                created_seq += 1

            if rows:
                with conn:
                    conn.executemany(
                        "INSERT OR IGNORE INTO recipe_details "
                        "(recipe_id, lru_seq, translated_to, data_json, created_seq) "
                        "VALUES (?, ?, ?, ?, ?)",
                        rows,
                    )
            self._next_lru_seq = seq
            self.mark_json_migrated()
            self._refresh_counters_locked(conn)
            return len(rows)

    async def async_migrate_from_legacy_store(self, legacy_store: Any, *, max_size: int) -> int:
        """Migrate from a legacy JSON store; no-op if already migrated."""
        already = await self._async_run(self.is_json_migrated)
        if already:
            return 0
        try:
            legacy_payload = await legacy_store.async_load()
        except Exception:
            _LOGGER.warning("Legacy JSON store load failed; skipping recipe detail migration", exc_info=True)
            return 0
        migrated = await self._async_run(
            functools.partial(
                self.migrate_from_json_payload, legacy_payload, max_size=max_size
            )
        )
        if migrated > 0:
            _LOGGER.info("Migrated %d recipe details from legacy JSON store", migrated)
        return migrated


class _KeysView:
    """Lightweight streaming keys view over a RecipeDetailSqliteCache."""

    def __init__(self, cache: RecipeDetailSqliteCache) -> None:
        self._cache = cache

    def __iter__(self) -> Iterator[str]:
        return iter(self._cache)

    def __reversed__(self) -> Iterator[str]:
        return reversed(self._cache)

    def __len__(self) -> int:
        return len(self._cache)

    def __contains__(self, recipe_id: object) -> bool:
        return recipe_id in self._cache


class _ItemsView:
    """Lightweight streaming items view over a RecipeDetailSqliteCache."""

    def __init__(self, cache: RecipeDetailSqliteCache) -> None:
        self._cache = cache

    def __iter__(self) -> Iterator[tuple[str, dict[str, Any]]]:
        return self._cache.iter_items()

    def __len__(self) -> int:
        return len(self._cache)

    def __contains__(self, item: object) -> bool:
        if isinstance(item, tuple) and len(item) == 2:
            rid, value = item
            cached = self._cache.get(rid)
            return cached is not None and cached == value
        return False


class _ValuesView:
    """Lightweight streaming values view over a RecipeDetailSqliteCache."""

    def __init__(self, cache: RecipeDetailSqliteCache) -> None:
        self._cache = cache

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return self._cache.iter_values()

    def __len__(self) -> int:
        return len(self._cache)

    def __contains__(self, value: object) -> bool:
        return any(entry == value for entry in self._cache.iter_values())


class RecipePoolView(Mapping[str, dict[str, Any]]):
    """Read-only merged view of the recipe detail cache and the favorites pool."""

    def __init__(
        self,
        detail_cache: RecipeDetailSqliteCache,
        favorites_pool: dict[str, dict[str, Any]],
        pool_size: int,
        max_created_seq: int | None = None,
    ) -> None:
        """Initialize pool view over detail cache plus favorites overlay."""
        self._detail_cache = detail_cache
        self._favorites = favorites_pool
        self._pool_size = pool_size
        self._max_created_seq = max_created_seq

    def _merge(self, rid: str) -> dict[str, Any] | None:
        """Build the single merged pool entry for rid (or None if absent everywhere)."""
        cached = self._detail_cache.get(rid, max_created_seq=self._max_created_seq)
        fav = self._favorites.get(rid)
        if cached is not None and fav is not None:
            merged = dict(cached)
            merged["is_favorite"] = True
            merged["collections"] = list(fav.get("collections") or [])
            return merged
        if cached is not None:
            return cached
        if fav is not None:
            fav_copy = dict(fav)
            fav_copy["is_favorite"] = True
            return fav_copy
        return None

    def __len__(self) -> int:
        return self._pool_size

    def __bool__(self) -> bool:
        return self._pool_size > 0

    def __contains__(self, recipe_id: object) -> bool:
        return recipe_id in self._favorites or self._detail_cache.contains(
            recipe_id, max_created_seq=self._max_created_seq
        )

    def __getitem__(self, recipe_id: str) -> dict[str, Any]:
        entry = self._merge(recipe_id)
        if entry is None:
            raise KeyError(recipe_id)
        return entry

    def get(self, recipe_id: str, default: Any = None) -> Any:
        """Return merged entry for recipe_id (or default)."""
        entry = self._merge(recipe_id)
        return entry if entry is not None else default

    def __iter__(self) -> Iterator[str]:
        seen: set[str] = set()
        for rid in self._detail_cache.iter_keys(max_created_seq=self._max_created_seq):
            seen.add(rid)
            yield rid
        for rid in self._favorites:
            if rid not in seen:
                yield rid

    def items(self):  # type: ignore[override]
        """Return a streaming items view over the merged pool."""
        return _PoolItemsView(self)

    def values(self):  # type: ignore[override]
        """Return a streaming values view over the merged pool."""
        return _PoolValuesView(self)


class _PoolItemsView:
    """Streaming (rid, merged entry) view over a RecipePoolView."""

    def __init__(self, pool: RecipePoolView) -> None:
        self._pool = pool

    def __iter__(self) -> Iterator[tuple[str, dict[str, Any]]]:
        seen: set[str] = set()
        for rid, cached in self._pool._detail_cache.iter_items(
            max_created_seq=self._pool._max_created_seq
        ):
            seen.add(rid)
            fav = self._pool._favorites.get(rid)
            if fav is not None:
                merged = dict(cached)
                merged["is_favorite"] = True
                merged["collections"] = list(fav.get("collections") or [])
                cached = merged
            yield rid, cached
        for rid, fav in self._pool._favorites.items():
            if rid not in seen:
                fav_copy = dict(fav)
                fav_copy["is_favorite"] = True
                yield rid, fav_copy

    def __len__(self) -> int:
        return len(self._pool)


class _PoolValuesView:
    """Streaming merged-entry values view over a RecipePoolView."""

    def __init__(self, pool: RecipePoolView) -> None:
        self._pool = pool

    def __iter__(self) -> Iterator[dict[str, Any]]:
        for _rid, entry in _PoolItemsView(self._pool):
            yield entry

    def __len__(self) -> int:
        return len(self._pool)


class OverlayRecipePool(Mapping[str, dict[str, Any]]):
    """Mapping overlaying a base pool with an override dict (overlay wins)."""

    def __init__(self, base: Mapping[str, dict[str, Any]], overlay: dict[str, dict[str, Any]]) -> None:
        """Initialize overlay pool over base and overlay mappings."""
        self._base = base
        self._overlay = overlay
        self._len: int | None = None

    def __len__(self) -> int:
        if self._len is None:
            self._len = len(self._base) + sum(1 for k in self._overlay if k not in self._base)
        return self._len

    def __bool__(self) -> bool:
        return bool(self._overlay) or bool(self._base)

    def __contains__(self, recipe_id: object) -> bool:
        return recipe_id in self._overlay or recipe_id in self._base

    def __getitem__(self, recipe_id: str) -> dict[str, Any]:
        if recipe_id in self._overlay:
            return self._overlay[recipe_id]
        return self._base[recipe_id]

    def get(self, recipe_id: str, default: Any = None) -> Any:
        """Return overlay entry first, then base entry (or default)."""
        if recipe_id in self._overlay:
            return self._overlay[recipe_id]
        return self._base.get(recipe_id, default)

    def _iter_rids(self) -> Iterator[str]:
        seen: set[str] = set()
        for rid in self._overlay:
            seen.add(rid)
            yield rid
        for rid in self._base:
            if rid not in seen:
                yield rid

    def __iter__(self) -> Iterator[str]:
        return self._iter_rids()

    def items(self):  # type: ignore[override]
        """Return streaming (rid, entry) pairs: overlay first, then base."""

        def _gen() -> Iterator[tuple[str, dict[str, Any]]]:
            seen: set[str] = set()
            for rid, entry in self._overlay.items():
                seen.add(rid)
                yield rid, entry
            for rid, entry in self._base.items():
                if rid not in seen:
                    yield rid, entry

        return _gen()

    def values(self):  # type: ignore[override]
        """Return streaming entry values: overlay first, then base."""

        def _gen() -> Iterator[dict[str, Any]]:
            for entry in self.items():
                yield entry[1]

        return _gen()