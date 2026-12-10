"""Background LLM translation and ingredient enrichment mixin."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from .llm_helper import recipe_needs_translation
from .planner import _slot_recipe_summary, _suggestion_preview

if TYPE_CHECKING:
    from .coordinator import CookidooMealplannerCoordinator

_LOGGER = logging.getLogger(__name__)


class TranslationLlmMixin:
    """Mixin handling non-German recipe translation and LLM ingredient categorization."""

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
        self: CookidooMealplannerCoordinator,
        draft: dict[str, Any],
        *,
        refresh_and_save: bool = True,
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
                    updated_sugs.append(_suggestion_preview(tr))
                    sug_changed = True
                else:
                    updated_sugs.append(sug)
            if sug_changed:
                slot["suggestions"] = updated_sugs
                changed = True

        if changed and refresh_and_save:
            self._refresh_draft(draft)
            await self._async_enrich_uncached_ingredients_with_llm(draft)
            await self.store.async_save_data()
        return changed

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
            if rid_s and rid_s not in self._attempted_translate_ids:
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
        self._refresh_draft(draft)
