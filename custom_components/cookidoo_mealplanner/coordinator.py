"""DataUpdateCoordinator and orchestration for Cookidoo Mealplanner."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
from datetime import date, datetime, timedelta
from itertools import islice
import logging
import random
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .catalog_search import (
    CATEGORY_FILTER_MAP,
    CookidooCatalogSearchClient,
    get_catalog_crawl_slices,
)
from .const import (
    CONF_AUTO_ADD_TO_CART,
    CONF_CLEAR_CALENDAR_ON_COMMIT,
    CONF_COUNTRY,
    CONF_EMAIL,
    CONF_EVERY_WEEK_LIST_NAME,
    CONF_LANGUAGE,
    CONF_LLM_API_KEY,
    CONF_LLM_BASE_URL,
    CONF_LLM_MODEL,
    CONF_PASSWORD,
    CONF_TARGET_LIST_NAME,
    CONF_TOKEN,
    CONF_VERIFY_WAREHOUSE_STOCK,
    DEFAULT_AUTO_ADD_TO_CART,
    DEFAULT_CLEAR_CALENDAR_ON_COMMIT,
    DEFAULT_COUNTRY,
    DEFAULT_CRAWLER_CONFIG,
    DEFAULT_DISCOVERY_RATIO,
    DEFAULT_EVERY_WEEK_LIST_NAME,
    DEFAULT_LANGUAGE,
    DEFAULT_MIN_RATING,
    DEFAULT_TARGET_LIST_NAME,
    DEFAULT_VERIFY_WAREHOUSE_STOCK,
    DOMAIN,
    FLASCHENPOST_CATALOG_SYNC_INTERVAL,
    RECIPE_DETAIL_CACHE_MAX_SIZE,
    STATUS_COMMITTED,
    STATUS_DRAFT_READY,
    STATUS_EMPTY,
    STATUS_GENERATING,
    SYNC_INTERVAL,
    WEEKDAY_META,
    WEEKDAYS,
)
from .cookidoo_client import (
    CookidooMealplannerAuthError,
    CookidooMealplannerClient,
    CookidooMealplannerConnectionError,
    async_create_cookidoo_client,
)
from .flaschenpost_catalog import (
    FlaschenpostCatalogIndex,
    _compact_alternative,
    async_fetch_warehouse_catalog,
    compact_catalog_product,
    compute_pack_plan,
    expand_search_queries,
    select_best_flaschenpost_sku,
)
from .llm_helper import LocalLlmHelper, recipe_needs_translation
from .normalizer import format_amount_display, format_flaschenpost_item
from .planner import (
    _recipe_contains_disliked,
    _recipe_matches_preferred_categories,
    _slot_recipe_summary,
    compute_target_week_start,
    filter_candidates,
    format_week_label,
    generate_week_plan,
    get_cooldown_recipe_ids,
    refresh_draft_metadata,
    score_recipe_for_slot,
    swap_slot_recipe,
)
from .store import CookidooMealplannerStore

_LOGGER = logging.getLogger(__name__)


class CookidooMealplannerCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinates Cookidoo full-catalog search, background crawler, draft planning, LLM assistance, and Flaschenpost export."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        store: CookidooMealplannerStore,
        cookidoo_client: CookidooMealplannerClient,
        llm: LocalLlmHelper,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=SYNC_INTERVAL,
            config_entry=entry,
        )
        self.store = store
        self.cookidoo_client = cookidoo_client
        self.catalog_search = CookidooCatalogSearchClient(
            cookidoo_client.cookidoo, cookidoo_client.session
        )
        self.llm = llm
        self.is_generating = False
        self.is_syncing = False
        self.is_crawling = False
        self.is_syncing_fp_catalog = False
        self._flaschenpost_categories: list[str] = []
        self._stock_task: asyncio.Task[None] | None = None
        self._fp_catalog_task: asyncio.Task[None] | None = None
        self._replenish_task: asyncio.Task[None] | None = None
        self._translate_task: asyncio.Task[None] | None = None
        self._cron_task: asyncio.Task[None] | None = None
        self._cron_unsub: Callable[[], None] | None = None
        self._pending_translate_ids: set[str] = set()
        self._attempted_translate_ids: set[str] = set()
        self._sync_lock = asyncio.Lock()
        self._generate_lock = asyncio.Lock()
        self._crawl_lock = asyncio.Lock()
        self._fp_catalog_lock = asyncio.Lock()
        self._stock_lock = asyncio.Lock()
        self._fp_index_cache: tuple[int, Any, int, int, FlaschenpostCatalogIndex] | None = None
        self._recent_search_hits: dict[str, dict[str, Any]] = {}

    @classmethod
    async def async_create(
        cls, hass: HomeAssistant, entry: ConfigEntry
    ) -> CookidooMealplannerCoordinator:
        """Build coordinator, restore storage, and configure Cookidoo + LLM clients."""
        store = CookidooMealplannerStore(hass, entry.entry_id)
        await store.async_load()

        @callback
        def _on_token_update(token_dict: dict[str, Any]) -> None:
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_TOKEN: token_dict}
            )

        raw_cookidoo, session = await async_create_cookidoo_client(
            hass,
            email=entry.data[CONF_EMAIL],
            password=entry.data[CONF_PASSWORD],
            country=entry.data.get(CONF_COUNTRY, DEFAULT_COUNTRY),
            language=entry.data.get(CONF_LANGUAGE, DEFAULT_LANGUAGE),
            token_data=entry.data.get(CONF_TOKEN),
            on_token_update=_on_token_update,
        )
        client = CookidooMealplannerClient(raw_cookidoo, session)
        llm = cls._build_llm(hass, entry)
        return cls(hass, entry, store, client, llm)

    @staticmethod
    def _build_llm(hass: HomeAssistant, entry: ConfigEntry) -> LocalLlmHelper:
        """Construct LocalLlmHelper from options or data."""
        cfg = {**entry.data, **entry.options}
        return LocalLlmHelper(
            hass,
            base_url=str(cfg.get(CONF_LLM_BASE_URL) or ""),
            api_key=str(cfg.get(CONF_LLM_API_KEY) or ""),
            model=str(cfg.get(CONF_LLM_MODEL) or ""),
        )

    def refresh_settings_from_entry(self) -> None:
        """Refresh LLM client when options change."""
        self.llm = self._build_llm(self.hass, self.config_entry)
        self.async_set_updated_data(self.build_status_summary())

    def _create_background_task(self, coro: Any, *, name: str) -> asyncio.Task[Any]:
        """Create a background task that never blocks HA bootstrap and cleans up on unload."""
        if hasattr(self.config_entry, "async_create_background_task"):
            return self.config_entry.async_create_background_task(
                self.hass, coro, name=name
            )
        if hasattr(self.hass, "async_create_background_task"):
            return self.hass.async_create_background_task(coro, name=name)
        return self.hass.async_create_task(coro, name=name)

    def start_catalog_cron(self) -> None:
        """Start or reschedule periodic background catalog discovery cron timer."""
        if self._cron_unsub is not None:
            try:
                self._cron_unsub()
            except Exception:
                pass
            self._cron_unsub = None

        cfg = self.store.crawler_config
        if not bool(cfg.get("cron_enabled", True)):
            return

        raw_interval = cfg.get("cron_interval_minutes")
        interval_min = max(
            5,
            min(
                1440,
                int(
                    raw_interval
                    if raw_interval is not None
                    else DEFAULT_CRAWLER_CONFIG["cron_interval_minutes"]
                ),
            ),
        )

        @callback
        def _on_cron_tick(_now: datetime | None = None) -> None:
            if self.is_generating or self.is_syncing or self.is_crawling:
                return
            if self._cron_task and not self._cron_task.done():
                return
            self._cron_task = self._create_background_task(
                self.async_discover_catalog_batch(force=False),
                name="cookidoo_mealplanner_catalog_cron",
            )

        try:
            self._cron_unsub = async_track_time_interval(
                self.hass, _on_cron_tick, timedelta(minutes=interval_min)
            )
        except Exception as err:
            _LOGGER.debug("Catalog cron timer registration skipped: %s", err)

    async def async_shutdown(self) -> None:
        """Cancel background cron timer and any in-flight background tasks on unload."""
        if self._cron_unsub is not None:
            try:
                self._cron_unsub()
            except Exception:
                pass
            self._cron_unsub = None
        for task in (
            self._cron_task,
            self._stock_task,
            self._fp_catalog_task,
            self._replenish_task,
            self._translate_task,
        ):
            if task and not task.done():
                task.cancel()

    @property
    def target_list_name(self) -> str:
        """Return target Flaschenpost shopping list name."""
        cfg = {**self.config_entry.data, **self.config_entry.options}
        return str(cfg.get(CONF_TARGET_LIST_NAME) or DEFAULT_TARGET_LIST_NAME)

    @property
    def every_week_list_name(self) -> str:
        """Return recurring Flaschenpost shopping list name to merge if auto-cart is enabled."""
        cfg = {**self.config_entry.data, **self.config_entry.options}
        return str(cfg.get(CONF_EVERY_WEEK_LIST_NAME) or DEFAULT_EVERY_WEEK_LIST_NAME)

    @property
    def verify_warehouse_stock(self) -> bool:
        """Return True if live Flaschenpost stock checks are enabled."""
        cfg = {**self.config_entry.data, **self.config_entry.options}
        return bool(cfg.get(CONF_VERIFY_WAREHOUSE_STOCK, DEFAULT_VERIFY_WAREHOUSE_STOCK))

    @property
    def default_auto_add_to_cart(self) -> bool:
        """Return default setting for merging into Flaschenpost cart on commit."""
        cfg = {**self.config_entry.data, **self.config_entry.options}
        return bool(cfg.get(CONF_AUTO_ADD_TO_CART, DEFAULT_AUTO_ADD_TO_CART))

    @property
    def clear_calendar_on_commit(self) -> bool:
        """Return whether existing Cookidoo calendar meals on target days are replaced."""
        cfg = {**self.config_entry.data, **self.config_entry.options}
        return bool(cfg.get(CONF_CLEAR_CALENDAR_ON_COMMIT, DEFAULT_CLEAR_CALENDAR_ON_COMMIT))

    def get_status(self) -> str:
        """Return current status string for sensor."""
        if self.is_generating or self.is_syncing:
            return STATUS_GENERATING
        draft = self.store.current_week_draft
        if not draft or not any(s.get("recipe") for s in (draft.get("slots") or [])):
            return STATUS_EMPTY
        if draft.get("status") == "committed":
            return STATUS_COMMITTED
        return STATUS_DRAFT_READY

    def build_status_summary(self) -> dict[str, Any]:
        """Build lightweight status & attributes dict for HA sensor (never stores big pools)."""
        draft = self.store.current_week_draft or {}
        slots = draft.get("slots") or []
        planned_count = sum(1 for s in slots if s.get("recipe"))
        week_start = draft.get("week_start") or self.store.selected_week_start
        week_label = draft.get("week_label") or format_week_label(
            date.fromisoformat(week_start)
        )
        crawl_st = self.store.catalog_crawl_state
        crawler_cfg = self.store.crawler_config
        return {
            "status": self.get_status(),
            "week_label": week_label,
            "week_start": week_start,
            "planned_count": planned_count,
            "to_buy_count": len(draft.get("to_buy") or []),
            "recipe_pool_size": self.store.recipe_pool_size,
            "translated_count": self.store.translated_count,
            "crawl_last_batch_new": int(crawl_st.get("last_batch_new") or 0),
            "crawl_completed_passes": int(crawl_st.get("completed_passes") or 0),
            "crawl_estimated_total_hits": int(crawl_st.get("estimated_total_hits") or 0),
            "cron_enabled": bool(crawler_cfg.get("cron_enabled", True)),
            "fp_catalog_product_count": len(
                (self.store.flaschenpost_catalog or {}).get("products") or {}
            ),
            "fp_catalog_synced_at": (self.store.flaschenpost_catalog or {}).get("synced_at"),
            "fp_catalog_syncing": self.is_syncing_fp_catalog,
            "target_flaschenpost_list": self.target_list_name,
            "last_synced": self.store.last_synced,
            "committed_at": draft.get("committed_at"),
        }

    def _recipe_card_preview(
        self,
        rid: str,
        rec: dict[str, Any],
        *,
        loved_ids: set[str],
        favorites_ids: set[str],
    ) -> dict[str, Any]:
        """Build compact preview item for Favorite Editor / profile UI."""
        return {
            "recipe_id": rid,
            "title": str(rec.get("title") or rid),
            "image_url": rec.get("image_url"),
            "thumbnail_url": rec.get("thumbnail_url") or rec.get("image_url"),
            "rating": rec.get("rating"),
            "rating_count": int(rec.get("rating_count") or 0),
            "active_time_min": int(rec.get("active_time_min") or 0),
            "total_time_min": int(rec.get("total_time_min") or 0),
            "categories": list(rec.get("categories") or [])[:4],
            "collections": list(rec.get("collections") or [])[:3],
            "is_loved": rid in loved_ids,
            "is_favorite": rid in favorites_ids or bool(rec.get("is_favorite")),
            "cookidoo_url": rec.get("cookidoo_url") or "",
        }

    def _loved_and_banned_examples(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Return full/cached recipe dicts for LLM taste training & curation."""
        loved_ids = [str(x) for x in (self.store.taste_profile.get("loved_recipe_ids") or [])]
        banned_ids = [str(x) for x in (self.store.taste_profile.get("banned_recipe_ids") or [])]

        loved_examples: list[dict[str, Any]] = []
        seen_loved: set[str] = set()
        for rid in loved_ids:
            if rid not in seen_loved:
                rec = self.store.get_recipe(rid)
                if rec is not None:
                    loved_examples.append(rec)
                    seen_loved.add(rid)
        if len(loved_examples) < 10:
            for rid, fav in self.store.favorites_pool.items():
                if rid not in seen_loved and rid not in banned_ids:
                    loved_examples.append(fav)
                    seen_loved.add(rid)
                    if len(loved_examples) >= 15:
                        break

        banned_examples = []
        for rid in banned_ids:
            rec = self.store.get_recipe(rid)
            if rec is not None:
                banned_examples.append(rec)
        return loved_examples, banned_examples

    def _other_planned_recipe_ids(self, exclude_week_start: str) -> set[str]:
        """Return recipe IDs already planned in other drafted/committed weeks."""
        used: set[str] = set()
        for ws, other_draft in self.store.week_drafts.items():
            if ws == exclude_week_start or not isinstance(other_draft, dict):
                continue
            for slot in other_draft.get("slots") or []:
                rec = slot.get("recipe")
                if rec and rec.get("recipe_id"):
                    used.add(str(rec["recipe_id"]))
        return used

    def get_full_ui_state(self) -> dict[str, Any]:
        """Return complete state payload for WebSocket API & Lovelace card."""
        loved_ids_list = [
            str(x) for x in (self.store.taste_profile.get("loved_recipe_ids") or [])
        ]
        loved_ids = set(loved_ids_list)
        banned_ids_list = [
            str(x) for x in (self.store.taste_profile.get("banned_recipe_ids") or [])
        ]
        banned_ids = set(banned_ids_list)
        favorites_ids = set(self.store.favorites_pool.keys())

        loved_recipes = [
            self._recipe_card_preview(
                rid,
                self.store.get_recipe(rid) or {"recipe_id": rid, "title": rid},
                loved_ids=loved_ids,
                favorites_ids=favorites_ids,
            )
            for rid in reversed(loved_ids_list)
        ]
        banned_recipes = [
            self._recipe_card_preview(
                rid,
                self.store.get_recipe(rid) or {"recipe_id": rid, "title": rid},
                loved_ids=loved_ids,
                favorites_ids=favorites_ids,
            )
            for rid in reversed(banned_ids_list)
        ]
        favorite_recipes = [
            self._recipe_card_preview(
                rid, rec, loved_ids=loved_ids, favorites_ids=favorites_ids
            )
            for rid, rec in self.store.favorites_pool.items()
            if rid not in banned_ids
        ]
        unrated_recipes: list[dict[str, Any]] = []
        for rid in reversed(list(self.store.recipe_detail_cache.keys())):
            if rid in loved_ids or rid in banned_ids or rid in favorites_ids:
                continue
            rec = self.store.recipe_detail_cache[rid]
            unrated_recipes.append(
                self._recipe_card_preview(
                    rid, rec, loved_ids=loved_ids, favorites_ids=favorites_ids
                )
            )
            if len(unrated_recipes) >= 48:
                break

        available_tags = self.store.get_available_tags(40)

        selected_ws = self.store.selected_week_start
        selected_draft = self.store.get_week_draft(selected_ws)
        selected_label = (
            selected_draft.get("week_label")
            if selected_draft and selected_draft.get("week_label")
            else format_week_label(date.fromisoformat(selected_ws))
        )

        # Build available_weeks summary (base week .. +3 weeks + any saved drafts)
        base_monday = compute_target_week_start(dt_util.now().date())
        week_keys: set[str] = {selected_ws, *self.store.week_drafts.keys()}
        for offset in range(4):
            week_keys.add((base_monday + timedelta(weeks=offset)).isoformat())

        available_weeks: list[dict[str, Any]] = []
        for ws in sorted(week_keys):
            d = self.store.week_drafts.get(ws)
            slots = (d or {}).get("slots") or []
            planned = sum(1 for s in slots if s.get("recipe"))
            st = "empty"
            if d and planned > 0:
                st = "committed" if d.get("status") == "committed" else "draft"
            lbl = (
                d.get("week_label")
                if d and d.get("week_label")
                else format_week_label(date.fromisoformat(ws))
            )
            available_weeks.append(
                {
                    "week_start": ws,
                    "week_label": lbl,
                    "status": st,
                    "planned_count": planned,
                }
            )

        if self.llm.is_configured:
            attempted = self._attempted_translate_ids
            needs_draft_translate = bool(
                selected_draft
                and any(
                    (
                        slot.get("recipe")
                        and str(slot["recipe"].get("recipe_id") or "") not in attempted
                        and recipe_needs_translation(slot["recipe"])
                    )
                    or any(
                        str(sug.get("recipe_id") or "") not in attempted
                        and recipe_needs_translation(sug)
                        for sug in (slot.get("suggestions") or [])
                    )
                    for slot in (selected_draft.get("slots") or [])
                )
            )
            unrated_need_tr = [
                str(r["recipe_id"])
                for r in unrated_recipes[:24]
                if str(r["recipe_id"]) not in attempted
                and recipe_needs_translation(
                    self.store.recipe_detail_cache.get(str(r["recipe_id"]), r)
                )
            ]
            if needs_draft_translate or unrated_need_tr:
                self._schedule_background_translation(
                    week_start=selected_ws,
                    recipe_ids=unrated_need_tr,
                )

        return {
            "status": self.get_status(),
            "selected_week_start": selected_ws,
            "selected_week_label": selected_label,
            "available_weeks": available_weeks,
            "draft": selected_draft,
            "profile": self.store.taste_profile,
            "pantry": self.store.pantry_config,
            "crawler": {
                "is_crawling": self.is_crawling,
                "config": dict(self.store.crawler_config),
                "progress": {
                    **self.store.catalog_crawl_state,
                    "total_slices": len(get_catalog_crawl_slices()),
                    "cached_recipes": len(self.store.recipe_detail_cache),
                    "max_cache_size": RECIPE_DETAIL_CACHE_MAX_SIZE,
                },
            },
            "pool_stats": {
                "total": self.store.recipe_pool_size,
                "favorites_count": len(self.store.favorites_pool),
                "cache_count": len(self.store.recipe_detail_cache),
                "last_synced": self.store.last_synced,
                "available_tags": available_tags,
                "loved_recipes": loved_recipes,
                "favorite_recipes": favorite_recipes,
                "unrated_recipes": unrated_recipes,
                "banned_recipes": banned_recipes,
            },
            "flaschenpost_catalog": self._flaschenpost_catalog_summary(),
            "history": self.store.cooking_history[-25:],
            "settings": {
                "target_list_name": self.target_list_name,
                "every_week_list_name": self.every_week_list_name,
                "verify_warehouse_stock": self.verify_warehouse_stock,
                "default_auto_add_to_cart": self.default_auto_add_to_cart,
                "clear_calendar_on_commit": self.clear_calendar_on_commit,
                "llm_enabled": self.llm.is_configured,
                "flaschenpost_available": (
                    self.hass.services.has_service("flaschenpost", "save_shopping_list")
                    or self._has_flaschenpost_integration()
                ),
            },
        }

    def _fp_catalog_index(self) -> FlaschenpostCatalogIndex:
        """Return cached FlaschenpostCatalogIndex over currently stored warehouse assortment."""
        cat = self.store.flaschenpost_catalog or {}
        prods = cat.get("products") or {}
        cache_key = (id(cat), cat.get("synced_at"), id(prods), len(prods))
        if self._fp_index_cache is not None and self._fp_index_cache[:4] == cache_key:
            return self._fp_index_cache[4]
        idx = FlaschenpostCatalogIndex(cat)
        self._fp_index_cache = (*cache_key, idx)
        return idx

    def _flaschenpost_catalog_summary(self) -> dict[str, Any]:
        """Return lightweight metadata about the synced Flaschenpost warehouse catalog."""
        cat = self.store.flaschenpost_catalog or {}
        return {
            "warehouse_id": cat.get("warehouse_id"),
            "synced_at": cat.get("synced_at"),
            "categories": list(cat.get("categories") or []),
            "subcategories_synced": int(cat.get("subcategories_synced") or 0),
            "product_count": len(cat.get("products") or {}),
            "is_syncing": self.is_syncing_fp_catalog,
        }

    def _has_flaschenpost_integration(self) -> bool:
        """Return True if sibling flaschenpost integration or services exist."""
        if self.hass.services.has_service("flaschenpost", "search_products"):
            return True
        if self.hass.services.has_service("flaschenpost", "get_categories"):
            return True
        return bool((getattr(self.hass, "data", None) or {}).get("flaschenpost"))

    def _is_fp_catalog_stale(self) -> bool:
        """Return True if synced Flaschenpost catalog is empty or older than sync interval."""
        cat = self.store.flaschenpost_catalog or {}
        if not (cat.get("products") or {}):
            return True
        synced_at = cat.get("synced_at")
        if not synced_at:
            return True
        try:
            synced_dt = datetime.fromisoformat(str(synced_at))
            if synced_dt.tzinfo is None:
                synced_dt = synced_dt.replace(tzinfo=dt_util.utcnow().tzinfo)
            age = (dt_util.utcnow() - synced_dt).total_seconds()
            return age >= FLASCHENPOST_CATALOG_SYNC_INTERVAL.total_seconds()
        except ValueError:
            return True

    def _schedule_flaschenpost_catalog_sync(self, *, force: bool = False) -> None:
        """Schedule non-blocking background sync of local Flaschenpost warehouse catalog."""
        if not self.verify_warehouse_stock or not self._has_flaschenpost_integration():
            return
        if self._fp_catalog_task and not self._fp_catalog_task.done():
            return
        self._fp_catalog_task = self._create_background_task(
            self.async_sync_flaschenpost_catalog(force=force, notify=True),
            name="cookidoo_mealplanner_fp_catalog_sync",
        )

    def _update_slot_availability_warnings(self, draft: dict[str, Any] | None) -> None:
        """Recompute per-slot unavailable ingredient warning pills after stock check or catalog sync."""
        if not draft:
            return
        idx = self._fp_catalog_index()
        effective_oos = self._out_of_stock_terms()
        confirmed_in_stock: set[str] = set()
        for bucket_name in ("to_buy", "pantry_check"):
            for it in draft.get(bucket_name) or []:
                if it.get("stock_status") == "in_stock" and it.get("canonical_name"):
                    confirmed_in_stock.add(str(it["canonical_name"]).lower())
                elif it.get("stock_status") == "not_found":
                    if it.get("canonical_name"):
                        effective_oos.add(str(it["canonical_name"]).lower())
                    if it.get("product"):
                        effective_oos.add(str(it["product"]).lower())

        for slot in draft.get("slots") or []:
            rec = slot.get("recipe")
            if not rec:
                slot["unavailable_ingredients"] = []
                slot["available_ingredients_pct"] = None
                continue
            unavail, avail_pct = idx.check_recipe_availability(
                rec,
                taste_profile=self.store.taste_profile,
                pantry_config=self.store.pantry_config,
                ingredient_cache=self.store.ingredient_cache,
                out_of_stock_terms=effective_oos,
            )
            unavail = [u for u in unavail if u.lower() not in confirmed_in_stock]
            slot["unavailable_ingredients"] = unavail
            slot["available_ingredients_pct"] = avail_pct

    async def async_sync_flaschenpost_catalog(
        self, *, force: bool = False, notify: bool = True
    ) -> dict[str, Any]:
        """Fetch and persist food-relevant local Flaschenpost warehouse SKUs."""
        async with self._fp_catalog_lock:
            if not force and not self._is_fp_catalog_stale():
                return self._flaschenpost_catalog_summary()
            self.is_syncing_fp_catalog = True
            if notify:
                self.async_set_updated_data(self.build_status_summary())
            try:
                catalog_data = await async_fetch_warehouse_catalog(self.hass)
                if catalog_data is not None:
                    existing_products = (self.store.flaschenpost_catalog or {}).get("products") or {}
                    new_products = catalog_data.get("products") or {}
                    if new_products or not existing_products:
                        self.store.flaschenpost_catalog = catalog_data
                    else:
                        merged_cat = dict(self.store.flaschenpost_catalog)
                        merged_cat["synced_at"] = catalog_data.get("synced_at")
                        if catalog_data.get("categories"):
                            merged_cat["categories"] = catalog_data["categories"]
                        merged_cat["subcategories_synced"] = catalog_data.get(
                            "subcategories_synced", merged_cat.get("subcategories_synced", 0)
                        )
                        self.store.flaschenpost_catalog = merged_cat
                    if catalog_data.get("categories"):
                        self._flaschenpost_categories = list(catalog_data["categories"])
                    await self.store.async_save_flaschenpost_catalog()

                    if self.store.current_week_draft:
                        self._update_slot_availability_warnings(self.store.current_week_draft)
                        await self.store.async_save_data()
                        self._schedule_stock_check()
            except Exception as err:
                _LOGGER.warning("Flaschenpost catalog sync failed: %s", err)
            finally:
                self.is_syncing_fp_catalog = False
                if notify:
                    self.async_set_updated_data(self.build_status_summary())
        return self._flaschenpost_catalog_summary()

    def _out_of_stock_terms(self) -> set[str]:
        """Return lowercase product/ingredient names marked not_available or out-of-stock."""
        terms: set[str] = set()
        for cname_key, cache_entry in self.store.ingredient_cache.items():
            if isinstance(cache_entry, dict) and bool(cache_entry.get("not_available")):
                terms.add(str(cname_key).lower())
        draft = self.store.current_week_draft
        if draft:
            for bucket_name in ("to_buy", "pantry_check"):
                for item in draft.get(bucket_name) or []:
                    if item.get("stock_status") == "not_found":
                        if item.get("canonical_name"):
                            terms.add(str(item["canonical_name"]).lower())
                        if item.get("product"):
                            terms.add(str(item["product"]).lower())
        return terms

    async def _async_translate_recipes_if_needed(
        self,
        recipes: list[dict[str, Any]],
        *,
        check_cache: bool = True,
    ) -> dict[str, dict[str, Any]]:
        """Translate non-German recipes via LLM and persist translations to caches."""
        if not recipes or not self.llm.is_configured:
            return {}

        translated_map: dict[str, dict[str, Any]] = {}
        to_translate: dict[str, dict[str, Any]] = {}

        for rec in recipes:
            rid = str(rec.get("recipe_id") or "").strip()
            if not rid or not recipe_needs_translation(rec):
                continue
            if check_cache:
                cached = self.store.recipe_detail_cache.get(rid) or self.store.favorites_pool.get(rid)
                if cached and cached.get("translated_to") == "de" and cached.get("ingredients"):
                    merged = dict(cached)
                    if rec.get("is_favorite") or rec.get("collections"):
                        merged["is_favorite"] = True
                        merged["collections"] = list(
                            dict.fromkeys(
                                [*(cached.get("collections") or []), *(rec.get("collections") or [])]
                            )
                        )
                    translated_map[rid] = merged
                    continue
            if rid not in to_translate:
                to_translate[rid] = rec

        cache_dirty = False
        data_dirty = False

        if to_translate:
            batch_in = list(to_translate.values())
            batch_out = await self.llm.async_translate_recipes_batch(
                batch_in, concurrency=1
            )
            for tr in batch_out:
                rid = str(tr.get("recipe_id") or "").strip()
                if not rid or tr.get("translated_to") != "de":
                    continue
                self._attempted_translate_ids.discard(rid)
                translated_map[rid] = tr
                self.store.put_cached_detail(tr)
                cache_dirty = True
                if rid in self.store.favorites_pool:
                    fav_copy = dict(tr)
                    fav_copy["is_favorite"] = True
                    fav_copy["collections"] = list(
                        dict.fromkeys(
                            [
                                *(self.store.favorites_pool[rid].get("collections") or []),
                                *(tr.get("collections") or []),
                            ]
                        )
                    )
                    self.store.favorites_pool[rid] = fav_copy
                    data_dirty = True

            failed_ids = [rid for rid in to_translate if rid not in translated_map]
            if failed_ids:
                if len(self._attempted_translate_ids) > 2000:
                    self._attempted_translate_ids.clear()
                self._attempted_translate_ids.update(failed_ids)

        if cache_dirty:
            await self.store.async_save_detail_cache()
        if data_dirty:
            await self.store.async_save_data()

        return translated_map

    async def _async_translate_draft_slots_if_needed(
        self, draft: dict[str, Any], *, refresh_and_save: bool = True
    ) -> bool:
        """Translate any non-German recipes in draft slots and their 5 suggestions."""
        if not draft or not self.llm.is_configured:
            return False

        attempted = self._attempted_translate_ids
        needing: dict[str, dict[str, Any]] = {}
        for slot in draft.get("slots") or []:
            rec = slot.get("recipe")
            if rec and recipe_needs_translation(rec):
                rid = str(rec.get("recipe_id") or "")
                if rid and rid not in needing and rid not in attempted:
                    needing[rid] = self.store.get_recipe(rid) or rec
            for sug in slot.get("suggestions") or []:
                s_rid = str(sug.get("recipe_id") or "")
                if (
                    s_rid
                    and s_rid not in needing
                    and s_rid not in attempted
                    and recipe_needs_translation(sug)
                ):
                    needing[s_rid] = self.store.get_recipe(s_rid) or sug
        if not needing:
            return False

        translated_map = await self._async_translate_recipes_if_needed(list(needing.values()))
        if not translated_map:
            return False

        changed = False
        for slot in draft.get("slots") or []:
            rec = slot.get("recipe")
            if rec:
                rid = str(rec.get("recipe_id") or "")
                tr = translated_map.get(rid)
                if tr and tr.get("translated_to") == "de":
                    slot["recipe"] = _slot_recipe_summary(tr)
                    changed = True

            updated_sugs: list[dict[str, Any]] = []
            sug_changed = False
            for sug in slot.get("suggestions") or []:
                s_rid = str(sug.get("recipe_id") or "")
                tr = translated_map.get(s_rid)
                if tr and tr.get("translated_to") == "de":
                    from .planner import _suggestion_preview
                    updated_sugs.append(_suggestion_preview(tr))
                    sug_changed = True
                else:
                    updated_sugs.append(sug)
            if sug_changed:
                slot["suggestions"] = updated_sugs
                changed = True

        if changed and refresh_and_save:
            ws = str(draft.get("week_start") or "")
            refresh_draft_metadata(
                draft,
                self.store.recipe_pool,
                self.store.taste_profile,
                self.store.pantry_config,
                self.store.cooking_history,
                ingredient_cache=self.store.ingredient_cache,
                out_of_stock_terms=self._out_of_stock_terms(),
                flaschenpost_catalog_index=self._fp_catalog_index(),
                extra_cooldown_ids=self._other_planned_recipe_ids(ws),
            )
            await self._async_enrich_uncached_ingredients_with_llm(draft)
            await self.store.async_save_data()
        return changed

    def _schedule_draft_translation(self, week_start: str | None = None) -> None:
        """Schedule non-blocking background translation for untranslated draft slots."""
        self._schedule_background_translation(week_start=week_start)

    def _schedule_background_translation(
        self,
        *,
        week_start: str | None = None,
        recipe_ids: list[str] | None = None,
    ) -> None:
        """Schedule non-blocking background translation for draft slots & cached recipes."""
        if not self.llm.is_configured:
            return
        for rid in recipe_ids or []:
            rid_s = str(rid)
            if rid_s and rid_s not in self._attempted_translate_ids:
                self._pending_translate_ids.add(rid_s)
        if self._translate_task and not self._translate_task.done():
            return
        target_ws = week_start or self.store.selected_week_start
        self._translate_task = self._create_background_task(
            self._async_translate_draft_in_background(target_ws),
            name="cookidoo_mealplanner_translate_draft",
        )

    async def _async_translate_draft_in_background(self, week_start: str) -> None:
        """Translate untranslated recipes in target draft & pending cache/favorites IDs and notify card."""
        try:
            draft = self.store.get_week_draft(week_start)
            if draft:
                changed = await self._async_translate_draft_slots_if_needed(draft)
                if not changed:
                    await self._async_enrich_uncached_ingredients_with_llm(draft)
                if changed:
                    self._schedule_stock_check()
                    self.async_set_updated_data(self.build_status_summary())

            any_bg_translated = False
            while self._pending_translate_ids:
                batch_ids: list[str] = []
                while self._pending_translate_ids and len(batch_ids) < 4:
                    batch_ids.append(self._pending_translate_ids.pop())
                batch_recipes = []
                for rid in batch_ids:
                    if rid in self._attempted_translate_ids:
                        continue
                    rec = (
                        self.store.recipe_detail_cache.get(rid)
                        or self.store.favorites_pool.get(rid)
                    )
                    if rec and recipe_needs_translation(rec):
                        batch_recipes.append(rec)
                if not batch_recipes:
                    continue
                tr_map = await self._async_translate_recipes_if_needed(
                    batch_recipes, check_cache=False
                )
                if tr_map:
                    any_bg_translated = True
            if any_bg_translated:
                self.async_set_updated_data(self.build_status_summary())
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOGGER.warning("Background translation failed: %s", err)

    async def _async_update_data(self) -> dict[str, Any]:
        """Periodic daily refresh of Cookidoo favorites & initial draft bootstrap."""
        should_sync = True
        if self.store.last_synced and self.store.favorites_pool:
            try:
                last_dt = datetime.fromisoformat(self.store.last_synced)
                if (dt_util.utcnow() - last_dt).total_seconds() < 12 * 3600:
                    should_sync = False
            except ValueError:
                pass

        if should_sync:
            has_cached_pool = self.store.recipe_pool_size > 0
            try:
                if has_cached_pool:
                    async with asyncio.timeout(30):
                        await self.async_sync_recipes(force=False, notify=False)
                else:
                    await self.async_sync_recipes(force=False, notify=False)
            except CookidooMealplannerAuthError as err:
                raise ConfigEntryAuthFailed(
                    "Cookidoo-Anmeldung abgelaufen oder ungültig"
                ) from err
            except (CookidooMealplannerConnectionError, TimeoutError) as err:
                if not has_cached_pool:
                    raise UpdateFailed(f"Cookidoo nicht erreichbar: {err}") from err
                _LOGGER.warning(
                    "Cookidoo favorites sync skipped/timed out during refresh (keeping %d cached recipes): %s",
                    self.store.recipe_pool_size,
                    err,
                )

        if self.store.current_week_draft is not None and self.llm.is_configured:
            draft = self.store.current_week_draft
            attempted = self._attempted_translate_ids
            has_untranslated = any(
                (
                    slot.get("recipe")
                    and str(slot["recipe"].get("recipe_id") or "") not in attempted
                    and recipe_needs_translation(slot["recipe"])
                )
                or any(
                    str(sug.get("recipe_id") or "") not in attempted
                    and recipe_needs_translation(sug)
                    for sug in (slot.get("suggestions") or [])
                )
                for slot in (draft.get("slots") or [])
            )
            if has_untranslated or self._pending_translate_ids:
                ws = str(draft.get("week_start") or self.store.selected_week_start)
                self._schedule_background_translation(week_start=ws)

        # Ensure initial draft has 5 suggestions/day if upgrading from older schema
        if self.store.current_week_draft is not None:
            slots = self.store.current_week_draft.get("slots") or []
            if any(s.get("recipe") and not s.get("suggestions") for s in slots):
                ws = str(self.store.current_week_draft.get("week_start") or "")
                refresh_draft_metadata(
                    self.store.current_week_draft,
                    self.store.recipe_pool,
                    self.store.taste_profile,
                    self.store.pantry_config,
                    self.store.cooking_history,
                    ingredient_cache=self.store.ingredient_cache,
                    out_of_stock_terms=self._out_of_stock_terms(),
                    flaschenpost_catalog_index=self._fp_catalog_index(),
                    extra_cooldown_ids=self._other_planned_recipe_ids(ws),
                )
                await self.store.async_save_data()

        if self.store.current_week_draft is None and not self.store.week_drafts:
            try:
                async with asyncio.timeout(45):
                    await self.async_generate_week(notify=False)
            except Exception as err:
                _LOGGER.warning("Initial automatic week generation deferred: %s", err)

        if (
            self.verify_warehouse_stock
            and self._has_flaschenpost_integration()
            and self._is_fp_catalog_stale()
        ):
            self._schedule_flaschenpost_catalog_sync(force=False)

        return self.build_status_summary()

    async def async_select_week(
        self,
        *,
        target_week_start: date | str | None = None,
        offset_weeks: int = 0,
    ) -> dict[str, Any]:
        """Switch active/selected week (for planning weeks in advance)."""
        if target_week_start is not None:
            base_d = (
                date.fromisoformat(target_week_start[:10])
                if isinstance(target_week_start, str)
                else target_week_start
            )
            base_d = base_d - timedelta(days=base_d.weekday())
        else:
            base_d = date.fromisoformat(self.store.selected_week_start)

        new_d = base_d + timedelta(weeks=int(offset_weeks))
        new_ws = new_d.isoformat()
        self.store.selected_week_start = new_ws

        draft = self.store.get_week_draft(new_ws)
        if draft and self.llm.is_configured:
            self._schedule_background_translation(week_start=new_ws)

        await self.store.async_save_data()
        self.async_set_updated_data(self.build_status_summary())
        return self.get_full_ui_state()

    async def async_learn_profile_from_favorites(
        self, *, apply_changes: bool = True
    ) -> dict[str, Any]:
        """Train AI taste hint and tags immediately from loved & banned recipes."""
        loved_examples, banned_examples = self._loved_and_banned_examples()
        insights = await self.llm.async_learn_profile_from_favorites(
            loved_recipes=loved_examples,
            banned_recipes=banned_examples,
            current_profile=self.store.taste_profile,
        )
        if apply_changes:
            if insights.get("ai_hint"):
                self.store.taste_profile["ai_hint"] = str(insights["ai_hint"]).strip()
            suggested_tags = insights.get("suggested_liked_tags") or []
            if suggested_tags:
                existing_tags = list(self.store.taste_profile.get("liked_tags") or [])
                existing_lower = {t.lower() for t in existing_tags}
                for tag in suggested_tags:
                    t_clean = str(tag).strip()
                    if t_clean and t_clean.lower() not in existing_lower:
                        existing_tags.append(t_clean)
                        existing_lower.add(t_clean.lower())
                self.store.taste_profile["liked_tags"] = existing_tags[:16]
            await self.store.async_save_data()
            self.async_set_updated_data(self.build_status_summary())
        return {
            "insights": insights,
            "state": self.get_full_ui_state(),
        }

    async def async_sync_recipes(
        self,
        *,
        force: bool = False,
        notify: bool = True,
        wait_for_translation: bool = False,
    ) -> dict[str, Any]:
        """Sync managed collections, custom collections, and created recipes (Favorites Boost)."""
        pending_bg_translate_ids: list[str] = []
        async with self._sync_lock:
            self.is_syncing = True
            if notify:
                self.async_set_updated_data(self.build_status_summary())
            try:
                synced_favs = await self.cookidoo_client.async_sync_recipe_pool(
                    existing_pool=self.store.favorites_pool,
                    force_refresh_details=force,
                )
                # Fast in-memory preservation of already translated favorites/details (zero LLM wait)
                if synced_favs and not force:
                    for rid, rec in list(synced_favs.items()):
                        if not recipe_needs_translation(rec):
                            continue
                        cached = (
                            self.store.recipe_detail_cache.get(rid)
                            or self.store.favorites_pool.get(rid)
                        )
                        if (
                            cached
                            and cached.get("translated_to") == "de"
                            and cached.get("ingredients")
                        ):
                            merged = dict(cached)
                            merged["is_favorite"] = True
                            merged["collections"] = list(
                                dict.fromkeys(
                                    [
                                        *(rec.get("collections") or []),
                                        *(cached.get("collections") or []),
                                    ]
                                )
                            )
                            synced_favs[rid] = merged

                if wait_for_translation and self.llm.is_configured and synced_favs:
                    translated_map = await self._async_translate_recipes_if_needed(
                        list(synced_favs.values()), check_cache=not force
                    )
                    for rid, tr in translated_map.items():
                        if rid in synced_favs:
                            merged = dict(tr)
                            merged["is_favorite"] = True
                            merged["collections"] = list(
                                dict.fromkeys(
                                    [
                                        *(synced_favs[rid].get("collections") or []),
                                        *(tr.get("collections") or []),
                                    ]
                                )
                            )
                            synced_favs[rid] = merged

                self.store.favorites_pool = synced_favs
                for rec in synced_favs.values():
                    if rec.get("ingredients"):
                        self.store.put_cached_detail(rec)

                if self.llm.is_configured:
                    untranslated_fav_ids = [
                        str(rid)
                        for rid, rec in synced_favs.items()
                        if recipe_needs_translation(rec)
                    ]
                    stale_cached = list(
                        islice(
                            (
                                rec
                                for rec in self.store.recipe_detail_cache.values()
                                if recipe_needs_translation(rec)
                                and str(rec.get("recipe_id") or "")
                                not in self._attempted_translate_ids
                            ),
                            25,
                        )
                    )
                    if wait_for_translation and stale_cached:
                        await self._async_translate_recipes_if_needed(
                            stale_cached, check_cache=False
                        )
                    else:
                        pending_bg_translate_ids = list(
                            dict.fromkeys(
                                [
                                    *untranslated_fav_ids,
                                    *(
                                        str(rec.get("recipe_id") or "")
                                        for rec in stale_cached
                                        if rec.get("recipe_id")
                                    ),
                                ]
                            )
                        )

                self.store.last_synced = dt_util.utcnow().isoformat()
                if self.store.current_week_draft:
                    ws = str(self.store.current_week_draft.get("week_start") or "")
                    refresh_draft_metadata(
                        self.store.current_week_draft,
                        self.store.recipe_pool,
                        self.store.taste_profile,
                        self.store.pantry_config,
                        self.store.cooking_history,
                        ingredient_cache=self.store.ingredient_cache,
                        out_of_stock_terms=self._out_of_stock_terms(),
                        flaschenpost_catalog_index=self._fp_catalog_index(),
                        extra_cooldown_ids=self._other_planned_recipe_ids(ws),
                    )
                await self.store.async_save_data()
                await self.store.async_save_detail_cache()
                if pending_bg_translate_ids and self.llm.is_configured:
                    self._schedule_background_translation(
                        recipe_ids=pending_bg_translate_ids
                    )
            finally:
                self.is_syncing = False
                if notify:
                    self.async_set_updated_data(self.build_status_summary())
        return {
            "pool_size": self.store.recipe_pool_size,
            "favorites_count": len(self.store.favorites_pool),
            "last_synced": self.store.last_synced,
        }

    async def _async_fetch_flaschenpost_categories(self) -> list[str]:
        """Fetch top-level and subcategory names from flaschenpost integration."""
        if self._flaschenpost_categories:
            return self._flaschenpost_categories
        if not self.hass.services.has_service("flaschenpost", "get_categories"):
            return []
        try:
            resp = await self.hass.services.async_call(
                "flaschenpost",
                "get_categories",
                {},
                blocking=True,
                return_response=True,
            )
            cats: list[str] = []
            for cat in (resp or {}).get("categories") or []:
                if isinstance(cat, dict) and cat.get("name"):
                    cats.append(str(cat["name"]))
                    for sub in cat.get("subcategories") or []:
                        if isinstance(sub, dict) and sub.get("name"):
                            cats.append(str(sub["name"]))
            self._flaschenpost_categories = list(dict.fromkeys(cats))
        except Exception as err:
            _LOGGER.debug("Could not fetch flaschenpost categories: %s", err)
        return self._flaschenpost_categories

    async def _async_enrich_uncached_ingredients_with_llm(self, draft: dict[str, Any]) -> None:
        """Use optional LLM in background to resolve uncategorized ingredients & cache them."""
        if not self.llm.is_configured:
            return
        uncached: list[str] = []
        for bucket in ("to_buy", "pantry_check"):
            for item in draft.get(bucket) or []:
                cname = str(item.get("canonical_name") or "")
                key = cname.lower()
                if (
                    cname
                    and not item.get("category")
                    and key not in self.store.ingredient_cache
                    and cname not in uncached
                ):
                    uncached.append(cname)
        if not uncached:
            return

        categories = await self._async_fetch_flaschenpost_categories()
        if not categories:
            categories = [
                "Obst & Gemüse",
                "Eier & Molkerei",
                "Käse",
                "Fleisch & Fisch",
                "Kochen & Vorrat",
                "Reis & Getreide",
                "Nudeln & Kartoffelprodukte",
                "Saucen",
                "Backwaren",
                "Tiefkühl",
                "Frisch & Fertig",
            ]
        resolved = await self.llm.async_normalize_ingredients(
            uncached,
            categories,
            dict(self.store.taste_profile.get("substitutions") or {}),
        )
        if not resolved:
            return
        self.store.ingredient_cache.update(resolved)
        await self.store.async_save_ingredient_cache()
        ws = str(draft.get("week_start") or "")
        refresh_draft_metadata(
            draft,
            self.store.recipe_pool,
            self.store.taste_profile,
            self.store.pantry_config,
            self.store.cooking_history,
            ingredient_cache=self.store.ingredient_cache,
            out_of_stock_terms=self._out_of_stock_terms(),
            flaschenpost_catalog_index=self._fp_catalog_index(),
            extra_cooldown_ids=self._other_planned_recipe_ids(ws),
        )

    def _apply_sku_to_item(
        self,
        item: dict[str, Any],
        product: dict[str, Any],
        *,
        alternatives: list[dict[str, Any]] | None = None,
    ) -> None:
        """Populate exact Flaschenpost SKU, pack plan, prices, and #article_id on an aggregated shopping item."""
        raw_aid = product.get("article_id")
        aid: int | None = None
        if raw_aid is not None:
            try:
                aid = int(raw_aid)
            except (TypeError, ValueError):
                aid = None

        pack = compute_pack_plan(
            product,
            amount=item.get("amount"),
            unit=item.get("unit"),
        )
        unit_price = (
            float(product["price_eur"])
            if product.get("price_eur") is not None
            else (
                float(pack["unit_price_eur"])
                if pack.get("unit_price_eur")
                else None
            )
        )
        item["stock_status"] = "in_stock"
        item["stock_article_id"] = aid
        item["stock_product_name"] = str(product.get("name") or item.get("product") or "")
        item["stock_price_eur"] = unit_price
        item["stock_package_desc"] = product.get("description")
        item["stock_package_weight_g"] = product.get("package_weight_g")
        item["stock_package_volume_ml"] = product.get("package_volume_ml")
        item["stock_packs"] = int(pack.get("packs") or 1)
        item["stock_line_total_eur"] = (
            pack.get("line_total_eur") if unit_price is not None else None
        )
        item["stock_delivered_display"] = pack.get("delivered_display")
        item["stock_image_url"] = product.get("image_url")
        item["stock_product_url"] = product.get("product_url")
        item["stock_categories"] = [
            str(c) for c in (product.get("categories") or []) if c
        ][:4]
        if alternatives is not None:
            item["stock_alternatives"] = [_compact_alternative(a) for a in alternatives[:5]]
        item["flaschenpost_item"] = format_flaschenpost_item(
            float(item.get("amount") or 1.0),
            str(item.get("unit") or ""),
            item.get("category"),
            str(item.get("product") or item.get("canonical_name") or ""),
            article_id=aid,
        )
        if (
            item.get("pantry_bucket") == "to_buy"
            and not item.get("manual_checked")
            and not item.get("checked")
        ):
            item["checked"] = True

    def _clear_sku_on_item(
        self,
        item: dict[str, Any],
        *,
        not_found: bool = True,
    ) -> None:
        """Clear planned SKU metadata (and auto-uncheck unavailable items unless manually checked)."""
        item["stock_status"] = "not_found" if not_found else "unchecked"
        item["stock_article_id"] = None
        item["stock_price_eur"] = None
        item["stock_product_name"] = None
        item["stock_package_desc"] = None
        item["stock_package_weight_g"] = None
        item["stock_package_volume_ml"] = None
        item["stock_packs"] = 1
        item["stock_line_total_eur"] = None
        item["stock_delivered_display"] = None
        item["stock_image_url"] = None
        item["stock_product_url"] = None
        item["stock_categories"] = []
        if not_found:
            item["stock_alternatives"] = []
            if not item.get("manual_checked"):
                item["checked"] = False
        item["flaschenpost_item"] = format_flaschenpost_item(
            float(item.get("amount") or 1.0),
            str(item.get("unit") or ""),
            item.get("category"),
            str(item.get("product") or item.get("canonical_name") or ""),
            article_id=None,
        )

    def _schedule_stock_check(self) -> None:
        """Schedule non-blocking Flaschenpost SKU planning & stock verification."""
        if not self.verify_warehouse_stock:
            return
        if not (
            self._fp_catalog_index().is_populated
            or self.hass.services.has_service("flaschenpost", "search_products")
        ):
            return
        if self._stock_task and not self._stock_task.done():
            self._stock_task.cancel()
        self._stock_task = self._create_background_task(
            self._async_run_stock_check(),
            name="cookidoo_mealplanner_stock_check",
        )

    async def async_recheck_stock(self) -> dict[str, Any]:
        """Run exact Flaschenpost SKU resolution immediately and return full UI state."""
        prev_task = self._stock_task
        if prev_task and not prev_task.done():
            prev_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await prev_task
        await self._async_run_stock_check()
        return self.get_full_ui_state()

    async def _async_run_stock_check(self) -> None:
        """Resolve exact Flaschenpost SKUs, pack plans, and prices for draft items."""
        async with self._stock_lock:
            draft = self.store.current_week_draft
            if not draft:
                return
            catalog_idx = self._fp_catalog_index()
            has_live_search = self.hass.services.has_service(
                "flaschenpost", "search_products"
            )
            if not catalog_idx.is_populated and not has_live_search:
                return

            items = [
                *(draft.get("to_buy") or []),
                *(draft.get("pantry_check") or []),
                *(it for it in (draft.get("ignored") or []) if it.get("checked")),
            ]
            if not items:
                return

            loop = asyncio.get_running_loop()
            resolved: dict[int, tuple[dict[str, Any] | None, list[dict[str, Any]]]] = {}
            need_live: list[tuple[int, dict[str, Any], str, str, Any, Any, Any]] = []

            # Stage 1: Fast pinned SKU handling + local indexed catalog lookup
            for idx_num, item in enumerate(items):
                if idx_num and idx_num % 15 == 0:
                    await asyncio.sleep(0)
                canon = str(item.get("canonical_name") or "").strip()
                product = str(item.get("product") or canon).strip()
                if not (canon or product):
                    continue
                category = item.get("category")
                amount = item.get("amount")
                unit = item.get("unit")
                cache_entry = self.store.ingredient_cache.get(canon.lower())
                if not isinstance(cache_entry, dict):
                    cache_entry = {}

                if bool(cache_entry.get("not_available")):
                    self._clear_sku_on_item(item, not_found=True)
                    continue

                raw_pinned = cache_entry.get("article_id")
                if raw_pinned is not None and str(raw_pinned).strip() != "":
                    try:
                        pinned_aid = int(raw_pinned)
                    except (TypeError, ValueError):
                        pinned_aid = None
                    if pinned_aid is not None:
                        pinned_prod = catalog_idx.get_by_article_id(pinned_aid)
                        if pinned_prod is not None:
                            if bool(pinned_prod.get("is_available", True)):
                                alts = catalog_idx.search_products(
                                    product or canon,
                                    ingredient_name=canon,
                                    expected_category=category,
                                    amount=amount,
                                    unit=unit,
                                    only_available=True,
                                    strict_culinary=True,
                                    limit=5,
                                )
                                self._apply_sku_to_item(
                                    item, pinned_prod, alternatives=alts
                                )
                            else:
                                self._clear_sku_on_item(item, not_found=True)
                            continue
                        # Keep explicitly pinned SKU if catalog hasn't been synced yet
                        if not catalog_idx.is_populated:
                            self._apply_sku_to_item(
                                item,
                                {
                                    "article_id": pinned_aid,
                                    "name": cache_entry.get("stock_product_name")
                                    or product
                                    or canon,
                                    "price_eur": cache_entry.get("price_eur"),
                                    "description": cache_entry.get("package_desc"),
                                    "categories": [category] if category else [],
                                    "is_available": True,
                                },
                                alternatives=[],
                            )
                            continue

                try:
                    best: dict[str, Any] | None = None
                    ranked: list[dict[str, Any]] = []
                    if catalog_idx.is_populated:
                        best, ranked = catalog_idx.resolve_ingredient(
                            canon or product,
                            product_query=product,
                            expected_category=category,
                            amount=amount,
                            unit=unit,
                        )
                    resolved[idx_num] = (best, ranked)
                    if best is None and has_live_search:
                        need_live.append(
                            (idx_num, item, canon, product, category, amount, unit)
                        )
                except Exception as err:
                    _LOGGER.debug(
                        "Local stock check failed for '%s': %s", product or canon, err
                    )
                    item["stock_status"] = "unchecked"

            # Stage 2: Bounded live warehouse fallback only for unfound items
            if need_live:
                live_sem = asyncio.Semaphore(6)
                live_deadline = loop.time() + 25.0
                query_limit = 1 if catalog_idx.is_populated else 2

                async def _live_one(
                    entry_tuple: tuple[int, dict[str, Any], str, str, Any, Any, Any],
                ) -> None:
                    idx_num, _item, canon, product, category, amount, unit = entry_tuple
                    if loop.time() >= live_deadline:
                        return
                    async with live_sem:
                        if loop.time() >= live_deadline:
                            return
                        raw_cands: list[dict[str, Any]] = []
                        seen_live_aids: set[str] = set()
                        try:
                            for q in expand_search_queries(canon or product, product)[
                                :query_limit
                            ]:
                                remaining = live_deadline - loop.time()
                                if remaining <= 0.2:
                                    break
                                payload: dict[str, Any] = {
                                    "query": q,
                                    "sort_by": "relevance",
                                    "only_available": True,
                                    "limit": 20,
                                }
                                try:
                                    async with asyncio.timeout(min(6.0, remaining)):
                                        resp = await self.hass.services.async_call(
                                            "flaschenpost",
                                            "search_products",
                                            payload,
                                            blocking=True,
                                            return_response=True,
                                        )
                                except TimeoutError:
                                    _LOGGER.debug(
                                        "Live Flaschenpost SKU search timed out for '%s' (query='%s')",
                                        product or canon,
                                        q,
                                    )
                                    continue
                                for hit in (resp or {}).get("results") or []:
                                    if not isinstance(hit, dict):
                                        continue
                                    comp = compact_catalog_product(hit)
                                    aid_key = str(
                                        comp.get("article_id") or comp.get("name") or ""
                                    )
                                    if aid_key and aid_key not in seen_live_aids:
                                        seen_live_aids.add(aid_key)
                                        raw_cands.append(comp)
                            if raw_cands:
                                best_live, ranked_live = select_best_flaschenpost_sku(
                                    raw_cands,
                                    canon or product,
                                    product_query=product,
                                    expected_category=category,
                                    amount=amount,
                                    unit=unit,
                                    only_available=True,
                                    max_alternatives=5,
                                )
                                resolved[idx_num] = (best_live, ranked_live)
                        except asyncio.CancelledError:
                            raise
                        except Exception as err:
                            _LOGGER.debug(
                                "Live Flaschenpost SKU fallback failed for '%s': %s",
                                product or canon,
                                err,
                            )

                await asyncio.gather(*(_live_one(ent) for ent in need_live[:25]))

            # Stage 3: Bounded optional LLM tie-breaker for genuine close ambiguities
            if self.llm.is_configured:
                tie_candidates: list[
                    tuple[float, int, dict[str, Any], str, str, list[dict[str, Any]]]
                ] = []
                for idx_num, (best, ranked) in resolved.items():
                    if best is None or len(ranked) < 2:
                        continue
                    score0 = float(ranked[0].get("match_score") or 0.0)
                    score1 = float(ranked[1].get("match_score") or 0.0)
                    if abs(score0 - score1) >= 25.0:
                        continue
                    item = items[idx_num]
                    canon = str(item.get("canonical_name") or "").strip()
                    product = str(item.get("product") or canon).strip()
                    top_name_low = str(ranked[0].get("name") or "").strip().lower()
                    if top_name_low and top_name_low in (canon.lower(), product.lower()):
                        continue
                    tie_candidates.append((score0, idx_num, item, canon, product, ranked))

                if tie_candidates:
                    # Resolve lowest-confidence / most ambiguous ties first, bounded by time & count
                    tie_candidates.sort(key=lambda t: t[0])
                    llm_sem = asyncio.Semaphore(2)
                    llm_deadline = loop.time() + 15.0

                    async def _llm_tie_one(
                        tie_tuple: tuple[
                            float, int, dict[str, Any], str, str, list[dict[str, Any]]
                        ],
                    ) -> None:
                        _score0, idx_num, item, canon, product, ranked = tie_tuple
                        if loop.time() >= llm_deadline:
                            return
                        async with llm_sem:
                            remaining = llm_deadline - loop.time()
                            if remaining <= 0.5:
                                return
                            try:
                                async with asyncio.timeout(min(6.0, remaining)):
                                    llm_pick = await self.llm.async_select_flaschenpost_sku(
                                        ingredient_name=canon or product,
                                        amount_display=str(
                                            item.get("display_amount") or ""
                                        ),
                                        candidates=ranked,
                                    )
                            except asyncio.CancelledError:
                                raise
                            except (TimeoutError, Exception) as err:
                                _LOGGER.debug(
                                    "LLM SKU tie-breaker skipped for '%s': %s",
                                    product or canon,
                                    err,
                                )
                                return
                            if llm_pick is None:
                                return
                            if llm_pick.get("article_id") is None:
                                resolved[idx_num] = (None, ranked)
                            else:
                                picked_aid = int(llm_pick["article_id"])
                                matched = next(
                                    (
                                        r
                                        for r in ranked
                                        if r.get("article_id") == picked_aid
                                    ),
                                    None,
                                )
                                if matched is not None:
                                    resolved[idx_num] = (matched, ranked)

                    await asyncio.gather(*(_llm_tie_one(t) for t in tie_candidates[:4]))

            # Stage 4: Apply resolved SKUs / not_found state
            for idx_num, (best, ranked) in resolved.items():
                item = items[idx_num]
                if best is not None:
                    self._apply_sku_to_item(item, best, alternatives=ranked)
                else:
                    self._clear_sku_on_item(item, not_found=True)

            self._update_slot_availability_warnings(draft)
            await self.store.async_save_data()
            self.async_set_updated_data(self.build_status_summary())

    async def async_search_flaschenpost_skus(
        self,
        *,
        query: str = "",
        item_key: str | None = None,
        amount: float | None = None,
        unit: str | None = None,
        category: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Search synced catalog + live warehouse for the interactive SKU picker modal."""
        eff_amount = amount
        eff_unit = unit
        eff_category = category
        canon_name = query.strip()

        if item_key and self.store.current_week_draft:
            for bucket in ("to_buy", "pantry_check", "ignored"):
                for it in self.store.current_week_draft.get(bucket) or []:
                    if it.get("item_key") == item_key:
                        if eff_amount is None:
                            eff_amount = it.get("amount")
                        if eff_unit is None:
                            eff_unit = it.get("unit")
                        if eff_category is None:
                            eff_category = it.get("category")
                        canon_name = str(it.get("canonical_name") or canon_name)
                        if not query.strip():
                            query = str(it.get("product") or canon_name)
                        break

        q_clean = query.strip() or canon_name
        cap = max(1, min(40, int(limit)))
        catalog_idx = self._fp_catalog_index()
        results: list[dict[str, Any]] = []
        seen_aids: set[int] = set()

        if catalog_idx.is_populated and q_clean:
            for hit in catalog_idx.search_products(
                q_clean,
                ingredient_name=canon_name or q_clean,
                expected_category=eff_category,
                amount=eff_amount,
                unit=eff_unit,
                only_available=False,
                strict_culinary=False,
                limit=cap,
            ):
                aid = hit.get("article_id")
                if aid is not None:
                    seen_aids.add(int(aid))
                results.append(hit)

        if (
            self.hass.services.has_service("flaschenpost", "search_products")
            and q_clean
            and (not catalog_idx.is_populated or len(results) < 5)
        ):
            try:
                async with asyncio.timeout(6.0):
                    resp = await self.hass.services.async_call(
                        "flaschenpost",
                        "search_products",
                        {
                            "query": q_clean,
                            "sort_by": "relevance",
                            "only_available": False,
                            "limit": min(cap, 20),
                        },
                        blocking=True,
                        return_response=True,
                    )
                for raw_hit in (resp or {}).get("results") or []:
                    if not isinstance(raw_hit, dict):
                        continue
                    comp = compact_catalog_product(raw_hit)
                    aid = comp.get("article_id")
                    if aid is not None and int(aid) in seen_aids:
                        continue
                    if aid is not None:
                        seen_aids.add(int(aid))
                    pack = compute_pack_plan(comp, amount=eff_amount, unit=eff_unit)
                    results.append({**comp, **pack})
            except Exception as err:
                _LOGGER.debug("Live Flaschenpost SKU search failed for '%s': %s", q_clean, err)

        results.sort(key=lambda r: bool(r.get("is_available", True)), reverse=True)
        return {
            "query": q_clean,
            "results": [_compact_alternative(r) for r in results[:cap]],
            "catalog_count": len(catalog_idx.products),
        }

    async def _async_build_weekly_candidate_pool(
        self,
        taste_profile: dict[str, Any],
        *,
        target_hydrate_count: int = 38,
        extra_exclude_ids: set[str] | None = None,
        max_page: int = 4,
        translate: bool = False,
    ) -> dict[str, dict[str, Any]]:
        """Sample full Cookidoo catalog in parallel, hydrate details, and blend favorites."""
        await self.cookidoo_client.async_ensure_logged_in()

        banned_ids = {str(x) for x in (taste_profile.get("banned_recipe_ids") or [])}
        disliked = list(taste_profile.get("disliked_ingredients") or [])
        raw_cooldown = taste_profile.get("cooldown_weeks")
        cooldown_weeks = int(raw_cooldown if raw_cooldown is not None else 6)
        recent_ids = get_cooldown_recipe_ids(
            self.store.cooking_history, cooldown_weeks, dt_util.now().date()
        )
        exclude_ids = banned_ids | recent_ids | (extra_exclude_ids or set())
        raw_ratio = taste_profile.get("discovery_ratio")
        discovery_ratio = int(
            raw_ratio if raw_ratio is not None else DEFAULT_DISCOVERY_RATIO
        )

        # Optional LLM query expansion for richer semantic discovery (using loved/banned training!)
        llm_queries: list[str] = []
        if self.llm.is_configured:
            try:
                loved_examples, banned_examples = self._loved_and_banned_examples()
                llm_queries = await self.llm.async_expand_search_queries(
                    taste_profile,
                    count=6,
                    loved_examples=loved_examples,
                    banned_examples=banned_examples,
                )
            except Exception as err:
                _LOGGER.debug("LLM query expansion skipped: %s", err)

        catalog_hits: list[dict[str, Any]] = []
        if discovery_ratio > 0:
            try:
                catalog_hits = await self.catalog_search.async_sample_weekly_candidates(
                    taste_profile,
                    llm_queries=llm_queries,
                    per_query_hits=12,
                    max_page=max_page,
                )
            except Exception as err:
                _LOGGER.warning("Full-catalog sampling hit an error: %s", err)

        # Pre-filter obvious banned/cooldown/title-disliked hits before hydrating full details
        filtered_hits: list[dict[str, Any]] = []
        for hit in catalog_hits:
            rid = str(hit.get("recipe_id") or "")
            if not rid or rid in exclude_ids:
                continue
            if _recipe_contains_disliked(hit, disliked):
                continue
            filtered_hits.append(hit)

        # Prioritize brand-new uncached Cookidoo recipes before reusing cached ones
        filtered_hits.sort(
            key=lambda h: str(h.get("recipe_id") or "") in self.store.recipe_detail_cache
        )

        favorites_ids = set(self.store.favorites_pool.keys())
        hydrated_catalog: list[dict[str, Any]] = []
        if filtered_hits:
            hydrated_catalog = await self.cookidoo_client.async_fetch_recipe_details_batch(
                filtered_hits[:target_hydrate_count],
                self.store.get_cached_detail,
                self.store.put_cached_detail,
                favorites_ids=favorites_ids,
                concurrency=5,
            )
            await self.store.async_save_detail_cache()

        candidate_pool: dict[str, dict[str, Any]] = {}
        for rec in hydrated_catalog:
            candidate_pool[rec["recipe_id"]] = rec

        # Include favorites pool unless user requested 100% brand-new catalog discoveries (or catalog was thin)
        if discovery_ratio < 100 or len(candidate_pool) < 12:
            for rid, fav in self.store.favorites_pool.items():
                if rid not in candidate_pool:
                    fav_copy = dict(fav)
                    fav_copy["is_favorite"] = True
                    fav_copy.setdefault("source", "favorite")
                    candidate_pool[rid] = fav_copy

        # Fallback to LRU detail cache if live catalog & favorites yielded too few dishes
        if len(candidate_pool) < 12:
            for rid, cached in self.store.recipe_detail_cache.items():
                if rid not in candidate_pool:
                    candidate_pool[rid] = dict(cached)

        if translate and self.llm.is_configured and candidate_pool:
            translated_map = await self._async_translate_recipes_if_needed(
                list(candidate_pool.values())
            )
            for rid, tr in translated_map.items():
                if rid in candidate_pool:
                    candidate_pool[rid] = tr

        return candidate_pool

    def _schedule_reserve_replenishment(self) -> None:
        """Top up swap reserves in background without blocking the active swap."""
        if self._replenish_task and not self._replenish_task.done():
            return
        self._replenish_task = self._create_background_task(
            self._async_replenish_reserves(),
            name="cookidoo_mealplanner_replenish_reserves",
        )

    async def _async_replenish_reserves(self) -> None:
        """Fetch & cache another batch of catalog hits and refresh slot alternatives queues."""
        try:
            draft = self.store.current_week_draft
            ws = str((draft or {}).get("week_start") or self.store.selected_week_start)
            extra_cooldown = self._other_planned_recipe_ids(ws)
            extra_pool = await self._async_build_weekly_candidate_pool(
                self.store.taste_profile,
                target_hydrate_count=18,
                extra_exclude_ids=extra_cooldown,
            )
            if not draft or not extra_pool:
                return
            combined_pool = {**self.store.recipe_pool, **extra_pool}
            refresh_draft_metadata(
                draft,
                combined_pool,
                self.store.taste_profile,
                self.store.pantry_config,
                self.store.cooking_history,
                ingredient_cache=self.store.ingredient_cache,
                out_of_stock_terms=self._out_of_stock_terms(),
                flaschenpost_catalog_index=self._fp_catalog_index(),
                extra_cooldown_ids=extra_cooldown,
            )
            await self.store.async_save_data()
            self.async_set_updated_data(self.build_status_summary())
        except Exception as err:
            _LOGGER.debug("Background reserve replenishment skipped: %s", err)

    async def _async_fetch_fresh_catalog_recipes(
        self,
        *,
        count: int = 12,
        exclude_ids: set[str] | None = None,
        max_page: int = 10,
        query: str = "",
        translate: bool = True,
    ) -> dict[str, dict[str, Any]]:
        """Fetch genuinely new uncached recipes from Cookidoo catalog, hydrate & translate."""
        await self.cookidoo_client.async_ensure_logged_in()
        taste_profile = self.store.taste_profile
        banned_ids = {str(x) for x in (taste_profile.get("banned_recipe_ids") or [])}
        disliked = list(taste_profile.get("disliked_ingredients") or [])
        excl = banned_ids | (exclude_ids or set())

        hits: list[dict[str, Any]] = []
        q_clean = query.strip()
        if q_clean:
            tm_raw = taste_profile.get("preferred_tm_version")
            tm_version = str(tm_raw).strip() if tm_raw else None
            raw_min_rating = taste_profile.get("min_rating")
            min_rating: float | None = (
                float(raw_min_rating) if raw_min_rating is not None else DEFAULT_MIN_RATING
            )
            if min_rating is not None and min_rating <= 0:
                min_rating = None
            raw_rc = taste_profile.get("min_rating_count")
            min_rc = int(raw_rc) if raw_rc is not None else 0
            for pg in (random.randint(0, 2), 0):
                res = await self.catalog_search.async_search_catalog(
                    query=q_clean,
                    main_courses_only=False,
                    min_rating=min_rating,
                    min_rating_count=min_rc,
                    tm_version=tm_version,
                    page=pg,
                    hits_per_page=max(24, count * 2),
                )
                hits.extend(res.get("hits") or [])
                if len(hits) >= count * 2:
                    break
        else:
            hits = await self.catalog_search.async_sample_weekly_candidates(
                taste_profile,
                per_query_hits=14,
                max_page=max_page,
            )

        deduped: list[dict[str, Any]] = []
        seen: set[str] = set()
        for hit in hits:
            rid = str(hit.get("recipe_id") or "")
            if not rid or rid in seen or rid in excl:
                continue
            if _recipe_contains_disliked(hit, disliked):
                continue
            seen.add(rid)
            deduped.append(hit)

        # Put recipes not yet in recipe_detail_cache first so every fetch brings new dishes
        uncached = [h for h in deduped if str(h.get("recipe_id") or "") not in self.store.recipe_detail_cache]
        already_cached = [h for h in deduped if str(h.get("recipe_id") or "") in self.store.recipe_detail_cache]
        target_hits = uncached[:count] if uncached else already_cached[:count]
        if not target_hits:
            return {}

        favorites_ids = set(self.store.favorites_pool.keys())
        hydrated = await self.cookidoo_client.async_fetch_recipe_details_batch(
            target_hits,
            self.store.get_cached_detail,
            self.store.put_cached_detail,
            favorites_ids=favorites_ids,
            concurrency=5,
        )
        await self.store.async_save_detail_cache()

        out: dict[str, dict[str, Any]] = {rec["recipe_id"]: rec for rec in hydrated}
        if translate and self.llm.is_configured and out:
            translated_map = await self._async_translate_recipes_if_needed(list(out.values()))
            for rid, tr in translated_map.items():
                if rid in out:
                    out[rid] = tr
        return out

    async def async_discover_recipes(
        self, *, count: int = 16, query: str = ""
    ) -> dict[str, Any]:
        """Fetch fresh unrated Cookidoo recipes into cache for the Favorite Trainer tab."""
        profile = self.store.taste_profile
        loved_ids = {str(x) for x in (profile.get("loved_recipe_ids") or [])}
        banned_ids = {str(x) for x in (profile.get("banned_recipe_ids") or [])}
        fav_ids = set(self.store.favorites_pool.keys())
        cached_ids = set(self.store.recipe_detail_cache.keys())
        exclude = loved_ids | banned_ids | fav_ids | cached_ids

        fresh = await self._async_fetch_fresh_catalog_recipes(
            count=max(4, min(32, int(count))),
            exclude_ids=exclude,
            max_page=10,
            query=query,
            translate=False,
        )
        # If very narrow search query had all hits cached already, relax cached exclusion
        if not fresh and query.strip():
            fresh = await self._async_fetch_fresh_catalog_recipes(
                count=max(4, min(32, int(count))),
                exclude_ids=loved_ids | banned_ids,
                max_page=6,
                query=query,
                translate=False,
            )

        if self.llm.is_configured and fresh:
            self._schedule_background_translation(recipe_ids=list(fresh.keys()))

        self.async_set_updated_data(self.build_status_summary())
        return {
            "discovered_count": len(fresh),
            "state": self.get_full_ui_state(),
        }

    async def async_update_crawler_config(
        self,
        *,
        cron_enabled: bool | None = None,
        cron_interval_minutes: int | None = None,
        cron_batch_size: int | None = None,
    ) -> dict[str, Any]:
        """Persist background catalog crawler configuration and reschedule cron timer."""
        cfg = self.store.crawler_config
        if cron_enabled is not None:
            cfg["cron_enabled"] = bool(cron_enabled)
        if cron_interval_minutes is not None:
            cfg["cron_interval_minutes"] = max(5, min(1440, int(cron_interval_minutes)))
        if cron_batch_size is not None:
            cfg["cron_batch_size"] = max(5, min(100, int(cron_batch_size)))

        await self.store.async_save_data()
        self.start_catalog_cron()
        self.async_set_updated_data(self.build_status_summary())
        return self.get_full_ui_state()

    async def async_discover_catalog_batch(
        self,
        *,
        batch_size: int | None = None,
        reset: bool = False,
        force: bool = True,
    ) -> dict[str, Any]:
        """Incrementally sweep Cookidoo categories & alphabetical buckets to cache the full catalog."""
        if not force and (self.is_generating or self.is_syncing or self.is_crawling):
            return {
                "skipped": True,
                "added_count": 0,
                "cache_count": len(self.store.recipe_detail_cache),
                "crawl_state": dict(self.store.catalog_crawl_state),
            }

        async with self._crawl_lock:
            self.is_crawling = True
            if reset:
                self.store.reset_crawl_state()
            if force:
                self.async_set_updated_data(self.build_status_summary())

            try:
                await self.cookidoo_client.async_ensure_logged_in()
                cfg = self.store.crawler_config
                target_new = max(
                    5,
                    min(
                        100,
                        int(
                            batch_size
                            if batch_size is not None
                            else (cfg.get("cron_batch_size") or 20)
                        ),
                    ),
                )
                slices = get_catalog_crawl_slices()
                state = self.store.catalog_crawl_state
                cursor_idx = int(state.get("cursor_index") or 0) % len(slices)
                page = max(0, int(state.get("page") or 0))
                estimated_total = int(state.get("estimated_total_hits") or 0)
                last_slice_label = str(slices[cursor_idx]["label"])

                uncached_hits: list[dict[str, Any]] = []
                seen_new_ids: set[str] = set()
                pages_fetched = 0

                while pages_fetched < 5 and len(uncached_hits) < target_new:
                    cur_slice = slices[cursor_idx]
                    last_slice_label = str(cur_slice["label"])
                    res = await self.catalog_search.async_search_catalog(
                        query=str(cur_slice["query"]),
                        categories=cur_slice["categories"],
                        main_courses_only=False,
                        min_rating=None,
                        min_rating_count=0,
                        tm_version=None,
                        page=page,
                        hits_per_page=50,
                    )
                    pages_fetched += 1
                    hits = res.get("hits") or []
                    nb_hits = int(res.get("total_hits") or 0)
                    nb_pages = int(res.get("total_pages") or 0)
                    if nb_hits > 0:
                        estimated_total = max(estimated_total, nb_hits)

                    for hit in hits:
                        rid = str(hit.get("recipe_id") or "")
                        if (
                            not rid
                            or rid in self.store.recipe_detail_cache
                            or rid in seen_new_ids
                        ):
                            continue
                        seen_new_ids.add(rid)
                        uncached_hits.append(hit)

                    # Algolia indexes return up to 1000 hits per query slice (20 pages * 50)
                    max_reachable_page = min(max(1, nb_pages), 20)
                    if not hits or (page + 1) >= max_reachable_page:
                        page = 0
                        cursor_idx += 1
                        if cursor_idx >= len(slices):
                            cursor_idx = 0
                            state["completed_passes"] = int(state.get("completed_passes") or 0) + 1
                    else:
                        page += 1

                to_hydrate = uncached_hits[:target_new]
                hydrated: list[dict[str, Any]] = []
                if to_hydrate:
                    hydrated = await self.cookidoo_client.async_fetch_recipe_details_batch(
                        to_hydrate,
                        self.store.get_cached_detail,
                        self.store.put_cached_detail,
                        favorites_ids=set(self.store.favorites_pool.keys()),
                        concurrency=2,
                    )
                    await self.store.async_save_detail_cache()

                    if self.llm.is_configured:
                        need_tr = [
                            str(rec["recipe_id"])
                            for rec in hydrated
                            if rec.get("recipe_id") and recipe_needs_translation(rec)
                        ]
                        if need_tr:
                            self._schedule_background_translation(recipe_ids=need_tr[:12])

                added_count = len(hydrated)
                state["cursor_index"] = cursor_idx
                state["page"] = page
                state["estimated_total_hits"] = estimated_total
                state["last_run_at"] = dt_util.utcnow().isoformat()
                state["last_batch_new"] = added_count
                state["last_slice_label"] = last_slice_label
                state["last_error"] = None
                await self.store.async_save_data()

                return {
                    "skipped": False,
                    "added_count": added_count,
                    "cache_count": len(self.store.recipe_detail_cache),
                    "crawl_state": dict(state),
                    "state": self.get_full_ui_state(),
                }
            except Exception as err:
                self.store.catalog_crawl_state["last_error"] = str(err)[:200]
                try:
                    await self.store.async_save_data()
                except Exception:
                    pass
                if force:
                    raise
                _LOGGER.warning("Background catalog crawl batch failed: %s", err)
                return {
                    "skipped": False,
                    "added_count": 0,
                    "error": str(err),
                    "cache_count": len(self.store.recipe_detail_cache),
                    "crawl_state": dict(self.store.catalog_crawl_state),
                }
            finally:
                self.is_crawling = False
                self.async_set_updated_data(self.build_status_summary())

    def _select_local_pool_matches(
        self,
        taste_profile: dict[str, Any],
        *,
        exclude_ids: set[str],
        limit: int = 24,
        require_profile_match_if_tags: bool = False,
    ) -> dict[str, dict[str, Any]]:
        """Select diverse profile-matching recipes from the locally downloaded catalog cache."""
        if not self.store.recipe_detail_cache:
            return {}

        allowed_local, recent_local = filter_candidates(
            self.store.recipe_detail_cache,
            taste_profile,
            self.store.cooking_history,
            dt_util.now().date(),
        )
        effective_recent = recent_local | exclude_ids
        liked_tags = [
            str(t).strip().lower()
            for t in (taste_profile.get("liked_tags") or [])
            if str(t).strip()
        ]
        pref_cats = [
            str(c).strip()
            for c in (taste_profile.get("preferred_categories") or [])
            if str(c).strip()
        ]

        filtered: list[dict[str, Any]] = []
        for rec in allowed_local:
            rid = str(rec.get("recipe_id") or "")
            if not rid or rid in effective_recent:
                continue
            if require_profile_match_if_tags and liked_tags:
                txt = " ".join(
                    [
                        str(rec.get("title") or ""),
                        *(str(c) for c in (rec.get("categories") or [])),
                        *(str(c) for c in (rec.get("collections") or [])),
                    ]
                ).lower()
                tag_hit = any(t in txt for t in liked_tags)
                cat_hit = bool(pref_cats) and _recipe_matches_preferred_categories(rec, pref_cats)
                if not (tag_hit or cat_hit):
                    continue
            filtered.append(rec)

        if not filtered:
            return {}

        synergy_cache: dict[str, set[str]] = {}
        availability_cache: dict[str, tuple[list[str], int | None]] = {}
        fp_idx = self._fp_catalog_index()
        oos_terms = self._out_of_stock_terms()
        scored = [
            (
                score_recipe_for_slot(
                    r,
                    "mon",
                    taste_profile,
                    [],
                    self.store.pantry_config,
                    effective_recent,
                    synergy_cache,
                    out_of_stock_terms=oos_terms,
                    flaschenpost_catalog_index=fp_idx,
                    ingredient_cache=self.store.ingredient_cache,
                    availability_cache=availability_cache,
                    jitter=6.0,
                ),
                r,
            )
            for r in filtered
        ]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        top_slice = [r for _, r in scored[: max(limit * 2, limit)]]
        random.shuffle(top_slice)
        return {str(r["recipe_id"]): dict(r) for r in top_slice[:limit]}

    async def async_generate_week(
        self,
        *,
        target_week_start: date | None = None,
        ignore_existing_locks: bool = False,
        notify: bool = True,
    ) -> dict[str, Any]:
        """Generate a new weekly meal plan draft for the target/selected week."""
        async with self._generate_lock:
            self.is_generating = True
            if notify:
                self.async_set_updated_data(self.build_status_summary())
            try:
                if target_week_start is not None:
                    week_start = target_week_start - timedelta(
                        days=target_week_start.weekday()
                    )
                else:
                    week_start = date.fromisoformat(self.store.selected_week_start)

                ws_iso = week_start.isoformat()
                extra_cooldown = self._other_planned_recipe_ids(ws_iso)

                candidate_pool = await self._async_build_weekly_candidate_pool(
                    self.store.taste_profile,
                    target_hydrate_count=36,
                    extra_exclude_ids=extra_cooldown,
                    max_page=6,
                    translate=False,
                )
                local_matches = self._select_local_pool_matches(
                    self.store.taste_profile,
                    exclude_ids=extra_cooldown | set(candidate_pool.keys()),
                    limit=24,
                    require_profile_match_if_tags=len(candidate_pool) >= 15,
                )
                combined_pool = {**self.store.recipe_pool, **local_matches, **candidate_pool}
                if not combined_pool:
                    raise HomeAssistantError(
                        "Keine passenden Cookidoo-Rezepte gefunden. Bitte Suchfilter oder Profil prüfen."
                    )

                existing = (
                    None if ignore_existing_locks else self.store.get_week_draft(ws_iso)
                )

                # Combine live candidates with profile-matching downloaded local catalog items
                if len(candidate_pool) >= 15:
                    pool_for_plan = {**local_matches, **candidate_pool}
                    for s in (existing or {}).get("slots") or []:
                        rec = s.get("recipe")
                        if s.get("locked") and rec and rec.get("recipe_id"):
                            rid = str(rec["recipe_id"])
                            pool_for_plan.setdefault(rid, self.store.get_recipe(rid) or rec)
                    raw_ratio = self.store.taste_profile.get("discovery_ratio")
                    disc_ratio = int(raw_ratio if raw_ratio is not None else DEFAULT_DISCOVERY_RATIO)
                    if disc_ratio < 100:
                        for lid in self.store.taste_profile.get("loved_recipe_ids") or []:
                            lid_str = str(lid)
                            loved_rec = self.store.get_recipe(lid_str)
                            if loved_rec is not None:
                                pool_for_plan.setdefault(lid_str, loved_rec)
                else:
                    pool_for_plan = combined_pool

                out_of_stock = self._out_of_stock_terms()
                fp_idx = self._fp_catalog_index()
                llm_ids: list[str] | None = None
                llm_notes: dict[str, str] | None = None
                if self.llm.is_configured:
                    allowed, recent_ids = filter_candidates(
                        pool_for_plan,
                        self.store.taste_profile,
                        self.store.cooking_history,
                        dt_util.now().date(),
                    )
                    effective_recent = recent_ids | extra_cooldown
                    locked_recipes = [
                        s["recipe"]
                        for s in ((existing or {}).get("slots") or [])
                        if s.get("locked") and s.get("recipe")
                    ]
                    active_days = self.store.taste_profile.get("active_weekdays") or [
                        "mon",
                        "tue",
                        "wed",
                        "thu",
                        "fri",
                    ]
                    needed = max(0, len(active_days) - len(locked_recipes))
                    if needed > 0 and allowed:
                        synergy_cache: dict[str, set[str]] = {}
                        availability_cache: dict[str, tuple[list[str], int | None]] = {}
                        pre_ranked = sorted(
                            [r for r in allowed if r["recipe_id"] not in effective_recent]
                            or allowed,
                            key=lambda r: score_recipe_for_slot(
                                r,
                                "mon",
                                self.store.taste_profile,
                                locked_recipes,
                                self.store.pantry_config,
                                effective_recent,
                                synergy_cache,
                                out_of_stock_terms=out_of_stock,
                                flaschenpost_catalog_index=fp_idx,
                                ingredient_cache=self.store.ingredient_cache,
                                availability_cache=availability_cache,
                            ),
                            reverse=True,
                        )
                        loved_examples, banned_examples = self._loved_and_banned_examples()
                        llm_res = await self.llm.async_rank_and_curate_week(
                            candidates=pre_ranked[:42],
                            taste_profile=self.store.taste_profile,
                            needed_count=needed,
                            locked_recipes=locked_recipes,
                            loved_examples=loved_examples,
                            banned_examples=banned_examples,
                        )
                        if llm_res:
                            llm_ids, llm_notes = llm_res

                draft = generate_week_plan(
                    recipe_pool=pool_for_plan,
                    taste_profile=self.store.taste_profile,
                    pantry_config=self.store.pantry_config,
                    cooking_history=self.store.cooking_history,
                    existing_draft=existing,
                    ingredient_cache=self.store.ingredient_cache,
                    target_week_start=week_start,
                    llm_selected_ids=llm_ids,
                    llm_synergy_notes=llm_notes,
                    out_of_stock_terms=out_of_stock,
                    flaschenpost_catalog_index=fp_idx,
                    extra_cooldown_ids=extra_cooldown,
                )
                self.store.set_week_draft(draft, select=True)
                await self.store.async_save_data()
                if self.llm.is_configured:
                    self._schedule_background_translation(week_start=ws_iso)
                self._schedule_stock_check()
                return draft
            finally:
                self.is_generating = False
                if notify:
                    self.async_set_updated_data(self.build_status_summary())

    async def async_swap_slot(
        self,
        day_key: str,
        *,
        mode: str = "smart",
        recipe_id: str | None = None,
        keep_suggestions: bool = True,
    ) -> dict[str, Any]:
        """Swap one slot from 5-suggestions, reserves, or explicit catalog recipe_id."""
        if not self.store.current_week_draft:
            await self.async_generate_week(notify=False)
        draft = self.store.current_week_draft
        assert draft is not None

        effective_mode = "search" if recipe_id else mode
        if recipe_id:
            cached = self.store.get_cached_detail(recipe_id)
            if not cached or not cached.get("ingredients"):
                hint = self._recent_search_hits.get(recipe_id)
                is_fav = recipe_id in self.store.favorites_pool
                cached = await self.cookidoo_client.async_get_recipe_details(
                    recipe_id, catalog_hint=hint, is_favorite=is_fav
                )
                self.store.put_cached_detail(cached)
                await self.store.async_save_detail_cache()
            if cached and self.llm.is_configured and recipe_needs_translation(cached):
                await self._async_translate_recipes_if_needed([cached])

        ws = str(draft.get("week_start") or self.store.selected_week_start)
        other_week_ids = self._other_planned_recipe_ids(ws)
        boost_ids: set[str] | None = None

        if effective_mode != "search" and not keep_suggestions:
            raw_ratio = self.store.taste_profile.get("discovery_ratio")
            discovery_ratio = int(
                raw_ratio if raw_ratio is not None else DEFAULT_DISCOVERY_RATIO
            )
            if discovery_ratio > 0:
                target_slot = next(
                    (s for s in (draft.get("slots") or []) if s.get("day_key") == day_key),
                    None,
                )
                week_used_ids = {
                    str(s["recipe"]["recipe_id"])
                    for s in (draft.get("slots") or [])
                    if s.get("recipe") and s["recipe"].get("recipe_id")
                }
                cur_sug_ids = {
                    str(sg.get("recipe_id") or "")
                    for sg in ((target_slot or {}).get("suggestions") or [])
                    if sg.get("recipe_id")
                }
                try:
                    fresh_pool = await self._async_fetch_fresh_catalog_recipes(
                        count=10,
                        exclude_ids=week_used_ids | cur_sug_ids | other_week_ids,
                        max_page=10,
                        translate=False,
                    )
                    if fresh_pool:
                        boost_ids = set(fresh_pool.keys())
                except Exception as err:
                    _LOGGER.debug("Fresh Cookidoo reroll fetch skipped: %s", err)

        pool = self.store.recipe_pool
        fp_idx = self._fp_catalog_index()
        swap_slot_recipe(
            draft,
            day_key,
            recipe_pool=pool,
            taste_profile=self.store.taste_profile,
            pantry_config=self.store.pantry_config,
            cooking_history=self.store.cooking_history,
            ingredient_cache=self.store.ingredient_cache,
            mode=effective_mode,
            recipe_id=recipe_id,
            keep_suggestions=keep_suggestions,
            out_of_stock_terms=self._out_of_stock_terms(),
            flaschenpost_catalog_index=fp_idx,
            extra_cooldown_ids=other_week_ids,
            boost_recipe_ids=boost_ids,
        )
        if self.llm.is_configured:
            target_slot = next(
                (s for s in (draft.get("slots") or []) if s.get("day_key") == day_key),
                None,
            )
            active_rec = (target_slot or {}).get("recipe")
            if active_rec and recipe_needs_translation(active_rec):
                rid = str(active_rec.get("recipe_id") or "")
                tr_map = await self._async_translate_recipes_if_needed(
                    [pool.get(rid, active_rec)]
                )
                if rid in tr_map and target_slot is not None:
                    target_slot["recipe"] = _slot_recipe_summary(tr_map[rid])
                    pool[rid] = tr_map[rid]
                    refresh_draft_metadata(
                        draft,
                        pool,
                        self.store.taste_profile,
                        self.store.pantry_config,
                        self.store.cooking_history,
                        ingredient_cache=self.store.ingredient_cache,
                        out_of_stock_terms=self._out_of_stock_terms(),
                        flaschenpost_catalog_index=fp_idx,
                        extra_cooldown_ids=other_week_ids,
                    )
            self._schedule_background_translation(week_start=ws)
        await self.store.async_save_data()
        self._schedule_stock_check()

        # Replenish reserve candidates asynchronously if any slot queue runs low
        min_queue_len = min(
            (len(s.get("alternatives_queue") or []) for s in (draft.get("slots") or [])),
            default=0,
        )
        if min_queue_len < 5:
            self._schedule_reserve_replenishment()

        self.async_set_updated_data(self.build_status_summary())
        return draft

    async def async_search_catalog(
        self,
        *,
        query: str = "",
        category: str | None = None,
        max_active_time: int | None = None,
        min_rating: float | None = None,
        only_favorites: bool = False,
        page: int = 0,
        hits_per_page: int = 24,
    ) -> dict[str, Any]:
        """Search the full Cookidoo catalog (or only saved favorites) for the picker modal."""
        banned_ids = {
            str(x) for x in (self.store.taste_profile.get("banned_recipe_ids") or [])
        }
        loved_ids = {
            str(x) for x in (self.store.taste_profile.get("loved_recipe_ids") or [])
        }
        favorites_ids = set(self.store.favorites_pool.keys())
        tm_raw = self.store.taste_profile.get("preferred_tm_version")
        tm_version = str(tm_raw).strip() if tm_raw else None

        if only_favorites:
            q = query.strip().lower()
            cat_kw = ""
            if category and category.lower() in CATEGORY_FILTER_MAP:
                _, extra_kw = CATEGORY_FILTER_MAP[category.lower()]
                if extra_kw:
                    cat_kw = extra_kw.lower()
                else:
                    cat_kw = category.lower().replace("_", " ")
            elif category:
                cat_kw = category.lower()

            matches: list[tuple[int, dict[str, Any]]] = []
            # Combine favorites_pool + any loved recipes from cache
            fav_candidates: dict[str, dict[str, Any]] = dict(self.store.favorites_pool)
            for rid in loved_ids:
                if rid not in fav_candidates and rid in self.store.recipe_detail_cache:
                    fav_candidates[rid] = dict(self.store.recipe_detail_cache[rid])

            for rid, rec in fav_candidates.items():
                if not rid or rid in banned_ids:
                    continue
                active_min = int(rec.get("active_time_min") or 0)
                if max_active_time and max_active_time > 0 and active_min > max_active_time:
                    continue
                if min_rating and rec.get("rating") is not None:
                    if float(rec["rating"]) < float(min_rating):
                        continue
                title = str(rec.get("title") or "")
                all_text = " ".join(
                    [
                        title.lower(),
                        *(str(c).lower() for c in (rec.get("categories") or [])),
                        *(str(c).lower() for c in (rec.get("collections") or [])),
                    ]
                )
                if cat_kw and cat_kw not in all_text:
                    if not any(part in all_text for part in cat_kw.split()):
                        continue
                score = 20 if rid in loved_ids else 0
                if q:
                    if q in title.lower():
                        score += 30
                    elif q in all_text:
                        score += 10
                    else:
                        continue
                matches.append(
                    (
                        score,
                        {
                            "recipe_id": rid,
                            "title": title,
                            "image_url": rec.get("image_url"),
                            "thumbnail_url": rec.get("thumbnail_url") or rec.get("image_url"),
                            "rating": rec.get("rating"),
                            "rating_count": int(rec.get("rating_count") or 0),
                            "active_time_min": active_min,
                            "total_time_min": int(rec.get("total_time_min") or 0),
                            "portions": int(rec.get("portions") or 2),
                            "categories": list(rec.get("categories") or [])[:4],
                            "is_loved": rid in loved_ids,
                            "is_favorite": True,
                            "cookidoo_url": rec.get("cookidoo_url") or "",
                        },
                    )
                )
            matches.sort(key=lambda pair: (pair[0], pair[1]["title"]), reverse=True)
            total_hits = len(matches)
            total_pages = max(1, (total_hits + hits_per_page - 1) // hits_per_page)
            start = max(0, page) * hits_per_page
            page_hits = [item for _, item in matches[start : start + hits_per_page]]
            return {
                "hits": page_hits,
                "total_hits": total_hits,
                "total_pages": total_pages,
                "page": page,
                "backend": "favorites",
            }

        await self.cookidoo_client.async_ensure_logged_in()
        categories = [category] if category else None
        main_only = bool(self.store.taste_profile.get("main_courses_only", True)) and not bool(
            query.strip() or category
        )
        raw = await self.catalog_search.async_search_catalog(
            query=query,
            categories=categories,
            main_courses_only=main_only,
            max_active_time=max_active_time,
            min_rating=min_rating if min_rating is not None else 0.0,
            min_rating_count=0,
            tm_version=tm_version,
            page=page,
            hits_per_page=hits_per_page,
        )

        hits_out: list[dict[str, Any]] = []
        for hit in raw.get("hits") or []:
            rid = str(hit.get("recipe_id") or "")
            if not rid or rid in banned_ids:
                continue
            enriched = {
                **hit,
                "is_loved": rid in loved_ids,
                "is_favorite": rid in favorites_ids or rid in loved_ids,
            }
            cached = (
                self.store.recipe_detail_cache.get(rid)
                or self.store.favorites_pool.get(rid)
            )
            if cached and cached.get("translated_to") == "de" and cached.get("title"):
                enriched["title"] = cached["title"]
                if cached.get("original_title"):
                    enriched["original_title"] = cached["original_title"]
            self._recent_search_hits[rid] = enriched
            hits_out.append(enriched)

        if len(self._recent_search_hits) > 500:
            for old_key in list(self._recent_search_hits.keys())[:-500]:
                self._recent_search_hits.pop(old_key, None)

        return {
            "hits": hits_out,
            "total_hits": raw.get("total_hits", len(hits_out)),
            "total_pages": raw.get("total_pages", 1),
            "page": raw.get("page", page),
            "backend": raw.get("backend", "algolia"),
        }

    async def async_toggle_lock_slot(self, day_key: str) -> dict[str, Any] | None:
        """Lock or unlock a day slot."""
        draft = self.store.current_week_draft
        if not draft:
            return None
        for slot in draft.get("slots") or []:
            if slot.get("day_key") == day_key:
                slot["locked"] = not bool(slot.get("locked"))
                break
        await self.store.async_save_data()
        self.async_set_updated_data(self.build_status_summary())
        return draft

    async def async_set_slot_portions(
        self, day_key: str, portions: int
    ) -> dict[str, Any] | None:
        """Set per-day portion count and immediately recalculate shopping list."""
        draft = self.store.current_week_draft
        if not draft:
            return None
        portions = max(1, min(12, int(portions)))
        for slot in draft.get("slots") or []:
            if slot.get("day_key") == day_key:
                slot["portions_override"] = portions
                break
        ws = str(draft.get("week_start") or "")
        refresh_draft_metadata(
            draft,
            self.store.recipe_pool,
            self.store.taste_profile,
            self.store.pantry_config,
            self.store.cooking_history,
            ingredient_cache=self.store.ingredient_cache,
            out_of_stock_terms=self._out_of_stock_terms(),
            flaschenpost_catalog_index=self._fp_catalog_index(),
            extra_cooldown_ids=self._other_planned_recipe_ids(ws),
        )
        await self.store.async_save_data()
        self._schedule_stock_check()
        self.async_set_updated_data(self.build_status_summary())
        return draft

    async def async_toggle_day_slot(
        self, day_key: str, enabled: bool | None = None
    ) -> dict[str, Any] | None:
        """Add or remove a weekday slot in the current week draft."""
        if day_key not in WEEKDAY_META:
            return self.store.current_week_draft
        if not self.store.current_week_draft:
            await self.async_generate_week(notify=False)
        draft = self.store.current_week_draft
        assert draft is not None

        ws = str(draft.get("week_start") or "")
        slots = list(draft.get("slots") or [])
        existing_idx = next(
            (i for i, s in enumerate(slots) if s.get("day_key") == day_key), None
        )
        should_enable = (existing_idx is None) if enabled is None else bool(enabled)

        if not should_enable and existing_idx is not None:
            slots.pop(existing_idx)
        elif should_enable and existing_idx is None:
            week_start = date.fromisoformat(draft["week_start"])
            day_label, day_short, offset = WEEKDAY_META[day_key]
            slot_date = (week_start + timedelta(days=offset)).isoformat()
            default_portions = int(self.store.taste_profile.get("default_portions") or 2)
            slots.append(
                {
                    "day_key": day_key,
                    "day_label": day_label,
                    "day_short": day_short,
                    "date": slot_date,
                    "recipe": None,
                    "locked": False,
                    "portions_override": default_portions,
                    "synergy_badge": None,
                    "substitutions": [],
                    "alternatives_queue": [],
                    "suggestions": [],
                }
            )
            order = {dk: idx for idx, (dk, _, _, _) in enumerate(WEEKDAYS)}
            slots.sort(key=lambda s: order.get(str(s["day_key"]), 99))
            draft["slots"] = slots
            swap_slot_recipe(
                draft,
                day_key,
                recipe_pool=self.store.recipe_pool,
                taste_profile=self.store.taste_profile,
                pantry_config=self.store.pantry_config,
                cooking_history=self.store.cooking_history,
                ingredient_cache=self.store.ingredient_cache,
                mode="smart",
                out_of_stock_terms=self._out_of_stock_terms(),
                flaschenpost_catalog_index=self._fp_catalog_index(),
                extra_cooldown_ids=self._other_planned_recipe_ids(ws),
            )
            if self.llm.is_configured:
                self._schedule_background_translation(week_start=ws)
            await self.store.async_save_data()
            self._schedule_stock_check()
            self.async_set_updated_data(self.build_status_summary())
            return draft

        draft["slots"] = slots
        draft["week_label"] = format_week_label(
            date.fromisoformat(draft["week_start"]), slots
        )
        refresh_draft_metadata(
            draft,
            self.store.recipe_pool,
            self.store.taste_profile,
            self.store.pantry_config,
            self.store.cooking_history,
            ingredient_cache=self.store.ingredient_cache,
            out_of_stock_terms=self._out_of_stock_terms(),
            flaschenpost_catalog_index=self._fp_catalog_index(),
            extra_cooldown_ids=self._other_planned_recipe_ids(ws),
        )
        await self.store.async_save_data()
        self.async_set_updated_data(self.build_status_summary())
        return draft

    async def async_rate_recipe(
        self, recipe_id: str, rating: str
    ) -> dict[str, Any]:
        """Set recipe rating ('love' | 'neutral' | 'ban'); hydrates uncached hits & auto-swaps bans."""
        profile = self.store.taste_profile
        loved = [str(x) for x in (profile.get("loved_recipe_ids") or [])]
        banned = [str(x) for x in (profile.get("banned_recipe_ids") or [])]

        if rating == "love":
            if recipe_id not in loved:
                loved.append(recipe_id)
            if recipe_id in banned:
                banned.remove(recipe_id)
        elif rating == "ban":
            if recipe_id not in banned:
                banned.append(recipe_id)
            if recipe_id in loved:
                loved.remove(recipe_id)
        else:  # neutral / unban
            if recipe_id in loved:
                loved.remove(recipe_id)
            if recipe_id in banned:
                banned.remove(recipe_id)

        profile["loved_recipe_ids"] = loved
        profile["banned_recipe_ids"] = banned

        # If rated from Catalog Search in Favorite Editor, hydrate full recipe details so LLM learns ingredients
        if rating in ("love", "ban") and not self.store.get_cached_detail(recipe_id):
            hint = self._recent_search_hits.get(recipe_id)
            if hint is not None:
                try:
                    fetched = await self.cookidoo_client.async_get_recipe_details(
                        recipe_id,
                        catalog_hint=hint,
                        is_favorite=recipe_id in self.store.favorites_pool,
                    )
                    self.store.put_cached_detail(fetched)
                    if self.llm.is_configured and recipe_needs_translation(fetched):
                        await self._async_translate_recipes_if_needed([fetched])
                    await self.store.async_save_detail_cache()
                except Exception as err:
                    _LOGGER.debug("Optional hydration on rate skipped for %s: %s", recipe_id, err)
                    self.store.put_cached_detail(dict(hint))
                    await self.store.async_save_detail_cache()

        draft = self.store.current_week_draft
        if rating == "ban" and draft:
            ws = str(draft.get("week_start") or "")
            swapped_any = False
            pool_cache: dict[str, dict[str, Any]] | None = None
            for slot in list(draft.get("slots") or []):
                rec = slot.get("recipe")
                in_suggestions = any(
                    s.get("recipe_id") == recipe_id
                    for s in (slot.get("suggestions") or [])
                )
                if rec and rec.get("recipe_id") == recipe_id:
                    if pool_cache is None:
                        pool_cache = self.store.recipe_pool
                    slot["locked"] = False
                    swap_slot_recipe(
                        draft,
                        slot["day_key"],
                        recipe_pool=pool_cache,
                        taste_profile=profile,
                        pantry_config=self.store.pantry_config,
                        cooking_history=self.store.cooking_history,
                        ingredient_cache=self.store.ingredient_cache,
                        mode="smart",
                        out_of_stock_terms=self._out_of_stock_terms(),
                        flaschenpost_catalog_index=self._fp_catalog_index(),
                        extra_cooldown_ids=self._other_planned_recipe_ids(ws),
                    )
                    swapped_any = True
                elif in_suggestions:
                    if pool_cache is None:
                        pool_cache = self.store.recipe_pool
                    refresh_draft_metadata(
                        draft,
                        pool_cache,
                        profile,
                        self.store.pantry_config,
                        self.store.cooking_history,
                        ingredient_cache=self.store.ingredient_cache,
                        out_of_stock_terms=self._out_of_stock_terms(),
                        flaschenpost_catalog_index=self._fp_catalog_index(),
                        extra_cooldown_ids=self._other_planned_recipe_ids(ws),
                        force_refresh_suggestions_day=slot["day_key"],
                    )
            if swapped_any:
                if self.llm.is_configured:
                    self._schedule_background_translation(week_start=ws)
                self._schedule_stock_check()

        await self.store.async_save_data()
        self.async_set_updated_data(self.build_status_summary())
        return self.get_full_ui_state()

    def search_pool(
        self,
        *,
        query: str = "",
        filter_tags: list[str] | None = None,
        max_time: int | None = None,
        limit: int = 40,
    ) -> list[dict[str, Any]]:
        """Search local Cookidoo cache & favorites pool (offline fallback)."""
        banned_ids = {
            str(x) for x in (self.store.taste_profile.get("banned_recipe_ids") or [])
        }
        loved_ids = {
            str(x) for x in (self.store.taste_profile.get("loved_recipe_ids") or [])
        }
        q = query.strip().lower()
        tags_lower = [t.strip().lower() for t in (filter_tags or []) if t.strip()]

        matches: list[tuple[int, dict[str, Any]]] = []
        fav_ids = set(self.store.favorites_pool)

        def _iter_pool():
            for fid in fav_ids:
                f_rec = self.store.get_recipe(fid)
                if f_rec is not None:
                    yield f_rec
            for rid, c_rec in self.store.recipe_detail_cache.items():
                if rid not in fav_ids:
                    yield c_rec

        for rec in _iter_pool():
            rid = str(rec.get("recipe_id") or "")
            if not rid or rid in banned_ids:
                continue
            active_min = int(rec.get("active_time_min") or 0)
            if max_time is not None and max_time > 0 and active_min > max_time:
                continue

            title = str(rec.get("title") or "")
            title_l = title.lower()
            cats = [str(c).lower() for c in (rec.get("categories") or [])]
            cols = [str(c).lower() for c in (rec.get("collections") or [])]
            ing_names = [
                (ing.get("name") if isinstance(ing, dict) else str(ing)).lower()
                for ing in (rec.get("ingredients") or [])
            ]
            all_text = " ".join([title_l, *cats, *cols, *ing_names])

            if tags_lower and not all(t in all_text for t in tags_lower):
                continue

            score = 0
            if q:
                if q in title_l:
                    score += 30
                elif q in all_text:
                    score += 10
                else:
                    continue
            if rid in loved_ids:
                score += 20
            matches.append(
                (
                    score,
                    {
                        "recipe_id": rid,
                        "title": title,
                        "image_url": rec.get("image_url"),
                        "thumbnail_url": rec.get("thumbnail_url") or rec.get("image_url"),
                        "rating": rec.get("rating"),
                        "rating_count": int(rec.get("rating_count") or 0),
                        "active_time_min": active_min,
                        "total_time_min": int(rec.get("total_time_min") or 0),
                        "portions": int(rec.get("portions") or 2),
                        "categories": list(rec.get("categories") or [])[:4],
                        "collections": list(rec.get("collections") or [])[:3],
                        "ingredients_count": len(rec.get("ingredients") or []),
                        "is_loved": rid in loved_ids,
                        "is_favorite": bool(rec.get("is_favorite") or rid in loved_ids),
                        "cookidoo_url": rec.get("cookidoo_url") or "",
                    },
                )
            )

        matches.sort(key=lambda pair: (pair[0], pair[1]["title"]), reverse=True)
        return [item for _, item in matches[:limit]]

    async def async_update_profile(
        self,
        *,
        taste_profile: dict[str, Any] | None = None,
        pantry_config: dict[str, Any] | None = None,
        crawler_config: dict[str, Any] | None = None,
        regenerate: bool = False,
    ) -> dict[str, Any]:
        """Update taste_profile / pantry_config / crawler_config from UI, enforce constraints, and optionally regenerate week."""
        if taste_profile is not None:
            for key in (
                "active_weekdays",
                "max_active_minutes_weekday",
                "max_active_minutes_weekend",
                "cooldown_weeks",
                "default_portions",
                "discovery_ratio",
                "min_rating",
                "min_rating_count",
                "preferred_tm_version",
                "main_courses_only",
                "preferred_categories",
                "max_soups_per_week",
                "synergy_weight",
                "diversity_weight",
                "rating_weight",
                "time_fit_weight",
                "tag_weight",
                "loved_boost",
                "out_of_stock_penalty_weight",
                "liked_tags",
                "disliked_ingredients",
                "ai_hint",
                "substitutions",
                "loved_recipe_ids",
                "banned_recipe_ids",
            ):
                if key in taste_profile:
                    self.store.taste_profile[key] = taste_profile[key]

        if pantry_config is not None:
            if "always_ignore" in pantry_config:
                self.store.pantry_config["always_ignore"] = [
                    str(x).strip()
                    for x in pantry_config["always_ignore"]
                    if str(x).strip()
                ]
            if "check_at_home" in pantry_config:
                self.store.pantry_config["check_at_home"] = [
                    str(x).strip()
                    for x in pantry_config["check_at_home"]
                    if str(x).strip()
                ]

        if crawler_config is not None:
            cfg = self.store.crawler_config
            if "cron_enabled" in crawler_config:
                cfg["cron_enabled"] = bool(crawler_config["cron_enabled"])
            if "cron_interval_minutes" in crawler_config and crawler_config["cron_interval_minutes"] is not None:
                cfg["cron_interval_minutes"] = max(5, min(1440, int(crawler_config["cron_interval_minutes"])))
            if "cron_batch_size" in crawler_config and crawler_config["cron_batch_size"] is not None:
                cfg["cron_batch_size"] = max(5, min(100, int(crawler_config["cron_batch_size"])))
            self.start_catalog_cron()

        if regenerate:
            await self.store.async_save_data()
            await self.async_generate_week(notify=True)
            return self.get_full_ui_state()

        draft = self.store.current_week_draft
        if draft:
            ws = str(draft.get("week_start") or "")
            other_ids = self._other_planned_recipe_ids(ws)
            disliked = list(self.store.taste_profile.get("disliked_ingredients") or [])
            banned = {str(x) for x in (self.store.taste_profile.get("banned_recipe_ids") or [])}
            raw_mr = self.store.taste_profile.get("min_rating")
            min_rating = float(raw_mr) if raw_mr is not None else DEFAULT_MIN_RATING
            raw_rc = self.store.taste_profile.get("min_rating_count")
            min_rc = max(0, int(raw_rc)) if raw_rc is not None else 0
            pref_cats = [
                str(c).strip()
                for c in (self.store.taste_profile.get("preferred_categories") or [])
                if str(c).strip()
            ]

            pool_for_update = self.store.recipe_pool
            fp_idx = self._fp_catalog_index()
            out_of_stock = self._out_of_stock_terms()
            for slot in list(draft.get("slots") or []):
                if slot.get("locked"):
                    continue
                rec = slot.get("recipe")
                if not rec:
                    continue
                rid = str(rec.get("recipe_id") or "")
                is_fav = bool(rec.get("is_favorite") or rec.get("collections"))
                rating = rec.get("rating")
                violates_rating = (
                    min_rating > 0
                    and not is_fav
                    and rating is not None
                    and float(rating) < min_rating
                )
                rc_val = int(rec.get("rating_count") or 0)
                violates_rc = min_rc > 0 and not is_fav and rc_val > 0 and rc_val < min_rc
                violates_cat = (
                    bool(pref_cats)
                    and not is_fav
                    and bool(rec.get("categories") or rec.get("category_ids"))
                    and not _recipe_matches_preferred_categories(rec, pref_cats)
                )
                if (
                    rid in banned
                    or _recipe_contains_disliked(rec, disliked)
                    or violates_rating
                    or violates_rc
                    or violates_cat
                ):
                    swap_slot_recipe(
                        draft,
                        slot["day_key"],
                        recipe_pool=pool_for_update,
                        taste_profile=self.store.taste_profile,
                        pantry_config=self.store.pantry_config,
                        cooking_history=self.store.cooking_history,
                        ingredient_cache=self.store.ingredient_cache,
                        mode="smart",
                        keep_suggestions=False,
                        out_of_stock_terms=out_of_stock,
                        flaschenpost_catalog_index=fp_idx,
                        extra_cooldown_ids=other_ids,
                    )
                else:
                    sug_invalid = any(
                        str(sg.get("recipe_id") or "") in banned
                        or _recipe_contains_disliked(
                            pool_for_update.get(str(sg.get("recipe_id") or ""), sg),
                            disliked,
                        )
                        for sg in (slot.get("suggestions") or [])
                    )
                    if sug_invalid:
                        refresh_draft_metadata(
                            draft,
                            pool_for_update,
                            self.store.taste_profile,
                            self.store.pantry_config,
                            self.store.cooking_history,
                            ingredient_cache=self.store.ingredient_cache,
                            out_of_stock_terms=out_of_stock,
                            flaschenpost_catalog_index=fp_idx,
                            extra_cooldown_ids=other_ids,
                            force_refresh_suggestions_day=slot["day_key"],
                        )

            refresh_draft_metadata(
                draft,
                pool_for_update,
                self.store.taste_profile,
                self.store.pantry_config,
                self.store.cooking_history,
                ingredient_cache=self.store.ingredient_cache,
                out_of_stock_terms=self._out_of_stock_terms(),
                flaschenpost_catalog_index=self._fp_catalog_index(),
                extra_cooldown_ids=other_ids,
            )
            if self.llm.is_configured:
                self._schedule_background_translation(week_start=ws)
        await self.store.async_save_data()
        self.async_set_updated_data(self.build_status_summary())
        return self.get_full_ui_state()

    async def async_update_ingredient_mapping(
        self,
        *,
        item_key: str,
        checked: bool | None = None,
        flaschenpost_item: str | None = None,
        category: str | None = None,
        product: str | None = None,
        amount: float | None = None,
        unit: str | None = None,
        article_id: int | None = None,
        stock_product_name: str | None = None,
        price_eur: float | None = None,
        package_desc: str | None = None,
        categories: list[str] | None = None,
        clear_sku: bool = False,
        not_available: bool | None = None,
    ) -> dict[str, Any] | None:
        """Update checkbox, pinned Flaschenpost SKU, availability flag, or mapping for an ingredient item."""
        draft = self.store.current_week_draft
        if not draft:
            return None

        target_item: dict[str, Any] | None = None
        for bucket in ("to_buy", "pantry_check", "ignored"):
            for item in draft.get(bucket) or []:
                if item.get("item_key") == item_key:
                    target_item = item
                    break
            if target_item:
                break

        if not target_item:
            return draft

        if checked is not None:
            target_item["checked"] = bool(checked)
            target_item["manual_checked"] = True

        cname_key = str(target_item.get("canonical_name") or "").lower()
        cache_dirty = False
        recheck_needed = False

        if amount is not None:
            target_item["amount"] = float(amount)
        if unit is not None:
            target_item["unit"] = unit

        if flaschenpost_item is not None and flaschenpost_item.strip():
            target_item["flaschenpost_item"] = flaschenpost_item.strip()
            if "::" in flaschenpost_item:
                left, right = flaschenpost_item.rsplit("::", 1)
                parts = left.strip().split(None, 1)
                cat_guess = (
                    parts[1].strip()
                    if len(parts) == 2 and any(c.isdigit() for c in parts[0])
                    else left.strip()
                )
                target_item["category"] = cat_guess
                target_item["product"] = right.split(" #", 1)[0].strip()
                recheck_needed = True
                cache_dirty = True
        else:
            if category is not None:
                target_item["category"] = category.strip() or None
                cache_dirty = True
                if article_id is None and not clear_sku and not_available is None:
                    recheck_needed = True
            if product is not None and product.strip():
                target_item["product"] = product.strip()
                cache_dirty = True
                if article_id is None and not clear_sku and not_available is None:
                    recheck_needed = True

        if not_available is True:
            self._clear_sku_on_item(target_item, not_found=True)
            if checked is None:
                target_item["checked"] = False
            if cname_key:
                prev_c = dict(self.store.ingredient_cache.get(cname_key) or {})
                prev_c["category"] = str(target_item.get("category") or prev_c.get("category") or "")
                prev_c["product"] = str(target_item.get("product") or prev_c.get("product") or "")
                prev_c.pop("article_id", None)
                prev_c.pop("stock_product_name", None)
                prev_c.pop("price_eur", None)
                prev_c.pop("package_desc", None)
                prev_c["not_available"] = True
                self.store.ingredient_cache[cname_key] = prev_c
                cache_dirty = True
            recheck_needed = False
        elif clear_sku:
            self._clear_sku_on_item(target_item, not_found=False)
            if cname_key and cname_key in self.store.ingredient_cache:
                prev_c = dict(self.store.ingredient_cache[cname_key])
                prev_c.pop("article_id", None)
                prev_c.pop("stock_product_name", None)
                prev_c.pop("price_eur", None)
                prev_c.pop("package_desc", None)
                prev_c.pop("not_available", None)
                self.store.ingredient_cache[cname_key] = prev_c
                cache_dirty = True
            recheck_needed = True
        elif article_id is not None:
            aid_int = int(article_id)
            cat_prod = self._fp_catalog_index().get_by_article_id(aid_int)
            sku_prod = dict(cat_prod) if cat_prod is not None else {}
            sku_prod["article_id"] = aid_int
            if stock_product_name is not None and stock_product_name.strip():
                sku_prod["name"] = stock_product_name.strip()
            elif not sku_prod.get("name"):
                sku_prod["name"] = str(
                    target_item.get("product") or target_item.get("canonical_name") or ""
                )
            if price_eur is not None:
                sku_prod["price_eur"] = float(price_eur)
            if package_desc is not None:
                sku_prod["description"] = package_desc.strip() or None
            if categories:
                sku_prod["categories"] = [str(c) for c in categories if c]
            sku_prod.setdefault("is_available", True)

            if category is None and not target_item.get("category") and sku_prod.get("categories"):
                target_item["category"] = str(sku_prod["categories"][0])
            if product is None and sku_prod.get("name"):
                target_item["product"] = str(sku_prod["name"])

            self._apply_sku_to_item(target_item, sku_prod)
            if checked is None and target_item.get("pantry_bucket") == "to_buy":
                target_item["checked"] = True
            if cname_key:
                self.store.ingredient_cache[cname_key] = {
                    "category": str(target_item.get("category") or ""),
                    "product": str(target_item.get("product") or ""),
                    "article_id": aid_int,
                    "stock_product_name": str(sku_prod.get("name") or ""),
                    "price_eur": sku_prod.get("price_eur"),
                    "package_desc": sku_prod.get("description"),
                    "not_available": False,
                }
                cache_dirty = True
            recheck_needed = False
        else:
            if not_available is False and cname_key and cname_key in self.store.ingredient_cache:
                prev_c = dict(self.store.ingredient_cache[cname_key])
                prev_c.pop("not_available", None)
                self.store.ingredient_cache[cname_key] = prev_c
                cache_dirty = True
                recheck_needed = True
            if cache_dirty and cname_key:
                prev_c = dict(self.store.ingredient_cache.get(cname_key) or {})
                prev_c["category"] = str(target_item.get("category") or "")
                prev_c["product"] = str(target_item.get("product") or "")
                self.store.ingredient_cache[cname_key] = prev_c

        if (
            amount is not None
            or unit is not None
            or category is not None
            or product is not None
            or article_id is not None
            or clear_sku
            or not_available is not None
        ):
            target_item["display_amount"] = format_amount_display(
                float(target_item["amount"]), str(target_item["unit"])
            )
            if (
                article_id is None
                and not clear_sku
                and not_available is not True
                and target_item.get("stock_article_id") is not None
            ):
                pack = compute_pack_plan(
                    {
                        "price_eur": target_item.get("stock_price_eur"),
                        "description": target_item.get("stock_package_desc"),
                        "package_weight_g": target_item.get("stock_package_weight_g"),
                        "package_volume_ml": target_item.get("stock_package_volume_ml"),
                    },
                    amount=target_item.get("amount"),
                    unit=target_item.get("unit"),
                )
                target_item["stock_packs"] = int(pack.get("packs") or 1)
                if target_item.get("stock_price_eur") is not None:
                    target_item["stock_line_total_eur"] = pack.get("line_total_eur")
                if pack.get("delivered_display"):
                    target_item["stock_delivered_display"] = pack.get("delivered_display")

            if flaschenpost_item is None or not flaschenpost_item.strip():
                target_item["flaschenpost_item"] = format_flaschenpost_item(
                    float(target_item["amount"]),
                    str(target_item["unit"]),
                    target_item.get("category"),
                    str(target_item.get("product") or target_item.get("canonical_name")),
                    article_id=target_item.get("stock_article_id"),
                )

        if cache_dirty:
            await self.store.async_save_ingredient_cache()

        self._update_slot_availability_warnings(draft)
        await self.store.async_save_data()
        if recheck_needed:
            self._schedule_stock_check()
        self.async_set_updated_data(self.build_status_summary())
        return draft

    async def async_commit_week(
        self,
        *,
        shopping_items: list[str] | None = None,
        add_to_cart: bool | None = None,
        clear_calendar: bool | None = None,
    ) -> dict[str, Any]:
        """Push planned meals to Cookidoo calendar, save Flaschenpost list, and record history."""
        draft = self.store.current_week_draft
        if not draft or not any(s.get("recipe") for s in (draft.get("slots") or [])):
            raise HomeAssistantError("Kein aktiver Wochenplan vorhanden.")

        slots = [s for s in (draft.get("slots") or []) if s.get("recipe")]
        do_clear = self.clear_calendar_on_commit if clear_calendar is None else bool(clear_calendar)
        do_cart = self.default_auto_add_to_cart if add_to_cart is None else bool(add_to_cart)

        if shopping_items is None:
            final_items: list[str] = []
            for bucket in ("to_buy", "pantry_check", "ignored"):
                for item in draft.get(bucket) or []:
                    if item.get("checked") and item.get("flaschenpost_item"):
                        final_items.append(str(item["flaschenpost_item"]))
        else:
            final_items = [str(x).strip() for x in shopping_items if str(x).strip()]

        # Step 1: Push meals to Cookidoo Calendar ("Meine Woche")
        try:
            pushed_count = await self.cookidoo_client.async_push_week_to_calendar(
                slots, clear_existing=do_clear
            )
        except CookidooMealplannerAuthError as err:
            raise HomeAssistantError(
                f"Cookidoo-Authentifizierung fehlgeschlagen: {err}"
            ) from err
        except CookidooMealplannerConnectionError as err:
            raise HomeAssistantError(
                f"Cookidoo-Kalender konnte nicht aktualisiert werden: {err}"
            ) from err

        # Step 2: Save named shopping list on Flaschenpost
        list_name = self.target_list_name
        if not self.hass.services.has_service("flaschenpost", "save_shopping_list"):
            raise HomeAssistantError(
                "Flaschenpost-Integration (flaschenpost.save_shopping_list) nicht verfügbar."
            )
        await self.hass.services.async_call(
            "flaschenpost",
            "save_shopping_list",
            {
                "name": list_name,
                "items": final_items,
                "replace": True,
            },
            blocking=True,
        )

        # Step 3 (Optional): Merge Mealplan + Every week directly into live Flaschenpost cart
        added_to_cart = False
        if do_cart and self.hass.services.has_service(
            "flaschenpost", "add_shopping_lists_to_cart"
        ):
            lists_to_merge = [list_name]
            if self.every_week_list_name and self.every_week_list_name != list_name:
                lists_to_merge.insert(0, self.every_week_list_name)
            await self.hass.services.async_call(
                "flaschenpost",
                "add_shopping_lists_to_cart",
                {
                    "shopping_lists": lists_to_merge,
                    "clear_cart_first": False,
                    "mark_completed": False,
                },
                blocking=True,
            )
            added_to_cart = True

        # Step 4: Record cooking history for cooldown & mark committed
        now_iso = dt_util.utcnow().isoformat()
        committed_keys = {(str(s["recipe"]["recipe_id"]), str(s["date"])) for s in slots}
        self.store.data["cooking_history"] = [
            entry
            for entry in self.store.cooking_history
            if (str(entry.get("recipe_id") or ""), str(entry.get("cooked_date") or ""))
            not in committed_keys
        ]
        for slot in slots:
            rec = slot["recipe"]
            self.store.cooking_history.append(
                {
                    "recipe_id": rec["recipe_id"],
                    "title": rec["title"],
                    "cooked_date": slot["date"],
                    "committed_at": now_iso,
                }
            )
        if len(self.store.cooking_history) > 200:
            self.store.data["cooking_history"] = self.store.cooking_history[-200:]

        draft["status"] = "committed"
        draft["committed_at"] = now_iso
        await self.store.async_save_data()
        self.async_set_updated_data(self.build_status_summary())

        return {
            "pushed_calendar_count": pushed_count,
            "flaschenpost_list": list_name,
            "flaschenpost_item_count": len(final_items),
            "added_to_cart": added_to_cart,
            "committed_at": now_iso,
        }
