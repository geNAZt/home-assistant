"""Background catalog crawler and candidate pool builder mixin."""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
import random
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .catalog_search import get_catalog_crawl_slices
from .const import (
    CRAWLER_FAVORITES_REFRESH_MINUTES,
    CRAWLER_HYDRATE_CONCURRENCY,
    CRAWLER_MAX_BATCH_SIZE,
    CRAWLER_MAX_INTERVAL_MINUTES,
    CRAWLER_MIN_BATCH_SIZE,
    CRAWLER_MIN_INTERVAL_MINUTES,
    DEFAULT_CRAWLER_CONFIG,
    DEFAULT_DISCOVERY_RATIO,
    DEFAULT_MIN_RATING,
)
from .llm_helper import recipe_needs_translation
from .normalizer import filter_virtual_pantry_for_week
from .planner import (
    _ScoringContext,
    _recipe_contains_disliked,
    _recipe_matches_preferred_categories,
    _score_with_context,
    filter_candidates,
    get_cooldown_recipe_ids,
    recipe_matches_virtual_pantry,
)

if TYPE_CHECKING:
    from .coordinator import CookidooMealplannerCoordinator

_LOGGER = logging.getLogger(__name__)


def _select_local_pool_matches_sync(
    detail_cache_items: dict[str, dict[str, Any]],
    taste_profile: dict[str, Any],
    pantry_config: dict[str, list[str]],
    cooking_history: list[dict[str, Any]],
    ingredient_cache: dict[str, dict[str, Any]] | None,
    virtual_pantry: list[dict[str, Any]],
    fp_idx: Any,
    out_of_stock_terms: set[str] | None,
    exclude_ids: set[str],
    limit: int = 24,
    require_profile_match_if_tags: bool = False,
    target_week_start: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Select diverse profile-matching recipes from a snapshot of the local cache.

    Pure function (no shared mutable state beyond locally created caches) so it can run in an executor thread.
    """
    if not detail_cache_items:
        return {}

    allowed_local, recent_local = filter_candidates(
        detail_cache_items,
        taste_profile,
        cooking_history,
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
    vp_items = filter_virtual_pantry_for_week(virtual_pantry, target_week_start)
    has_vp = bool(vp_items)
    raw_syn = taste_profile.get("synergy_weight")
    synergy_w = int(raw_syn if raw_syn is not None else 50)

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
            vp_hit = bool(
                has_vp
                and synergy_w > 0
                and recipe_matches_virtual_pantry(
                    rec,
                    taste_profile,
                    pantry_config,
                    vp_items,
                    target_week_start=target_week_start,
                )
            )
            if not (tag_hit or cat_hit or vp_hit):
                continue
        filtered.append(rec)

    if not filtered:
        return {}

    synergy_cache: dict[str, set[str]] = {}
    availability_cache: dict[str, tuple[list[str], int | None]] = {}
    ctx = _ScoringContext(
        taste_profile,
        pantry_config,
        effective_recent,
        synergy_cache,
        out_of_stock_terms=out_of_stock_terms,
        flaschenpost_catalog_index=fp_idx,
        ingredient_cache=ingredient_cache,
        availability_cache=availability_cache,
        virtual_pantry=vp_items,
        target_week_start=target_week_start,
    )
    scored = [
        (
            _score_with_context(r, False, ctx, [], jitter=6.0),
            r,
        )
        for r in filtered
    ]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    top_slice = [r for _, r in scored[: max(limit * 2, limit)]]
    random.shuffle(top_slice)
    return {str(r["recipe_id"]): dict(r) for r in top_slice[:limit]}


class CatalogCrawlerMixin:
    """Mixin managing Cookidoo catalog cron crawling, reserve replenishment, and discovery."""

    def start_catalog_cron(self: CookidooMealplannerCoordinator) -> None:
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
            CRAWLER_MIN_INTERVAL_MINUTES,
            min(
                CRAWLER_MAX_INTERVAL_MINUTES,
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

    async def _async_build_weekly_candidate_pool(
        self: CookidooMealplannerCoordinator,
        taste_profile: dict[str, Any],
        *,
        target_hydrate_count: int = 38,
        extra_exclude_ids: set[str] | None = None,
        max_page: int = 4,
        translate: bool = False,
        target_week_start: str | None = None,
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
        vp_items = filter_virtual_pantry_for_week(self.store.virtual_pantry, target_week_start)

        llm_queries: list[str] = []
        if self.llm.is_configured:
            try:
                # Use the SQLite-cached search terms (cron-driven); refreshes in the background
                # when the underlying data changed, without blocking the caller.
                cached = await self.get_cached_search_queries()
                if cached:
                    llm_queries = list(cached)
                else:
                    loved_examples, banned_examples = self._loved_and_banned_examples()
                    llm_queries = await self.llm.async_expand_search_queries(
                        taste_profile,
                        count=6,
                        loved_examples=loved_examples,
                        banned_examples=banned_examples,
                        virtual_pantry=vp_items,
                    )
            except Exception as err:
                _LOGGER.debug("LLM query expansion skipped: %s", err)

        catalog_hits: list[dict[str, Any]] = []
        if discovery_ratio > 0:
            try:
                catalog_hits = await self.catalog_search.async_sample_weekly_candidates(
                    taste_profile,
                    llm_queries=llm_queries,
                    virtual_pantry=vp_items,
                    target_week_start=target_week_start,
                    per_query_hits=12,
                    max_page=max_page,
                )
            except Exception as err:
                _LOGGER.warning("Full-catalog sampling hit an error: %s", err)

        filtered_hits: list[dict[str, Any]] = []
        for hit in catalog_hits:
            rid = str(hit.get("recipe_id") or "")
            if not rid or rid in exclude_ids:
                continue
            if _recipe_contains_disliked(hit, disliked):
                continue
            filtered_hits.append(hit)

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
            self.store.schedule_save_detail_cache()

        candidate_pool: dict[str, dict[str, Any]] = {}
        for rec in hydrated_catalog:
            candidate_pool[rec["recipe_id"]] = rec

        if discovery_ratio < 100 or len(candidate_pool) < 12:
            for rid, fav in self.store.favorites_pool.items():
                if rid not in candidate_pool:
                    fav_copy = dict(fav)
                    fav_copy["is_favorite"] = True
                    fav_copy.setdefault("source", "favorite")
                    candidate_pool[rid] = fav_copy

        if len(candidate_pool) < 12:
            for rid, cached in self.store.recipe_detail_cache.items():
                if rid not in candidate_pool:
                    candidate_pool[rid] = dict(cached)

        if translate and self.llm.is_configured and candidate_pool:
            # Never block planning on the LLM: queue for background translation
            self._schedule_background_translation(
                recipe_ids=[
                    rid
                    for rid, rec in candidate_pool.items()
                    if recipe_needs_translation(rec)
                ][:24]
            )

        return candidate_pool

    def _schedule_reserve_replenishment(self: CookidooMealplannerCoordinator) -> None:
        """Top up swap reserves in background without blocking the active swap."""
        if self._replenish_task and not self._replenish_task.done():
            return
        self._replenish_task = self._create_background_task(
            self._async_replenish_reserves(),
            name="cookidoo_mealplanner_replenish_reserves",
        )

    async def _async_replenish_reserves(self: CookidooMealplannerCoordinator) -> None:
        """Fetch & cache another batch of catalog hits and refresh slot alternatives queues."""
        try:
            draft = self.store.current_week_draft
            ws = str((draft or {}).get("week_start") or self.store.selected_week_start)
            extra_cooldown = self._other_planned_recipe_ids(ws)
            extra_pool = await self._async_build_weekly_candidate_pool(
                self.store.taste_profile,
                target_hydrate_count=18,
                extra_exclude_ids=extra_cooldown,
                target_week_start=ws,
            )
            if not draft or not extra_pool:
                return
            for rec in extra_pool.values():
                rid = str(rec.get("recipe_id") or "")
                if rid and rid not in self.store.recipe_detail_cache:
                    self.store.put_cached_detail(rec)
            await self._async_refresh_draft(draft)
            await self.store.async_save_data()
            self.async_set_updated_data(self.build_status_summary())
        except Exception as err:
            _LOGGER.debug("Background reserve replenishment skipped: %s", err)

    async def _async_fetch_fresh_catalog_recipes(
        self: CookidooMealplannerCoordinator,
        *,
        count: int = 12,
        exclude_ids: set[str] | None = None,
        max_page: int = 10,
        query: str = "",
        translate: bool = False,
        target_week_start: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Fetch genuinely new uncached recipes from Cookidoo catalog and hydrate them.

        With translate=True, non-German hits are queued for background translation
        (never awaited inline).
        """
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
                virtual_pantry=filter_virtual_pantry_for_week(
                    self.store.virtual_pantry, target_week_start
                ),
                target_week_start=target_week_start,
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

        uncached = [
            h
            for h in deduped
            if str(h.get("recipe_id") or "") not in self.store.recipe_detail_cache
        ]
        already_cached = [
            h
            for h in deduped
            if str(h.get("recipe_id") or "") in self.store.recipe_detail_cache
        ]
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
        self.store.schedule_save_detail_cache()

        out: dict[str, dict[str, Any]] = {rec["recipe_id"]: rec for rec in hydrated}
        if translate and self.llm.is_configured and out:
            self._schedule_background_translation(
                recipe_ids=[rid for rid, rec in out.items() if recipe_needs_translation(rec)]
            )
        return out

    async def async_discover_recipes(
        self: CookidooMealplannerCoordinator, *, count: int = 16, query: str = ""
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
        self: CookidooMealplannerCoordinator,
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
            cfg["cron_interval_minutes"] = max(
                CRAWLER_MIN_INTERVAL_MINUTES,
                min(CRAWLER_MAX_INTERVAL_MINUTES, int(cron_interval_minutes)),
            )
        if cron_batch_size is not None:
            cfg["cron_batch_size"] = max(
                CRAWLER_MIN_BATCH_SIZE,
                min(CRAWLER_MAX_BATCH_SIZE, int(cron_batch_size)),
            )

        await self.store.async_save_data()
        self.start_catalog_cron()
        self.async_set_updated_data(self.build_status_summary())
        return self.get_full_ui_state()

    async def _async_collect_priority_recipe_hits(
        self: CookidooMealplannerCoordinator,
        *,
        force_refresh: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        """Collect uncached Cookidoo favorites, user lists, and profile list recipes to sync first."""
        discovered_stubs: dict[str, dict[str, Any]] = {}
        custom_pool: dict[str, dict[str, Any]] = {}
        now = dt_util.utcnow()

        if hasattr(self.cookidoo_client, "async_discover_favorite_recipe_stubs"):
            cached_at: datetime | None = getattr(self, "_crawler_fav_stubs_at", None)
            cached_stubs: dict[str, dict[str, Any]] | None = getattr(
                self, "_crawler_fav_stubs", None
            )
            is_fresh = (
                not force_refresh
                and cached_at is not None
                and cached_stubs is not None
                and (now - cached_at) < timedelta(minutes=CRAWLER_FAVORITES_REFRESH_MINUTES)
            )
            if is_fresh:
                discovered_stubs = dict(cached_stubs)
            else:
                try:
                    discovered_stubs, custom_pool = (
                        await self.cookidoo_client.async_discover_favorite_recipe_stubs()
                    )
                    self._crawler_fav_stubs = dict(discovered_stubs)
                    self._crawler_fav_stubs_at = now
                except Exception as err:
                    _LOGGER.debug(
                        "Priority favorites discovery skipped during catalog crawl: %s",
                        err,
                    )
                    if cached_stubs is not None:
                        discovered_stubs = dict(cached_stubs)

        # Persist user-created custom recipes immediately if discovered
        if custom_pool:
            updated_favs = dict(self.store.favorites_pool)
            favs_changed = False
            for cr_id, cr_entry in custom_pool.items():
                if cr_id not in updated_favs:
                    updated_favs[cr_id] = cr_entry
                    favs_changed = True
                if cr_id not in self.store.recipe_detail_cache:
                    self.store.put_cached_detail(cr_entry)
            if favs_changed:
                self.store.favorites_pool = updated_favs

        priority_hits: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        detail_cache = self.store.recipe_detail_cache
        fav_pool = self.store.favorites_pool
        fav_updates: dict[str, dict[str, Any]] = {}

        # 1. Cookidoo managed collections + custom collections / user lists
        for rid, stub in discovered_stubs.items():
            rid_str = str(rid or "").strip()
            if not rid_str or rid_str in seen_ids:
                continue
            cached_detail = detail_cache.get(rid_str)
            if cached_detail and cached_detail.get("ingredients"):
                if rid_str not in fav_pool:
                    merged = dict(cached_detail)
                    merged["is_favorite"] = True
                    merged["source"] = "favorite"
                    merged["collections"] = list(
                        dict.fromkeys(
                            [*(merged.get("collections") or []), *(stub.get("collections") or [])]
                        )
                    )
                    fav_updates[rid_str] = merged
                continue
            existing_fav = fav_pool.get(rid_str)
            if existing_fav and existing_fav.get("ingredients"):
                self.store.put_cached_detail(dict(existing_fav))
                continue
            seen_ids.add(rid_str)
            priority_hits.append(
                {
                    "recipe_id": rid_str,
                    "title": stub.get("title") or stub.get("name") or rid_str,
                    "collections": list(stub.get("collections") or []),
                    "is_favorite": True,
                    "source": "favorite",
                }
            )

        if fav_updates:
            merged_favs = dict(self.store.favorites_pool)
            merged_favs.update(fav_updates)
            self.store.favorites_pool = merged_favs

        # 2. Existing favorites_pool entries missing full ingredients
        for rid, entry in fav_pool.items():
            rid_str = str(rid or "").strip()
            if not rid_str or rid_str in seen_ids:
                continue
            cached_detail = detail_cache.get(rid_str)
            if cached_detail and cached_detail.get("ingredients"):
                continue
            if entry and entry.get("ingredients"):
                self.store.put_cached_detail(dict(entry))
                continue
            seen_ids.add(rid_str)
            priority_hits.append(
                {
                    "recipe_id": rid_str,
                    "title": (entry or {}).get("title") or rid_str,
                    "collections": list((entry or {}).get("collections") or []),
                    "is_favorite": True,
                    "source": "favorite",
                }
            )

        # 3. Profile recipe lists (loved_recipe_ids)
        for raw_rid in self.store.taste_profile.get("loved_recipe_ids") or []:
            rid_str = str(raw_rid or "").strip()
            if not rid_str or rid_str in seen_ids:
                continue
            cached_detail = detail_cache.get(rid_str)
            if cached_detail and cached_detail.get("ingredients"):
                continue
            existing_fav = fav_pool.get(rid_str)
            if existing_fav and existing_fav.get("ingredients"):
                self.store.put_cached_detail(dict(existing_fav))
                continue
            seen_ids.add(rid_str)
            priority_hits.append(
                {
                    "recipe_id": rid_str,
                    "title": rid_str,
                    "is_favorite": True,
                    "source": "favorite",
                }
            )

        return priority_hits, discovered_stubs

    async def async_discover_catalog_batch(
        self: CookidooMealplannerCoordinator,
        *,
        batch_size: int | None = None,
        reset: bool = False,
        force: bool = True,
    ) -> dict[str, Any]:
        """Incrementally sweep Cookidoo favorites/lists first, then catalog slices."""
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
                    CRAWLER_MIN_BATCH_SIZE,
                    min(
                        CRAWLER_MAX_BATCH_SIZE,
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

                # Phase 1: Prioritize Cookidoo favorites, user lists, and profile recipe lists
                priority_hits, discovered_fav_stubs = (
                    await self._async_collect_priority_recipe_hits(
                        force_refresh=bool(force or reset)
                    )
                )
                uncached_hits: list[dict[str, Any]] = list(priority_hits)
                seen_new_ids: set[str] = {
                    str(h.get("recipe_id") or "") for h in priority_hits if h.get("recipe_id")
                }
                pages_fetched = 0
                max_pages = max(5, min(60, (target_new // 25) + 10))
                page_overflowed = False
                overflow_advance_to: tuple[int, int, bool] | None = None

                if priority_hits and len(uncached_hits) >= target_new:
                    last_slice_label = "Favoriten & Listen"

                # Phase 2: Fill remaining batch capacity from deterministic catalog slices
                while pages_fetched < max_pages and len(uncached_hits) < target_new:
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

                    max_reachable_page = min(max(1, nb_pages), 20)
                    exhausted_slice = not hits or (page + 1) >= max_reachable_page
                    if exhausted_slice:
                        next_page = 0
                        next_cursor_idx = cursor_idx + 1
                        wrapped = next_cursor_idx >= len(slices)
                        if wrapped:
                            next_cursor_idx = 0
                    else:
                        next_page = page + 1
                        next_cursor_idx = cursor_idx
                        wrapped = False

                    if len(uncached_hits) > target_new:
                        # Keep cursor on this page so leftover unhydrated recipes are synced
                        # on the next run before advancing to the next page/slice.
                        page_overflowed = True
                        overflow_advance_to = (next_cursor_idx, next_page, wrapped)
                        break

                    cursor_idx = next_cursor_idx
                    page = next_page
                    if wrapped:
                        state["completed_passes"] = (
                            int(state.get("completed_passes") or 0) + 1
                        )

                to_hydrate = uncached_hits[:target_new]
                hydrated: list[dict[str, Any]] = []
                if to_hydrate:
                    priority_fav_ids = (
                        set(self.store.favorites_pool.keys())
                        | set(discovered_fav_stubs.keys())
                        | {
                            str(x).strip()
                            for x in (self.store.taste_profile.get("loved_recipe_ids") or [])
                            if str(x).strip()
                        }
                    )
                    hydrated = await self.cookidoo_client.async_fetch_recipe_details_batch(
                        to_hydrate,
                        self.store.get_cached_detail,
                        self.store.put_cached_detail,
                        favorites_ids=priority_fav_ids,
                        concurrency=CRAWLER_HYDRATE_CONCURRENCY,
                    )
                    if discovered_fav_stubs:
                        updated_favs = dict(self.store.favorites_pool)
                        favs_changed = False
                        for rec in hydrated:
                            rid = str(rec.get("recipe_id") or "")
                            if rid and rid in discovered_fav_stubs:
                                fav_entry = dict(rec)
                                fav_entry["is_favorite"] = True
                                fav_entry["source"] = "favorite"
                                stub_cols = discovered_fav_stubs[rid].get("collections") or []
                                fav_entry["collections"] = list(
                                    dict.fromkeys(
                                        [*(fav_entry.get("collections") or []), *stub_cols]
                                    )
                                )
                                updated_favs[rid] = fav_entry
                                favs_changed = True
                        if favs_changed:
                            self.store.favorites_pool = updated_favs
                    self.store.schedule_save_detail_cache()

                    if self.llm.is_configured:
                        need_tr = [
                            str(rec["recipe_id"])
                            for rec in hydrated
                            if rec.get("recipe_id") and recipe_needs_translation(rec)
                        ]
                        if need_tr:
                            self._schedule_background_translation(recipe_ids=need_tr[:12])

                # Guard against stalling forever if every hydration attempt on an overflowing page failed
                if page_overflowed and not hydrated and overflow_advance_to is not None:
                    cursor_idx, page, wrapped = overflow_advance_to
                    if wrapped:
                        state["completed_passes"] = (
                            int(state.get("completed_passes") or 0) + 1
                        )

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
        self: CookidooMealplannerCoordinator,
        taste_profile: dict[str, Any],
        *,
        exclude_ids: set[str],
        limit: int = 24,
        require_profile_match_if_tags: bool = False,
        target_week_start: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Select diverse profile-matching and leftover-using recipes from the local cache."""
        return _select_local_pool_matches_sync(
            self.store.get_catalog_snapshot().pool,
            taste_profile,
            self.store.pantry_config,
            list(self.store.cooking_history or []),
            dict(self.store.ingredient_cache) if self.store.ingredient_cache else None,
            list(self.store.virtual_pantry or []),
            self._fp_catalog_index(),
            self._out_of_stock_terms(),
            exclude_ids,
            limit=limit,
            require_profile_match_if_tags=require_profile_match_if_tags,
            target_week_start=target_week_start,
        )

    async def _async_select_local_pool_matches(
        self: CookidooMealplannerCoordinator,
        taste_profile: dict[str, Any],
        *,
        exclude_ids: set[str],
        limit: int = 24,
        require_profile_match_if_tags: bool = False,
        target_week_start: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Async variant of `_select_local_pool_matches`; runs filtering/scoring off the event loop."""
        fp_idx = await self._async_fp_catalog_index()
        detail_cache = self.store.get_catalog_snapshot().pool
        ingredient_cache = (
            dict(self.store.ingredient_cache) if self.store.ingredient_cache else None
        )
        return await self.hass.async_add_executor_job(
            _select_local_pool_matches_sync,
            detail_cache,
            taste_profile,
            self.store.pantry_config,
            list(self.store.cooking_history or []),
            ingredient_cache,
            list(self.store.virtual_pantry or []),
            fp_idx,
            self._out_of_stock_terms(),
            exclude_ids,
            limit,
            require_profile_match_if_tags,
            target_week_start,
        )
