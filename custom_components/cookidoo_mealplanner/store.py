"""Persistent .storage manager for Cookidoo Mealplanner."""

from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import (
    DEFAULT_PANTRY_CONFIG,
    DEFAULT_TASTE_PROFILE,
    RECIPE_DETAIL_CACHE_MAX_SIZE,
    STORAGE_KEY_DATA,
    STORAGE_KEY_DETAIL_CACHE,
    STORAGE_KEY_INGREDIENT_CACHE,
    STORAGE_VERSION,
)


def _default_data() -> dict[str, Any]:
    """Return initial store schema."""
    return {
        "favorites_pool": {},
        "taste_profile": deepcopy(DEFAULT_TASTE_PROFILE),
        "pantry_config": deepcopy(DEFAULT_PANTRY_CONFIG),
        "current_week_draft": None,
        "cooking_history": [],
        "last_synced": None,
    }


class CookidooMealplannerStore:
    """Manages HA .storage persistence for favorites, detail LRU cache, profile, drafts, and ingredients."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Initialize stores scoped cleanly for Home Assistant."""
        self._data_store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY_DATA}.{entry_id}"
        )
        self._cache_store: Store[dict[str, dict[str, str]]] = Store(
            hass, STORAGE_VERSION, STORAGE_KEY_INGREDIENT_CACHE
        )
        self._detail_cache_store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, STORAGE_KEY_DETAIL_CACHE
        )
        self.data: dict[str, Any] = _default_data()
        self.ingredient_cache: dict[str, dict[str, str]] = {}
        self.recipe_detail_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()

    async def async_load(self) -> None:
        """Load persisted data from .storage."""
        loaded_data = await self._data_store.async_load()
        if isinstance(loaded_data, dict):
            merged = _default_data()
            # Migrate legacy "recipe_pool" into favorites_pool if upgrading
            if "favorites_pool" not in loaded_data and isinstance(
                loaded_data.get("recipe_pool"), dict
            ):
                merged["favorites_pool"] = loaded_data["recipe_pool"]

            for key in (
                "favorites_pool",
                "taste_profile",
                "pantry_config",
                "current_week_draft",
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
            self.data = merged

        loaded_cache = await self._cache_store.async_load()
        if isinstance(loaded_cache, dict):
            self.ingredient_cache = {
                str(k).lower(): dict(v)
                for k, v in loaded_cache.items()
                if isinstance(v, dict)
            }

        loaded_details = await self._detail_cache_store.async_load()
        if isinstance(loaded_details, dict):
            items = loaded_details.get("items")
            order = loaded_details.get("order")
            if isinstance(items, dict):
                ordered_keys = (
                    [str(k) for k in order if str(k) in items]
                    if isinstance(order, list)
                    else list(items.keys())
                )
                for rid in ordered_keys[-RECIPE_DETAIL_CACHE_MAX_SIZE:]:
                    val = items.get(rid)
                    if isinstance(val, dict):
                        self.recipe_detail_cache[rid] = dict(val)

    async def async_save_data(self) -> None:
        """Persist main mealplanner store."""
        await self._data_store.async_save(self.data)

    async def async_save_ingredient_cache(self) -> None:
        """Persist ingredient normalization cache."""
        await self._cache_store.async_save(self.ingredient_cache)

    async def async_save_detail_cache(self) -> None:
        """Persist LRU recipe detail cache."""
        payload = {
            "order": list(self.recipe_detail_cache.keys()),
            "items": dict(self.recipe_detail_cache),
        }
        await self._detail_cache_store.async_save(payload)

    def get_cached_detail(self, recipe_id: str) -> dict[str, Any] | None:
        """Return cached recipe details and mark as recently used."""
        entry = self.recipe_detail_cache.get(recipe_id)
        if entry is not None:
            self.recipe_detail_cache.move_to_end(recipe_id)
            return entry
        fav = self.favorites_pool.get(recipe_id)
        if fav and fav.get("ingredients"):
            return fav
        return None

    def put_cached_detail(self, recipe: dict[str, Any]) -> None:
        """Insert or refresh a recipe in the LRU detail cache (max 1000)."""
        rid = str(recipe.get("recipe_id") or "")
        if not rid:
            return
        self.recipe_detail_cache[rid] = dict(recipe)
        self.recipe_detail_cache.move_to_end(rid)
        while len(self.recipe_detail_cache) > RECIPE_DETAIL_CACHE_MAX_SIZE:
            self.recipe_detail_cache.popitem(last=False)

    @property
    def favorites_pool(self) -> dict[str, dict[str, Any]]:
        """Return synced Cookidoo saved collections & custom recipes (favorites boost)."""
        return self.data["favorites_pool"]

    @favorites_pool.setter
    def favorites_pool(self, value: dict[str, dict[str, Any]]) -> None:
        self.data["favorites_pool"] = value

    @property
    def recipe_pool(self) -> dict[str, dict[str, Any]]:
        """Return combined view of detail cache + favorites pool."""
        combined: dict[str, dict[str, Any]] = dict(self.recipe_detail_cache)
        for rid, fav in self.favorites_pool.items():
            if rid in combined:
                merged = dict(combined[rid])
                merged["is_favorite"] = True
                if fav.get("collections"):
                    merged["collections"] = list(fav["collections"])
                combined[rid] = merged
            else:
                fav_copy = dict(fav)
                fav_copy["is_favorite"] = True
                combined[rid] = fav_copy
        return combined

    @property
    def taste_profile(self) -> dict[str, Any]:
        """Return editable family taste profile."""
        return self.data["taste_profile"]

    @property
    def pantry_config(self) -> dict[str, list[str]]:
        """Return pantry ignore and check-at-home configuration."""
        return self.data["pantry_config"]

    @property
    def current_week_draft(self) -> dict[str, Any] | None:
        """Return current week draft dict or None."""
        return self.data.get("current_week_draft")

    @current_week_draft.setter
    def current_week_draft(self, value: dict[str, Any] | None) -> None:
        self.data["current_week_draft"] = value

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
