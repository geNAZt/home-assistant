"""End-to-end and branch-and-bound tests for Virtual Pantry (Resteverwertung)."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import date, datetime, timezone
import sys
import types
import unittest

from tests import load_component_modules
from tests.test_flaschenpost_sku import (
    _FakeFpHass,
    _load_mod,
    _sample_catalog_products,
)

const, normalizer, planner = load_component_modules()
fp_catalog = _load_mod("flaschenpost_catalog", "flaschenpost_catalog.py")
llm_helper = _load_mod("llm_helper", "llm_helper.py")
store_mod = _load_mod("store", "store.py")
catalog_search = _load_mod("catalog_search", "catalog_search.py")
_load_mod("cookidoo_client", "cookidoo_client.py")
coordinator_mod = _load_mod("coordinator", "coordinator.py")


class TestVirtualPantry(unittest.TestCase):
    """Test Virtual Pantry query injection, BnB parity, CRUD, and commit idempotency."""

    def test_catalog_search_injects_virtual_pantry_queries_by_synergy_weight(self) -> None:
        vp = [
            {"id": "vp1", "canonical_name": "Schweine Steak", "amount": 250.0, "unit": "g"},
            {"id": "vp2", "canonical_name": "Schlagsahne", "amount": 200.0, "unit": "ml"},
            {"id": "vp3", "canonical_name": "Paprika", "amount": 2.0, "unit": "stk"},
        ]

        # synergy_weight == 0 -> no virtual pantry queries injected
        prof_zero = {**deepcopy(const.DEFAULT_TASTE_PROFILE), "synergy_weight": 0, "liked_tags": []}
        specs_zero = catalog_search.build_sampling_queries(
            prof_zero, virtual_pantry=vp, count=7
        )
        queries_zero = {s["query"] for s in specs_zero if s.get("query")}
        self.assertNotIn("Schweine Steak", queries_zero)
        self.assertNotIn("Schlagsahne", queries_zero)

        # synergy_weight == 50 -> up to 2 virtual pantry queries prioritized
        prof_50 = {**deepcopy(const.DEFAULT_TASTE_PROFILE), "synergy_weight": 50, "liked_tags": []}
        specs_50 = catalog_search.build_sampling_queries(
            prof_50, virtual_pantry=vp, count=7
        )
        queries_50 = [s["query"] for s in specs_50 if s.get("query")]
        self.assertEqual(queries_50[:2], ["Schweine Steak", "Schlagsahne"])

        # synergy_weight == 100 -> up to 3 virtual pantry queries prioritized
        prof_100 = {**deepcopy(const.DEFAULT_TASTE_PROFILE), "synergy_weight": 100, "liked_tags": []}
        specs_100 = catalog_search.build_sampling_queries(
            prof_100, virtual_pantry=vp, count=7
        )
        queries_100 = [s["query"] for s in specs_100 if s.get("query")]
        self.assertEqual(queries_100[:3], ["Schweine Steak", "Schlagsahne", "Paprika"])

        # Week-scoped entry from 2026-12-14 is skipped in 2026-12-14, prioritized in 2026-12-21
        vp_scoped = [
            {
                "id": "vp_w1",
                "canonical_name": "Cherrytomaten",
                "amount": 250.0,
                "unit": "g",
                "source_week_start": "2026-12-14",
            },
            *vp,
        ]
        specs_same_week = catalog_search.build_sampling_queries(
            prof_100, virtual_pantry=vp_scoped, target_week_start="2026-12-14", count=7
        )
        queries_same = [s["query"] for s in specs_same_week if s.get("query")]
        self.assertNotIn("Cherrytomaten", queries_same)
        self.assertEqual(queries_same[:3], ["Schweine Steak", "Schlagsahne", "Paprika"])

        specs_next_week = catalog_search.build_sampling_queries(
            prof_100, virtual_pantry=vp_scoped, target_week_start="2026-12-21", count=7
        )
        queries_next = [s["query"] for s in specs_next_week if s.get("query")]
        self.assertEqual(queries_next[:3], ["Cherrytomaten", "Schweine Steak", "Schlagsahne"])

    def test_planner_branch_and_bound_parity_with_virtual_pantry(self) -> None:
        """Ensure branch-and-bound top-K pruning matches brute force with active Virtual Pantry."""
        raw_prods = dict(_sample_catalog_products())
        idx = fp_catalog.FlaschenpostCatalogIndex(
            {
                "warehouse_id": 7,
                "synced_at": datetime.now(timezone.utc).isoformat(),
                "products": raw_prods,
            }
        )

        pool: dict[str, dict] = {}
        for i in range(160):
            rid = f"vp_rec_{i}"
            ings = [{"name": "Kartoffeln", "description": "300 g"}]
            if i % 3 == 0:
                ings.append({"name": "Schweinesteak", "description": "150 g"})
            if i % 5 == 0:
                ings.append({"name": "Zucchini", "description": "200 g"})
            if i % 7 == 0:
                ings.append({"name": "Hähnchenbrustfilet", "description": "250 g"})
            pool[rid] = {
                "recipe_id": rid,
                "title": f"VP Gericht {i}",
                "rating": 4.0 + (i % 9) * 0.1,
                "rating_count": 20 + i,
                "active_time_min": 15 + (i % 25),
                "total_time_min": 30 + (i % 25),
                "portions": 2,
                "categories": ["Fleisch"] if i % 2 == 0 else ["Gemüse"],
                "collections": [],
                "ingredients": ings,
                "is_favorite": False,
                "translated_to": "de",
            }

        profile = {**deepcopy(const.DEFAULT_TASTE_PROFILE), "synergy_weight": 80}
        pantry = deepcopy(const.DEFAULT_PANTRY_CONFIG)
        vp = [
            {"id": "vp1", "canonical_name": "Schweine Steak", "amount": 250.0, "unit": "g"},
            {"id": "vp2", "canonical_name": "Zucchini", "amount": 400.0, "unit": "g"},
        ]

        cands = list(pool.values())
        selected = [pool["vp_rec_0"], pool["vp_rec_5"]]
        ctx = planner._ScoringContext(
            profile,
            pantry,
            {"vp_rec_1"},
            {},
            flaschenpost_catalog_index=idx,
            availability_cache={},
            virtual_pantry=vp,
        )
        ranked_bnb = planner._rank_top_k_with_ctx(
            cands,
            False,
            ctx,
            selected,
            limit=15,
            jitter=0.0,
            boost_ids={"vp_rec_12"},
        )
        brute = [
            (
                planner.score_recipe_for_slot(
                    r,
                    "mon",
                    profile,
                    selected,
                    pantry,
                    {"vp_rec_1"},
                    {},
                    flaschenpost_catalog_index=idx,
                    virtual_pantry=vp,
                )
                + (40.0 if r["recipe_id"] == "vp_rec_12" else 0.0),
                r["recipe_id"],
            )
            for r in cands
        ]
        brute.sort(key=lambda t: t[0], reverse=True)
        self.assertEqual([r["recipe_id"] for _, r in ranked_bnb], [rid for _, rid in brute[:15]])
        for (sc_bnb, _), (sc_brute, _) in zip(ranked_bnb, brute[:15]):
            self.assertAlmostEqual(sc_bnb, sc_brute, places=6)

    def test_coordinator_virtual_pantry_crud_and_commit_idempotency(self) -> None:
        async def _run() -> None:
            steak_sku = {
                "article_id": 4001,
                "name": "Bio Schweine Steak 500g",
                "description": "500 g Packung",
                "categories": ["Fleisch & Fisch"],
                "is_available": True,
                "price_eur": 7.99,
                "package_weight_g": 500.0,
            }
            cream_sku = {
                "article_id": 4002,
                "name": "Bio Schlagsahne 250ml",
                "description": "250 ml Becher",
                "categories": ["Eier & Molkerei"],
                "is_available": True,
                "price_eur": 1.49,
                "package_volume_ml": 250.0,
            }
            hass = _FakeFpHass(
                live_search_results=[steak_sku, cream_sku],
                catalog_products=[steak_sku, cream_sku],
            )
            entry = types.SimpleNamespace(
                entry_id="entry_vp_test",
                data={const.CONF_VERIFY_WAREHOUSE_STOCK: True},
                options={},
            )
            st = store_mod.CookidooMealplannerStore(hass, "entry_vp_test")
            await st.async_load()

            r_need = {
                "recipe_id": "r_vp_week",
                "title": "Steak-Rahm-Pfanne",
                "portions": 2,
                "rating": 4.8,
                "active_time_min": 20,
                "categories": ["Fleisch"],
                "ingredients": [
                    {"name": "Schweinesteak", "description": "150 g"},
                    {"name": "Schlagsahne", "description": "100 ml"},
                    {"name": "Paprika", "description": "2 Stück"},
                ],
            }
            st.put_cached_detail(r_need)
            st.ingredient_cache["schlagsahne"] = {
                "category": "Eier & Molkerei",
                "product": "Bio Schlagsahne 250ml",
                "article_id": 4002,
                "stock_product_name": "Bio Schlagsahne 250ml",
                "not_available": False,
            }

            async def _push_cal(slots, clear_existing=False):
                return len(slots)

            fake_client = types.SimpleNamespace(
                cookidoo=object(),
                session=object(),
                async_ensure_logged_in=lambda: asyncio.sleep(0),
                async_push_week_to_calendar=_push_cal,
            )
            llm = llm_helper.LocalLlmHelper(hass, base_url="", api_key="", model="")
            coord = coordinator_mod.CookidooMealplannerCoordinator(
                hass, entry, st, fake_client, llm
            )

            ha_exc = sys.modules["homeassistant.exceptions"]
            SvcValErr = getattr(ha_exc, "ServiceValidationError")

            # 1. Validation rejects below-threshold manual entry
            with self.assertRaises(SvcValErr):
                await coord.async_save_virtual_pantry_item(
                    name="Schweine Steak", amount=4.0, unit="g", deduct_reserve=False
                )

            # 2. Manual add with deduct_reserve=True: 500g -> 400g usable (20% reserve stored)
            state1 = await coord.async_save_virtual_pantry_item(
                name="Schweine Steak", amount=500.0, unit="g", deduct_reserve=True
            )
            self.assertEqual(len(state1["virtual_pantry"]), 1)
            vp_entry = state1["virtual_pantry"][0]
            self.assertEqual(vp_entry["amount"], 400.0)
            self.assertEqual(vp_entry["gross_amount"], 500.0)
            self.assertEqual(vp_entry["reserve_pct"], 20.0)
            self.assertEqual(vp_entry["reserve_amount"], 100.0)
            vp_id = vp_entry["id"]

            # 3. Direct update via item_id deducts netto directly without reserve double-subtraction
            state2 = await coord.async_save_virtual_pantry_item(
                name="Schweine Steak", amount=250.0, unit="g", deduct_reserve=False, item_id=vp_id
            )
            self.assertEqual(state2["virtual_pantry"][0]["amount"], 250.0)

            # 4. Accumulating same item adds amount cleanly
            state3 = await coord.async_save_virtual_pantry_item(
                name="Schweine Steak", amount=150.0, unit="g", deduct_reserve=False
            )
            self.assertEqual(len(state3["virtual_pantry"]), 1)
            self.assertEqual(state3["virtual_pantry"][0]["amount"], 400.0)

            # 5. Build draft + recheck stock: Schweinesteak (150g) covered by VP; Schlagsahne (100ml) resolved -> 150ml leftover (minus 20% = 100ml)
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
                        "recipe": planner._slot_recipe_summary(r_need),
                        "locked": False,
                        "portions_override": 2,
                        "suggestions": [],
                        "alternatives_queue": [],
                    }
                ],
            }
            st.set_week_draft(draft, select=True)
            coord._refresh_draft(draft)
            await coord._async_run_stock_check()

            # Schweinesteak is in pantry_covered; Schlagsahne is in to_buy with expected_leftover
            # AND live auto_pack sync already persisted Schlagsahne (100ml) scoped to 2026-12-14 without self-consumption
            self.assertEqual(
                [c["canonical_name"] for c in draft["pantry_covered"]], ["Schweinesteak"]
            )
            self.assertIn("Schweine Steak", draft["slots"][0]["pantry_badge"])
            sahne = next(it for it in draft["to_buy"] if it["canonical_name"] == "Schlagsahne")
            self.assertEqual(sahne["stock_article_id"], 4002)
            self.assertEqual(sahne["amount"], 100.0)
            self.assertIsNotNone(sahne["expected_leftover"])
            self.assertEqual(sahne["expected_leftover"]["amount"], 100.0)  # 250 - 100 - 50 (20%)
            vp_live = {e["canonical_name"]: e for e in st.virtual_pantry}
            self.assertIn("Schlagsahne", vp_live)
            self.assertEqual(vp_live["Schlagsahne"]["amount"], 100.0)
            self.assertEqual(vp_live["Schlagsahne"]["source"], "auto_pack")
            self.assertEqual(vp_live["Schlagsahne"]["source_week_start"], "2026-12-14")

            # Unchecked item (e.g. Paprika if unchecked with expected_leftover) must NOT auto-add
            paprika = next(it for it in draft["to_buy"] if it["canonical_name"] == "Paprika")
            paprika["checked"] = False
            paprika["expected_leftover"] = {"canonical_name": "Paprika", "amount": 2.0, "unit": "stk"}

            # 6. First commit: deducts 150g Steak (400 -> 250, NO second reserve deduction); Schlagsahne already synced live (added=0)
            res1 = await coord.async_commit_week(add_to_cart=False, clear_calendar=False)
            self.assertTrue(draft["virtual_pantry_committed"])
            self.assertEqual(res1["virtual_pantry_deducted"], 1)
            self.assertEqual(res1["virtual_pantry_added"], 0)
            vp_after = {e["canonical_name"]: e for e in st.virtual_pantry}
            self.assertEqual(vp_after["Schweine Steak"]["amount"], 250.0)
            self.assertEqual(vp_after["Schlagsahne"]["amount"], 100.0)
            self.assertNotIn("Paprika", vp_after)

            # 7. Second commit on same draft is idempotent (0 deducted, 0 added)
            res2 = await coord.async_commit_week(add_to_cart=False, clear_calendar=False)
            self.assertEqual(res2["virtual_pantry_deducted"], 0)
            self.assertEqual(res2["virtual_pantry_added"], 0)
            vp_after2 = {e["canonical_name"]: e for e in st.virtual_pantry}
            self.assertEqual(vp_after2["Schweine Steak"]["amount"], 250.0)
            self.assertEqual(vp_after2["Schlagsahne"]["amount"], 100.0)

            # 8. Test virtual_pantry_auto_leftovers=False skips auto-adding surpluses on new uncommitted week draft
            await coord.async_update_profile(
                taste_profile={"virtual_pantry_auto_leftovers": False}
            )
            draft2 = deepcopy(draft)
            draft2["week_start"] = "2026-12-21"
            draft2["virtual_pantry_committed"] = False
            draft2["virtual_pantry_usage"] = []
            st.set_week_draft(draft2, select=True)
            res3 = await coord.async_commit_week(add_to_cart=False, clear_calendar=False)
            self.assertEqual(res3["virtual_pantry_added"], 0)
            vp_after3 = {e["canonical_name"]: e for e in st.virtual_pantry}
            self.assertEqual(vp_after3["Schlagsahne"]["amount"], 100.0)

            # 9. Setting item_id amount to 0 removes entry, and delete removes by ID
            await coord.async_save_virtual_pantry_item(
                amount=0.0, unit="g", item_id=vp_after3["Schweine Steak"]["id"]
            )
            self.assertFalse(any(e["canonical_name"] == "Schweine Steak" for e in st.virtual_pantry))
            await coord.async_delete_virtual_pantry_item(item_id=vp_after3["Schlagsahne"]["id"])
            self.assertEqual(st.virtual_pantry, [])

            await coord.async_shutdown()

        asyncio.run(_run())


    def test_live_auto_pack_override_anti_doubling_and_no_same_week_self_consumption(self) -> None:
        async def _run() -> None:
            cherry_sku = {
                "article_id": 5001,
                "name": "Bio Cherrytomaten 400g",
                "description": "400 g Schale",
                "categories": ["Obst & Gemüse"],
                "is_available": True,
                "price_eur": 2.99,
                "package_weight_g": 400.0,
            }
            cream_sku = {
                "article_id": 5002,
                "name": "Bio Schlagsahne 250ml",
                "description": "250 ml Becher",
                "categories": ["Eier & Molkerei"],
                "is_available": True,
                "price_eur": 1.49,
                "package_volume_ml": 250.0,
            }
            hass = _FakeFpHass(
                live_search_results=[cherry_sku, cream_sku],
                catalog_products=[cherry_sku, cream_sku],
            )
            entry = types.SimpleNamespace(
                entry_id="entry_vp_cherry",
                data={const.CONF_VERIFY_WAREHOUSE_STOCK: True},
                options={},
            )
            st = store_mod.CookidooMealplannerStore(hass, "entry_vp_cherry")
            await st.async_load()

            r_w1 = {
                "recipe_id": "r_cherry_w1",
                "title": "Tomaten-Sahne-Pasta",
                "portions": 2,
                "rating": 4.8,
                "active_time_min": 20,
                "categories": ["Pasta"],
                "ingredients": [
                    {"name": "Cherrytomaten", "description": "150 g"},
                    {"name": "Schlagsahne", "description": "100 ml"},
                ],
            }
            st.put_cached_detail(r_w1)
            st.ingredient_cache["cherrytomaten"] = {
                "category": "Obst & Gemüse",
                "product": "Bio Cherrytomaten 400g",
                "article_id": 5001,
                "stock_product_name": "Bio Cherrytomaten 400g",
                "not_available": False,
            }
            st.ingredient_cache["schlagsahne"] = {
                "category": "Eier & Molkerei",
                "product": "Bio Schlagsahne 250ml",
                "article_id": 5002,
                "stock_product_name": "Bio Schlagsahne 250ml",
                "not_available": False,
            }

            fake_client = types.SimpleNamespace(
                cookidoo=object(),
                session=object(),
                async_ensure_logged_in=lambda: asyncio.sleep(0),
            )
            llm = llm_helper.LocalLlmHelper(hass, base_url="", api_key="", model="")
            coord = coordinator_mod.CookidooMealplannerCoordinator(
                hass, entry, st, fake_client, llm
            )

            draft_w1 = {
                "week_start": "2026-12-14",
                "week_label": "KW 51",
                "status": "draft",
                "slots": [
                    {
                        "day_key": "mon",
                        "day_label": "Montag",
                        "day_short": "Mo",
                        "date": "2026-12-14",
                        "recipe": planner._slot_recipe_summary(r_w1),
                        "locked": False,
                        "portions_override": 2,
                        "suggestions": [],
                        "alternatives_queue": [],
                    }
                ],
            }
            st.set_week_draft(draft_w1, select=True)
            coord._refresh_draft(draft_w1)
            await coord._async_run_stock_check()

            # 1. Both Cherrytomaten (400-150-80 = 170g) and Schlagsahne (250-100-50 = 100ml) auto-added live
            vp_by_name = {e["canonical_name"]: e for e in st.virtual_pantry}
            self.assertEqual(vp_by_name["Cherrytomaten"]["amount"], 170.0)
            self.assertEqual(vp_by_name["Cherrytomaten"]["source"], "auto_pack")
            self.assertEqual(vp_by_name["Cherrytomaten"]["source_week_start"], "2026-12-14")
            self.assertEqual(vp_by_name["Cherrytomaten"]["source_item_key"], "cherrytomaten::g")
            self.assertEqual(vp_by_name["Schlagsahne"]["amount"], 100.0)

            # Current week 2026-12-14 does NOT self-consume either surplus
            to_buy_w1 = {it["canonical_name"]: it for it in draft_w1["to_buy"]}
            self.assertEqual(to_buy_w1["Cherrytomaten"]["amount"], 150.0)
            self.assertEqual(draft_w1["pantry_covered"], [])

            # 2. Manual override of Cherrytomaten to 250g (available_next_week=True, source_item_key="cherrytomaten::g")
            # replaces the auto_pack entry in-place WITHOUT doubling (not 170 + 250 = 420)
            await coord.async_save_virtual_pantry_item(
                name="Cherrytomaten",
                amount=250.0,
                unit="g",
                deduct_reserve=False,
                available_next_week=True,
                source_item_key="cherrytomaten::g",
            )
            cherry_entries = [e for e in st.virtual_pantry if e["canonical_name"] == "Cherrytomaten"]
            self.assertEqual(len(cherry_entries), 1)
            self.assertEqual(cherry_entries[0]["amount"], 250.0)
            self.assertTrue(cherry_entries[0]["manual_override"])
            self.assertEqual(cherry_entries[0]["source_week_start"], "2026-12-14")

            # Current week STILL buys 150g Cherrytomaten!
            to_buy_w1_after = {it["canonical_name"]: it for it in draft_w1["to_buy"]}
            self.assertEqual(to_buy_w1_after["Cherrytomaten"]["amount"], 150.0)
            self.assertEqual(draft_w1["pantry_covered"], [])

            # 3. Unchecking Schlagsahne removes its non-overridden auto_pack entry immediately
            await coord.async_update_ingredient_mapping(
                item_key="schlagsahne::ml", checked=False
            )
            self.assertFalse(
                any(e["canonical_name"] == "Schlagsahne" for e in st.virtual_pantry)
            )
            # Re-checking restores it; deleting it suppresses re-creation on stock check
            await coord.async_update_ingredient_mapping(
                item_key="schlagsahne::ml", checked=True
            )
            sahne_vp = next(e for e in st.virtual_pantry if e["canonical_name"] == "Schlagsahne")
            await coord.async_delete_virtual_pantry_item(item_id=sahne_vp["id"])
            self.assertIn("schlagsahne::ml", draft_w1.get("suppressed_auto_vp_keys", []))
            await coord._async_run_stock_check()
            self.assertFalse(
                any(e["canonical_name"] == "Schlagsahne" for e in st.virtual_pantry)
            )

            # 4. Next week 2026-12-21 DOES consume Cherrytomaten (150g from 250g -> pantry_covered, 100g remaining)
            draft_w2 = {
                "week_start": "2026-12-21",
                "week_label": "KW 52",
                "status": "draft",
                "slots": [
                    {
                        "day_key": "mon",
                        "day_label": "Montag",
                        "day_short": "Mo",
                        "date": "2026-12-21",
                        "recipe": planner._slot_recipe_summary(r_w1),
                        "locked": False,
                        "portions_override": 2,
                        "suggestions": [],
                        "alternatives_queue": [],
                    }
                ],
            }
            st.set_week_draft(draft_w2, select=True)
            coord._refresh_draft(draft_w2)
            self.assertEqual(
                [c["canonical_name"] for c in draft_w2["pantry_covered"]],
                ["Cherrytomaten"],
            )
            self.assertEqual(draft_w2["virtual_pantry_usage"][0]["used_amount"], 150.0)
            self.assertEqual(draft_w2["virtual_pantry_usage"][0]["remaining_amount"], 100.0)

            await coord.async_shutdown()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
