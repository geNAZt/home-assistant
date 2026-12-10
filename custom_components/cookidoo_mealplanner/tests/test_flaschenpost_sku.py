"""Unit tests for v1.4.0 Flaschenpost catalog sync, strict SKU resolution, pack planning, and interactive SKU picker."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import date, datetime, timezone
import importlib.util
from pathlib import Path
import sys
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


class _FakeFpHass:
    """Minimal Hass stub supporting services, data['flaschenpost'], and async tasks."""

    def __init__(self, *, live_search_results: list[dict] | None = None, fp_client=None) -> None:
        self.tasks: list[asyncio.Task] = []
        self._cron_registrations: list[dict] = []
        self._cron_unsubs: list = []
        self.data: dict = {}
        if fp_client is not None:
            self.data["flaschenpost"] = {"fp_entry": types.SimpleNamespace(client=fp_client)}
        self.service_calls: list[tuple[str, str, dict]] = []
        self._live_results = live_search_results or []

        async def _async_call(domain, service, data, blocking=True, return_response=False):
            self.service_calls.append((domain, service, dict(data)))
            if domain == "flaschenpost" and service == "search_products":
                return {"results": list(self._live_results)}
            if domain == "flaschenpost" and service == "get_categories":
                return {"categories": []}
            return {}

        self.services = types.SimpleNamespace(
            has_service=lambda dom, srv: (
                dom == "flaschenpost"
                and srv in ("search_products", "get_categories", "save_shopping_list")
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

    def test_compute_pack_plan_multipack_and_tier_discount(self) -> None:
        zucchini = _sample_catalog_products()["2004"]
        # Need 500g with 200g unit -> ceil(500/200) = 3 packs, triggers tier price 0.90 €/pack -> 2.70 €
        plan = fp_catalog.compute_pack_plan(zucchini, amount=500, unit="g")
        self.assertEqual(plan["packs"], 3)
        self.assertAlmostEqual(plan["unit_price_eur"], 0.90)
        self.assertAlmostEqual(plan["line_total_eur"], 2.70)
        self.assertTrue(plan["tier_applied"])
        self.assertEqual(plan["delivered_display"], "3 × 200 g Stück (600g)")

        # Need 200g -> 1 pack * 1.20€, tier 3 packs is 2.70€ > 1.20€ so sticks to 1 pack
        plan_one = fp_catalog.compute_pack_plan(zucchini, amount=200, unit="g")
        self.assertEqual(plan_one["packs"], 1)
        self.assertAlmostEqual(plan_one["line_total_eur"], 1.20)
        self.assertFalse(plan_one["tier_applied"])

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
            searched_paths: list[str] = []
            prods_by_sub = {
                "Obst & Gemüse::Gemüse": [
                    {
                        "article_id": 2004,
                        "name": "Bio Zucchini",
                        "description": "200 g Stück",
                        "categories": ["Obst & Gemüse", "Gemüse"],
                        "is_available": True,
                        "price_eur": 1.20,
                        "package_weight_g": 200.0,
                        "price_tiers": [{"min_quantity": 3, "unit_price_eur": 0.90}],
                    }
                ],
                "Obst & Gemüse::Salat & Kräuter": [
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
                        "categories": ["Joghurt & Desserts"],
                        "is_available": True,
                        "price_eur": 2.49,
                        "package_weight_g": 500.0,
                    },
                ],
            }

            async def fake_fp_get_categories():
                return tree

            async def fake_fp_search_products(*, query="", category="", limit=500, only_available=False):
                searched_paths.append(category)
                return prods_by_sub.get(category, [])

            fp_client = types.SimpleNamespace(
                _warehouse_id=77,
                async_get_categories=fake_fp_get_categories,
                async_search_products=fake_fp_search_products,
            )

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

            hass = _FakeFpHass(live_search_results=live_fallback_hits, fp_client=fp_client)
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

            # A. Sync Flaschenpost catalog (Tierbedarf skipped!)
            summary = await coord.async_sync_flaschenpost_catalog(force=True, notify=False)
            self.assertEqual(summary["warehouse_id"], 77)
            self.assertEqual(summary["product_count"], 3)
            self.assertEqual(sorted(searched_paths), ["Obst & Gemüse::Gemüse", "Obst & Gemüse::Salat & Kräuter"])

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
            await coord._async_run_stock_check()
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
                stock_product_name="Thai Curry Paste Grün",
                price_eur=2.19,
                package_desc="100 g Glas",
                categories=["Saucen"],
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

            hass = _FakeFpHass()
            # Make live search time out/fail to simulate stalled external API
            async def _stalled_call(domain, service, data, blocking=True, return_response=False):
                hass.service_calls.append((domain, service, dict(data)))
                if domain == "flaschenpost" and service == "search_products":
                    raise TimeoutError("Simulated ElasticSearch timeout")
                return {}

            hass.services.async_call = _stalled_call  # type: ignore[method-assign]

            entry = types.SimpleNamespace(
                entry_id="entry_scale_test",
                data={const.CONF_VERIFY_WAREHOUSE_STOCK: True},
                options={},
            )
            st = store_mod.CookidooMealplannerStore(hass, "entry_scale_test")
            await st.async_load()
            st.flaschenpost_catalog = {
                "warehouse_id": 77,
                "synced_at": datetime.now(timezone.utc).isoformat(),
                "products": products,
            }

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
            # Catalog populated -> at most 1 live fallback query per unfound item (5 items -> <= 5 calls)
            self.assertLessEqual(len(hass.service_calls), 5)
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
            st = store_mod.CookidooMealplannerStore(hass, "test_o1")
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
                st2 = store_mod.CookidooMealplannerStore(hass, "test_o1")
                st2._detail_cache_store = st._detail_cache_store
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

            # Wait for background translation task triggered by get_full_ui_state
            if coord._translate_task:
                await coord._translate_task
            self.assertEqual(llm_calls, 1)
            self.assertIn("pl_1", coord._attempted_translate_ids)

            # Calling get_full_ui_state again must NOT re-queue failed 'pl_1'
            coord._translate_task = None
            coord.get_full_ui_state()
            self.assertIsNone(coord._translate_task)
            self.assertEqual(llm_calls, 1)

            await coord.async_shutdown()

        asyncio.run(_run())

if __name__ == "__main__":
    unittest.main()
