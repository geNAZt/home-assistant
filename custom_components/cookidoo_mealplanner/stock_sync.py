"""Flaschenpost warehouse catalog sync, SKU resolution, and custom pack handling mixin."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .flaschenpost_catalog import (
    FlaschenpostCatalogIndex,
    _compact_alternative,
    async_fetch_warehouse_catalog,
    compact_catalog_product,
    expand_search_queries,
    select_best_flaschenpost_sku,
)
from .normalizer import compute_item_pack_leftover, format_flaschenpost_item

if TYPE_CHECKING:
    from .coordinator import CookidooMealplannerCoordinator

_LOGGER = logging.getLogger(__name__)


def _stage1_prematch(
    items: list[dict[str, Any]],
    ingredient_cache: dict[str, dict[str, Any]],
    catalog_idx: "FlaschenpostCatalogIndex",
) -> tuple[
    dict[int, tuple[Any, list[dict[str, Any]]]],
    list[tuple[int, str, str, Any, Any, Any]],
    set[int],
    set[int],
]:
    """Pure synchronous Stage 1 matching pass (pinned SKU handling + indexed lookup)."""
    resolved: dict[int, tuple[Any, list[dict[str, Any]]]] = {}
    need_live: list[tuple[int, str, str, Any, Any, Any]] = []
    cleared: set[int] = set()
    errored: set[int] = set()

    for idx_num, item in enumerate(items):
        canon = str(item.get("canonical_name") or "").strip()
        product = str(item.get("product") or canon).strip()
        if not (canon or product):
            continue
        category = item.get("category")
        amount = item.get("amount")
        unit = item.get("unit")
        cache_entry = ingredient_cache.get(canon.lower())
        if not isinstance(cache_entry, dict):
            cache_entry = {}

        if bool(cache_entry.get("not_available")):
            cleared.add(idx_num)
            continue

        raw_pinned = cache_entry.get("article_id")
        if raw_pinned is not None and str(raw_pinned).strip() != "":
            try:
                pinned_aid = int(raw_pinned)
            except (TypeError, ValueError):
                pinned_aid = None
            if pinned_aid is not None:
                alts = (
                    catalog_idx.search_products(
                        product or canon,
                        ingredient_name=canon,
                        expected_category=category,
                        amount=amount,
                        unit=unit,
                        only_available=True,
                        strict_culinary=True,
                        limit=5,
                    )
                    if catalog_idx.is_populated
                    else []
                )
                pinned_prod = catalog_idx.get_by_article_id(pinned_aid) or {
                    "article_id": pinned_aid
                }
                resolved[idx_num] = (pinned_prod, alts)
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
            if best is None:
                need_live.append((idx_num, canon, product, category, amount, unit))
        except Exception as err:
            _LOGGER.debug(
                "Local stock check failed for '%s': %s", product or canon, err
            )
            errored.add(idx_num)

    return resolved, need_live, cleared, errored


class FlaschenpostStockMixin:
    """Mixin handling Flaschenpost catalog sync, live SKU resolution, and custom amounts."""

    def _fp_catalog_index(self: CookidooMealplannerCoordinator) -> FlaschenpostCatalogIndex:
        """Return in-memory FlaschenpostCatalogIndex over ha-flaschenpost's catalog."""
        cat = self._fp_catalog or {}
        prods = cat.get("products") or {}
        cache_key = (id(cat), cat.get("synced_at"), len(prods))
        cached = self._fp_index_cache
        if cached is not None and cached[:3] == cache_key:
            return cached[3]
        idx = FlaschenpostCatalogIndex(cat)
        self._fp_index_cache = (*cache_key, idx)
        return idx

    async def _async_fp_catalog_index(self: CookidooMealplannerCoordinator) -> FlaschenpostCatalogIndex:
        """Async variant of `_fp_catalog_index`; builds the index off the event loop on miss."""
        cat = self._fp_catalog or {}
        prods = cat.get("products") or {}
        cache_key = (id(cat), cat.get("synced_at"), len(prods))
        cached = self._fp_index_cache
        if cached is not None and cached[:3] == cache_key:
            return cached[3]
        if prods:
            idx = await self.hass.async_add_executor_job(FlaschenpostCatalogIndex, cat)
        else:
            idx = FlaschenpostCatalogIndex()
        self._fp_index_cache = (*cache_key, idx)
        return idx

    def _flaschenpost_catalog_summary(self: CookidooMealplannerCoordinator) -> dict[str, Any]:
        """Return lightweight metadata about the loaded Flaschenpost warehouse catalog."""
        cat = self._fp_catalog or {}
        return {
            "warehouse_id": cat.get("warehouse_id"),
            "synced_at": cat.get("synced_at"),
            "categories": list(cat.get("categories") or []),
            "subcategories_synced": int(cat.get("subcategories_synced") or 0),
            "product_count": len(cat.get("products") or {}),
            "is_syncing": self.is_syncing_fp_catalog,
        }

    def _schedule_flaschenpost_catalog_sync(
        self: CookidooMealplannerCoordinator, *, force: bool = False
    ) -> None:
        """Schedule non-blocking background load/refresh of Flaschenpost warehouse catalog."""
        if not self.verify_warehouse_stock:
            return
        if self._fp_catalog_task and not self._fp_catalog_task.done():
            return
        self._fp_catalog_task = self._create_background_task(
            self.async_sync_flaschenpost_catalog(force=force, notify=True),
            name="cookidoo_mealplanner_fp_catalog_sync",
        )

    def _out_of_stock_terms(self: CookidooMealplannerCoordinator) -> set[str]:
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

    def _update_slot_availability_warnings(
        self: CookidooMealplannerCoordinator, draft: dict[str, Any] | None
    ) -> None:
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
        self: CookidooMealplannerCoordinator, *, force: bool = False, notify: bool = True
    ) -> dict[str, Any]:
        """Load food-relevant local Flaschenpost warehouse SKUs from `ha-flaschenpost`."""
        async with self._fp_catalog_lock:
            self.is_syncing_fp_catalog = True
            if notify:
                self.async_set_updated_data(self.build_status_summary())
            try:
                catalog_data = await async_fetch_warehouse_catalog(
                    self.hass, force_refresh=force
                )
                if catalog_data is not None:
                    self._fp_catalog = catalog_data
                    self._fp_index_cache = None
                    await self._async_fp_catalog_index()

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

    async def _async_resolve_items(
        self: CookidooMealplannerCoordinator,
        items_payload: list[dict[str, Any]],
        *,
        only_available: bool = True,
    ) -> list[dict[str, Any]] | None:
        """Delegate pack counts, prices, and SKU custom amounts to `flaschenpost.resolve_items`."""
        if not items_payload:
            return None
        try:
            async with asyncio.timeout(10.0):
                resp = await self.hass.services.async_call(
                    "flaschenpost",
                    "resolve_items",
                    {
                        "items": items_payload,
                        "only_available": only_available,
                    },
                    blocking=True,
                    return_response=True,
                )
            return list((resp or {}).get("items") or [])
        except Exception as err:
            _LOGGER.debug("Flaschenpost resolve_items failed: %s", err)
            return None

    async def _async_fetch_product_by_id(
        self: CookidooMealplannerCoordinator, article_id: int
    ) -> dict[str, Any] | None:
        """Hydrate a single SKU via `flaschenpost.get_products`."""
        try:
            async with asyncio.timeout(8.0):
                resp = await self.hass.services.async_call(
                    "flaschenpost",
                    "get_products",
                    {"article_ids": [int(article_id)], "compact": True},
                    blocking=True,
                    return_response=True,
                )
            prods = (resp or {}).get("products") or []
            if prods and isinstance(prods[0], dict):
                return prods[0]
        except Exception as err:
            _LOGGER.debug("Flaschenpost get_products failed for #%s: %s", article_id, err)
        return None

    async def _async_fetch_flaschenpost_categories(
        self: CookidooMealplannerCoordinator,
    ) -> list[str]:
        """Fetch top-level and subcategory names from `flaschenpost.get_categories`."""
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
            return list(dict.fromkeys(cats))
        except Exception as err:
            _LOGGER.debug("Could not fetch flaschenpost categories: %s", err)
            return []

    @staticmethod
    def _merge_resolved_product(
        base_product: dict[str, Any] | None,
        resolved_entry: dict[str, Any],
        *,
        article_id: int | None = None,
    ) -> dict[str, Any]:
        """Merge local catalog SKU metadata with authoritative `flaschenpost.resolve_items` product info."""
        merged = dict(base_product or {})
        prod_raw = resolved_entry.get("product")
        if isinstance(prod_raw, dict):
            merged.update(compact_catalog_product(prod_raw))
            if prod_raw.get("custom_amounts"):
                merged["custom_amounts"] = list(prod_raw["custom_amounts"])
            else:
                merged.pop("custom_amounts", None)
        if article_id is not None:
            merged["article_id"] = int(article_id)
        return merged

    def _apply_sku_to_item(
        self: CookidooMealplannerCoordinator,
        item: dict[str, Any],
        product: dict[str, Any],
        *,
        alternatives: list[dict[str, Any]] | None = None,
        resolved_entry: dict[str, Any],
    ) -> None:
        """Populate exact Flaschenpost SKU, pack plan, and price directly from `flaschenpost.resolve_items`."""
        raw_aid = product.get("article_id")
        aid: int | None = None
        if raw_aid is not None:
            try:
                aid = int(raw_aid)
            except (TypeError, ValueError):
                aid = None

        packs = int(resolved_entry.get("packs") or 1)
        raw_up = resolved_entry.get("unit_price_eur")
        unit_price = (
            float(raw_up)
            if raw_up is not None
            else (float(product["price_eur"]) if product.get("price_eur") is not None else None)
        )
        line_total = (
            resolved_entry.get("line_total_eur")
            if resolved_entry.get("line_total_eur") is not None
            else (round(packs * unit_price, 2) if unit_price is not None else None)
        )
        delivered_display = resolved_entry.get("delivered_amount")
        custom_unit_matched = bool(resolved_entry.get("custom_unit_matched", False))

        item["stock_status"] = "in_stock"
        item["stock_article_id"] = aid
        item["stock_product_name"] = str(product.get("name") or item.get("product") or "")
        item["stock_price_eur"] = unit_price
        item["stock_package_desc"] = product.get("description")
        item["stock_package_weight_g"] = product.get("package_weight_g")
        item["stock_package_volume_ml"] = product.get("package_volume_ml")
        item["stock_piece_count"] = product.get("piece_count") or 1
        item["stock_custom_amounts"] = list(product.get("custom_amounts") or [])
        item["stock_custom_unit_matched"] = custom_unit_matched
        item["stock_packs"] = packs
        item["stock_line_total_eur"] = line_total
        item["stock_delivered_display"] = delivered_display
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
        reserve_pct = float(self.store.taste_profile.get("virtual_pantry_reserve_pct", 20))
        item["expected_leftover"] = compute_item_pack_leftover(
            item, reserve_pct=reserve_pct
        )
        if (
            item.get("pantry_bucket") == "to_buy"
            and not item.get("manual_checked")
            and not item.get("checked")
        ):
            item["checked"] = True

    def _clear_sku_on_item(
        self: CookidooMealplannerCoordinator,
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
        item["stock_piece_count"] = 1
        item["stock_custom_amounts"] = []
        item["stock_custom_unit_matched"] = False
        item["stock_packs"] = 1
        item["stock_line_total_eur"] = None
        item["stock_delivered_display"] = None
        item["stock_image_url"] = None
        item["stock_product_url"] = None
        item["stock_categories"] = []
        item["expected_leftover"] = None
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

    def _schedule_stock_check(self: CookidooMealplannerCoordinator) -> None:
        """Schedule non-blocking Flaschenpost SKU planning & stock verification."""
        if not self.verify_warehouse_stock:
            return
        if self._stock_task and not self._stock_task.done():
            self._stock_task.cancel()
        self._stock_task = self._create_background_task(
            self._async_run_stock_check(),
            name="cookidoo_mealplanner_stock_check",
        )

    async def async_recheck_stock(self: CookidooMealplannerCoordinator) -> dict[str, Any]:
        """Run exact Flaschenpost SKU resolution immediately and return full UI state."""
        prev_task = self._stock_task
        if prev_task and not prev_task.done():
            prev_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await prev_task
        await self._async_run_stock_check()
        return self.get_full_ui_state()

    async def _async_run_stock_check(self: CookidooMealplannerCoordinator) -> None:
        """Resolve exact Flaschenpost SKUs, pack plans, and prices for draft items."""
        async with self._stock_lock:
            draft = self.store.current_week_draft
            if not draft:
                return
            catalog_idx = await self._async_fp_catalog_index()
            if not catalog_idx.is_populated and self._fp_catalog.get("synced_at") is None:
                await self.async_sync_flaschenpost_catalog(force=False, notify=False)
                catalog_idx = await self._async_fp_catalog_index()

            items = [
                *(draft.get("to_buy") or []),
                *(draft.get("pantry_check") or []),
                *(it for it in (draft.get("ignored") or []) if it.get("checked")),
            ]
            if not items:
                return

            loop = asyncio.get_running_loop()
            stage1_cache = dict(self.store.ingredient_cache or {})
            resolved, need_live, cleared_indices, errored_indices = (
                await self.hass.async_add_executor_job(
                    _stage1_prematch, items, stage1_cache, catalog_idx
                )
            )
            for idx in cleared_indices:
                self._clear_sku_on_item(items[idx], not_found=True)
            for idx in errored_indices:
                items[idx]["stock_status"] = "unchecked"

            # Stage 2: Bounded live warehouse fallback only for unfound items
            if need_live:
                live_sem = asyncio.Semaphore(6)
                live_deadline = loop.time() + 25.0
                query_limit = 1 if catalog_idx.is_populated else 2

                async def _live_one(
                    entry_tuple: tuple[int, str, str, Any, Any, Any],
                ) -> None:
                    idx_num, canon, product, category, amount, unit = entry_tuple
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

            # Stage 3.5: Let ha-flaschenpost compute authoritative stock, prices, packs & custom units
            resolved_entries: dict[int, dict[str, Any]] = {}
            if resolved:
                resolve_indices: list[int] = []
                resolve_payload: list[dict[str, Any]] = []
                for idx_num, (best, _ranked) in resolved.items():
                    if best is None or best.get("article_id") is None:
                        continue
                    item = items[idx_num]
                    resolve_indices.append(idx_num)
                    resolve_payload.append(
                        {
                            "article_id": int(best["article_id"]),
                            "amount": float(item.get("amount") or 1.0),
                            "unit": str(item.get("unit") or ""),
                        }
                    )
                res_list = await self._async_resolve_items(resolve_payload, only_available=True)
                if res_list is not None:
                    for pos, res_entry in enumerate(res_list):
                        if not isinstance(res_entry, dict) or pos >= len(resolve_indices):
                            continue
                        idx_num = resolve_indices[pos]
                        best, ranked = resolved[idx_num]
                        if best is None:
                            continue
                        if res_entry.get("status") == "resolved":
                            merged_prod = self._merge_resolved_product(best, res_entry)
                            resolved[idx_num] = (merged_prod, ranked)
                            resolved_entries[idx_num] = res_entry
                        else:
                            resolved[idx_num] = (None, ranked)

            # Stage 4: Apply resolved SKUs / not_found state
            for idx_num, (best, ranked) in resolved.items():
                item = items[idx_num]
                res_entry = resolved_entries.get(idx_num)
                if best is not None and res_entry is not None:
                    self._apply_sku_to_item(
                        item,
                        best,
                        alternatives=ranked,
                        resolved_entry=res_entry,
                    )
                else:
                    self._clear_sku_on_item(item, not_found=True)

            # Marks this week's list as SKU-checked so the card won't auto-trigger again
            draft["stock_checked_at"] = dt_util.utcnow().isoformat()
            self._update_slot_availability_warnings(draft)
            vp_changed, _ = self._sync_auto_virtual_pantry_from_draft(draft)
            if vp_changed:
                self._refresh_subsequent_drafts(str(draft.get("week_start") or ""))
            await self.store.async_save_data()
            self.async_set_updated_data(self.build_status_summary())

    async def async_search_flaschenpost_skus(
        self: CookidooMealplannerCoordinator,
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

        stripped_id = q_clean.lstrip("#").strip()
        if stripped_id.isdigit():
            direct_aid = int(stripped_id)
            direct_prod = catalog_idx.get_by_article_id(direct_aid)
            if direct_prod is None:
                direct_prod = await self._async_fetch_product_by_id(direct_aid)
            if direct_prod is not None:
                comp_direct = compact_catalog_product(direct_prod)
                seen_aids.add(direct_aid)
                results.append(comp_direct)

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

        if q_clean and (not catalog_idx.is_populated or len(results) < 5):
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
                    results.append(comp)
            except Exception as err:
                _LOGGER.debug("Live Flaschenpost SKU search failed for '%s': %s", q_clean, err)

        results.sort(key=lambda r: bool(r.get("is_available", True)), reverse=True)
        top_results = results[:cap]
        if top_results:
            res_list = await self._async_resolve_items(
                [
                    {
                        "article_id": int(r["article_id"]),
                        "amount": float(eff_amount if eff_amount is not None else 1.0),
                        "unit": str(eff_unit or ""),
                    }
                    for r in top_results
                    if r.get("article_id") is not None
                ],
                only_available=False,
            )
            if res_list:
                res_by_aid = {
                    int(e["article_id"]): e
                    for e in res_list
                    if isinstance(e, dict)
                    and e.get("status") == "resolved"
                    and e.get("article_id") is not None
                }
                for r in top_results:
                    aid_val = r.get("article_id")
                    if aid_val is not None and int(aid_val) in res_by_aid:
                        re_entry = res_by_aid[int(aid_val)]
                        r["packs"] = int(re_entry.get("packs") or r.get("packs") or 1)
                        if re_entry.get("unit_price_eur") is not None:
                            r["price_eur"] = float(re_entry["unit_price_eur"])
                        if re_entry.get("line_total_eur") is not None:
                            r["line_total_eur"] = float(re_entry["line_total_eur"])
                        if re_entry.get("delivered_amount"):
                            r["delivered_display"] = re_entry["delivered_amount"]
        return {
            "query": q_clean,
            "results": [_compact_alternative(r) for r in top_results],
            "catalog_count": len(catalog_idx.products),
        }

    async def _async_refresh_sku_via_flaschenpost(
        self: CookidooMealplannerCoordinator, aid: int
    ) -> None:
        """Ask `flaschenpost.resolve_items` to recalculate all draft items pinned/matched to `aid`."""
        drafts: list[dict[str, Any]] = []
        if self.store.current_week_draft:
            drafts.append(self.store.current_week_draft)
        for d in (self.store.week_drafts or {}).values():
            if isinstance(d, dict) and d not in drafts:
                drafts.append(d)

        matching_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for d in drafts:
            for bucket in ("to_buy", "pantry_check", "ignored"):
                for item in d.get(bucket) or []:
                    if item.get("stock_article_id") == aid:
                        matching_pairs.append((d, item))

        if matching_pairs:
            res_list = await self._async_resolve_items(
                [
                    {
                        "article_id": aid,
                        "amount": float(it.get("amount") or 1.0),
                        "unit": str(it.get("unit") or ""),
                    }
                    for _, it in matching_pairs
                ],
                only_available=False,
            )
            if res_list:
                cat_prod = self._fp_catalog_index().get_by_article_id(aid) or {}
                touched_drafts: list[dict[str, Any]] = []
                for (parent_draft, it), re_entry in zip(matching_pairs, res_list):
                    if not isinstance(re_entry, dict) or re_entry.get("status") != "resolved":
                        continue
                    merged_prod = self._merge_resolved_product(
                        cat_prod, re_entry, article_id=aid
                    )
                    self._apply_sku_to_item(it, merged_prod, resolved_entry=re_entry)
                    if parent_draft not in touched_drafts:
                        touched_drafts.append(parent_draft)
                for td in touched_drafts:
                    vp_changed, _ = self._sync_auto_virtual_pantry_from_draft(td)
                    if vp_changed:
                        self._refresh_subsequent_drafts(str(td.get("week_start") or ""))

        await self.store.async_save_data()
        self.async_set_updated_data(self.build_status_summary())

    async def async_set_sku_custom_amount(
        self: CookidooMealplannerCoordinator,
        *,
        article_id: int,
        amount: float,
        unit: str = "Stück",
        product_name: str | None = None,
    ) -> dict[str, Any]:
        """Delegate custom pack content to `flaschenpost.set_sku_custom_amount` and refresh via `resolve_items`."""
        aid = int(article_id)
        amt = float(amount)
        unit_clean = str(unit or "Stück").strip() or "Stück"
        if amt <= 0:
            raise HomeAssistantError("Menge pro Packung muss größer als 0 sein.")
        payload: dict[str, Any] = {"article_id": aid, "amount": amt, "unit": unit_clean}
        if product_name and str(product_name).strip():
            payload["product_name"] = str(product_name).strip()
        resp = await self.hass.services.async_call(
            "flaschenpost", "set_sku_custom_amount", payload, blocking=True, return_response=True
        )
        await self._async_refresh_sku_via_flaschenpost(aid)
        return {
            "entry": (resp or {}).get("entry") if isinstance(resp, dict) else None,
            "state": self.get_full_ui_state(),
        }

    async def async_delete_sku_custom_amount(
        self: CookidooMealplannerCoordinator,
        *,
        article_id: int,
        unit: str | None = None,
        entry_id: int | None = None,
    ) -> dict[str, Any]:
        """Delegate custom pack deletion to `flaschenpost.delete_sku_custom_amount` and refresh via `resolve_items`."""
        aid = int(article_id)
        payload: dict[str, Any] = {"article_id": aid}
        if entry_id is not None:
            payload["id"] = int(entry_id)
        if unit and str(unit).strip():
            payload["unit"] = str(unit).strip()
        await self.hass.services.async_call(
            "flaschenpost", "delete_sku_custom_amount", payload, blocking=True, return_response=True
        )
        await self._async_refresh_sku_via_flaschenpost(aid)
        return {"deleted": True, "state": self.get_full_ui_state()}
