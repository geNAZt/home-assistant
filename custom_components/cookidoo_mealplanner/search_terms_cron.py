"""Periodic background regeneration of LLM search terms (Suchbegriffe).

The terms are cached in SQLite and only re-generated in the background when the
underlying data changes (taste profile, virtual pantry, loved/banned examples).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback
from homeassistant.helpers.event import async_track_time_interval

from .const import (
    SEARCH_TERMS_CRON_INTERVAL,
    SEARCH_TERMS_CRON_STARTUP_DELAY_SECONDS,
)
from .cron import async_track_cron
from .normalizer import filter_virtual_pantry_for_week
from .search_terms import SearchTermsSqliteStorage

if TYPE_CHECKING:
    from .coordinator import CookidooMealplannerCoordinator

_LOGGER = logging.getLogger(__name__)


def _signature_for(
    taste_profile: dict[str, Any],
    loved_ids: list[str],
    banned_ids: list[str],
    virtual_pantry: list[dict[str, Any]],
) -> str:
    """Stable signature of the inputs that drive search-term expansion."""
    payload = {
        "liked_tags": [str(t).lower() for t in (taste_profile.get("liked_tags") or [])],
        "preferred_categories": [
            str(c).lower() for c in (taste_profile.get("preferred_categories") or [])
        ],
        "main_courses_only": bool(taste_profile.get("main_courses_only", True)),
        "ai_hint": str(taste_profile.get("ai_hint") or "").strip().lower(),
        "synergy_weight": int(taste_profile.get("synergy_weight", 50) or 0),
        "disliked_ingredients": [
            str(i).lower() for i in (taste_profile.get("disliked_ingredients") or [])
        ],
        "loved_ids": sorted(str(x) for x in loved_ids),
        "banned_ids": sorted(str(x) for x in banned_ids),
        "virtual_pantry": [
            {
                "item": str(v.get("item") or "").lower(),
                "amount": str(v.get("amount") or "").lower(),
                "unit": str(v.get("unit") or "").lower(),
                "expires_at": str(v.get("expires_at") or "").lower(),
                "week_start": str(v.get("week_start") or "").lower(),
            }
            for v in virtual_pantry
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class SearchTermsCronMixin:
    """Mixin handling scheduled, background regeneration of LLM search terms."""

    # ------------------------------------------------------------------
    # Startup / teardown
    # ------------------------------------------------------------------

    def init_search_terms(self: CookidooMealplannerCoordinator) -> None:
        """Wire the SQLite-backed search-term store and start the cron."""
        if getattr(self, "_search_terms_storage", None) is None:
            self._search_terms_storage = SearchTermsSqliteStorage(
                self.hass.config.path("cookidoo_mealplanner_search_terms.db")
            )
        self._search_terms_task = None
        self.start_search_terms_cron()

    async def async_shutdown_search_terms(self: CookidooMealplannerCoordinator) -> None:
        """Cancel the cron timer and any in-flight regeneration task."""
        unsub = getattr(self, "_search_terms_cron_unsub", None)
        if unsub is not None:
            try:
                unsub()
            except Exception:
                pass
            self._search_terms_cron_unsub = None
        task = getattr(self, "_search_terms_task", None)
        if task and not task.done():
            task.cancel()
        self._search_terms_task = None
        storage = getattr(self, "_search_terms_storage", None)
        if storage is not None:
            try:
                storage.close()
            except Exception:
                pass
            self._search_terms_storage = None

    def schedule_search_terms_refresh(self: CookidooMealplannerCoordinator) -> bool:
        """Kick off a forced search-terms refresh in the background. Returns True if started."""
        task = getattr(self, "_search_terms_task", None)
        if task and not task.done():
            return False
        if self.is_generating or self.is_syncing:
            return False
        if not self.llm.is_configured:
            return False
        self._search_terms_task = self._create_background_task(
            self.async_refresh_search_terms_now(),
            name="cookidoo_mealplanner_search_terms_refresh_now",
        )
        return True

    def start_search_terms_cron(self: CookidooMealplannerCoordinator) -> None:
        """Start or reschedule the periodic search-term refresh cron timer."""
        if getattr(self, "_search_terms_cron_unsub", None) is not None:
            try:
                self._search_terms_cron_unsub()
            except Exception:
                pass
            self._search_terms_cron_unsub = None

        @callback
        def _on_search_terms_tick(_now: datetime | None = None) -> None:
            if not self.llm.is_configured:
                return
            if self.is_generating or self.is_syncing:
                return
            task = getattr(self, "_search_terms_task", None)
            if task and not task.done():
                return
            self._search_terms_task = self._create_background_task(
                self._async_refresh_search_terms(),
                name="cookidoo_mealplanner_search_terms_cron",
            )

        try:
            self._search_terms_cron_unsub = async_track_cron(
                self.hass, self._llm_cron_expr("search_terms_cron"), _on_search_terms_tick
            )
        except Exception as err:
            _LOGGER.debug("Search-terms cron timer registration skipped: %s", err)

        # Initial refresh after startup delay, but only when the LLM is set up.
        if self.llm.is_configured:
            task = getattr(self, "_search_terms_task", None)
            if not (task and not task.done()):
                self._search_terms_task = self._create_background_task(
                    self._async_initial_search_terms_delay(),
                    name="cookidoo_mealplanner_search_terms_initial",
                )

    async def _async_initial_search_terms_delay(self: CookidooMealplannerCoordinator) -> None:
        await asyncio.sleep(SEARCH_TERMS_CRON_STARTUP_DELAY_SECONDS)
        await self._async_refresh_search_terms()

    # ------------------------------------------------------------------
    # Sync state
    # ------------------------------------------------------------------

    def _current_virtual_pantry_signature_items(self: CookidooMealplannerCoordinator) -> list[dict[str, Any]]:
        """Return the virtual pantry items relevant for the current week (signature input)."""
        try:
            return filter_virtual_pantry_for_week(
                self.store.virtual_pantry, self.store.selected_week_start
            )
        except Exception:
            return self.store.virtual_pantry or []

    def _search_terms_signature(self: CookidooMealplannerCoordinator) -> str:
        """Compute the current signature of the search-term inputs."""
        loved_ids = [str(x) for x in (self.store.taste_profile.get("loved_recipe_ids") or [])]
        banned_ids = [str(x) for x in (self.store.taste_profile.get("banned_recipe_ids") or [])]
        vp_items = self._current_virtual_pantry_signature_items()
        return _signature_for(self.store.taste_profile, loved_ids, banned_ids, vp_items)

    async def get_cached_search_queries(self: CookidooMealplannerCoordinator) -> list[str] | None:
        """Return cached queries when their signature still matches; refresh in background otherwise."""
        storage = getattr(self, "_search_terms_storage", None)
        if storage is None:
            return None
        current_sig = self._search_terms_signature()
        try:
            cached_sig = await storage.async_get_signature()
            cached_queries = await storage.async_get_queries()
        except Exception as err:
            _LOGGER.debug("Failed to read cached search terms: %s", err)
            cached_sig = None
            cached_queries = None
        if cached_queries and cached_sig == current_sig:
            return cached_queries
        # Data changed: refresh in the background (never block the caller).
        task = getattr(self, "_search_terms_task", None)
        if not (task and not task.done()):
            self._search_terms_task = self._create_background_task(
                self._async_refresh_search_terms(),
                name="cookidoo_mealplanner_search_terms_refresh",
            )
        return cached_queries or None

    async def _async_refresh_search_terms(self: CookidooMealplannerCoordinator) -> None:
        """Regenerate search terms via LLM and persist them when data changed."""
        storage = getattr(self, "_search_terms_storage", None)
        if storage is None:
            return
        if not self.llm.is_configured:
            return
        if self.is_generating or self.is_syncing:
            return
        taste_profile = self.store.taste_profile
        current_sig = self._search_terms_signature()
        try:
            cached_sig = await storage.async_get_signature()
        except Exception:
            cached_sig = None
        if cached_sig == current_sig:
            return  # nothing changed
        try:
            loved_examples, banned_examples = self._loved_and_banned_examples()
            vp_items = self._current_virtual_pantry_signature_items()
            queries = await self.llm.async_expand_search_queries(
                taste_profile,
                count=6,
                loved_examples=loved_examples,
                banned_examples=banned_examples,
                virtual_pantry=vp_items,
            )
        except Exception as err:
            _LOGGER.debug("Search term expansion failed: %s", err)
            await storage.async_set_meta("last_error", str(err)[:500])
            return
        if not queries:
            return
        try:
            await storage.async_set_queries(queries, current_sig)
            await storage.async_set_meta("last_success_at", _utc_now_iso())
            await storage.async_set_meta("query_count", str(len(queries)))
        except Exception as err:
            _LOGGER.debug("Failed to persist search terms: %s", err)
        await update_search_terms_summary_cache(self)

    async def async_refresh_search_terms_now(self: CookidooMealplannerCoordinator) -> list[str] | None:
        """Force regeneration and persist unconditionally (used by frontend refresh button)."""
        storage = getattr(self, "_search_terms_storage", None)
        if storage is None:
            return None
        if not self.llm.is_configured:
            return None
        taste_profile = self.store.taste_profile
        current_sig = self._search_terms_signature()
        try:
            loved_examples, banned_examples = self._loved_and_banned_examples()
            vp_items = self._current_virtual_pantry_signature_items()
            queries = await self.llm.async_expand_search_queries(
                taste_profile,
                count=6,
                loved_examples=loved_examples,
                banned_examples=banned_examples,
                virtual_pantry=vp_items,
            )
        except Exception as err:
            _LOGGER.debug("Search term expansion failed: %s", err)
            return None
        if not queries:
            return None
        try:
            await storage.async_set_queries(queries, current_sig)
            await storage.async_set_meta("last_success_at", _utc_now_iso())
            await storage.async_set_meta("query_count", str(len(queries)))
        except Exception as err:
            _LOGGER.debug("Failed to persist search terms: %s", err)
        await update_search_terms_summary_cache(self)
        return queries


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def update_search_terms_summary_cache(self: CookidooMealplannerCoordinator) -> None:
    """Refresh the in-memory search-terms summary cache used by get_full_ui_state."""
    storage = getattr(self, "_search_terms_storage", None)
    if storage is None:
        self._search_terms_summary_cache = {"queries": [], "generated_at": None, "is_stale": False, "error": None}
        return
    try:
        current_sig = self._search_terms_signature()
        cached_sig = await storage.async_get_signature()
        queries = await storage.async_get_queries()
        generated_at = await storage.async_get_meta("last_success_at")
        error = await storage.async_get_meta("last_error")
    except Exception as err:
        _LOGGER.debug("Search terms summary cache update failed: %s", err)
        return
    is_stale = bool(current_sig and cached_sig != current_sig)
    self._search_terms_summary_cache = {
        "queries": list(queries or []),
        "generated_at": generated_at,
        "is_stale": is_stale,
        "error": error,
    }
