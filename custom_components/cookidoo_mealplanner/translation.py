"""Background LLM translation and ingredient enrichment mixin."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import (
    TRANSLATION_CRON_BATCH_SIZE,
    TRANSLATION_CRON_INTERVAL,
    TRANSLATION_CRON_STARTUP_DELAY_SECONDS,
    TRANSLATION_RETRY_AFTER,
)
from .cron import async_track_cron
from .llm_helper import recipe_needs_translation
from .planner import _slot_recipe_summary, _suggestion_preview

if TYPE_CHECKING:
    from .coordinator import CookidooMealplannerCoordinator

_LOGGER = logging.getLogger(__name__)

# Recipes translated per LLM chunk inside one sweep (checked for user activity in between)
_SWEEP_CHUNK_SIZE = 4
# Max detail-cache entries inspected per sweep (incremental cursor, keeps event loop responsive)
_SWEEP_CACHE_SCAN_LIMIT = 2500
_SWEEP_YIELD_EVERY = 250
_MAX_TRACKED_FAILURES = 5000


class TranslationLlmMixin:
    """Mixin handling non-German recipe translation and LLM ingredient categorization."""

    # ------------------------------------------------------------------
    # Failure bookkeeping (failed recipes are retried after a cooldown)
    # ------------------------------------------------------------------

    def _prune_translation_failures(self: CookidooMealplannerCoordinator) -> None:
        """Forget failures older than the retry cooldown."""
        if not self._translate_failed_at:
            return
        cutoff = time.monotonic() - TRANSLATION_RETRY_AFTER.total_seconds()
        expired = [rid for rid, ts in self._translate_failed_at.items() if ts < cutoff]
        for rid in expired:
            del self._translate_failed_at[rid]

    @property
    def _attempted_translate_ids(self: CookidooMealplannerCoordinator) -> set[str]:
        """Return IDs whose translation failed recently (still in cooldown)."""
        self._prune_translation_failures()
        return set(self._translate_failed_at)

    def _translation_recently_failed(self: CookidooMealplannerCoordinator, rid: str) -> bool:
        """Return True if translation of rid failed within the retry cooldown."""
        ts = self._translate_failed_at.get(rid)
        if ts is None:
            return False
        if time.monotonic() - ts >= TRANSLATION_RETRY_AFTER.total_seconds():
            del self._translate_failed_at[rid]
            return False
        return True

    def _mark_translation_failed(self: CookidooMealplannerCoordinator, recipe_ids: list[str]) -> None:
        """Remember failed translations so they are not retried before the cooldown."""
        if len(self._translate_failed_at) > _MAX_TRACKED_FAILURES:
            self._prune_translation_failures()
            if len(self._translate_failed_at) > _MAX_TRACKED_FAILURES:
                self._translate_failed_at.clear()
        now = time.monotonic()
        for rid in recipe_ids:
            self._translate_failed_at[rid] = now

    # ------------------------------------------------------------------
    # Core translation helpers
    # ------------------------------------------------------------------

    async def _async_translate_recipes_if_needed(
        self: CookidooMealplannerCoordinator,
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
                cached = (
                    self.store.recipe_detail_cache.get(rid)
                    or self.store.favorites_pool.get(rid)
                )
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
                self._translate_failed_at.pop(rid, None)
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
                self._mark_translation_failed(failed_ids)

        if cache_dirty:
            self.store.schedule_save_detail_cache()
        if data_dirty:
            await self.store.async_save_data()

        return translated_map

    def _apply_translations_to_draft(
        self: CookidooMealplannerCoordinator,
        draft: dict[str, Any],
        translated_map: dict[str, dict[str, Any]],
    ) -> bool:
        """Replace slot recipes and suggestions in draft with translated versions."""
        if not draft or not translated_map:
            return False
        changed = False
        for slot in draft.get("slots") or []:
            rec = slot.get("recipe")
            if rec:
                rid = str(rec.get("recipe_id") or "")
                tr = translated_map.get(rid)
                if tr and tr.get("translated_to") == "de" and rec.get("translated_to") != "de":
                    slot["recipe"] = _slot_recipe_summary(tr)
                    changed = True

            updated_sugs: list[dict[str, Any]] = []
            sug_changed = False
            for sug in slot.get("suggestions") or []:
                s_rid = str(sug.get("recipe_id") or "")
                tr = translated_map.get(s_rid)
                if tr and tr.get("translated_to") == "de" and sug.get("translated_to") != "de":
                    updated_sugs.append(_suggestion_preview(tr))
                    sug_changed = True
                else:
                    updated_sugs.append(sug)
            if sug_changed:
                slot["suggestions"] = updated_sugs
                changed = True
        return changed

    async def _async_translate_draft_slots_if_needed(
        self: CookidooMealplannerCoordinator,
        draft: dict[str, Any],
        *,
        refresh_and_save: bool = True,
    ) -> bool:
        """Translate any non-German recipes in draft slots and their 5 suggestions."""
        if not draft or not self.llm.is_configured:
            return False

        needing = self._draft_recipes_needing_translation(draft)
        if not needing:
            return False

        translated_map = await self._async_translate_recipes_if_needed(list(needing.values()))
        if not translated_map:
            return False

        changed = self._apply_translations_to_draft(draft, translated_map)
        if changed and refresh_and_save:
            await self._async_refresh_draft(draft)
            await self._async_enrich_uncached_ingredients_with_llm(draft)
            await self.store.async_save_data()
        return changed

    def _draft_recipes_needing_translation(
        self: CookidooMealplannerCoordinator,
        draft: dict[str, Any],
        *,
        include_suggestions: bool = True,
    ) -> dict[str, dict[str, Any]]:
        """Return {recipe_id: recipe} for untranslated slot recipes (and suggestions) of a draft."""
        needing: dict[str, dict[str, Any]] = {}
        for slot in draft.get("slots") or []:
            rec = slot.get("recipe")
            if rec and recipe_needs_translation(rec):
                rid = str(rec.get("recipe_id") or "")
                if rid and rid not in needing and not self._translation_recently_failed(rid):
                    needing[rid] = self.store.get_recipe(rid) or rec
        if include_suggestions:
            for slot in draft.get("slots") or []:
                for sug in slot.get("suggestions") or []:
                    s_rid = str(sug.get("recipe_id") or "")
                    if (
                        s_rid
                        and s_rid not in needing
                        and recipe_needs_translation(sug)
                        and not self._translation_recently_failed(s_rid)
                    ):
                        needing[s_rid] = self.store.get_recipe(s_rid) or sug
        return needing

    # ------------------------------------------------------------------
    # Event-driven background translation (after sync / swap / generation)
    # ------------------------------------------------------------------

    def _schedule_background_translation(
        self: CookidooMealplannerCoordinator,
        *,
        week_start: str | None = None,
        recipe_ids: list[str] | None = None,
    ) -> None:
        """Schedule non-blocking background translation for draft slots & cached recipes."""
        if not self.llm.is_configured:
            return
        for rid in recipe_ids or []:
            rid_s = str(rid)
            if rid_s and not self._translation_recently_failed(rid_s):
                self._pending_translate_ids.add(rid_s)
        if self._translate_task and not self._translate_task.done():
            return
        target_ws = week_start or self.store.selected_week_start
        self._translate_task = self._create_background_task(
            self._async_translate_draft_in_background(target_ws),
            name="cookidoo_mealplanner_translate_draft",
        )

    async def _async_translate_draft_in_background(
        self: CookidooMealplannerCoordinator, week_start: str
    ) -> None:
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
                while self._pending_translate_ids and len(batch_ids) < _SWEEP_CHUNK_SIZE:
                    batch_ids.append(self._pending_translate_ids.pop())
                batch_recipes = []
                for rid in batch_ids:
                    if self._translation_recently_failed(rid):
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

    # ------------------------------------------------------------------
    # Periodic translation cron (runs even when no user is active)
    # ------------------------------------------------------------------

    def start_translation_cron(self: CookidooMealplannerCoordinator) -> None:
        """Start periodic background translation sweep plus one delayed startup sweep."""
        if self._translate_cron_unsub is not None:
            try:
                self._translate_cron_unsub()
            except Exception:
                pass
            self._translate_cron_unsub = None

        @callback
        def _on_translate_tick(_now: datetime | None = None) -> None:
            self.schedule_translation_sweep()

        try:
            self._translate_cron_unsub = async_track_cron(
                self.hass, self._llm_cron_expr("translation_cron"), _on_translate_tick
            )
        except Exception as err:
            _LOGGER.debug("Translation cron timer registration skipped: %s", err)

        self.schedule_translation_sweep(initial_delay=TRANSLATION_CRON_STARTUP_DELAY_SECONDS)

    def schedule_translation_sweep(
        self: CookidooMealplannerCoordinator, *, initial_delay: float = 0.0
    ) -> bool:
        """Start a bounded translation sweep unless the LLM is busy or not configured."""
        if not self.llm.is_configured:
            return False
        if self.is_generating or self.is_syncing:
            return False
        if self._translate_task and not self._translate_task.done():
            return False
        self._translate_task = self._create_background_task(
            self._async_translation_sweep(initial_delay=initial_delay),
            name="cookidoo_mealplanner_translate_cron",
        )
        return True

    def _translation_sweep_drafts(self: CookidooMealplannerCoordinator) -> list[dict[str, Any]]:
        """Return drafts from the current week onward (selected week first)."""
        today = dt_util.now().date()
        current_monday = (today - timedelta(days=today.weekday())).isoformat()
        selected = self.store.selected_week_start
        drafts = [
            d
            for ws, d in sorted(self.store.week_drafts.items())
            if ws >= current_monday and isinstance(d, dict)
        ]
        drafts.sort(key=lambda d: 0 if d.get("week_start") == selected else 1)
        return drafts

    async def _async_collect_sweep_candidates(
        self: CookidooMealplannerCoordinator,
        drafts: list[dict[str, Any]],
        limit: int,
    ) -> dict[str, dict[str, Any]]:
        """Collect up to `limit` untranslated recipes in priority order."""
        candidates: dict[str, dict[str, Any]] = {}

        def _add(rid: str, rec: dict[str, Any] | None) -> bool:
            if len(candidates) >= limit:
                return False
            if not rid or rid in candidates or not rec:
                return True
            if not recipe_needs_translation(rec) or self._translation_recently_failed(rid):
                return True
            candidates[rid] = rec
            return len(candidates) < limit

        # 1) Planned recipes of current/upcoming weeks, 2) their suggestions
        for include_suggestions in (False, True):
            for draft in drafts:
                needing = self._draft_recipes_needing_translation(
                    draft, include_suggestions=include_suggestions
                )
                for rid, rec in needing.items():
                    if not _add(rid, rec):
                        return candidates

        # 3) IDs queued by sync/discovery, 4) favorites
        for rid in list(self._pending_translate_ids):
            rec = self.store.recipe_detail_cache.get(rid) or self.store.favorites_pool.get(rid)
            self._pending_translate_ids.discard(rid)
            if not _add(rid, rec):
                return candidates
        for rid, rec in list(self.store.favorites_pool.items()):
            if not _add(str(rid), rec):
                return candidates

        # 5) Detail cache, scanned incrementally with a rotating cursor
        keys = list(self.store.recipe_detail_cache.keys())
        total = len(keys)
        if not total:
            return candidates
        start = self._translate_scan_cursor % total
        scanned = 0
        while scanned < min(total, _SWEEP_CACHE_SCAN_LIMIT):
            rid = keys[(start + scanned) % total]
            scanned += 1
            if not _add(rid, self.store.recipe_detail_cache.get(rid)):
                break
            if scanned % _SWEEP_YIELD_EVERY == 0:
                await asyncio.sleep(0)
        self._translate_scan_cursor = (start + scanned) % total
        return candidates

    async def _async_translation_sweep(
        self: CookidooMealplannerCoordinator,
        *,
        initial_delay: float = 0.0,
        batch_size: int = TRANSLATION_CRON_BATCH_SIZE,
    ) -> dict[str, Any]:
        """Translate a bounded batch of untranslated recipes (drafts first, then caches)."""
        status = self._translation_status
        try:
            if initial_delay > 0:
                await asyncio.sleep(initial_delay)
            if not self.llm.is_configured:
                return dict(status)

            drafts = self._translation_sweep_drafts()
            candidates = await self._async_collect_sweep_candidates(drafts, batch_size)
            status.update(
                {
                    "is_running": True,
                    "last_started_at": dt_util.utcnow().isoformat(),
                    "last_candidates": len(candidates),
                }
            )

            translated: dict[str, dict[str, Any]] = {}
            failed = 0
            stopped_reason: str | None = None
            items = list(candidates.values())
            for idx in range(0, len(items), _SWEEP_CHUNK_SIZE):
                if self.is_generating or self.is_syncing:
                    stopped_reason = "user_activity"
                    break
                chunk = items[idx : idx + _SWEEP_CHUNK_SIZE]
                tr_map = await self._async_translate_recipes_if_needed(chunk, check_cache=False)
                translated.update(tr_map)
                chunk_failed = sum(
                    1 for rec in chunk if str(rec.get("recipe_id") or "") not in tr_map
                )
                failed += chunk_failed
                if chunk_failed == len(chunk):
                    # Whole chunk failed -> LLM likely down; retry on the next tick
                    stopped_reason = "llm_failing"
                    break

            drafts_changed = False
            if translated:
                for draft in drafts:
                    if self._apply_translations_to_draft(draft, translated):
                        await self._async_refresh_draft(draft)
                        drafts_changed = True
                if drafts_changed:
                    await self.store.async_save_data()
                    self._schedule_stock_check()
                self.async_set_updated_data(self.build_status_summary())

            status.update(
                {
                    "last_finished_at": dt_util.utcnow().isoformat(),
                    "last_translated": len(translated),
                    "last_failed": failed,
                    "last_stopped_reason": stopped_reason,
                    "total_translated": int(status.get("total_translated") or 0)
                    + len(translated),
                    "runs": int(status.get("runs") or 0) + 1,
                }
            )
            if translated or failed:
                _LOGGER.debug(
                    "Translation sweep: %d translated, %d failed (stopped: %s)",
                    len(translated),
                    failed,
                    stopped_reason,
                )
        except asyncio.CancelledError:
            raise
        except Exception as err:
            status["last_error"] = str(err)
            _LOGGER.warning("Background translation sweep failed: %s", err)
        finally:
            status["is_running"] = False
        return dict(status)

    def translation_status(self: CookidooMealplannerCoordinator) -> dict[str, Any]:
        """Return background translation cron status for the Audit tab."""
        return {
            **self._translation_status,
            "interval_minutes": int(TRANSLATION_CRON_INTERVAL.total_seconds() // 60),
            "batch_size": TRANSLATION_CRON_BATCH_SIZE,
            "retry_after_hours": int(TRANSLATION_RETRY_AFTER.total_seconds() // 3600),
            "failed_in_cooldown": len(self._attempted_translate_ids),
            "pending_queue": len(self._pending_translate_ids),
            "translated_count": self.store.translated_count,
        }

    # ------------------------------------------------------------------
    # Ingredient enrichment
    # ------------------------------------------------------------------

    async def _async_enrich_uncached_ingredients_with_llm(
        self: CookidooMealplannerCoordinator, draft: dict[str, Any]
    ) -> None:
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
            return
        resolved = await self.llm.async_normalize_ingredients(
            uncached,
            categories,
            dict(self.store.taste_profile.get("substitutions") or {}),
        )
        if not resolved:
            return
        self.store.ingredient_cache.update(resolved)
        await self.store.async_save_ingredient_cache()
        await self._async_refresh_draft(draft)
