"""DataUpdateCoordinator and orchestration for Cookidoo Mealplanner."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import date, datetime, timedelta
from itertools import islice
import functools
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .catalog_search import (
    CATEGORY_FILTER_MAP,
    CookidooCatalogSearchClient,
    get_catalog_crawl_slices,
)
from .const import (
    AUTO_PLAN_LOOKAHEAD_WEEKS,
    DEFAULT_LLM_CONFIG,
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
    CRAWLER_MAX_BATCH_SIZE,
    CRAWLER_MAX_INTERVAL_MINUTES,
    CRAWLER_MIN_BATCH_SIZE,
    CRAWLER_MIN_INTERVAL_MINUTES,
    DEFAULT_AUTO_ADD_TO_CART,
    DEFAULT_CLEAR_CALENDAR_ON_COMMIT,
    DEFAULT_COUNTRY,
    DEFAULT_DISCOVERY_RATIO,
    DEFAULT_EVERY_WEEK_LIST_NAME,
    DEFAULT_LANGUAGE,
    DEFAULT_MIN_RATING,
    DEFAULT_TARGET_LIST_NAME,
    DEFAULT_VERIFY_WAREHOUSE_STOCK,
    DEFAULT_VIRTUAL_PANTRY_RESERVE_PCT,
    DOMAIN,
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
from .crawler import CatalogCrawlerMixin
from .flaschenpost_catalog import FlaschenpostCatalogIndex
from .llm_audit import LlmAuditLog
from .llm_helper import LocalLlmHelper, recipe_needs_translation
from .normalizer import (
    _normalize_sub_unit,
    _parse_substitution_entry,
    _vp_min_threshold,
    compute_item_pack_leftover,
    filter_virtual_pantry_for_week,
    format_amount_display,
    format_flaschenpost_item,
    normalize_virtual_pantry_input,
    normalize_virtual_pantry_unit,
)
from .planner import (
    _recipe_contains_disliked,
    _recipe_matches_preferred_categories,
    compute_target_week_start,
    filter_candidates,
    format_week_label,
    generate_week_plan,
    get_cooldown_recipe_ids,
    refresh_draft_metadata,
    score_recipe_for_slot,
    swap_slot_recipe,
)
from .cron import validate_cron
from .recipe_detail_storage import OverlayRecipePool
from .stock_sync import FlaschenpostStockMixin
from .store import CookidooMealplannerStore
from .search_terms_cron import SearchTermsCronMixin
from .translation import TranslationLlmMixin

_LOGGER = logging.getLogger(__name__)


def resolve_coordinator(
    hass: HomeAssistant, config_entry_id: str | None = None
) -> CookidooMealplannerCoordinator:
    """Resolve active CookidooMealplannerCoordinator for service and WebSocket handlers."""
    entries: dict[str, CookidooMealplannerCoordinator] = hass.data.get(DOMAIN, {})
    if not entries:
        raise ServiceValidationError("Cookidoo Mealplanner ist nicht konfiguriert.")
    if config_entry_id:
        coord = entries.get(config_entry_id)
        if not coord:
            raise ServiceValidationError(
                f"Cookidoo Mealplanner entry '{config_entry_id}' nicht gefunden."
            )
        return coord
    return next(iter(entries.values()))


class CookidooMealplannerCoordinator(
    CatalogCrawlerMixin,
    TranslationLlmMixin,
    SearchTermsCronMixin,
    FlaschenpostStockMixin,
    DataUpdateCoordinator[dict[str, Any]],
):
    """Coordinates Cookidoo full-catalog search, background crawler, draft planning, LLM assistance, and Flaschenpost export."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        store: CookidooMealplannerStore,
        cookidoo_client: CookidooMealplannerClient,
        llm: LocalLlmHelper,
        llm_audit: LlmAuditLog | None = None,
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
        self.llm.paused = bool(store.llm_config.get("paused"))
        self.llm_audit = llm_audit or LlmAuditLog(None, entry.entry_id)
        self.is_generating = False
        self.is_ranking = False
        self.is_syncing = False
        self.is_crawling = False
        self.is_syncing_fp_catalog = False
        self._fp_catalog: dict[str, Any] = {}
        self._stock_task: asyncio.Task[None] | None = None
        self._fp_catalog_task: asyncio.Task[None] | None = None
        self._replenish_task: asyncio.Task[None] | None = None
        self._translate_task: asyncio.Task[None] | None = None
        self._cron_task: asyncio.Task[None] | None = None
        self._auto_plan_task: asyncio.Task[None] | None = None
        self._auto_plan_pending: set[str] = set()
        self._search_terms_storage = None
        self._search_terms_task: asyncio.Task[None] | None = None
        self._search_terms_cron_unsub: Callable[[], None] | None = None
        self._search_terms_summary_cache: dict[str, Any] = {
            "queries": [],
            "generated_at": None,
            "is_stale": False,
            "error": None,
        }
        self._cron_unsub: Callable[[], None] | None = None
        self._translate_cron_unsub: Callable[[], None] | None = None
        self._pending_translate_ids: set[str] = set()
        # recipe_id -> monotonic timestamp of last failed translation (retry after cooldown)
        self._translate_failed_at: dict[str, float] = {}
        self._translate_scan_cursor = 0
        self._translation_status: dict[str, Any] = {
            "is_running": False,
            "runs": 0,
            "total_translated": 0,
            "last_started_at": None,
            "last_finished_at": None,
            "last_candidates": 0,
            "last_translated": 0,
            "last_failed": 0,
            "last_stopped_reason": None,
            "last_error": None,
        }
        self._sync_lock = asyncio.Lock()
        self._generate_lock = asyncio.Lock()
        self._crawl_lock = asyncio.Lock()
        self._fp_catalog_lock = asyncio.Lock()
        self._stock_lock = asyncio.Lock()
        self._fp_index_cache: tuple[int, str | None, int, FlaschenpostCatalogIndex] | None = None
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
        llm_audit = LlmAuditLog(hass, entry.entry_id)
        await llm_audit.async_load()
        llm = cls._build_llm(hass, entry, audit_log=llm_audit)
        return cls(hass, entry, store, client, llm, llm_audit)

    @staticmethod
    def _build_llm(
        hass: HomeAssistant,
        entry: ConfigEntry,
        *,
        audit_log: LlmAuditLog | None = None,
    ) -> LocalLlmHelper:
        """Construct LocalLlmHelper from options or data."""
        cfg = {**entry.data, **entry.options}
        return LocalLlmHelper(
            hass,
            base_url=str(cfg.get(CONF_LLM_BASE_URL) or ""),
            api_key=str(cfg.get(CONF_LLM_API_KEY) or ""),
            model=str(cfg.get(CONF_LLM_MODEL) or ""),
            audit_log=audit_log,
        )

    def refresh_settings_from_entry(self) -> None:
        """Refresh LLM client when options change."""
        self.llm = self._build_llm(self.hass, self.config_entry, audit_log=self.llm_audit)
        self.llm.paused = bool(store.llm_config.get("paused"))
        self.llm_audit = llm_audit or LlmAuditLog(None, entry.entry_id)
        self.async_set_updated_data(self.build_status_summary())

    def _llm_cron_expr(self, key: str) -> str:
        """Return the stored cron expression for `key`, falling back to the default if invalid."""
        raw = str(self.store.llm_config.get(key) or "")
        try:
            return validate_cron(raw)
        except ValueError:
            _LOGGER.warning("Invalid cron %r for %s, using default", raw, key)
            return str(DEFAULT_LLM_CONFIG[key])

    def get_llm_config(self) -> dict[str, Any]:
        """Return the user-controllable LLM usage settings."""
        cfg = self.store.llm_config
        return {
            "paused": bool(cfg.get("paused")),
            "translation_cron": str(cfg.get("translation_cron") or ""),
            "search_terms_cron": str(cfg.get("search_terms_cron") or ""),
            "has_endpoint": self.llm.has_endpoint,
        }

    async def async_update_llm_config(
        self,
        *,
        paused: bool | None = None,
        translation_cron: str | None = None,
        search_terms_cron: str | None = None,
    ) -> dict[str, Any]:
        """Persist LLM pause switch / cron expressions and reschedule the LLM crons.

        Raises ValueError for invalid cron expressions (nothing is saved then).
        """
        cfg = self.store.llm_config
        new_translation = validate_cron(translation_cron) if translation_cron is not None else None
        new_search = validate_cron(search_terms_cron) if search_terms_cron is not None else None
        if paused is not None:
            cfg["paused"] = bool(paused)
        if new_translation is not None:
            cfg["translation_cron"] = new_translation
        if new_search is not None:
            cfg["search_terms_cron"] = new_search
        self.llm.paused = bool(cfg.get("paused"))
        await self.store.async_save_data()
        self.start_translation_cron()
        self.start_search_terms_cron()
        self.async_set_updated_data(self.build_status_summary())
        return self.get_llm_config()

    def get_llm_log(self, limit: int | None = None) -> dict[str, Any]:
        """Return the last LLM conversations (newest first) for the Audit tab."""
        return {
            "entries": self.llm_audit.entries(limit),
            "max_entries": self.llm_audit.max_entries,
            "llm_enabled": self.llm.is_configured,
            "llm_config": self.get_llm_config(),
            "translation": self.translation_status(),
            "search_terms": dict(getattr(self, "_search_terms_summary_cache", None) or {"queries": [], "generated_at": None, "is_stale": False, "error": None}),
        }

    async def async_clear_llm_log(self) -> None:
        """Clear the persisted LLM audit log."""
        await self.llm_audit.async_clear()

    def _create_background_task(self, coro: Any, *, name: str) -> asyncio.Task[Any]:
        """Create a background task that never blocks HA bootstrap and cleans up on unload."""
        if hasattr(self.config_entry, "async_create_background_task"):
            return self.config_entry.async_create_background_task(
                self.hass, coro, name=name
            )
        if hasattr(self.hass, "async_create_background_task"):
            return self.hass.async_create_background_task(coro, name=name)
        return self.hass.async_create_task(coro, name=name)

    async def async_shutdown(self) -> None:
        """Cancel background cron timers and any in-flight background tasks on unload."""
        for attr in ("_cron_unsub", "_translate_cron_unsub", "_search_terms_cron_unsub"):
            unsub = getattr(self, attr, None)
            if unsub is not None:
                try:
                    unsub()
                except Exception:
                    pass
                setattr(self, attr, None)
        try:
            await self.async_shutdown_search_terms()
        except Exception:
            pass
        for task in (
            self._cron_task,
            self._stock_task,
            self._fp_catalog_task,
            self._replenish_task,
            self._translate_task,
            self._auto_plan_task,
            self._search_terms_task,
        ):
            if task and not task.done():
                task.cancel()
        try:
            await self.store.async_flush_detail_cache()
        except Exception:
            pass
        try:
            await self.store.async_close()
        except Exception:
            pass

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
        is_ranking = bool(getattr(self, "is_ranking", False))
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
            "is_ranking": is_ranking,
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
                (self._fp_catalog or {}).get("products") or {}
            ),
            "fp_catalog_synced_at": (self._fp_catalog or {}).get("synced_at"),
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

    def _sync_auto_virtual_pantry_from_draft(
        self,
        draft: dict[str, Any] | None,
        *,
        now_iso: str | None = None,
    ) -> tuple[bool, int]:
        """Reconcile week-scoped automatic pack leftovers (`source='auto_pack'`) with ``draft``.

        Entries originating from an uncommitted draft are added/updated live as soon as pack
        surpluses strictly exceed ``virtual_pantry_reserve_pct`` (default > 20%), and removed
        automatically if unchecked, unavailable, covered, or below threshold.
        """
        if not isinstance(draft, dict) or bool(draft.get("virtual_pantry_committed", False)):
            return False, 0

        ws = str(draft.get("week_start") or "").strip()[:10]
        if not ws:
            return False, 0

        eff_now = now_iso or dt_util.utcnow().isoformat()
        auto_enabled = bool(
            self.store.taste_profile.get("virtual_pantry_auto_leftovers", True)
        )
        reserve_pct = float(
            self.store.taste_profile.get(
                "virtual_pantry_reserve_pct", DEFAULT_VIRTUAL_PANTRY_RESERVE_PCT
            )
        )
        suppressed = {
            str(k).strip()
            for k in (draft.get("suppressed_auto_vp_keys") or [])
            if str(k).strip()
        }

        desired_by_key: dict[str, dict[str, Any]] = {}
        for bucket in ("to_buy", "pantry_check", "ignored"):
            for item in draft.get(bucket) or []:
                if not isinstance(item, dict):
                    continue
                exp = compute_item_pack_leftover(item, reserve_pct=reserve_pct)
                item["expected_leftover"] = exp
                if not auto_enabled:
                    continue
                if not item.get("checked") or item.get("stock_status") != "in_stock":
                    continue
                if not exp:
                    continue
                exp_amt = float(exp.get("amount") or 0.0)
                exp_unit = str(exp.get("unit") or item.get("unit") or "stk")
                exp_name = str(
                    exp.get("canonical_name")
                    or item.get("canonical_name")
                    or item.get("product")
                    or ""
                ).strip()
                if not exp_name or exp_amt < _vp_min_threshold(exp_unit):
                    continue
                ik = str(item.get("item_key") or "").strip() or (
                    f"{exp_name.lower()}::{exp_unit}"
                )
                if not ik or ik in suppressed:
                    continue
                note_str = (
                    str(item.get("stock_product_name") or item.get("product") or "").strip()
                    or None
                )
                norm_new = normalize_virtual_pantry_input(
                    exp_name,
                    exp_amt,
                    exp_unit,
                    deduct_reserve=False,
                    source="auto_pack",
                    source_week_start=ws,
                    source_item_key=ik,
                    manual_override=False,
                    note=note_str,
                    created_at=eff_now,
                    updated_at=eff_now,
                )
                norm_new["gross_amount"] = exp.get("gross_amount", norm_new["gross_amount"])
                norm_new["reserve_pct"] = exp.get("reserve_pct", reserve_pct)
                norm_new["reserve_amount"] = exp.get("reserve_amount", 0.0)
                desired_by_key[ik] = norm_new

        vp_list = [dict(e) for e in self.store.virtual_pantry if isinstance(e, dict)]
        overridden_keys = {
            str(e.get("source_item_key") or "").strip()
            for e in vp_list
            if str(e.get("source_week_start") or "").strip()[:10] == ws
            and bool(e.get("manual_override"))
            and str(e.get("source_item_key") or "").strip()
        }
        overridden_name_units = {
            (
                str(e.get("canonical_name") or "").strip().lower(),
                str(e.get("unit") or "").strip().lower(),
            )
            for e in vp_list
            if str(e.get("source_week_start") or "").strip()[:10] == ws
            and bool(e.get("manual_override"))
        }

        new_vp_list: list[dict[str, Any]] = []
        matched_keys: set[str] = set()
        changed = False
        added_count = 0

        for entry in vp_list:
            src = str(entry.get("source") or "manual")
            e_ws = str(entry.get("source_week_start") or "").strip()[:10]
            if src != "auto_pack" or e_ws != ws:
                new_vp_list.append(entry)
                continue

            e_ik = str(entry.get("source_item_key") or "").strip()
            if bool(entry.get("manual_override")):
                new_vp_list.append(entry)
                if e_ik:
                    matched_keys.add(e_ik)
                continue

            desired = desired_by_key.get(e_ik) if e_ik else None
            if (
                desired is not None
                and e_ik not in overridden_keys
                and (desired["canonical_name"].lower(), desired["unit"])
                not in overridden_name_units
            ):
                matched_keys.add(e_ik)
                updated_entry = {
                    **desired,
                    "id": str(entry.get("id") or desired["id"]),
                    "created_at": entry.get("created_at") or desired["created_at"],
                }
                differs = any(
                    updated_entry.get(k) != entry.get(k)
                    for k in (
                        "canonical_name",
                        "name",
                        "amount",
                        "gross_amount",
                        "reserve_pct",
                        "reserve_amount",
                        "unit",
                        "display_amount",
                        "note",
                    )
                )
                if differs:
                    updated_entry["updated_at"] = eff_now
                    changed = True
                else:
                    updated_entry["updated_at"] = entry.get("updated_at")
                new_vp_list.append(updated_entry)
            else:
                changed = True

        for ik, desired in desired_by_key.items():
            if (
                ik in matched_keys
                or ik in overridden_keys
                or (desired["canonical_name"].lower(), desired["unit"])
                in overridden_name_units
            ):
                continue
            new_vp_list.append(desired)
            added_count += 1
            changed = True

        if changed:
            self.store.virtual_pantry = new_vp_list
        return changed, added_count

    def _refresh_subsequent_drafts(
        self, after_week_start: str | None = None
    ) -> None:
        """Refresh uncommitted drafts (strictly after ``after_week_start`` if provided)."""
        after_ws = str(after_week_start or "").strip()[:10]
        for ws_key, other_draft in list((self.store.week_drafts or {}).items()):
            if not isinstance(other_draft, dict):
                continue
            if bool(other_draft.get("virtual_pantry_committed", False)):
                continue
            d_ws = str(other_draft.get("week_start") or ws_key or "").strip()[:10]
            if after_ws and (not d_ws or d_ws <= after_ws):
                continue
            self._refresh_draft(other_draft, _sync_auto_vp=False)

    def _refresh_draft(
        self,
        draft: dict[str, Any],
        *,
        recipe_pool: dict[str, dict[str, Any]] | None = None,
        force_refresh_suggestions_day: str | None = None,
        _sync_auto_vp: bool = True,
    ) -> None:
        """Recalculate draft shopping list, synergy badges, and slot metadata with shared context."""
        ws = str(draft.get("week_start") or "")
        if recipe_pool is not None:
            pool = recipe_pool
            catalog_version: int | None = None
        else:
            snap = self.store.get_catalog_snapshot()
            pool = snap.pool
            catalog_version = snap.version
        refresh_draft_metadata(
            draft,
            pool,
            self.store.taste_profile,
            self.store.pantry_config,
            self.store.cooking_history,
            ingredient_cache=self.store.ingredient_cache,
            out_of_stock_terms=self._out_of_stock_terms(),
            flaschenpost_catalog_index=self._fp_catalog_index(),
            extra_cooldown_ids=self._other_planned_recipe_ids(ws),
            force_refresh_suggestions_day=force_refresh_suggestions_day,
            virtual_pantry=self.store.virtual_pantry,
            catalog_version=catalog_version,
        )
        if _sync_auto_vp:
            vp_changed, _ = self._sync_auto_virtual_pantry_from_draft(draft)
            if vp_changed:
                self._refresh_subsequent_drafts(ws)

    async def _async_refresh_subsequent_drafts(
        self, after_week_start: str | None = None
    ) -> None:
        """Refresh uncommitted drafts strictly after ``after_week_start`` off the event loop."""
        after_ws = str(after_week_start or "").strip()[:10]
        for ws_key, other_draft in list((self.store.week_drafts or {}).items()):
            if not isinstance(other_draft, dict):
                continue
            if bool(other_draft.get("virtual_pantry_committed", False)):
                continue
            d_ws = str(other_draft.get("week_start") or ws_key or "").strip()[:10]
            if after_ws and (not d_ws or d_ws <= after_ws):
                continue
            await self._async_refresh_draft(other_draft, _sync_auto_vp=False)

    async def _async_run_in_executor(self, func: Any, *args: Any) -> Any:
        executor = getattr(self.hass, "async_add_executor_job", None)
        if callable(executor):
            return await executor(func, *args)
        return func(*args)

    async def _async_refresh_draft(
        self,
        draft: dict[str, Any],
        *,
        recipe_pool: dict[str, dict[str, Any]] | None = None,
        force_refresh_suggestions_day: str | None = None,
        force_refresh_all_queues: bool = False,
        _sync_auto_vp: bool = True,
    ) -> None:
        """Async variant of ``_refresh_draft``; runs metadata refresh off the event loop."""
        if recipe_pool is not None:
            pool = recipe_pool
            catalog_version: int | None = None
        else:
            snap = self.store.get_catalog_snapshot()
            pool = snap.pool
            catalog_version = snap.version
        ws = str(draft.get("week_start") or "")

        def _job() -> dict[str, Any]:
            return refresh_draft_metadata(
                draft,
                recipe_pool=pool,
                catalog_version=catalog_version,
                taste_profile=self.store.taste_profile,
                pantry_config=self.store.pantry_config,
                cooking_history=list(self.store.cooking_history),
                ingredient_cache=dict(self.store.ingredient_cache),
                out_of_stock_terms=set(self._out_of_stock_terms()),
                flaschenpost_catalog_index=self._fp_catalog_index(),
                extra_cooldown_ids=set(self._other_planned_recipe_ids(ws)),
                force_refresh_suggestions_day=force_refresh_suggestions_day,
                virtual_pantry=list(self.store.virtual_pantry),
                force_refresh_all_queues=force_refresh_all_queues,
            )

        await self._async_run_in_executor(_job)
        if _sync_auto_vp:
            vp_changed, _ = self._sync_auto_virtual_pantry_from_draft(draft)
            if vp_changed:
                await self._async_refresh_subsequent_drafts(ws)

    async def _async_swap_slot_recipe(
        self,
        draft: dict[str, Any],
        day_key: str,
        *,
        recipe_pool: dict[str, dict[str, Any]] | None = None,
        taste_profile: dict[str, Any] | None = None,
        mode: str = "smart",
        recipe_id: str | None = None,
        keep_suggestions: bool = True,
        out_of_stock_terms: set[str] | None = None,
        extra_cooldown_ids: set[str] | None = None,
        boost_recipe_ids: set[str] | None = None,
        virtual_pantry: list[dict[str, Any]] | None = None,
        cooking_history: list[dict[str, Any]] | None = None,
        ingredient_cache: dict[str, dict[str, Any]] | None = None,
        pantry_config: dict[str, list[str]] | None = None,
    ) -> None:
        """Run ``swap_slot_recipe`` off the event loop with thread-safe snapshots."""
        if recipe_pool is not None:
            pool = recipe_pool
            catalog_version: int | None = None
        else:
            snap = self.store.get_catalog_snapshot()
            pool = snap.pool
            catalog_version = snap.version
        profile = taste_profile if taste_profile is not None else self.store.taste_profile

        def _job() -> dict[str, Any]:
            return swap_slot_recipe(
                draft,
                day_key,
                recipe_pool=pool,
                catalog_version=catalog_version,
                taste_profile=profile,
                pantry_config=self.store.pantry_config if pantry_config is None else pantry_config,
                cooking_history=list(cooking_history) if cooking_history is not None else list(self.store.cooking_history),
                ingredient_cache=dict(ingredient_cache) if ingredient_cache is not None else dict(self.store.ingredient_cache),
                mode=mode,
                recipe_id=recipe_id,
                keep_suggestions=keep_suggestions,
                out_of_stock_terms=set(out_of_stock_terms) if out_of_stock_terms is not None else set(self._out_of_stock_terms()),
                flaschenpost_catalog_index=self._fp_catalog_index(),
                extra_cooldown_ids=set(extra_cooldown_ids) if extra_cooldown_ids is not None else set(self._other_planned_recipe_ids(str(draft.get("week_start") or ""))),
                boost_recipe_ids=boost_recipe_ids,
                virtual_pantry=list(virtual_pantry) if virtual_pantry is not None else list(self.store.virtual_pantry),
            )

        await self._async_run_in_executor(_job)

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
        for rid in reversed(self.store.recipe_detail_cache):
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
                    "auto_plan": ws >= base_monday.isoformat()
                    and self._week_needs_auto_plan(ws),
                }
            )

        # NOTE: no translation is triggered from here anymore. Reading the UI state
        # must stay cheap; the periodic translation cron (start_translation_cron)
        # translates drafts, favorites and the catalog cache in the background.

        return {
            "status": self.get_status(),
            "is_ranking": bool(getattr(self, "is_ranking", False)),
            "selected_week_start": selected_ws,
            "selected_week_label": selected_label,
            "available_weeks": available_weeks,
            "auto_plan_from": base_monday.isoformat(),
            "draft": selected_draft,
            "profile": self.store.taste_profile,
            "pantry": self.store.pantry_config,
            "virtual_pantry": list(self.store.virtual_pantry),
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
                "llm_config": self.get_llm_config(),
            },
            "search_terms": dict(getattr(self, "_search_terms_summary_cache", None) or {"queries": [], "generated_at": None, "is_stale": False, "error": None}),
        }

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
            has_untranslated = bool(self._draft_recipes_needing_translation(draft))
            if has_untranslated or self._pending_translate_ids:
                ws = str(draft.get("week_start") or self.store.selected_week_start)
                self._schedule_background_translation(week_start=ws)

        # Ensure initial draft has 5 suggestions/day if upgrading from older schema
        if self.store.current_week_draft is not None:
            slots = self.store.current_week_draft.get("slots") or []
            if any(s.get("recipe") and not s.get("suggestions") for s in slots):
                await self._async_refresh_draft(self.store.current_week_draft)
                await self.store.async_save_data()

        if self.store.current_week_draft is None and not self.store.week_drafts:
            try:
                async with asyncio.timeout(45):
                    await self.async_generate_week(notify=False)
            except Exception as err:
                _LOGGER.warning("Initial automatic week generation deferred: %s", err)

        # Roll the planning window forward once a week is over: keep the current
        # planning week plus the following weeks drafted (in the background).
        self._schedule_auto_plan_weeks(self._auto_plan_window_start(), include_start=True)

        if (
            self.verify_warehouse_stock
            and not (self._fp_catalog.get("products") or {})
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

        if new_d >= self._auto_plan_window_start():
            if self._week_needs_auto_plan(new_ws):
                self._auto_plan_pending.discard(new_ws)
                try:
                    await self.async_generate_week(
                        target_week_start=new_d, skip_if_planned=True
                    )
                except Exception as err:  # noqa: BLE001 - keep week switch usable
                    _LOGGER.warning(
                        "Automatic planning of selected week %s failed: %s", new_ws, err
                    )
            self._schedule_auto_plan_weeks(new_d, include_start=False)

        self.async_set_updated_data(self.build_status_summary())
        return self.get_full_ui_state()

    def _auto_plan_window_start(self) -> date:
        """Return the first week that is eligible for automatic planning."""
        return compute_target_week_start(dt_util.now().date())

    def _week_needs_auto_plan(self, week_start: str) -> bool:
        """Return True if a week has no draft or only slots without recipes.

        A draft whose slots were all removed by the user (no active days) is
        treated as intentionally empty and is never auto-planned.
        """
        draft = self.store.week_drafts.get(week_start)
        if draft is None:
            return True
        slots = draft.get("slots") or []
        return bool(slots) and not any(s.get("recipe") for s in slots)

    def _schedule_auto_plan_weeks(
        self, start: date, *, include_start: bool
    ) -> None:
        """Queue background planning for ``start`` (optional) and the next lookahead weeks."""
        min_week = self._auto_plan_window_start()
        first_offset = 0 if include_start else 1
        for offset in range(first_offset, AUTO_PLAN_LOOKAHEAD_WEEKS + 1):
            week = start + timedelta(weeks=offset)
            ws = week.isoformat()
            if week >= min_week and self._week_needs_auto_plan(ws):
                self._auto_plan_pending.add(ws)
        if not self._auto_plan_pending:
            return
        if self._auto_plan_task and not self._auto_plan_task.done():
            return
        self._auto_plan_task = self._create_background_task(
            self._async_run_auto_plan(),
            name="cookidoo_mealplanner_auto_plan_weeks",
        )

    async def _async_run_auto_plan(self) -> None:
        """Generate drafts for queued weeks sequentially (earliest first)."""
        while self._auto_plan_pending:
            ws = min(self._auto_plan_pending)
            self._auto_plan_pending.discard(ws)
            if not self._week_needs_auto_plan(ws):
                continue
            try:
                await self.async_generate_week(
                    target_week_start=date.fromisoformat(ws),
                    select=False,
                    skip_if_planned=True,
                )
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - background best effort
                _LOGGER.warning("Automatic planning of week %s failed: %s", ws, err)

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

                # Translation never blocks the sync: untranslated favorites are
                # queued for the background translation task below.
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
                                and not self._translation_recently_failed(
                                    str(rec.get("recipe_id") or "")
                                )
                            ),
                            25,
                        )
                    )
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
                    await self._async_refresh_draft(self.store.current_week_draft)
                await self.store.async_save_data()
                self.store.schedule_save_detail_cache()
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

    async def async_generate_week(
        self,
        *,
        target_week_start: date | None = None,
        ignore_existing_locks: bool = False,
        notify: bool = True,
        select: bool = True,
        skip_if_planned: bool = False,
    ) -> dict[str, Any]:
        """Generate a new weekly meal plan draft for the target/selected week.

        ``select=False`` keeps the currently selected week (background planning).
        ``skip_if_planned=True`` returns the existing draft if the week got planned
        while waiting for the generate lock (avoids double generation).
        """
        async with self._generate_lock:
            if skip_if_planned:
                ws_check = (
                    target_week_start - timedelta(days=target_week_start.weekday())
                    if target_week_start is not None
                    else date.fromisoformat(self.store.selected_week_start)
                ).isoformat()
                if not self._week_needs_auto_plan(ws_check):
                    return self.store.week_drafts[ws_check]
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
                    target_week_start=ws_iso,
                )
                local_matches = await self._async_select_local_pool_matches(
                    self.store.taste_profile,
                    exclude_ids=extra_cooldown | set(candidate_pool.keys()),
                    limit=24,
                    require_profile_match_if_tags=len(candidate_pool) >= 15,
                    target_week_start=ws_iso,
                )
                snap = self.store.get_catalog_snapshot()
                catalog_version: int | None = None
                combined_pool = OverlayRecipePool(
                    snap.pool, {**local_matches, **candidate_pool}
                )
                if not combined_pool:
                    raise HomeAssistantError(
                        "Keine passenden Cookidoo-Rezepte gefunden. Bitte Suchfilter oder Profil prüfen."
                    )

                existing = (
                    None if ignore_existing_locks else self.store.get_week_draft(ws_iso)
                )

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
                fp_idx = await self._async_fp_catalog_index()
                vp_items = self.store.virtual_pantry
                llm_ids: list[str] | None = None
                llm_notes: dict[str, str] | None = None
                if self.llm.is_configured:
                    def _filter_job() -> tuple[list[dict[str, Any]], set[str]]:
                        return filter_candidates(
                            pool_for_plan,
                            self.store.taste_profile,
                            list(self.store.cooking_history),
                            dt_util.now().date(),
                            catalog_version=catalog_version,
                        )

                    allowed, recent_ids = await self._async_run_in_executor(_filter_job)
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
                                virtual_pantry=vp_items,
                                target_week_start=ws_iso,
                            ),
                            reverse=True,
                        )
                        loved_examples, banned_examples = self._loved_and_banned_examples()
                        self.is_ranking = True
                        if notify:
                            self.async_set_updated_data(self.build_status_summary())
                        try:
                            llm_res = await self.llm.async_rank_and_curate_week(
                                candidates=pre_ranked[:42],
                                taste_profile=self.store.taste_profile,
                                needed_count=needed,
                                locked_recipes=locked_recipes,
                                loved_examples=loved_examples,
                                banned_examples=banned_examples,
                                virtual_pantry=filter_virtual_pantry_for_week(
                                    vp_items, ws_iso
                                ),
                            )
                        finally:
                            self.is_ranking = False
                            if notify:
                                self.async_set_updated_data(self.build_status_summary())
                        if llm_res:
                            llm_ids, llm_notes = llm_res

                draft = await self.hass.async_add_executor_job(
                    functools.partial(
                        generate_week_plan,
                        recipe_pool=pool_for_plan,
                        taste_profile=self.store.taste_profile,
                        pantry_config=self.store.pantry_config,
                        cooking_history=list(self.store.cooking_history),
                        existing_draft=existing,
                        ingredient_cache=dict(self.store.ingredient_cache),
                        target_week_start=week_start,
                        llm_selected_ids=llm_ids,
                        llm_synergy_notes=llm_notes,
                        out_of_stock_terms=set(out_of_stock) if out_of_stock else None,
                        flaschenpost_catalog_index=fp_idx,
                        extra_cooldown_ids=extra_cooldown,
                        virtual_pantry=list(vp_items or []),
                        catalog_version=catalog_version,
                    )
                )
                self.store.set_week_draft(draft, select=select)
                await self.store.async_save_data()
                if self.llm.is_configured:
                    self._schedule_background_translation(week_start=ws_iso)
                if ws_iso == self.store.selected_week_start:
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
                self.store.schedule_save_detail_cache()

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
                        target_week_start=ws,
                    )
                    if fresh_pool:
                        boost_ids = set(fresh_pool.keys())
                except Exception as err:
                    _LOGGER.debug("Fresh Cookidoo reroll fetch skipped: %s", err)

        await self._async_swap_slot_recipe(
            draft,
            day_key,
            mode=effective_mode,
            recipe_id=recipe_id,
            keep_suggestions=keep_suggestions,
            extra_cooldown_ids=other_week_ids,
            boost_recipe_ids=boost_ids,
        )
        if self.llm.is_configured:
            # Never wait for the LLM here: the swapped-in recipe (and its new
            # suggestions) are translated in the background and pushed to the card.
            self._schedule_background_translation(week_start=ws)
        await self.store.async_save_data()
        self._schedule_stock_check()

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
        await self._async_refresh_draft(draft)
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
                    "pantry_badge": None,
                    "substitutions": [],
                    "alternatives_queue": [],
                    "suggestions": [],
                }
            )
            order = {dk: idx for idx, (dk, _, _, _) in enumerate(WEEKDAYS)}
            slots.sort(key=lambda s: order.get(str(s["day_key"]), 99))
            draft["slots"] = slots
            await self._async_swap_slot_recipe(draft, day_key, mode="smart")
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
        await self._async_refresh_draft(draft)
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
        else:
            if recipe_id in loved:
                loved.remove(recipe_id)
            if recipe_id in banned:
                banned.remove(recipe_id)

        profile["loved_recipe_ids"] = loved
        profile["banned_recipe_ids"] = banned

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
                    self.store.schedule_save_detail_cache()
                    if self.llm.is_configured and recipe_needs_translation(fetched):
                        self._schedule_background_translation(recipe_ids=[recipe_id])
                except Exception as err:
                    _LOGGER.debug("Optional hydration on rate skipped for %s: %s", recipe_id, err)
                    self.store.put_cached_detail(dict(hint))
                    self.store.schedule_save_detail_cache()

        draft = self.store.current_week_draft
        if rating == "ban" and draft:
            ws = str(draft.get("week_start") or "")
            swapped_any = False
            for slot in list(draft.get("slots") or []):
                rec = slot.get("recipe")
                in_suggestions = any(
                    s.get("recipe_id") == recipe_id
                    for s in (slot.get("suggestions") or [])
                )
                if rec and rec.get("recipe_id") == recipe_id:
                    slot["locked"] = False
                    await self._async_swap_slot_recipe(
                        draft,
                        slot["day_key"],
                        taste_profile=profile,
                        extra_cooldown_ids=self._other_planned_recipe_ids(ws),
                    )
                    swapped_any = True
                elif in_suggestions:
                    await self._async_refresh_draft(
                        draft,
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
                "virtual_pantry_reserve_pct",
                "virtual_pantry_auto_leftovers",
                "liked_tags",
                "disliked_ingredients",
                "ai_hint",
                "substitutions",
                "loved_recipe_ids",
                "banned_recipe_ids",
            ):
                if key in taste_profile:
                    if key == "substitutions" and isinstance(taste_profile[key], dict):
                        cleaned_subs: dict[str, Any] = {}
                        for sub_k, sub_v in taste_profile[key].items():
                            parsed_sub = _parse_substitution_entry(str(sub_k), sub_v)
                            if parsed_sub is not None:
                                k_clean, t_clean, f_u, t_u, s_amt = parsed_sub
                                cleaned_subs[k_clean] = self._build_substitution_value(
                                    k_clean, t_clean, f_u, t_u, s_amt
                                )
                        self.store.taste_profile[key] = cleaned_subs
                    elif key == "virtual_pantry_reserve_pct":
                        try:
                            pct_val = int(round(float(taste_profile[key])))
                        except (TypeError, ValueError):
                            pct_val = DEFAULT_VIRTUAL_PANTRY_RESERVE_PCT
                        self.store.taste_profile[key] = max(0, min(90, pct_val))
                    elif key == "virtual_pantry_auto_leftovers":
                        self.store.taste_profile[key] = bool(taste_profile[key])
                    else:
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
                cfg["cron_interval_minutes"] = max(
                    CRAWLER_MIN_INTERVAL_MINUTES,
                    min(CRAWLER_MAX_INTERVAL_MINUTES, int(crawler_config["cron_interval_minutes"])),
                )
            if "cron_batch_size" in crawler_config and crawler_config["cron_batch_size"] is not None:
                cfg["cron_batch_size"] = max(
                    CRAWLER_MIN_BATCH_SIZE,
                    min(CRAWLER_MAX_BATCH_SIZE, int(crawler_config["cron_batch_size"])),
                )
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
            out_of_stock = self._out_of_stock_terms()
            vp_items = self.store.virtual_pantry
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
                    await self._async_swap_slot_recipe(
                        draft,
                        slot["day_key"],
                        recipe_pool=pool_for_update,
                        keep_suggestions=False,
                        out_of_stock_terms=out_of_stock,
                        extra_cooldown_ids=other_ids,
                        virtual_pantry=vp_items,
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
                        await self._async_refresh_draft(
                            draft,
                            recipe_pool=pool_for_update,
                            force_refresh_suggestions_day=slot["day_key"],
                            force_refresh_all_queues=True,
                        )

            await self._async_refresh_draft(
                draft, recipe_pool=pool_for_update, force_refresh_all_queues=True
            )
            self._schedule_stock_check()
            if self.llm.is_configured:
                self._schedule_background_translation(week_start=ws)
        await self.store.async_save_data()
        self.async_set_updated_data(self.build_status_summary())
        return self.get_full_ui_state()

    @staticmethod
    def _build_substitution_value(
        orig_clean: str,
        target_clean: str,
        from_u: str,
        to_u: str,
        amt_val: float | None,
    ) -> str | dict[str, Any]:
        """Serialize a substitution rule as plain string (name-only) or rich dict."""
        if not from_u and not to_u and amt_val is None:
            return target_clean
        rule: dict[str, Any] = {"target": target_clean or orig_clean}
        if from_u:
            rule["from_unit"] = from_u
        if to_u:
            rule["unit"] = to_u
        if amt_val is not None:
            amt_rounded = round(float(amt_val), 2)
            rule["amount"] = int(amt_rounded) if float(amt_rounded).is_integer() else amt_rounded
        return rule

    async def async_save_ingredient_replacement(
        self,
        *,
        original_name: str,
        target_name: str = "",
        from_unit: str = "",
        unit: str = "",
        amount: float | None = None,
        delete: bool = False,
    ) -> dict[str, Any]:
        """Create, update, or delete a persistent ingredient replacement rule and refresh draft."""
        orig_clean = str(original_name or "").strip()
        if not orig_clean:
            raise ServiceValidationError("Zutat darf nicht leer sein.")

        subs = dict(self.store.taste_profile.get("substitutions") or {})
        orig_lower = orig_clean.lower()
        existing_key = next(
            (k for k in subs if str(k).strip().lower() == orig_lower),
            None,
        )

        if delete:
            if existing_key is not None:
                subs.pop(existing_key, None)
            else:
                subs.pop(orig_clean, None)
        else:
            target_clean = str(target_name or "").strip() or orig_clean
            from_u = _normalize_sub_unit(from_unit)
            to_u = _normalize_sub_unit(unit)
            amt_val: float | None = None
            if amount is not None and str(amount).strip() != "":
                try:
                    parsed_amt = float(str(amount).replace(",", "."))
                except (TypeError, ValueError) as err:
                    raise ServiceValidationError("Ungültige Ziel-Menge.") from err
                if parsed_amt <= 0:
                    raise ServiceValidationError("Ziel-Menge muss größer als 0 sein.")
                amt_val = round(parsed_amt, 2)

            if target_clean.lower() == orig_lower and not to_u and amt_val is None:
                raise ServiceValidationError(
                    "Bitte Ziel-Zutat, Ziel-Einheit oder Ziel-Menge angeben."
                )

            key_to_use = existing_key if existing_key is not None else orig_clean
            subs[key_to_use] = self._build_substitution_value(
                orig_clean, target_clean, from_u, to_u, amt_val
            )

        self.store.taste_profile["substitutions"] = subs
        draft = self.store.current_week_draft
        if draft:
            await self._async_refresh_draft(draft)
            self._schedule_stock_check()
        await self.store.async_save_data()
        self.async_set_updated_data(self.build_status_summary())
        return self.get_full_ui_state()

    async def async_save_virtual_pantry_item(
        self,
        *,
        name: str = "",
        amount: float = 0.0,
        unit: str = "g",
        deduct_reserve: bool = False,
        item_id: str | None = None,
        note: str | None = None,
        available_next_week: bool = False,
        source_week_start: str | None = None,
        source_item_key: str | None = None,
    ) -> dict[str, Any]:
        """Add, accumulate, override, or update a Virtual Pantry leftover entry and recalculate weeks."""
        try:
            parsed_amt = float(str(amount).replace(",", "."))
        except (TypeError, ValueError) as err:
            raise ServiceValidationError("Ungültige Vorrats-Menge.") from err
        if parsed_amt < 0:
            raise ServiceValidationError("Menge darf nicht negativ sein.")

        reserve_pct = float(
            self.store.taste_profile.get(
                "virtual_pantry_reserve_pct", DEFAULT_VIRTUAL_PANTRY_RESERVE_PCT
            )
        )
        now_iso = dt_util.utcnow().isoformat()
        vp_list = [dict(e) for e in self.store.virtual_pantry if isinstance(e, dict)]
        cur_draft = self.store.current_week_draft

        eff_source_ws = str(source_week_start or "").strip()[:10] or None
        if available_next_week and not eff_source_ws:
            eff_source_ws = (
                str((cur_draft or {}).get("week_start") or self.store.selected_week_start or "")
                .strip()[:10]
                or None
            )
        eff_item_key = str(source_item_key or "").strip() or None

        if item_id:
            target_idx = next(
                (i for i, e in enumerate(vp_list) if str(e.get("id") or "") == str(item_id)),
                None,
            )
            if target_idx is None:
                raise ServiceValidationError("Vorratseintrag nicht gefunden.")
            existing = vp_list[target_idx]
            eff_name = str(name or "").strip() or str(
                existing.get("canonical_name") or existing.get("name") or ""
            ).strip()
            if not eff_name:
                raise ServiceValidationError("Zutat darf nicht leer sein.")
            eff_unit = str(unit or existing.get("unit") or "stk").strip()
            if parsed_amt <= 0:
                vp_list.pop(target_idx)
            else:
                preserved_ws = (
                    eff_source_ws
                    if (source_week_start is not None or available_next_week)
                    else existing.get("source_week_start")
                )
                preserved_ik = (
                    eff_item_key
                    if source_item_key is not None
                    else existing.get("source_item_key")
                )
                updated = normalize_virtual_pantry_input(
                    eff_name,
                    parsed_amt,
                    eff_unit,
                    deduct_reserve=bool(deduct_reserve),
                    reserve_pct=reserve_pct,
                    item_id=str(existing["id"]),
                    source=str(existing.get("source") or "manual"),
                    source_week_start=preserved_ws,
                    source_item_key=preserved_ik,
                    manual_override=bool(existing.get("manual_override"))
                    or (existing.get("source") == "auto_pack"),
                    note=note if note is not None else existing.get("note"),
                    created_at=existing.get("created_at") or now_iso,
                    updated_at=now_iso,
                )
                if float(updated["amount"]) < _vp_min_threshold(str(updated["unit"])):
                    vp_list.pop(target_idx)
                else:
                    vp_list[target_idx] = updated
        else:
            name_clean = str(name or "").strip()
            if not name_clean:
                raise ServiceValidationError("Zutat darf nicht leer sein.")
            if parsed_amt <= 0:
                raise ServiceValidationError("Menge muss größer als 0 sein.")
            if eff_source_ws and eff_item_key:
                src_draft = (self.store.week_drafts or {}).get(eff_source_ws)
                if src_draft is None and cur_draft and str(cur_draft.get("week_start") or "")[:10] == eff_source_ws:
                    src_draft = cur_draft
                if isinstance(src_draft, dict) and src_draft.get("suppressed_auto_vp_keys"):
                    src_draft["suppressed_auto_vp_keys"] = [
                        k
                        for k in src_draft["suppressed_auto_vp_keys"]
                        if str(k).strip() != eff_item_key
                    ]

            new_entry = normalize_virtual_pantry_input(
                name_clean,
                parsed_amt,
                unit,
                deduct_reserve=bool(deduct_reserve),
                reserve_pct=reserve_pct,
                source="manual",
                source_week_start=eff_source_ws,
                source_item_key=eff_item_key,
                manual_override=bool(eff_source_ws),
                note=note,
                created_at=now_iso,
                updated_at=now_iso,
            )
            if float(new_entry["amount"]) <= 0.01:
                raise ServiceValidationError(
                    "Nach Abzug der Reserve bleibt kein verwertbarer Rest übrig."
                )
            if float(new_entry["amount"]) < _vp_min_threshold(str(new_entry["unit"])):
                raise ServiceValidationError(
                    "Restmenge liegt unter der Mindestgrenze (5g/5ml bzw. 1 Stk.)."
                )

            replaced_auto = False
            if eff_source_ws and eff_item_key:
                for idx_ex, ex in enumerate(vp_list):
                    ex_ws = str(ex.get("source_week_start") or "").strip()[:10]
                    ex_ik = str(ex.get("source_item_key") or "").strip()
                    if ex_ws == eff_source_ws and ex_ik == eff_item_key:
                        new_entry["id"] = str(ex.get("id") or new_entry["id"])
                        new_entry["created_at"] = ex.get("created_at") or now_iso
                        new_entry["manual_override"] = True
                        vp_list[idx_ex] = new_entry
                        replaced_auto = True
                        break

            if not replaced_auto:
                new_key = (
                    str(new_entry["canonical_name"]).lower(),
                    str(new_entry["unit"]),
                    eff_source_ws or "",
                )
                merged = False
                for ex in vp_list:
                    c_canon, _, u_norm = normalize_virtual_pantry_unit(
                        str(ex.get("canonical_name") or ex.get("name") or ""),
                        float(ex.get("amount") or 0.0),
                        str(ex.get("unit") or "stk"),
                    )
                    ex_ws = str(ex.get("source_week_start") or "").strip()[:10]
                    if (c_canon.lower(), u_norm, ex_ws) == new_key:
                        new_amt = round(
                            float(ex.get("amount") or 0.0) + float(new_entry["amount"]),
                            2 if u_norm == "stk" else 1,
                        )
                        ex["amount"] = new_amt
                        ex["gross_amount"] = round(
                            float(ex.get("gross_amount") or ex.get("amount") or 0.0)
                            + float(new_entry.get("gross_amount") or 0.0),
                            2 if u_norm == "stk" else 1,
                        )
                        ex["reserve_amount"] = round(
                            float(ex.get("reserve_amount") or 0.0)
                            + float(new_entry.get("reserve_amount") or 0.0),
                            2 if u_norm == "stk" else 1,
                        )
                        if new_entry.get("reserve_pct"):
                            ex["reserve_pct"] = new_entry["reserve_pct"]
                        if ex.get("source") == "auto_pack" or eff_source_ws:
                            ex["manual_override"] = True
                        disp = format_amount_display(new_amt, u_norm)
                        if u_norm == "stk":
                            disp = f"{disp} Stk."
                        ex["display_amount"] = disp
                        ex["updated_at"] = now_iso
                        if note and str(note).strip():
                            ex["note"] = str(note).strip()
                        merged = True
                        break
                if not merged:
                    vp_list.append(new_entry)

        self.store.virtual_pantry = vp_list
        for d in list((self.store.week_drafts or {}).values()):
            if isinstance(d, dict) and not bool(d.get("virtual_pantry_committed", False)):
                await self._async_refresh_draft(d, _sync_auto_vp=True)
        if cur_draft and cur_draft not in (self.store.week_drafts or {}).values():
            if not bool(cur_draft.get("virtual_pantry_committed", False)):
                await self._async_refresh_draft(cur_draft, _sync_auto_vp=True)
        if cur_draft and not bool(cur_draft.get("virtual_pantry_committed", False)):
            self._schedule_stock_check()
        await self.store.async_save_data()
        self.async_set_updated_data(self.build_status_summary())
        return self.get_full_ui_state()

    async def async_delete_virtual_pantry_item(
        self, *, item_id: str
    ) -> dict[str, Any]:
        """Delete a Virtual Pantry leftover entry by ID and recalculate uncommitted weeks."""
        id_clean = str(item_id or "").strip()
        if not id_clean:
            raise ServiceValidationError("item_id darf nicht leer sein.")
        deleted = next(
            (
                e
                for e in self.store.virtual_pantry
                if isinstance(e, dict) and str(e.get("id") or "") == id_clean
            ),
            None,
        )
        self.store.virtual_pantry = [
            e
            for e in self.store.virtual_pantry
            if isinstance(e, dict) and str(e.get("id") or "") != id_clean
        ]
        cur_draft = self.store.current_week_draft
        if isinstance(deleted, dict) and deleted.get("source") == "auto_pack":
            src_ws = str(deleted.get("source_week_start") or "").strip()[:10]
            src_ik = str(deleted.get("source_item_key") or "").strip()
            if src_ws and src_ik:
                src_draft = (self.store.week_drafts or {}).get(src_ws)
                if src_draft is None and cur_draft and str(cur_draft.get("week_start") or "")[:10] == src_ws:
                    src_draft = cur_draft
                if isinstance(src_draft, dict):
                    suppressed = [
                        str(k).strip()
                        for k in (src_draft.get("suppressed_auto_vp_keys") or [])
                        if str(k).strip()
                    ]
                    if src_ik not in suppressed:
                        suppressed.append(src_ik)
                    src_draft["suppressed_auto_vp_keys"] = suppressed

        for d in list((self.store.week_drafts or {}).values()):
            if isinstance(d, dict) and not bool(d.get("virtual_pantry_committed", False)):
                await self._async_refresh_draft(d, _sync_auto_vp=True)
        if cur_draft and cur_draft not in (self.store.week_drafts or {}).values():
            if not bool(cur_draft.get("virtual_pantry_committed", False)):
                await self._async_refresh_draft(cur_draft, _sync_auto_vp=True)
        if cur_draft and not bool(cur_draft.get("virtual_pantry_committed", False)):
            self._schedule_stock_check()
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
        clear_sku: bool = False,
        not_available: bool | None = None,
        pantry_bucket: str | None = None,
    ) -> dict[str, Any] | None:
        """Update checkbox, pantry bucket, pinned Flaschenpost SKU, availability flag, or mapping for an ingredient item."""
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
                prev_c.pop("not_available", None)
                self.store.ingredient_cache[cname_key] = prev_c
                cache_dirty = True
            recheck_needed = True
        elif article_id is not None:
            aid_int = int(article_id)
            cat_prod = self._fp_catalog_index().get_by_article_id(aid_int)
            sku_prod = dict(cat_prod) if cat_prod is not None else {"article_id": aid_int}
            sku_prod.setdefault("is_available", True)

            res_list = await self._async_resolve_items(
                [
                    {
                        "article_id": aid_int,
                        "amount": float(target_item.get("amount") or 1.0),
                        "unit": str(target_item.get("unit") or ""),
                    }
                ],
                only_available=False,
            )
            res_entry = (
                res_list[0]
                if res_list and isinstance(res_list[0], dict) and res_list[0].get("status") == "resolved"
                else None
            )
            if res_entry is not None:
                sku_prod = self._merge_resolved_product(
                    sku_prod, res_entry, article_id=aid_int
                )
                if category is None and not target_item.get("category") and sku_prod.get("categories"):
                    target_item["category"] = str(sku_prod["categories"][0])
                if product is None and sku_prod.get("name"):
                    target_item["product"] = str(sku_prod["name"])

                self._apply_sku_to_item(target_item, sku_prod, resolved_entry=res_entry)
                if checked is None and target_item.get("pantry_bucket") == "to_buy":
                    target_item["checked"] = True
            else:
                self._clear_sku_on_item(target_item, not_found=True)
            if cname_key:
                self.store.ingredient_cache[cname_key] = {
                    "category": str(target_item.get("category") or ""),
                    "product": str(target_item.get("product") or ""),
                    "article_id": aid_int,
                    "stock_product_name": str(sku_prod.get("name") or ""),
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
                aid_cur = int(target_item["stock_article_id"])
                res_list = await self._async_resolve_items(
                    [
                        {
                            "article_id": aid_cur,
                            "amount": float(target_item.get("amount") or 1.0),
                            "unit": str(target_item.get("unit") or ""),
                        }
                    ],
                    only_available=False,
                )
                if res_list and isinstance(res_list[0], dict) and res_list[0].get("status") == "resolved":
                    re_entry = res_list[0]
                    base_prod = self._merge_resolved_product(
                        self._fp_catalog_index().get_by_article_id(aid_cur),
                        re_entry,
                        article_id=aid_cur,
                    )
                    self._apply_sku_to_item(target_item, base_prod, resolved_entry=re_entry)
                elif res_list and isinstance(res_list[0], dict) and res_list[0].get("status") == "unresolved":
                    self._clear_sku_on_item(target_item, not_found=True)
            elif (
                article_id is None
                and not clear_sku
                and not_available is not True
                and target_item.get("stock_article_id") is None
            ):
                reserve_pct = float(
                    self.store.taste_profile.get(
                        "virtual_pantry_reserve_pct", DEFAULT_VIRTUAL_PANTRY_RESERVE_PCT
                    )
                )
                target_item["expected_leftover"] = compute_item_pack_leftover(
                    target_item, reserve_pct=reserve_pct
                )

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

        bucket_refreshed = False
        if pantry_bucket is not None:
            if pantry_bucket not in ("to_buy", "pantry_check", "always_ignore"):
                raise ServiceValidationError(f"Ungültiger Vorrats-Bereich: {pantry_bucket}")
            canon = str(target_item.get("canonical_name") or "").strip()
            if canon:
                canon_lower = canon.lower()
                always_ignore = [
                    str(x).strip()
                    for x in (self.store.pantry_config.get("always_ignore") or [])
                    if str(x).strip() and str(x).strip().lower() != canon_lower
                ]
                check_at_home = [
                    str(x).strip()
                    for x in (self.store.pantry_config.get("check_at_home") or [])
                    if str(x).strip() and str(x).strip().lower() != canon_lower
                ]
                if pantry_bucket == "pantry_check":
                    check_at_home.append(canon)
                    if checked is None:
                        target_item["checked"] = False
                        target_item["manual_checked"] = False
                elif pantry_bucket == "always_ignore":
                    always_ignore.append(canon)
                    if checked is None:
                        target_item["checked"] = False
                        target_item["manual_checked"] = False
                elif pantry_bucket == "to_buy":
                    if checked is None:
                        target_item["checked"] = (
                            False if target_item.get("stock_status") == "not_found" else True
                        )
                        target_item["manual_checked"] = False
                    if target_item.get("stock_status") == "unchecked":
                        recheck_needed = True
                self.store.pantry_config["always_ignore"] = always_ignore
                self.store.pantry_config["check_at_home"] = check_at_home
                await self._async_refresh_draft(draft)
                bucket_refreshed = True

        if not bucket_refreshed:
            self._update_slot_availability_warnings(draft)
            vp_changed, _ = self._sync_auto_virtual_pantry_from_draft(draft)
            if vp_changed:
                self._refresh_subsequent_drafts(str(draft.get("week_start") or ""))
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
        """Push planned meals to Cookidoo calendar, save Flaschenpost list, and update Virtual Pantry."""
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

        list_name = self.target_list_name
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

        added_to_cart = False
        if do_cart:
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

        vp_deducted_count = 0
        vp_added_count = 0
        if not bool(draft.get("virtual_pantry_committed", False)):
            vp_list = [dict(e) for e in self.store.virtual_pantry if isinstance(e, dict)]
            by_id = {
                str(e.get("id") or ""): e for e in vp_list if str(e.get("id") or "").strip()
            }

            # 1. Deduct planned Virtual Pantry consumption directly (no double reserve deduction)
            for usage in draft.get("virtual_pantry_usage") or []:
                if not isinstance(usage, dict):
                    continue
                rem_deduct = float(usage.get("used_amount") or 0.0)
                if rem_deduct <= 0.01:
                    continue
                source_ids = [
                    str(s.get("id") or "")
                    for s in (usage.get("sources") or [])
                    if isinstance(s, dict) and s.get("id")
                ]
                if not source_ids:
                    source_ids = [str(x) for x in (usage.get("ids") or []) if x]
                if not source_ids and usage.get("id"):
                    source_ids = [str(usage["id"])]

                for sid in source_ids:
                    if rem_deduct <= 0.01:
                        break
                    entry = by_id.get(sid)
                    if entry is None:
                        continue
                    cur_amt = float(entry.get("amount") or 0.0)
                    if cur_amt <= 0.01:
                        continue
                    unit_e = str(entry.get("unit") or usage.get("unit") or "stk")
                    take = min(cur_amt, rem_deduct)
                    new_amt = max(0.0, cur_amt - take)
                    new_amt = round(new_amt, 2) if unit_e == "stk" else round(new_amt, 1)
                    rem_deduct = max(0.0, rem_deduct - take)
                    entry["amount"] = new_amt
                    entry["updated_at"] = now_iso
                    if new_amt <= 0:
                        entry["display_amount"] = (
                            "0 Stk." if unit_e == "stk" else f"0{unit_e}"
                        )
                    else:
                        disp = format_amount_display(new_amt, unit_e)
                        if unit_e == "stk":
                            disp = f"{disp} Stk."
                        entry["display_amount"] = disp
                    vp_deducted_count += 1

            vp_list = [
                e
                for e in vp_list
                if float(e.get("amount") or 0.0)
                >= _vp_min_threshold(str(e.get("unit") or "stk"))
            ]

            self.store.virtual_pantry = vp_list

            # 2. Ensure week-scoped auto leftovers (> reserve_pct%) are synced before locking commit
            _, vp_added_count = self._sync_auto_virtual_pantry_from_draft(
                draft, now_iso=now_iso
            )
            draft["virtual_pantry_committed"] = True
            self._refresh_subsequent_drafts(str(draft.get("week_start") or ""))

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
            "virtual_pantry_deducted": vp_deducted_count,
            "virtual_pantry_added": vp_added_count,
        }
