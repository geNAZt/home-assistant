"""Unit tests for v1.4.0 Flaschenpost catalog sync, strict SKU resolution, pack planning, and interactive SKU picker."""

from __future__ import annotations

import asyncio
import math
from copy import deepcopy
from datetime import date, datetime, timezone
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

from tests import load_component_modules

PACKAGE_NAME = "cookidoo_mealplanner"
PACKAGE_DIR = Path(__file__).resolve().parent.parent


def _ensure_stubs() -> None:
    """Install minimal Home Assistant, aiohttp, and cookidoo_api stubs if absent."""
    from tests.test_features_v12 import _ensure_ha_storage_stubs

    _ensure_ha_storage_stubs()


def _load_mod(name: str, filename: str) -> types.ModuleType:
    full_name = f"{PACKAGE_NAME}.{name}"
    if full_name in sys.modules:
        return sys.modules[full_name]
    _ensure_stubs()
    spec = importlib.util.spec_from_file_location(full_name, PACKAGE_DIR / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = mod
    spec.loader.exec_module(mod)
    return mod


const, normalizer, planner = load_component_modules()
fp_catalog = _load_mod("flaschenpost_catalog", "flaschenpost_catalog.py")
llm_helper = _load_mod("llm_helper", "llm_helper.py")
store_mod = _load_mod("store", "store.py")
catalog_search = _load_mod("catalog_search", "catalog_search.py")
_load_mod("cookidoo_client", "cookidoo_client.py")
coordinator_mod = _load_mod("coordinator", "coordinator.py")


def _sample_catalog_products() -> dict[str, dict]:
    """Return realistic German Flaschenpost warehouse catalog products including false-positive traps."""
    prods = [
        # Traps for Sojasprossen
        {
            "article_id": 1001,
            "name": "Alpro Soja Pudding Vanille",
            "description": "4 × 125 g Becher",
            "categories": ["Joghurt & Desserts", "Vegane Desserts"],
            "is_available": True,
            "price_eur": 2.49,
            "package_weight_g": 500.0,
        },
        {
            "article_id": 1002,
            "name": "Taifun Tofu Natur",
            "description": "200 g Packung",
            "categories": ["Kühlregal", "Tofu & Fleischalternativen"],
            "is_available": True,
            "price_eur": 2.29,
            "package_weight_g": 200.0,
        },
        # True culinary match for Sojasprossen via synonym
        {
            "article_id": 2001,
            "name": "Frische Mungobohnensprossen",
            "description": "125 g Schale",
            "categories": ["Obst & Gemüse", "Salat & Kräuter", "Sprossen"],
            "is_available": True,
            "price_eur": 1.49,
            "package_weight_g": 125.0,
        },
        # Trap vs True match for Hähnchenbrustfilet
        {
            "article_id": 1003,
            "name": "Gutfried Hähnchenbrust Aufschnitt",
            "description": "100 g Packung",
            "categories": ["Wurst & Aufschnitt"],
            "is_available": True,
            "price_eur": 1.99,
            "package_weight_g": 100.0,
        },
        {
            "article_id": 1004,
            "name": "Hähnchenbrust-Fertiggericht mit Reis",
            "description": "400 g Schale",
            "categories": ["Fertiggerichte"],
            "is_available": True,
            "price_eur": 4.99,
            "package_weight_g": 400.0,
        },
        {
            "article_id": 2002,
            "name": "Wiesenhof Frisches Hähnchenbrustfilet",
            "description": "400 g Packung",
            "categories": ["Fleisch & Fisch", "Geflügel"],
            "is_available": True,
            "price_eur": 5.49,
            "package_weight_g": 400.0,
        },
        # Trap vs True match for Zimt
        {
            "article_id": 1005,
            "name": "Müller Milchreis Zimt",
            "description": "200 g Becher",
            "categories": ["Joghurt & Desserts"],
            "is_available": True,
            "price_eur": 0.99,
            "package_weight_g": 200.0,
        },
        {
            "article_id": 1006,
            "name": "Frische Zimtschnecken",
            "description": "2 Stück",
            "categories": ["Backwaren", "Süßgebäck"],
            "is_available": True,
            "price_eur": 2.49,
            "package_weight_g": 180.0,
        },
        {
            "article_id": 2003,
            "name": "Ostmann Ceylon Zimt gemahlen",
            "description": "40 g Dose",
            "categories": ["Kochen & Vorrat", "Gewürze"],
            "is_available": True,
            "price_eur": 2.19,
            "package_weight_g": 40.0,
        },
        # Traps for exotic spices NOT stocked (should return None)
        {
            "article_id": 1007,
            "name": "Fritz-Limo Honigmelone Limette",
            "description": "330 ml Flasche",
            "categories": ["Getränke", "Limonaden"],
            "is_available": True,
            "price_eur": 1.39,
            "package_volume_ml": 330.0,
        },
        {
            "article_id": 1008,
            "name": "Lindt Schokolade Limette",
            "description": "100 g Tafel",
            "categories": ["Süßigkeiten & Snacks", "Schokolade"],
            "is_available": True,
            "price_eur": 2.79,
            "package_weight_g": 100.0,
        },
        {
            "article_id": 1009,
            "name": "Fleur de Sel Meersalz",
            "description": "125 g Dose",
            "categories": ["Kochen & Vorrat", "Gewürze"],
            "is_available": True,
            "price_eur": 3.49,
            "package_weight_g": 125.0,
        },
        {
            "article_id": 1010,
            "name": "Ostmann Cayennepfeffer gemahlen",
            "description": "35 g Streuer",
            "categories": ["Kochen & Vorrat", "Gewürze"],
            "is_available": True,
            "price_eur": 2.29,
            "package_weight_g": 35.0,
        },
        # Multi-pack & tier discount test item: Zucchini 250g/Stück
        {
            "article_id": 2004,
            "name": "Bio Zucchini",
            "description": "200 g Stück",
            "categories": ["Obst & Gemüse", "Gemüse"],
            "is_available": True,
            "price_eur": 1.20,
            "package_weight_g": 200.0,
            "price_tiers": [{"min_quantity": 3, "unit_price_eur": 0.90}],
        },
    ]
    return {str(p["article_id"]): fp_catalog.compact_catalog_product(p) for p in prods}


class _StrictHassData(dict):
    """Dict stub asserting cookidoo_mealplanner NEVER accesses hass.data['flaschenpost']."""

    def get(self, key, default=None):
        if key == "flaschenpost":
            raise AssertionError("Forbidden internal access to hass.data['flaschenpost']!")
        return super().get(key, default)

    def __getitem__(self, key):
        if key == "flaschenpost":
            raise AssertionError("Forbidden internal access to hass.data['flaschenpost']!")
        return super().__getitem__(key)

    def __contains__(self, key):
        if key == "flaschenpost":
            raise AssertionError("Forbidden internal access to hass.data['flaschenpost']!")
        return super().__contains__(key)


class _FakeFpHass:
    """Minimal Hass stub supporting official `flaschenpost.*` services only (zero internal access)."""

    def __init__(
        self,
        *,
        live_search_results: list[dict] | None = None,
        catalog_products: list[dict] | None = None,
        categories_tree: list[dict] | None = None,
        warehouse_id: int | None = 77,
        custom_amounts: list[dict] | None = None,
        enable_get_catalog: bool = True,
        extra_services: dict | None = None,
    ) -> None:
        self.tasks: list[asyncio.Task] = []
        self._cron_registrations: list[dict] = []
        self._cron_unsubs: list = []
        self.data: dict = _StrictHassData()
        self.service_calls: list[tuple[str, str, dict]] = []
        self._live_results = list(live_search_results or [])
        self._catalog_products = [dict(p) for p in (catalog_products or [])]
        self._categories_tree = list(categories_tree or [])
        self._warehouse_id = warehouse_id
        self._custom_amounts: list[dict] = [dict(c) for c in (custom_amounts or [])]
        self._next_custom_id = 1
        self._extra_services = dict(extra_services or {})

        supported = {
            "search_products",
            "get_categories",
            "get_products",
            "resolve_items",
            "get_sku_custom_amounts",
            "set_sku_custom_amount",
            "delete_sku_custom_amount",
            "save_shopping_list",
            "add_shopping_lists_to_cart",
        }
        if enable_get_catalog:
            supported.add("get_catalog")
        self._supported_fp_services = supported

        def _enrich_product(prod: dict) -> dict:
            out = dict(prod)
            aid = out.get("article_id")
            if aid is not None:
                cas = [dict(c) for c in self._custom_amounts if int(c["article_id"]) == int(aid)]
                if cas:
                    out["custom_amounts"] = cas
                    for c in cas:
                        if c.get("unit_normalized") == "unit" and float(c.get("amount") or 0) > 0:
                            amt = float(c["amount"])
                            out["piece_count"] = int(amt) if amt.is_integer() else round(amt, 4)
                            break
            return out

        def _find_product(aid: int) -> dict | None:
            for pool in (self._catalog_products, self._live_results):
                for p in pool:
                    if p.get("article_id") == aid:
                        return _enrich_product(p)
            return None

        async def _async_call(domain, service, data, blocking=True, return_response=False):
            self.service_calls.append((domain, service, dict(data)))
            if domain == "flaschenpost" and service in self._extra_services:
                res = self._extra_services[service](data)
                if asyncio.iscoroutine(res):
                    return await res
                return res
            if domain == "flaschenpost" and service == "get_catalog":
                cats = [str(c).lower() for c in (data.get("categories") or [])]
                excl = {str(s).lower() for s in (data.get("exclude_subcategories") or [])}
                prods = []
                for p in self._catalog_products:
                    p_cats = [str(c).lower() for c in (p.get("categories") or [])]
                    if cats and not (p_cats and p_cats[0] in cats):
                        continue
                    if any(c in excl for c in p_cats):
                        continue
                    prods.append(_enrich_product(p))
                return {
                    "warehouse_id": self._warehouse_id,
                    "synced_at": datetime.now(timezone.utc).isoformat(),
                    "categories": [
                        {"name": c.get("name")} for c in self._categories_tree if c.get("name")
                    ],
                    "subcategories_synced": len(self._categories_tree),
                    "products": prods,
                }
            if domain == "flaschenpost" and service == "search_products":
                q = str(data.get("query") or "").lower()
                cat = str(data.get("category") or "")
                if cat:
                    cat_parts = [c.strip().lower() for c in cat.split("::") if c.strip()]
                    hits = []
                    for p in self._catalog_products + self._live_results:
                        p_cats = [str(c).lower() for c in (p.get("categories") or [])]
                        if all(cp in p_cats for cp in cat_parts):
                            hits.append(_enrich_product(p))
                    return {"results": hits}
                return {"results": [_enrich_product(p) for p in self._live_results if not q or True]}
            if domain == "flaschenpost" and service == "get_categories":
                return {"categories": list(self._categories_tree)}
            if domain == "flaschenpost" and service == "get_products":
                aids = [int(a) for a in (data.get("article_ids") or [])]
                found = [p for aid in aids if (p := _find_product(aid)) is not None]
                return {"products": found}
            if domain == "flaschenpost" and service == "get_sku_custom_amounts":
                aid_filter = data.get("article_id")
                rows = [
                    dict(c)
                    for c in self._custom_amounts
                    if aid_filter is None or int(c["article_id"]) == int(aid_filter)
                ]
                return {"custom_amounts": rows}
            if domain == "flaschenpost" and service == "set_sku_custom_amount":
                aid = int(data["article_id"])
                unit = str(data.get("unit") or "Stück").strip()
                u_low = unit.lower()
                u_norm = (
                    "unit" if u_low in ("stück", "stueck", "stk", "count", "unit")
                    else "weight_g" if u_low == "g"
                    else "volume_ml" if u_low == "ml"
                    else f"custom:{u_low}"
                )
                entry = {
                    "id": self._next_custom_id,
                    "article_id": aid,
                    "unit": unit,
                    "unit_normalized": u_norm,
                    "amount": float(data["amount"]),
                    "product_name": data.get("product_name"),
                }
                self._next_custom_id += 1
                self._custom_amounts = [
                    c for c in self._custom_amounts
                    if not (int(c["article_id"]) == aid and c["unit_normalized"] == u_norm)
                ]
                self._custom_amounts.append(entry)
                return {"entry": dict(entry), "custom_units": []}
            if domain == "flaschenpost" and service == "delete_sku_custom_amount":
                aid = int(data["article_id"])
                eid = data.get("id")
                u = str(data.get("unit") or "").strip().lower()
                if eid is not None:
                    self._custom_amounts = [
                        c for c in self._custom_amounts
                        if not (int(c["article_id"]) == aid and c.get("id") == int(eid))
                    ]
                elif u:
                    self._custom_amounts = [
                        c for c in self._custom_amounts
                        if not (
                            int(c["article_id"]) == aid
                            and (str(c.get("unit") or "").lower() == u or str(c.get("unit_normalized") or "").lower() == u)
                        )
                    ]
                else:
                    self._custom_amounts = [
                        c for c in self._custom_amounts if int(c["article_id"]) != aid
                    ]
                return {"deleted": True}
            if domain == "flaschenpost" and service == "resolve_items":
                out_items = []
                for req in data.get("items") or []:
                    aid = req.get("article_id")
                    prod = _find_product(int(aid)) if aid is not None else None
                    if prod is None:
                        out_items.append({"status": "unresolved"})
                        continue
                    amt = float(req.get("amount") or 1.0)
                    u_low = str(req.get("unit") or "").strip().lower()
                    u_norm = (
                        "unit" if u_low in ("", "stück", "stueck", "stk", "count", "unit")
                        else "weight_g" if u_low == "g"
                        else "volume_ml" if u_low == "ml"
                        else f"custom:{u_low}"
                    )
                    matched_ca = None
                    for ca in prod.get("custom_amounts") or []:
                        if ca.get("unit_normalized") == u_norm or str(ca.get("unit") or "").lower() == u_low:
                            matched_ca = ca
                            break
                    if matched_ca and float(matched_ca.get("amount") or 0) > 0:
                        per_pack = float(matched_ca["amount"])
                        packs = max(1, math.ceil(amt / per_pack - 1e-9))
                        unit_price = float(prod.get("price_eur") or 0.0)
                        line_total = round(packs * unit_price, 2)
                        desc = str(prod.get("description") or "").strip()
                        tot_custom = packs * per_pack
                        tot_str = str(int(tot_custom)) if tot_custom.is_integer() else str(round(tot_custom, 2))
                        c_unit = str(matched_ca.get("unit") or req.get("unit") or "Stück")
                        delivered = f"{packs} × {desc} ({tot_str} {c_unit})" if desc else f"{packs} × {tot_str} {c_unit}"
                        custom_matched = True
                    else:
                        pkg_w = prod.get("package_weight_g")
                        pkg_v = prod.get("package_volume_ml")
                        if u_low == "g" and pkg_w and float(pkg_w) > 0:
                            packs = max(1, math.ceil(amt / float(pkg_w) - 1e-9))
                        elif u_low == "ml" and pkg_v and float(pkg_v) > 0:
                            packs = max(1, math.ceil(amt / float(pkg_v) - 1e-9))
                        elif u_low in ("stk", "stück", "stueck", "count", "") and amt > 0:
                            packs = max(1, math.ceil(amt - 1e-9))
                        else:
                            packs = 1
                        reg_price = float(prod.get("price_eur") or 0.0)
                        unit_price = reg_price
                        line_total = round(packs * reg_price, 2)
                        for tier in prod.get("price_tiers") or []:
                            min_q = int(tier.get("min_quantity") or 0)
                            t_up = float(tier.get("unit_price_eur") or 0)
                            if min_q > 1 and t_up > 0:
                                q_eff = max(packs, min_q)
                                q_tot = round(q_eff * t_up, 2)
                                if q_tot < line_total or packs >= min_q:
                                    packs = q_eff
                                    unit_price = t_up
                                    line_total = q_tot
                        desc = str(prod.get("description") or "1 Stk.").strip()
                        delivered = f"{packs} × {desc}"
                        custom_matched = False
                    out_items.append(
                        {
                            "status": "resolved",
                            "article_id": prod["article_id"],
                            "packs": packs,
                            "unit_price_eur": unit_price,
                            "line_total_eur": line_total,
                            "delivered_amount": delivered,
                            "custom_unit_matched": custom_matched,
                            "product": prod,
                        }
                    )
                return {"items": out_items}
            return {}

        self.services = types.SimpleNamespace(
            has_service=lambda dom, srv: (
                dom == "flaschenpost" and srv in self._supported_fp_services
            ),
            async_call=_async_call,
        )

    def async_create_task(self, coro, name: str | None = None):
        task = asyncio.create_task(coro)
        self.tasks.append(task)
        return task


class TestFlaschenpostSku(unittest.TestCase):
    """Comprehensive tests for Flaschenpost SKU resolution, catalog sync, planner, and coordinator."""

    def test_false_positive_rejections_and_synonym_resolution(self) -> None:
        idx = fp_catalog.FlaschenpostCatalogIndex(
            {
                "warehouse_id": 42,
                "synced_at": datetime.now(timezone.utc).isoformat(),
                "products": _sample_catalog_products(),
            }
        )
        self.assertTrue(idx.is_populated)

        # 1. Sojasprossen resolves to Mungobohnensprossen (#2001), NEVER Pudding (#1001) or Tofu (#1002)
        best_soja, _ = idx.resolve_ingredient("Sojasprossen", amount=125, unit="g")
        self.assertIsNotNone(best_soja)
        assert best_soja is not None
        self.assertEqual(best_soja["article_id"], 2001)

        # 2. Hähnchenbrustfilet picks fresh poultry (#2002), NEVER Aufschnitt (#1003) or Fertiggericht (#1004)
        best_chicken, _ = idx.resolve_ingredient("Hähnchenbrustfilet", amount=400, unit="g")
        self.assertIsNotNone(best_chicken)
        assert best_chicken is not None
        self.assertEqual(best_chicken["article_id"], 2002)

        # 3. Zimt picks Spice (#2003), NEVER Milchreis (#1005) or Zimtschnecken (#1006)
        best_zimt, _ = idx.resolve_ingredient("Zimt", amount=5, unit="g")
        self.assertIsNotNone(best_zimt)
        assert best_zimt is not None
        self.assertEqual(best_zimt["article_id"], 2003)

        # 4. Kaffir-Limettenblätter rejects Limettenlimonade (#1007) & Schokolade (#1008) -> None
        best_kaffir, ranked_kaffir = idx.resolve_ingredient("Kaffir-Limettenblätter", amount=2, unit="stk")
        self.assertIsNone(best_kaffir)
        self.assertEqual(ranked_kaffir, [])

        # 5. Szechuanpfeffer rejects Fleur de Sel (#1009) & Cayennepfeffer (#1010) -> None
        best_szechuan, ranked_szechuan = idx.resolve_ingredient("Szechuanpfeffer", amount=5, unit="g")
        self.assertIsNone(best_szechuan)
        self.assertEqual(ranked_szechuan, [])

        # 6. Synonym query expansion includes Mungobohnensprossen
        queries = fp_catalog.expand_search_queries("Sojasprossen")
        self.assertIn("Mungobohnensprossen", queries)

    def test_normalizer_article_id_and_not_available_aggregation(self) -> None:
        # Trailing #<article_id> format matches flaschenpost/shopping_list.py expectation
        formatted = normalizer.format_flaschenpost_item(
            125.0, "g", "Obst & Gemüse", "Mungobohnensprossen", article_id=2001
        )
        self.assertTrue(formatted.endswith(" #2001"))
        self.assertEqual(normalizer.format_flaschenpost_item(2, "stk", "Gemüse", "Zucchini", article_id=2004), "2 Gemüse::Zucchini #2004")

        # Aggregating a recipe where ingredient_cache marks 'kaffir-limettenblätter' as not_available=True
        # and 'zucchini' as pinned article_id=2004
        slots = [
            {
                "day_key": "mon",
                "day_label": "Montag",
                "portions_override": 2,
                "recipe": {
                    "recipe_id": "r_thai",
                    "title": "Thai-Pfanne",
                    "portions": 2,
                    "ingredients": [
                        {"name": "Zucchini", "description": "500 g"},
                        {"name": "Kaffir-Limettenblätter", "description": "2 Stück"},
                    ],
                },
            }
        ]
        cache = {
            "zucchini": {
                "category": "Obst & Gemüse",
                "product": "Bio Zucchini",
                "article_id": 2004,
                "stock_product_name": "Bio Zucchini",
                "price_eur": 1.20,
                "package_desc": "200 g Stück",
            },
            "kaffir-limettenblätter": {
                "not_available": True,
            },
        }
        agg = normalizer.aggregate_week_ingredients(
            slots,
            pantry_config={"always_ignore": [], "check_at_home": []},
            taste_profile={"substitutions": {}, "default_portions": 2},
            ingredient_cache=cache,
        )
        by_key = {it["canonical_name"]: it for it in agg["to_buy"]}
        self.assertIn("Zucchini", by_key)
        self.assertIn("Kaffir-Limettenblätter", by_key)

        z_item = by_key["Zucchini"]
        self.assertEqual(z_item["stock_article_id"], 2004)
        self.assertTrue(z_item["flaschenpost_item"].endswith(" #2004"))
        self.assertTrue(z_item["checked"])

        k_item = by_key["Kaffir-Limettenblätter"]
        self.assertEqual(k_item["stock_status"], "not_found")
        self.assertFalse(k_item["checked"])

    def test_planner_catalog_availability_penalty_and_warnings(self) -> None:
        idx = fp_catalog.FlaschenpostCatalogIndex(
            {
                "warehouse_id": 42,
                "synced_at": datetime.now(timezone.utc).isoformat(),
                "products": _sample_catalog_products(),
            }
        )
        pantry = deepcopy(const.DEFAULT_PANTRY_CONFIG)

        rec_available = {
            "recipe_id": "r_avail",
            "title": "Hähnchen mit Zucchini",
            "rating": 4.6,
            "rating_count": 40,
            "active_time_min": 20,
            "categories": ["Geflügel"],
            "ingredients": [
                {"name": "Hähnchenbrustfilet", "description": "400 g"},
                {"name": "Zucchini", "description": "200 g"},
            ],
        }
        rec_missing = {
            "recipe_id": "r_missing",
            "title": "Asiatisches Spezialgericht",
            "rating": 4.6,
            "rating_count": 40,
            "active_time_min": 20,
            "categories": ["Geflügel"],
            "ingredients": [
                {"name": "Hähnchenbrustfilet", "description": "400 g"},
                {"name": "Kaffir-Limettenblätter", "description": "2 Stück"},
                {"name": "Szechuanpfeffer", "description": "5 g"},
            ],
        }

        unavail, pct = idx.check_recipe_availability(
            rec_missing,
            taste_profile=const.DEFAULT_TASTE_PROFILE,
            pantry_config=pantry,
        )
        self.assertEqual(unavail, ["Kaffir-Limettenblätter", "Szechuanpfeffer"])
        self.assertLess(pct or 100, 50)

        # With out_of_stock_penalty_weight=0 -> no penalty difference
        prof_zero = {**deepcopy(const.DEFAULT_TASTE_PROFILE), "out_of_stock_penalty_weight": 0, "tag_weight": 0}
        s_avail_0 = planner.score_recipe_for_slot(
            rec_available, "mon", prof_zero, [], pantry, set(), {}, flaschenpost_catalog_index=idx
        )
        s_miss_0 = planner.score_recipe_for_slot(
            rec_missing, "mon", prof_zero, [], pantry, set(), {}, flaschenpost_catalog_index=idx
        )
        self.assertEqual(s_avail_0, s_miss_0)

        # With out_of_stock_penalty_weight=50 -> available recipe wins clearly
        prof_50 = {**prof_zero, "out_of_stock_penalty_weight": 50}
        s_avail_50 = planner.score_recipe_for_slot(
            rec_available, "mon", prof_50, [], pantry, set(), {}, flaschenpost_catalog_index=idx
        )
        s_miss_50 = planner.score_recipe_for_slot(
            rec_missing, "mon", prof_50, [], pantry, set(), {}, flaschenpost_catalog_index=idx
        )
        self.assertGreater(s_avail_50, s_miss_50)

        # refresh_draft_metadata populates slot unavailable_ingredients
        draft = {
            "week_start": "2026-12-14",
            "slots": [
                {
                    "day_key": "mon",
                    "day_label": "Montag",
                    "recipe": planner._slot_recipe_summary(rec_missing),
                    "portions_override": 2,
                    "suggestions": [],
                    "alternatives_queue": [],
                }
            ],
        }
        planner.refresh_draft_metadata(
            draft,
            {"r_missing": rec_missing},
            prof_50,
            pantry,
            [],
            flaschenpost_catalog_index=idx,
        )
        self.assertEqual(
            draft["slots"][0]["unavailable_ingredients"],
            ["Kaffir-Limettenblätter", "Szechuanpfeffer"],
        )

    def test_coordinator_catalog_sync_stock_check_llm_and_sku_picker(self) -> None:
        async def _run() -> None:
            # 1. Mock Flaschenpost client tree (Food + Pet/Drogerie non-food skipped)
            tree = [
                {
                    "name": "Obst & Gemüse",
                    "subcategories": [
                        {"name": "Gemüse", "external_id": "veg"},
                        {"name": "Salat & Kräuter", "external_id": "salad"},
                    ],
                },
                {
                    "name": "Tierbedarf",
                    "subcategories": [{"name": "Hundefutter", "external_id": "dog"}],
                },
            ]
            catalog_products = [
                {
                    "article_id": 2004,
                    "name": "Bio Zucchini",
                    "description": "200 g Stück",
                    "categories": ["Obst & Gemüse", "Gemüse"],
                    "is_available": True,
                    "price_eur": 1.20,
                    "package_weight_g": 200.0,
                    "price_tiers": [{"min_quantity": 3, "unit_price_eur": 0.90}],
                },
                {
                    "article_id": 2001,
                    "name": "Frische Mungobohnensprossen",
                    "description": "125 g Schale",
                    "categories": ["Obst & Gemüse", "Salat & Kräuter"],
                    "is_available": True,
                    "price_eur": 1.49,
                    "package_weight_g": 125.0,
                },
                {
                    "article_id": 1001,
                    "name": "Alpro Soja Pudding",
                    "description": "500 g",
                    "categories": ["Eier & Molkerei", "Pudding, Grieß & Milchreis"],
                    "is_available": True,
                    "price_eur": 2.49,
                    "package_weight_g": 500.0,
                },
                {
                    "article_id": 9999,
                    "name": "Premium Hundefutter",
                    "description": "800 g Dose",
                    "categories": ["Tierbedarf", "Hundefutter"],
                    "is_available": True,
                    "price_eur": 3.49,
                    "package_weight_g": 800.0,
                },
            ]

            # Live fallback returns two close Curry-Paste candidates so LLM tie-breaker triggers!
            live_fallback_hits = [
                {
                    "article_id": 3001,
                    "name": "Thai Curry Paste Grün",
                    "description": "100 g Glas",
                    "categories": ["Kochen & Vorrat", "Saucen"],
                    "is_available": True,
                    "price_eur": 2.19,
                    "package_weight_g": 100.0,
                },
                {
                    "article_id": 3002,
                    "name": "Thai Curry Paste Rot",
                    "description": "100 g Glas",
                    "categories": ["Kochen & Vorrat", "Saucen"],
                    "is_available": True,
                    "price_eur": 2.19,
                    "package_weight_g": 100.0,
                },
            ]

            hass = _FakeFpHass(
                live_search_results=live_fallback_hits,
                catalog_products=catalog_products,
                categories_tree=tree,
                warehouse_id=77,
            )
            entry = types.SimpleNamespace(
                entry_id="entry_sku_test",
                data={const.CONF_VERIFY_WAREHOUSE_STOCK: True},
                options={},
            )
            st = store_mod.CookidooMealplannerStore(hass, "entry_sku_test")
            await st.async_load()

            recipe = {
                "recipe_id": "r_wok",
                "title": "Asia Wok",
                "portions": 2,
                "rating": 4.8,
                "active_time_min": 20,
                "categories": ["Hauptgerichte"],
                "ingredients": [
                    {"name": "Sojasprossen", "description": "125 g"},
                    {"name": "Zucchini", "description": "500 g"},
                    {"name": "Thai Curry Paste", "description": "50 g"},
                    {"name": "Kaffir-Limettenblätter", "description": "2 Stück"},
                ],
            }
            st.put_cached_detail(recipe)
            draft = {
                "week_start": "2026-12-14",
                "week_label": "KW 51 (14.12.–20.12.)",
                "status": "draft",
                "slots": [
                    {
                        "day_key": "mon",
                        "day_label": "Montag",
                        "day_short": "Mo",
                        "date": "2026-12-14",
                        "recipe": planner._slot_recipe_summary(recipe),
                        "locked": False,
                        "portions_override": 2,
                        "suggestions": [],
                        "alternatives_queue": [],
                    }
                ],
            }
            st.set_week_draft(draft, select=True)

            fake_client = types.SimpleNamespace(
                cookidoo=object(),
                session=object(),
                async_ensure_logged_in=lambda: asyncio.sleep(0),
            )
            llm = llm_helper.LocalLlmHelper(
                hass, base_url="http://localhost:11434/v1", api_key="", model="qwen3"
            )
            llm_tie_calls: list[dict] = []

            async def fake_llm_select_sku(*, ingredient_name, amount_display, candidates):
                llm_tie_calls.append({"ingredient": ingredient_name, "count": len(candidates)})
                return {"article_id": 3002, "reason": "Best Thai paste match"}

            llm.async_select_flaschenpost_sku = fake_llm_select_sku  # type: ignore[method-assign]

            coord = coordinator_mod.CookidooMealplannerCoordinator(
                hass, entry, st, fake_client, llm
            )

            # A. Sync Flaschenpost catalog via flaschenpost.get_catalog (Tierbedarf skipped!)
            summary = await coord.async_sync_flaschenpost_catalog(force=True, notify=False)
            self.assertEqual(summary["warehouse_id"], 77)
            self.assertEqual(summary["product_count"], 3)
            self.assertNotIn("9999", coord._fp_catalog.get("products") or {})
            self.assertTrue(
                any(d == "flaschenpost" and s == "get_catalog" for d, s, _ in hass.service_calls)
            )

            # Refresh draft so metadata is initialized, then run stock check
            planner.refresh_draft_metadata(
                st.current_week_draft,
                st.recipe_pool,
                st.taste_profile,
                st.pantry_config,
                [],
                ingredient_cache=st.ingredient_cache,
                flaschenpost_catalog_index=coord._fp_catalog_index(),
            )

            # B. Run stock check
            self.assertNotIn("stock_checked_at", st.current_week_draft)
            await coord._async_run_stock_check()
            # Card relies on this marker to skip the automatic SKU check on open
            self.assertTrue(st.current_week_draft.get("stock_checked_at"))
            by_name = {it["canonical_name"]: it for it in st.current_week_draft["to_buy"]}

            # Sojasprossen -> #2001 (# not Alpro Soja Pudding!)
            soja = by_name["Sojasprossen"]
            self.assertEqual(soja["stock_status"], "in_stock")
            self.assertEqual(soja["stock_article_id"], 2001)
            self.assertTrue(soja["flaschenpost_item"].endswith(" #2001"))

            # Zucchini -> #2004, 3 packs via tier discount
            zuc = by_name["Zucchini"]
            self.assertEqual(zuc["stock_article_id"], 2004)
            self.assertEqual(zuc["stock_packs"], 3)
            self.assertAlmostEqual(zuc["stock_line_total_eur"], 2.70)

            # Thai Curry Paste -> live fallback + LLM tie-breaker chose #3002
            paste = by_name["Thai Curry Paste"]
            self.assertEqual(paste["stock_article_id"], 3002)
            self.assertGreaterEqual(len(llm_tie_calls), 1)

            # Kaffir-Limettenblätter -> not_found and auto-unchecked
            kaffir = by_name["Kaffir-Limettenblätter"]
            self.assertEqual(kaffir["stock_status"], "not_found")
            self.assertFalse(kaffir["checked"])
            self.assertIn("Kaffir-Limettenblätter", st.current_week_draft["slots"][0]["unavailable_ingredients"])

            # C. Interactive search + pin SKU #3001 onto Thai Curry Paste
            search_res = await coord.async_search_flaschenpost_skus(
                query="Mungobohnensprossen",
                item_key=soja["item_key"],
            )
            self.assertTrue(any(r["article_id"] == 2001 for r in search_res["results"]))

            await coord.async_update_ingredient_mapping(
                item_key=paste["item_key"],
                article_id=3001,
                not_available=False,
            )
            updated_paste = next(
                it for it in st.current_week_draft["to_buy"] if it["item_key"] == paste["item_key"]
            )
            self.assertEqual(updated_paste["stock_article_id"], 3001)
            self.assertTrue(updated_paste["flaschenpost_item"].endswith(" #3001"))
            self.assertEqual(
                st.ingredient_cache[paste["canonical_name"].lower()]["article_id"],
                3001,
            )

            # D. Clear SKU pin & Mark not available
            await coord.async_update_ingredient_mapping(
                item_key=zuc["item_key"],
                not_available=True,
            )
            updated_zuc = next(
                it for it in st.current_week_draft["to_buy"] if it["item_key"] == zuc["item_key"]
            )
            self.assertEqual(updated_zuc["stock_status"], "not_found")
            self.assertFalse(updated_zuc["checked"])
            self.assertTrue(st.ingredient_cache["zucchini"]["not_available"])
            self.assertIn("Zucchini", st.current_week_draft["slots"][0]["unavailable_ingredients"])

            await coord.async_update_ingredient_mapping(
                item_key=zuc["item_key"],
                clear_sku=True,
            )
            self.assertNotIn("article_id", st.ingredient_cache.get("zucchini", {}))
            self.assertNotIn("not_available", st.ingredient_cache.get("zucchini", {}))

            await coord.async_shutdown()

        asyncio.run(_run())


    def test_stock_check_scale_index_cache_and_timeout_bounds(self) -> None:
        async def _run() -> None:
            # Build a 1,600-product synthetic catalog with 10 close brand/variant tie pairs
            products: dict[str, dict] = {}
            tie_bases = [
                ("Tomaten passiert", "Passierte Tomaten"),
                ("Kokosmilch cremig", "Kokosmilch"),
                ("Speisezwiebeln gelb", "Zwiebeln"),
                ("Knoblauch frisch", "Knoblauch"),
                ("Paprika rot", "Paprika"),
                ("Vollmilch frisch", "Vollmilch"),
                ("Schlagsahne", "Schlagsahne"),
                ("Butter irisch", "Butter"),
                ("Olivenöl nativ", "Olivenöl"),
                ("Reis Basmati", "Basmatireis"),
            ]
            aid = 10000
            for label, _canon in tie_bases:
                for brand in ("Marke Alpha", "Marke Beta"):
                    aid += 1
                    products[str(aid)] = fp_catalog.compact_catalog_product(
                        {
                            "article_id": aid,
                            "name": f"{brand} {label}",
                            "description": "500 g Packung",
                            "categories": ["Kochen & Vorrat"],
                            "is_available": True,
                            "price_eur": 1.99,
                            "package_weight_g": 500.0,
                        }
                    )
            for i in range(1580):
                aid += 1
                products[str(aid)] = fp_catalog.compact_catalog_product(
                    {
                        "article_id": aid,
                        "name": f"Sonstiges Artikel Nr {i}",
                        "description": "250 g",
                        "categories": ["Kochen & Vorrat"],
                        "is_available": True,
                        "price_eur": 2.49,
                        "package_weight_g": 250.0,
                    }
                )

            hass = _FakeFpHass(catalog_products=list(products.values()))
            orig_call = hass.services.async_call

            # Make live search time out/fail to simulate stalled external API, while resolve_items works
            async def _stalled_call(domain, service, data, blocking=True, return_response=False):
                if domain == "flaschenpost" and service == "search_products":
                    hass.service_calls.append((domain, service, dict(data)))
                    raise TimeoutError("Simulated ElasticSearch timeout")
                return await orig_call(domain, service, data, blocking=blocking, return_response=return_response)

            hass.services.async_call = _stalled_call  # type: ignore[method-assign]

            entry = types.SimpleNamespace(
                entry_id="entry_scale_test",
                data={const.CONF_VERIFY_WAREHOUSE_STOCK: True},
                options={},
            )
            st = store_mod.CookidooMealplannerStore(hass, "entry_scale_test")
            await st.async_load()

            to_buy = [
                {
                    "item_key": f"k_{idx}",
                    "canonical_name": canon,
                    "product": label,
                    "category": "Kochen & Vorrat",
                    "amount": 500.0,
                    "unit": "g",
                    "display_amount": "500 g",
                    "pantry_bucket": "to_buy",
                    "checked": True,
                }
                for idx, (label, canon) in enumerate(tie_bases)
            ]
            # Add 5 unfound items that trigger live fallback
            for u_idx in range(5):
                to_buy.append(
                    {
                        "item_key": f"missing_{u_idx}",
                        "canonical_name": f"Exotische Zutat {u_idx}",
                        "product": f"Exotische Zutat {u_idx}",
                        "category": "Kochen & Vorrat",
                        "amount": 100.0,
                        "unit": "g",
                        "display_amount": "100 g",
                        "pantry_bucket": "to_buy",
                        "checked": True,
                    }
                )

            st.set_week_draft(
                {
                    "week_start": "2026-12-14",
                    "week_label": "KW 51 (14.12.–20.12.)",
                    "status": "draft",
                    "slots": [],
                    "to_buy": to_buy,
                    "pantry_check": [],
                    "ignored": [],
                },
                select=True,
            )

            fake_client = types.SimpleNamespace(
                cookidoo=object(),
                session=object(),
                async_ensure_logged_in=lambda: asyncio.sleep(0),
            )
            llm = llm_helper.LocalLlmHelper(
                hass, base_url="http://localhost:11434/v1", api_key="", model="qwen3"
            )
            llm_calls = 0

            async def _slow_timeout_llm(*, ingredient_name, amount_display, candidates):
                nonlocal llm_calls
                llm_calls += 1
                raise TimeoutError("Simulated LLM timeout")

            llm.async_select_flaschenpost_sku = _slow_timeout_llm  # type: ignore[method-assign]

            coord = coordinator_mod.CookidooMealplannerCoordinator(
                hass, entry, st, fake_client, llm
            )
            coord._fp_catalog = {
                "warehouse_id": 77,
                "synced_at": datetime.now(timezone.utc).isoformat(),
                "products": products,
            }

            # Index caching check: repeated calls reuse the exact same FlaschenpostCatalogIndex instance
            idx1 = coord._fp_catalog_index()
            idx2 = coord._fp_catalog_index()
            self.assertIs(idx1, idx2)

            # Simulate background _stock_task running while async_recheck_stock cancels it cleanly
            coord._stock_task = asyncio.create_task(asyncio.sleep(10))
            t0 = asyncio.get_running_loop().time()
            await coord.async_recheck_stock()
            elapsed = asyncio.get_running_loop().time() - t0

            # Fast completion even under 1,600 SKUs + failing live search + failing LLM
            self.assertLess(elapsed, 2.0)
            # LLM tie-breaker must be capped (at most 4 calls even with 10 close ties)
            self.assertLessEqual(llm_calls, 4)
            # Catalog populated -> at most 1 live search per unfound item (<=5) + 1 batch resolve_items
            live_search_calls = [c for c in hass.service_calls if c[1] == "search_products"]
            self.assertLessEqual(len(live_search_calls), 5)
            self.assertLessEqual(len(hass.service_calls), 7)
            # Despite LLM timeout, deterministic top SKU still wins for matched items!
            matched_item = next(
                it for it in st.current_week_draft["to_buy"] if it["item_key"] == "k_0"
            )
            self.assertEqual(matched_item["stock_status"], "in_stock")
            self.assertIsNotNone(matched_item["stock_article_id"])

            await coord.async_shutdown()

        asyncio.run(_run())

    def test_planner_branch_and_bound_parity_and_scale_cpu(self) -> None:
        """Verify exact parity between branch-and-bound top-K ranking and brute-force scoring, plus <1s scale."""
        raw_prods = dict(_sample_catalog_products())
        for i in range(1500):
            aid = 5000 + i
            mod = i % 3
            raw_prods[str(aid)] = fp_catalog.compact_catalog_product(
                {
                    "article_id": aid,
                    "name": (
                        f"Wiesenhof Frisches Hähnchenbrustfilet {i}"
                        if mod == 0
                        else (f"Bio Zucchini {i}" if mod == 1 else f"Frische Mungobohnensprossen {i}")
                    ),
                    "description": "400 g Packung",
                    "categories": [
                        "Fleisch & Fisch" if mod == 0 else "Obst & Gemüse"
                    ],
                    "is_available": (i % 5 != 0),
                    "price_eur": 2.49,
                    "package_weight_g": 400.0,
                }
            )
        idx = fp_catalog.FlaschenpostCatalogIndex(
            {"warehouse_id": 7, "synced_at": datetime.now(timezone.utc).isoformat(), "products": raw_prods}
        )

        pool = {}
        for i in range(500):
            rid = f"scale_{i}"
            ings = (
                [{"name": "Hähnchenbrustfilet", "description": "400 g"}, {"name": "Zucchini", "description": "200 g"}]
                if i % 4 != 0
                else [{"name": "Kaffir-Limettenblätter", "description": "2 Stück"}, {"name": "Szechuanpfeffer", "description": "5 g"}]
            )
            pool[rid] = {
                "recipe_id": rid,
                "title": f"Gericht {i} mit Zucchini",
                "rating": 3.9 + (i % 10) * 0.1,
                "rating_count": 30 + i,
                "active_time_min": 15 + (i % 30),
                "total_time_min": 25 + (i % 30),
                "portions": 2,
                "categories": ["Geflügel"] if i % 2 == 0 else ["Gemüse"],
                "collections": ["Favoriten"] if i % 25 == 0 else [],
                "ingredients": ings,
                "is_favorite": (i % 25 == 0),
                "translated_to": "de",
            }

        profile = deepcopy(const.DEFAULT_TASTE_PROFILE)
        profile["liked_tags"] = ["Geflügel"]
        pantry = deepcopy(const.DEFAULT_PANTRY_CONFIG)

        # 1. Parity check on top 15 with non-empty selected_recipes
        cands = list(pool.values())
        selected = [pool["scale_1"], pool["scale_2"]]
        synergy_cache: dict = {}
        availability_cache: dict = {}
        ctx = planner._ScoringContext(
            profile,
            pantry,
            {"scale_0"},
            synergy_cache,
            flaschenpost_catalog_index=idx,
            availability_cache=availability_cache,
        )
        ranked_bnb = planner._rank_top_k_with_ctx(
            cands, False, ctx, selected, limit=15, jitter=0.0, boost_ids={"scale_9"}
        )
        brute = [
            (
                planner.score_recipe_for_slot(
                    r,
                    "mon",
                    profile,
                    selected,
                    pantry,
                    {"scale_0"},
                    {},
                    flaschenpost_catalog_index=idx,
                )
                + (40.0 if r["recipe_id"] == "scale_9" else 0.0),
                r["recipe_id"],
            )
            for r in cands
        ]
        brute.sort(key=lambda t: t[0], reverse=True)
        self.assertEqual([r["recipe_id"] for _, r in ranked_bnb], [rid for _, rid in brute[:15]])
        for (sc_bnb, _), (sc_brute, _) in zip(ranked_bnb, brute[:15]):
            self.assertAlmostEqual(sc_bnb, sc_brute, places=6)

        # 2. Scale CPU check: generate + refresh_draft_metadata over 500 recipes x 1500 SKUs < 1.0s
        t0 = time.perf_counter()
        draft = planner.generate_week_plan(
            recipe_pool=pool,
            taste_profile=profile,
            pantry_config=pantry,
            cooking_history=[],
            target_week_start=date(2026, 12, 14),
            flaschenpost_catalog_index=idx,
        )
        draft = planner.refresh_draft_metadata(
            draft,
            pool,
            profile,
            pantry,
            [],
            flaschenpost_catalog_index=idx,
        )
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 1.0)
        self.assertEqual(len(draft["slots"]), 5)

    def test_store_o1_counters_and_no_loop_on_failed_translation(self) -> None:
        """Verify O(1) store counters/tags, zero recipe_pool copy on status/UI polling, and failed-translation guard."""

        async def _run() -> None:
            hass = _FakeFpHass()
            entry = types.SimpleNamespace(
                entry_id="test_o1",
                data={
                    "email": "a@b.de",
                    "password": "pw",
                    "target_list_name": "Kochen",
                    "every_week_list_name": "Jede Woche",
                    "verify_warehouse_stock": False,
                },
                options={},
            )
            with tempfile.TemporaryDirectory() as tmpdir:
                db_path = os.path.join(tmpdir, "recipes.db")
                st = store_mod.CookidooMealplannerStore(hass, "test_o1", detail_db_path=db_path)
                st2 = None
                try:
                    with patch.object(store_mod, "RECIPE_DETAIL_CACHE_MAX_SIZE", 3):
                        st.put_cached_detail(
                            {"recipe_id": "a", "title": "A", "categories": ["Pasta"], "translated_to": "de"}
                        )
                        st.put_cached_detail(
                            {"recipe_id": "b", "title": "B", "categories": ["Suppe"], "translated_to": "pl"}
                        )
                        self.assertEqual(st.translated_count, 1)
                        self.assertEqual(st.recipe_pool_size, 2)
                        self.assertEqual(st.get_available_tags(), ["Pasta", "Suppe"])

                        # Overwrite 'a' with non-German -> decrements translated_count
                        st.put_cached_detail(
                            {"recipe_id": "a", "title": "A", "categories": ["Pasta"], "translated_to": None}
                        )
                        self.assertEqual(st.translated_count, 0)

                        # Mark 'b' as German, then evict oldest ('b' after 'a' moved to end) -> stays accurate
                        st.put_cached_detail(
                            {"recipe_id": "b", "title": "B", "categories": ["Suppe"], "translated_to": "de"}
                        )
                        self.assertEqual(st.translated_count, 1)
                        st.put_cached_detail(
                            {"recipe_id": "c", "title": "C", "categories": ["Ofen"], "translated_to": "de"}
                        )
                        st.put_cached_detail(
                            {"recipe_id": "d", "title": "D", "categories": ["Salat"], "translated_to": None}
                        )
                        # 'a' was LRU before 'b', wait order after ops: a, b, c, d -> 'a' evicted; add 'e' -> 'b' evicted!
                        st.put_cached_detail(
                            {"recipe_id": "e", "title": "E", "categories": ["Reis"], "translated_to": None}
                        )
                        self.assertEqual(len(st.recipe_detail_cache), 3)
                        self.assertEqual(st.translated_count, 1)  # only 'c' remains translated

                        # Persist & reload recomputes counters accurately
                        await st.async_save_detail_cache()
                        st2 = store_mod.CookidooMealplannerStore(hass, "test_o1", detail_db_path=db_path)
                        await st2.async_load()
                        self.assertEqual(st2.translated_count, 1)
                        self.assertEqual(st2.recipe_pool_size, 3)

                    # Verify favorites overlap & get_recipe
                    st.favorites_pool = {
                        "c": {"recipe_id": "c", "title": "C Fav", "collections": ["Top"], "is_favorite": True},
                        "f1": {"recipe_id": "f1", "title": "F1", "collections": ["Woche"], "is_favorite": True},
                    }
                    self.assertEqual(st.recipe_pool_size, 4)  # c, d, e + f1
                    self.assertEqual(st.get_recipe("c")["collections"], ["Top"])
                    self.assertIn("Top", st.get_available_tags())

                    # Coordinator build_status_summary & get_full_ui_state must NEVER copy recipe_pool
                    fake_client = types.SimpleNamespace(cookidoo=object(), session=object())
                    llm = llm_helper.LocalLlmHelper(
                        hass, base_url="http://localhost:11434/v1", api_key="", model="qwen3"
                    )
                    llm_calls = 0

                    async def _failing_translate(recipes, *, concurrency=1):
                        nonlocal llm_calls
                        llm_calls += 1
                        return []

                    llm.async_translate_recipes_batch = _failing_translate  # type: ignore[method-assign]

                    # Put an untranslated recipe in detail cache for translation loop test
                    st.put_cached_detail(
                        {
                            "recipe_id": "pl_1",
                            "title": "Chleb twarogowy z jajkami",
                            "categories": ["Suppe"],
                            "ingredients": [{"name": "mąki pszennej", "description": "400 g"}],
                        }
                    )
                    coord = coordinator_mod.CookidooMealplannerCoordinator(
                        hass, entry, st, fake_client, llm
                    )

                    with patch.object(
                        store_mod.CookidooMealplannerStore,
                        "recipe_pool",
                        new_callable=property,
                        fget=lambda _self: (_ for _ in ()).throw(AssertionError("Should not copy full recipe_pool!")),
                    ):
                        summary = coord.build_status_summary()
                        self.assertEqual(summary["recipe_pool_size"], st.recipe_pool_size)
                        self.assertEqual(summary["translated_count"], st.translated_count)

                        ui_state1 = coord.get_full_ui_state()
                        self.assertEqual(ui_state1["pool_stats"]["total"], st.recipe_pool_size)

                    # Reading the UI state must never trigger LLM translation work
                    self.assertIsNone(coord._translate_task)
                    self.assertEqual(llm_calls, 0)

                    # The periodic translation cron sweep picks up the untranslated cache entry
                    await coord._async_translation_sweep()
                    self.assertEqual(llm_calls, 1)
                    self.assertIn("pl_1", coord._attempted_translate_ids)
                    self.assertEqual(coord.translation_status()["last_failed"], 1)

                    # A second sweep must NOT retry the failed 'pl_1' within the cooldown
                    await coord._async_translation_sweep()
                    self.assertEqual(llm_calls, 1)

                    # ...but after the retry cooldown it is attempted again
                    for rid in list(coord._translate_failed_at):
                        coord._translate_failed_at[rid] -= const.TRANSLATION_RETRY_AFTER.total_seconds() + 1
                    self.assertNotIn("pl_1", coord._attempted_translate_ids)
                    await coord._async_translation_sweep()
                    self.assertEqual(llm_calls, 2)

                    await coord.async_shutdown()
                finally:
                    if st2 is not None:
                        st2.close()
                    st.close()

        asyncio.run(_run())

    def test_fetch_warehouse_catalog_via_get_catalog(self) -> None:
        """Verify catalog fetch delegates directly to `flaschenpost.get_catalog` with cache TTL options."""

        async def _run() -> None:
            products = [
                {
                    "article_id": 15237,
                    "name": "Barilla La Collezione Cannelloni",
                    "description": "250g",
                    "categories": ["Kochen & Vorrat", "Nudeln & Kartoffelprodukte", "Lasagne"],
                    "is_available": True,
                    "price_eur": 2.37,
                    "package_weight_g": 250.0,
                },
                {
                    "article_id": 2004,
                    "name": "Bio Zucchini",
                    "description": "200 g Stück",
                    "categories": ["Obst & Gemüse", "Gemüse"],
                    "is_available": True,
                    "price_eur": 1.20,
                    "package_weight_g": 200.0,
                },
                {
                    "article_id": 9999,
                    "name": "Hundefutter",
                    "description": "800 g",
                    "categories": ["Tierbedarf", "Hundefutter"],
                    "is_available": True,
                    "price_eur": 3.00,
                },
            ]
            custom = [
                {
                    "id": 1,
                    "article_id": 15237,
                    "unit": "Stück",
                    "unit_normalized": "unit",
                    "amount": 25.0,
                    "product_name": "Barilla La Collezione Cannelloni",
                }
            ]

            hass_primary = _FakeFpHass(
                catalog_products=products,
                warehouse_id=88,
                custom_amounts=custom,
            )
            cat_cached = await fp_catalog.async_fetch_warehouse_catalog(hass_primary, force_refresh=False)
            self.assertIsNotNone(cat_cached)
            assert cat_cached is not None
            self.assertEqual(cat_cached["warehouse_id"], 88)
            self.assertIn("15237", cat_cached["products"])
            self.assertNotIn("9999", cat_cached["products"])
            self.assertEqual(cat_cached["products"]["15237"]["piece_count"], 25)
            self.assertEqual(hass_primary.service_calls[0][1], "get_catalog")
            self.assertFalse(hass_primary.service_calls[0][2]["force_refresh"])
            self.assertEqual(hass_primary.service_calls[0][2]["max_age_hours"], 24)

            await fp_catalog.async_fetch_warehouse_catalog(hass_primary, force_refresh=True)
            self.assertTrue(hass_primary.service_calls[1][2]["force_refresh"])
            self.assertEqual(hass_primary.service_calls[1][2]["max_age_hours"], 0)
            self.assertEqual([s for _, s, _ in hass_primary.service_calls], ["get_catalog", "get_catalog"])

        asyncio.run(_run())

    def test_coordinator_custom_amount_set_delete_recheck_and_reaggregation(self) -> None:
        """End-to-end Cannelloni #15237 scenario delegating resolution & custom units to ha-flaschenpost."""

        async def _run() -> None:
            cannelloni = {
                "article_id": 15237,
                "name": "Barilla La Collezione Cannelloni",
                "description": "250g",
                "categories": ["Kochen & Vorrat", "Nudeln & Kartoffelprodukte", "Lasagne"],
                "is_available": True,
                "price_eur": 2.37,
                "package_weight_g": 250.0,
            }
            hass = _FakeFpHass(live_search_results=[cannelloni], catalog_products=[])
            entry = types.SimpleNamespace(
                entry_id="entry_custom_unit_test",
                data={const.CONF_VERIFY_WAREHOUSE_STOCK: True},
                options={},
            )
            st = store_mod.CookidooMealplannerStore(hass, "entry_custom_unit_test")
            await st.async_load()

            recipe = {
                "recipe_id": "r_cannelloni",
                "title": "Cannelloni al Forno",
                "portions": 2,
                "rating": 4.9,
                "active_time_min": 30,
                "categories": ["Pasta"],
                "ingredients": [
                    {"name": "Cannelloni", "description": "6 Stück"},
                ],
            }
            st.put_cached_detail(recipe)
            draft = {
                "week_start": "2026-12-14",
                "week_label": "KW 51 (14.12.–20.12.)",
                "status": "draft",
                "slots": [
                    {
                        "day_key": "mon",
                        "day_label": "Montag",
                        "day_short": "Mo",
                        "date": "2026-12-14",
                        "recipe": planner._slot_recipe_summary(recipe),
                        "locked": False,
                        "portions_override": 2,
                        "suggestions": [],
                        "alternatives_queue": [],
                    }
                ],
            }
            st.set_week_draft(draft, select=True)

            # Pin Cannelloni -> #15237 in ingredient_cache (missing from local catalog so resolve_items hydrates it)
            st.ingredient_cache["cannelloni"] = {
                "category": "Kochen & Vorrat",
                "product": "Barilla La Collezione Cannelloni",
                "article_id": 15237,
                "stock_product_name": "Barilla La Collezione Cannelloni",
                "price_eur": 2.37,
                "package_desc": "250g",
                "not_available": False,
            }
            planner.refresh_draft_metadata(
                st.current_week_draft,
                st.recipe_pool,
                st.taste_profile,
                st.pantry_config,
                [],
                ingredient_cache=st.ingredient_cache,
            )

            fake_client = types.SimpleNamespace(
                cookidoo=object(),
                session=object(),
                async_ensure_logged_in=lambda: asyncio.sleep(0),
            )
            llm = llm_helper.LocalLlmHelper(hass, base_url="", api_key="", model="")
            coord = coordinator_mod.CookidooMealplannerCoordinator(
                hass, entry, st, fake_client, llm
            )

            # 1. Initial recheck: resolves pinned #15237 via flaschenpost.resolve_items -> 6 packs = 14.22 EUR
            await coord.async_recheck_stock()
            item = next(it for it in st.current_week_draft["to_buy"] if it["canonical_name"] == "Cannelloni")
            self.assertEqual(item["stock_article_id"], 15237)
            self.assertEqual(item["stock_packs"], 6)
            self.assertAlmostEqual(item["stock_line_total_eur"], 14.22)
            self.assertTrue(any(s == "resolve_items" for _, s, _ in hass.service_calls))

            # 2. Save custom unit override: 25 Stück per pack -> set_sku_custom_amount + resolve_items -> 1 pack = 2.37 EUR
            set_res = await coord.async_set_sku_custom_amount(
                article_id=15237,
                amount=25,
                unit="Stück",
                product_name="Barilla La Collezione Cannelloni",
            )
            self.assertEqual(set_res["entry"]["unit_normalized"], "unit")
            item_after = next(
                it for it in st.current_week_draft["to_buy"] if it["canonical_name"] == "Cannelloni"
            )
            self.assertEqual(item_after["stock_packs"], 1)
            self.assertAlmostEqual(item_after["stock_line_total_eur"], 2.37)
            self.assertTrue(item_after["stock_custom_unit_matched"])
            self.assertEqual(item_after["stock_delivered_display"], "1 × 250g (25 Stück)")
            self.assertEqual(item_after["stock_piece_count"], 25)
            self.assertEqual(len(item_after["stock_custom_amounts"]), 1)

            # 3. Direct SKU search hydrates #15237 via get_products & resolve_items (1 pack = 2.37 EUR)
            search_res = await coord.async_search_flaschenpost_skus(
                query="#15237", item_key=item_after["item_key"]
            )
            self.assertTrue(any(s == "get_products" for _, s, _ in hass.service_calls))
            self.assertEqual(len(search_res["results"]), 1)
            self.assertEqual(search_res["results"][0]["packs"], 1)
            self.assertAlmostEqual(search_res["results"][0]["line_total_eur"], 2.37)

            # 4. Re-aggregate via slot portions override (4 portions -> 12 Stück -> still 1 pack via resolve_items!)
            await coord.async_set_slot_portions("mon", 4)
            if coord._stock_task:
                await coord._stock_task
            item_4p = next(
                it for it in st.current_week_draft["to_buy"] if it["canonical_name"] == "Cannelloni"
            )
            self.assertEqual(item_4p["amount"], 12.0)
            self.assertEqual(item_4p["stock_packs"], 1)
            self.assertAlmostEqual(item_4p["stock_line_total_eur"], 2.37)
            self.assertTrue(item_4p["stock_custom_unit_matched"])

            # 5. Delete custom amount override -> reverts back to 12 packs (28.44 EUR)
            await coord.async_delete_sku_custom_amount(article_id=15237, unit="Stück")
            item_del = next(
                it for it in st.current_week_draft["to_buy"] if it["canonical_name"] == "Cannelloni"
            )
            self.assertEqual(item_del["stock_packs"], 12)
            self.assertAlmostEqual(item_del["stock_line_total_eur"], 28.44)
            self.assertFalse(item_del["stock_custom_unit_matched"])
            self.assertEqual(item_del["stock_custom_amounts"], [])
            self.assertEqual(item_del["stock_piece_count"], 1)

            await coord.async_shutdown()

        asyncio.run(_run())


    def test_coordinator_pantry_bucket_quick_toggle_preserves_sku_and_recalculates(self) -> None:
        """One-click move between Einkauf (to_buy) and Vorrats-Check preserves SKU pins & persists."""

        async def _run() -> None:
            parmesan = {
                "article_id": 3001,
                "name": "Parmigiano Reggiano",
                "description": "150 g",
                "categories": ["Käse"],
                "is_available": True,
                "price_eur": 3.99,
                "package_weight_g": 150.0,
            }
            hass = _FakeFpHass(live_search_results=[parmesan], catalog_products=[parmesan])
            entry = types.SimpleNamespace(
                entry_id="entry_bucket_toggle",
                data={const.CONF_VERIFY_WAREHOUSE_STOCK: False},
                options={},
            )
            st = store_mod.CookidooMealplannerStore(hass, "entry_bucket_toggle")
            await st.async_load()

            recipe = {
                "recipe_id": "r_parm",
                "title": "Pasta Parmesan",
                "portions": 2,
                "rating": 4.8,
                "active_time_min": 20,
                "categories": ["Pasta"],
                "ingredients": [{"name": "Parmesan", "description": "100 g"}],
            }
            st.put_cached_detail(recipe)
            st.ingredient_cache["parmesan"] = {
                "category": "Käse",
                "product": "Parmigiano Reggiano",
                "article_id": 3001,
                "stock_product_name": "Parmigiano Reggiano",
                "not_available": False,
            }
            draft = {
                "week_start": "2026-12-14",
                "week_label": "KW 51 (14.12.–20.12.)",
                "status": "draft",
                "slots": [
                    {
                        "day_key": "mon",
                        "day_label": "Montag",
                        "day_short": "Mo",
                        "date": "2026-12-14",
                        "recipe": planner._slot_recipe_summary(recipe),
                        "locked": False,
                        "portions_override": 2,
                        "suggestions": [],
                        "alternatives_queue": [],
                    }
                ],
            }
            planner.refresh_draft_metadata(
                draft,
                st.recipe_pool,
                st.taste_profile,
                st.pantry_config,
                [],
                ingredient_cache=st.ingredient_cache,
            )
            st.set_week_draft(draft, select=True)

            fake_client = types.SimpleNamespace(
                cookidoo=object(),
                session=object(),
                async_ensure_logged_in=lambda: asyncio.sleep(0),
            )
            llm = llm_helper.LocalLlmHelper(hass, base_url="", api_key="", model="")
            coord = coordinator_mod.CookidooMealplannerCoordinator(
                hass, entry, st, fake_client, llm
            )

            # 1. Move to pantry_check -> unchecked by default, persisted to check_at_home, SKU kept
            await coord.async_update_ingredient_mapping(
                item_key="parmesan::g", pantry_bucket="pantry_check"
            )
            self.assertFalse(
                any(it["item_key"] == "parmesan::g" for it in st.current_week_draft["to_buy"])
            )
            pc_item = next(
                it for it in st.current_week_draft["pantry_check"] if it["item_key"] == "parmesan::g"
            )
            self.assertFalse(pc_item["checked"])
            self.assertEqual(pc_item["pantry_bucket"], "pantry_check")
            self.assertEqual(pc_item["stock_article_id"], 3001)
            self.assertIn("Parmesan", st.pantry_config["check_at_home"])

            # 2. Move back to to_buy -> checked by default, removed from check_at_home, SKU kept
            await coord.async_update_ingredient_mapping(
                item_key="parmesan::g", pantry_bucket="to_buy"
            )
            self.assertFalse(
                any(it["item_key"] == "parmesan::g" for it in st.current_week_draft["pantry_check"])
            )
            tb_item = next(
                it for it in st.current_week_draft["to_buy"] if it["item_key"] == "parmesan::g"
            )
            self.assertTrue(tb_item["checked"])
            self.assertEqual(tb_item["pantry_bucket"], "to_buy")
            self.assertEqual(tb_item["stock_article_id"], 3001)
            self.assertNotIn("parmesan", [x.lower() for x in st.pantry_config["check_at_home"]])

            await coord.async_shutdown()

        asyncio.run(_run())

    def test_coordinator_save_ingredient_replacement_applies_to_draft_and_future_plans(self) -> None:
        """Saving an ingredient replacement updates active draft, future week plans, LLM flattening, and deletes cleanly."""

        async def _run() -> None:
            hass = _FakeFpHass(live_search_results=[], catalog_products=[])
            entry = types.SimpleNamespace(
                entry_id="entry_replacement_test",
                data={const.CONF_VERIFY_WAREHOUSE_STOCK: False},
                options={},
            )
            st = store_mod.CookidooMealplannerStore(hass, "entry_replacement_test")
            await st.async_load()

            recipe = {
                "recipe_id": "r_ginger_curry",
                "title": "Ingwer Curry",
                "portions": 2,
                "rating": 4.9,
                "active_time_min": 25,
                "categories": ["Gemüse"],
                "ingredients": [
                    {"name": "Ingwer", "description": "1 Stück"},
                    {"name": "Kokosmilch", "description": "400 ml"},
                ],
            }
            st.put_cached_detail(recipe)
            draft = {
                "week_start": "2026-12-14",
                "week_label": "KW 51 (14.12.–20.12.)",
                "status": "draft",
                "slots": [
                    {
                        "day_key": "mon",
                        "day_label": "Montag",
                        "day_short": "Mo",
                        "date": "2026-12-14",
                        "recipe": planner._slot_recipe_summary(recipe),
                        "locked": False,
                        "portions_override": 2,
                        "suggestions": [],
                        "alternatives_queue": [],
                    }
                ],
            }
            planner.refresh_draft_metadata(
                draft,
                st.recipe_pool,
                st.taste_profile,
                st.pantry_config,
                [],
                ingredient_cache=st.ingredient_cache,
            )
            st.set_week_draft(draft, select=True)
            self.assertTrue(
                any(it["item_key"] == "ingwer::stk" for it in st.current_week_draft["to_buy"])
            )

            fake_client = types.SimpleNamespace(
                cookidoo=object(),
                session=object(),
                async_ensure_logged_in=lambda: asyncio.sleep(0),
            )
            llm = llm_helper.LocalLlmHelper(
                hass, base_url="http://localhost:11434/v1", api_key="test", model="qwen3"
            )
            captured_payloads: list[dict] = []

            async def _fake_chat_json(sys_prompt, payload, timeout_seconds=25.0, **_kwargs):
                captured_payloads.append(payload)
                return {"mappings": {"ingwer": {"category": "Obst & Gemüse", "product": "Ingwer"}}}

            llm._chat_json = _fake_chat_json  # type: ignore[method-assign]
            coord = coordinator_mod.CookidooMealplannerCoordinator(
                hass, entry, st, fake_client, llm
            )

            # 1. Save rich replacement: 1 Stück Ingwer -> 5 g Ingwer
            await coord.async_save_ingredient_replacement(
                original_name="Ingwer",
                target_name="Ingwer",
                from_unit="stk",
                unit="g",
                amount=5,
            )
            if coord._stock_task:
                await coord._stock_task

            self.assertEqual(
                st.taste_profile["substitutions"]["Ingwer"],
                {"target": "Ingwer", "from_unit": "stk", "unit": "g", "amount": 5.0},
            )
            self.assertFalse(
                any(it["item_key"] == "ingwer::stk" for it in st.current_week_draft["to_buy"])
            )
            ing_item = next(
                it for it in st.current_week_draft["to_buy"] if it["item_key"] == "ingwer::g"
            )
            self.assertEqual(ing_item["amount"], 5.0)
            self.assertEqual(ing_item["unit"], "g")
            self.assertEqual(ing_item["substitution"], "Ingwer (stk) → 5g Ingwer")

            # 2. Verify future week plan generation uses saved rule automatically
            future_draft = planner.generate_week_plan(
                recipe_pool=st.recipe_pool,
                taste_profile=st.taste_profile,
                pantry_config=st.pantry_config,
                cooking_history=[],
                target_week_start=date(2026, 12, 21),
                ingredient_cache=st.ingredient_cache,
            )
            active_slots = sum(1 for s in future_draft["slots"] if s.get("recipe"))
            self.assertGreaterEqual(active_slots, 1)
            future_ing = next(
                it for it in future_draft["to_buy"] if it["item_key"] == "ingwer::g"
            )
            self.assertEqual(future_ing["amount"], 5.0 * active_slots)
            self.assertEqual(future_ing["unit"], "g")

            # 3. Verify llm_helper flattens dict substitution entries safely
            await llm.async_normalize_ingredients(
                ["Ingwer"], ["Obst & Gemüse"], st.taste_profile["substitutions"]
            )
            self.assertEqual(captured_payloads[0]["substitutions"]["Ingwer"], "Ingwer")

            # 4. Delete replacement rule -> active draft reverts to ingwer::stk
            await coord.async_save_ingredient_replacement(
                original_name="Ingwer",
                delete=True,
            )
            if coord._stock_task:
                await coord._stock_task
            self.assertNotIn("Ingwer", st.taste_profile["substitutions"])
            self.assertTrue(
                any(it["item_key"] == "ingwer::stk" for it in st.current_week_draft["to_buy"])
            )

            await coord.async_shutdown()

        asyncio.run(_run())

if __name__ == "__main__":
    unittest.main()
