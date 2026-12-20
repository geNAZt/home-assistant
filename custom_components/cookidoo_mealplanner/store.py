"""Persistent .storage manager for Cookidoo Mealplanner."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import (
    DEFAULT_CRAWLER_CONFIG,
    DEFAULT_LLM_CONFIG,
    DEFAULT_PANTRY_CONFIG,
    DEFAULT_TASTE_PROFILE,
    RECIPE_DETAIL_CACHE_MAX_SIZE,
    RECIPE_DETAIL_DB_FILENAME,
    STORAGE_KEY_DATA,
    STORAGE_KEY_DETAIL_CACHE,
    STORAGE_KEY_INGREDIENT_CACHE,
    STORAGE_VERSION,
)
from .recipe_detail_storage import RecipeDetailSqliteCache, RecipePoolView


@dataclass(frozen=True, slots=True)
class RecipeCatalogSnapshot:
    version: int
    pool: Mapping[str, dict[str, Any]]
    tags: tuple[str, ...]
    pool_size: int
    translated_count: int


def _default_week_start_iso(reference_date: date | None = None) -> str:
    """Return ISO Monday of current week (Mon-Tue) or upcoming Monday (Wed-Sun)."""
    today = reference_date or date.today()
    weekday = today.weekday()
    monday = today - timedelta(days=weekday) if weekday <= 1 else today + timedelta(days=7 - weekday)
    return monday.isoformat()


def _default_crawl_state() -> dict[str, Any]:
    """Return initial background catalog crawler progress state."""
    return {
        "cursor_index": 0,
        "page": 0,
        "estimated_total_hits": 0,
        "last_run_at": None,
        "last_batch_new": 0,
        "last_slice_label": "",
        "completed_passes": 0,
        "last_error": None,
    }


def _default_data() -> dict[str, Any]:
    """Return initial store schema."""
    return {
        "favorites_pool": {},
        "taste_profile": deepcopy(DEFAULT_TASTE_PROFILE),
        "pantry_config": deepcopy(DEFAULT_PANTRY_CONFIG),
        "virtual_pantry": [],
        "crawler_config": deepcopy(DEFAULT_CRAWLER_CONFIG),
        "llm_config": deepcopy(DEFAULT_LLM_CONFIG),
        "catalog_crawl_state": _default_crawl_state(),
        "week_drafts": {},
        "selected_week_start": None,
        "cooking_history": [],
        "last_synced": None,
    }


class CookidooMealplannerStore:
    """Manages HA .storage persistence for favorites, detail LRU cache, profile, crawler, multi-week drafts, and ingredients."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        *,
        detail_db_path: str | Path | None = None,
    ) -> None:
        """Initialize stores scoped cleanly for Home Assistant."""
        self._data_store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY_DATA}.{entry_id}"
        )
        self._cache_store: Store[dict[str, dict[str, Any]]] = Store(
            hass, STORAGE_VERSION, STORAGE_KEY_INGREDIENT_CACHE
        )
        # Legacy JSON store, used only for one-time migration on async_load.
        self._detail_cache_store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, STORAGE_KEY_DETAIL_CACHE
        )
        self._hass = hass
        if detail_db_path is not None:
            resolved_db_path: str | Path = detail_db_path
        elif callable(getattr(getattr(hass, "config", None), "path", None)):
            resolved_db_path = hass.config.path(RECIPE_DETAIL_DB_FILENAME)
        else:
            resolved_db_path = ":memory:"
        self.data: dict[str, Any] = _default_data()
        self.ingredient_cache: dict[str, dict[str, Any]] = {}
        self.recipe_detail_cache = RecipeDetailSqliteCache(
            db_path=resolved_db_path, hass=hass
        )
        self._cached_tags: list[str] | None = None
        self._cached_recipe_pool: dict[str, dict[str, Any]] | None = None
        self._detail_cache_dirty: bool = False
        self._catalog_version: int = 0
        self._snapshot: RecipeCatalogSnapshot | None = None
        self._tag_set: set[str] = set()
        self._tags_dirty: bool = True

    async def async_load(self) -> None:
        """Load persisted data from .storage."""
        loaded_data = await self._data_store.async_load()
        if isinstance(loaded_data, dict):
            merged = _default_data()
            for key in (
                "favorites_pool",
                "taste_profile",
                "pantry_config",
                "virtual_pantry",
                "crawler_config",
                "llm_config",
                "catalog_crawl_state",
                "week_drafts",
                "selected_week_start",
                "cooking_history",
                "last_synced",
            ):
                if key in loaded_data and loaded_data[key] is not None:
                    merged[key] = loaded_data[key]
            # Ensure nested defaults exist if upgrading
            for pk, pv in DEFAULT_TASTE_PROFILE.items():
                merged["taste_profile"].setdefault(pk, deepcopy(pv))
            for pk, pv in DEFAULT_PANTRY_CONFIG.items():
                merged["pantry_config"].setdefault(pk, deepcopy(pv))
            if not isinstance(merged.get("virtual_pantry"), list):
                merged["virtual_pantry"] = []
            for pk, pv in DEFAULT_CRAWLER_CONFIG.items():
                merged["crawler_config"].setdefault(pk, deepcopy(pv))
            for pk, pv in DEFAULT_LLM_CONFIG.items():
                merged["llm_config"].setdefault(pk, deepcopy(pv))
            for pk, pv in _default_crawl_state().items():
                merged["catalog_crawl_state"].setdefault(pk, pv)

            # One-time migration from legacy single current_week_draft into week_drafts map
            if not isinstance(merged.get("week_drafts"), dict):
                merged["week_drafts"] = {}
            legacy_draft = loaded_data.get("current_week_draft")
            if isinstance(legacy_draft, dict) and legacy_draft.get("week_start"):
                ws = str(legacy_draft["week_start"])
                merged["week_drafts"].setdefault(ws, legacy_draft)
                if not merged.get("selected_week_start"):
                    merged["selected_week_start"] = ws

            self.data = merged

        loaded_cache = await self._cache_store.async_load()
        if isinstance(loaded_cache, dict):
            self.ingredient_cache = {
                str(k).lower(): dict(v)
                for k, v in loaded_cache.items()
                if isinstance(v, dict)
            }

        await self.recipe_detail_cache.async_init()
        await self.recipe_detail_cache.async_migrate_from_legacy_store(
            self._detail_cache_store, max_size=RECIPE_DETAIL_CACHE_MAX_SIZE
        )
        self._detail_cache_dirty = False
        self._cached_tags = None
        self._cached_recipe_pool = None
        self._snapshot = None
        self._catalog_version += 1
        self._tags_dirty = True

    async def async_save_data(self) -> None:
        """Persist main mealplanner store."""
        self.prune_old_drafts()
        self.data.pop("current_week_draft", None)
        await self._data_store.async_save(self.data)

    async def async_save_ingredient_cache(self) -> None:
        """Persist ingredient normalization cache."""
        await self._cache_store.async_save(self.ingredient_cache)

    async def async_save_detail_cache(self) -> None:
        """Persist LRU recipe detail cache."""
        self._detail_cache_dirty = False
        await self.recipe_detail_cache.async_flush()

    def schedule_save_detail_cache(self, delay: float = 15.0) -> None:
        """Mark the detail cache dirty; writes are already persisted immediately in SQLite."""
        self._detail_cache_dirty = True

    async def async_flush_detail_cache(self) -> None:
        """Flush pending LRU touches to SQLite."""
        self._detail_cache_dirty = False
        await self.recipe_detail_cache.async_flush()

    def close(self) -> None:
        """Synchronously close the SQLite-backed detail cache."""
        self.recipe_detail_cache.close()

    async def async_close(self) -> None:
        """Asynchronously close the SQLite-backed detail cache."""
        await self.recipe_detail_cache.async_close()

    def get_cached_detail(self, recipe_id: str) -> dict[str, Any] | None:
        """Return cached recipe details and mark as recently used."""
        rid = str(recipe_id)
        cached = self.recipe_detail_cache.get(rid, touch=True)
        if cached is not None:
            return cached
        fav = self.favorites_pool.get(recipe_id)
        if fav and fav.get("ingredients"):
            return fav
        return None

    def put_cached_detail(self, recipe: dict[str, Any]) -> None:
        """Insert or refresh a recipe in the detail cache (up to RECIPE_DETAIL_CACHE_MAX_SIZE)."""
        rid = str(recipe.get("recipe_id") or "")
        if not rid:
            return
        had_prev, evicted_rids = self.recipe_detail_cache.put(
            recipe, max_size=RECIPE_DETAIL_CACHE_MAX_SIZE
        )
        self._cached_tags = None
        self._cached_recipe_pool = None
        self._snapshot = None
        self._catalog_version += 1
        if had_prev or evicted_rids:
            self._tags_dirty = True
        elif not self._tags_dirty:
            for key in ("categories", "collections"):
                for value in recipe.get(key) or []:
                    if value:
                        self._tag_set.add(str(value))
            tags = recipe.get("tags")
            if isinstance(tags, list):
                for t in tags:
                    if t:
                        self._tag_set.add(str(t))

    @property
    def favorites_pool(self) -> dict[str, dict[str, Any]]:
        """Return synced Cookidoo saved collections & custom recipes (favorites boost)."""
        return self.data["favorites_pool"]

    @favorites_pool.setter
    def favorites_pool(self, value: dict[str, dict[str, Any]]) -> None:
        self.data["favorites_pool"] = value
        self._cached_tags = None
        self._cached_recipe_pool = None
        self._snapshot = None
        self._tags_dirty = True
        self._catalog_version += 1

    @property
    def recipe_pool_size(self) -> int:
        """Return total unique recipes across detail cache + favorites without copying the pool."""
        snap = self._snapshot
        if snap is not None and snap.version == self._catalog_version:
            return snap.pool_size
        extra_favs = sum(
            1 for rid in self.favorites_pool if rid not in self.recipe_detail_cache
        )
        return len(self.recipe_detail_cache) + extra_favs

    @property
    def translated_count(self) -> int:
        """Return O(1) count of German-translated recipes in recipe_detail_cache."""
        return self.recipe_detail_cache.translated_count

    def get_recipe(self, rid: str) -> dict[str, Any] | None:
        """Return merged recipe dict for a single recipe_id without copying the full pool."""
        cached = self.recipe_detail_cache.get(rid)
        fav = self.favorites_pool.get(rid)
        if cached is not None and fav is not None:
            merged = dict(cached)
            merged["is_favorite"] = True
            if fav.get("collections"):
                merged["collections"] = list(fav["collections"])
            return merged
        if cached is not None:
            return cached
        if fav is not None:
            fav_copy = dict(fav)
            fav_copy["is_favorite"] = True
            return fav_copy
        return None

    def _merged_pool_entry(self, rid: str) -> dict[str, Any] | None:
        """Build the single merged pool entry for ``rid`` (or None if absent everywhere)."""
        cached = self.recipe_detail_cache.get(rid)
        fav = self.favorites_pool.get(rid)
        if cached is not None and fav is not None:
            merged = dict(cached)
            merged["is_favorite"] = True
            if fav.get("collections"):
                merged["collections"] = list(fav["collections"])
            return merged
        if cached is not None:
            return cached
        if fav is not None:
            fav_copy = dict(fav)
            fav_copy["is_favorite"] = True
            return fav_copy
        return None

    @property
    def catalog_version(self) -> int:
        """Return monotonic catalog version counter."""
        return self._catalog_version

    def get_catalog_snapshot(self) -> RecipeCatalogSnapshot:
        """Publish/return an immutable read-only view of the recipe pool."""
        snap = self._snapshot
        if snap is not None and snap.version == self._catalog_version:
            return snap
        favs = dict(self.favorites_pool)
        pool_size = len(self.recipe_detail_cache) + sum(
            1 for rid in favs if rid not in self.recipe_detail_cache
        )
        tags_rebuilt = self._tags_dirty
        if self._tags_dirty:
            tag_set = self.recipe_detail_cache.collect_tags()
            for rec in favs.values():
                tag_set.update(str(c) for c in (rec.get("categories") or []) if c)
                tag_set.update(str(c) for c in (rec.get("collections") or []) if c)
                tags = rec.get("tags")
                if isinstance(tags, list):
                    tag_set.update(str(t) for t in tags if t)
            self._tag_set = tag_set
            self._tags_dirty = False
        snap_prev = self._snapshot
        if (
            not tags_rebuilt
            and snap_prev is not None
            and len(self._tag_set) == len(snap_prev.tags)
        ):
            tags = snap_prev.tags
        else:
            tags = tuple(sorted(self._tag_set))
        pool = RecipePoolView(
            self.recipe_detail_cache,
            favs,
            pool_size,
            max_created_seq=self.recipe_detail_cache.current_created_seq,
        )
        new_snap = RecipeCatalogSnapshot(
            version=self._catalog_version,
            pool=pool,
            tags=tags,
            pool_size=pool_size,
            translated_count=self.recipe_detail_cache.translated_count,
        )
        self._snapshot = new_snap
        return new_snap

    def get_available_tags(self, limit: int = 40) -> list[str]:
        """Return cached sorted unique category/collection tags across cache and favorites."""
        return list(self.get_catalog_snapshot().tags[:limit])

    @property
    def recipe_pool(self) -> Mapping[str, dict[str, Any]]:
        """Return combined view of detail cache + favorites pool (read-only snapshot)."""
        return self.get_catalog_snapshot().pool

    @property
    def taste_profile(self) -> dict[str, Any]:
        """Return editable family taste profile."""
        return self.data["taste_profile"]

    @property
    def pantry_config(self) -> dict[str, list[str]]:
        """Return pantry ignore and check-at-home configuration."""
        return self.data["pantry_config"]

    @property
    def virtual_pantry(self) -> list[dict[str, Any]]:
        """Return virtual pantry leftover items available across weeks."""
        vp = self.data.get("virtual_pantry")
        if not isinstance(vp, list):
            vp = []
            self.data["virtual_pantry"] = vp
        return vp

    @virtual_pantry.setter
    def virtual_pantry(self, value: list[dict[str, Any]]) -> None:
        self.data["virtual_pantry"] = list(value)

    @property
    def crawler_config(self) -> dict[str, Any]:
        """Return background catalog crawler & cron settings."""
        cfg = self.data.get("crawler_config")
        if not isinstance(cfg, dict):
            cfg = deepcopy(DEFAULT_CRAWLER_CONFIG)
            self.data["crawler_config"] = cfg
        return cfg

    @property
    def llm_config(self) -> dict[str, Any]:
        """Return LLM usage settings (pause switch + cron intervals)."""
        cfg = self.data.get("llm_config")
        if not isinstance(cfg, dict):
            cfg = deepcopy(DEFAULT_LLM_CONFIG)
            self.data["llm_config"] = cfg
        return cfg

    @property
    def catalog_crawl_state(self) -> dict[str, Any]:
        """Return background catalog crawler progress cursor & counters."""
        st = self.data.get("catalog_crawl_state")
        if not isinstance(st, dict):
            st = _default_crawl_state()
            self.data["catalog_crawl_state"] = st
        return st

    def reset_crawl_state(self) -> None:
        """Reset catalog crawler cursor to start a fresh full sweep."""
        prev_passes = int(self.catalog_crawl_state.get("completed_passes") or 0)
        self.data["catalog_crawl_state"] = {
            **_default_crawl_state(),
            "completed_passes": prev_passes,
        }

    @property
    def week_drafts(self) -> dict[str, dict[str, Any]]:
        """Return map of week_start ISO string -> weekly draft."""
        drafts = self.data.get("week_drafts")
        if not isinstance(drafts, dict):
            drafts = {}
            self.data["week_drafts"] = drafts
        return drafts

    @property
    def selected_week_start(self) -> str:
        """Return currently active/selected week_start ISO string."""
        raw = self.data.get("selected_week_start")
        if isinstance(raw, str) and raw:
            return raw
        ws = _default_week_start_iso()
        self.data["selected_week_start"] = ws
        return ws

    @selected_week_start.setter
    def selected_week_start(self, value: str) -> None:
        self.data["selected_week_start"] = value

    def get_week_draft(self, week_start: str | None = None) -> dict[str, Any] | None:
        """Return draft for given week_start (defaults to selected_week_start)."""
        key = week_start or self.selected_week_start
        return self.week_drafts.get(key)

    def set_week_draft(self, draft: dict[str, Any] | None, *, select: bool = True) -> None:
        """Store a weekly draft keyed by its week_start."""
        if draft is None:
            key = self.selected_week_start
            self.week_drafts.pop(key, None)
            return
        ws = str(draft.get("week_start") or self.selected_week_start)
        self.week_drafts[ws] = draft
        if select:
            self.data["selected_week_start"] = ws

    def prune_old_drafts(self, keep_past_weeks: int = 8) -> None:
        """Drop drafts older than `keep_past_weeks` relative to today."""
        cutoff = (date.today() - timedelta(weeks=keep_past_weeks)).isoformat()
        selected = self.data.get("selected_week_start")
        for ws in list(self.week_drafts.keys()):
            if ws < cutoff and ws != selected:
                self.week_drafts.pop(ws, None)

    @property
    def current_week_draft(self) -> dict[str, Any] | None:
        """Return active selected week draft dict or None."""
        return self.week_drafts.get(self.selected_week_start)

    @current_week_draft.setter
    def current_week_draft(self, value: dict[str, Any] | None) -> None:
        self.set_week_draft(value, select=True)

    @property
    def cooking_history(self) -> list[dict[str, Any]]:
        """Return list of past committed recipes for cooldown tracking."""
        return self.data["cooking_history"]

    @property
    def last_synced(self) -> str | None:
        """Return ISO timestamp of last Cookidoo favorites sync."""
        return self.data.get("last_synced")

    @last_synced.setter
    def last_synced(self, value: str | None) -> None:
        self.data["last_synced"] = value
