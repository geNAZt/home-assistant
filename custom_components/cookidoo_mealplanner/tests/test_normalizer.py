"""Unit tests for German culinary ingredient normalization and aggregation."""

from __future__ import annotations

from copy import deepcopy
import unittest

from tests import load_component_modules

const, normalizer, _planner = load_component_modules()


class TestNormalizer(unittest.TestCase):
    """Test suite for normalizer.py."""

    def setUp(self) -> None:
        self.profile = deepcopy(const.DEFAULT_TASTE_PROFILE)
        self.profile["substitutions"] = {
            "Weizenmehl": "Glutenfreies Mehl",
            "Dinkelmehl": "Glutenfreies Mehl",
            "Spaghetti": "Glutenfreie Spaghetti",
            "Sojasauce": "Glutenfreie Sojasauce",
        }
        self.pantry = deepcopy(const.DEFAULT_PANTRY_CONFIG)

    def test_clean_ingredient_name(self) -> None:
        self.assertEqual(normalizer.clean_ingredient_name("Zwiebeln, halbiert"), "Zwiebeln")
        self.assertEqual(normalizer.clean_ingredient_name("Karotten, in Stücken"), "Karotten")
        self.assertEqual(normalizer.clean_ingredient_name("frische Petersilie (gehackt)"), "Petersilie")
        self.assertEqual(normalizer.clean_ingredient_name("Butter, weich"), "Butter")

    def test_container_weight_extraction_and_fallback(self) -> None:
        tomaten = normalizer.parse_ingredient_entry(
            {"name": "stückige Tomaten (400 g)", "description": "1 Dose"},
            substitutions=self.profile["substitutions"],
            pantry_config=self.pantry,
        )
        self.assertIsNotNone(tomaten)
        assert tomaten is not None
        self.assertEqual(tomaten.canonical_name, "Stückige Tomaten")
        self.assertEqual(tomaten.amount, 400.0)
        self.assertEqual(tomaten.unit, "g")
        self.assertEqual(tomaten.category, "Kochen & Vorrat")

        kokos = normalizer.parse_ingredient_entry(
            {"name": "Kokosmilch", "description": "1 Dose"},
            substitutions=self.profile["substitutions"],
            pantry_config=self.pantry,
        )
        self.assertIsNotNone(kokos)
        assert kokos is not None
        self.assertEqual(kokos.canonical_name, "Kokosmilch")
        self.assertEqual(kokos.amount, 400.0)
        self.assertEqual(kokos.unit, "ml")

    def test_liquid_gram_to_ml_and_aggregation(self) -> None:
        slots = [
            {
                "day_key": "mon",
                "day_short": "Mo",
                "portions_override": 2,
                "recipe": {
                    "recipe_id": "r1",
                    "portions": 4,
                    "ingredients": [
                        {"name": "Sahne", "description": "400 g"},
                        {"name": "Basmatireis", "description": "300 g"},
                    ],
                },
            },
            {
                "day_key": "wed",
                "day_short": "Mi",
                "portions_override": 2,
                "recipe": {
                    "recipe_id": "r2",
                    "portions": 2,
                    "ingredients": [
                        {"name": "Schlagsahne", "description": "150 ml"},
                        {"name": "Basmatireis", "description": "200 g"},
                    ],
                },
            },
        ]
        agg = normalizer.aggregate_week_ingredients(
            slots, taste_profile=self.profile, pantry_config=self.pantry
        )
        to_buy = {it["canonical_name"]: it for it in agg["to_buy"]}
        pantry_check = {it["canonical_name"]: it for it in agg["pantry_check"]}

        # 400g * 0.5 (4->2 portions) = 200ml + 150ml = 350ml
        self.assertIn("Schlagsahne", to_buy)
        self.assertEqual(to_buy["Schlagsahne"]["amount"], 350.0)
        self.assertEqual(to_buy["Schlagsahne"]["unit"], "ml")
        self.assertEqual(
            to_buy["Schlagsahne"]["flaschenpost_item"],
            "350ml Eier & Molkerei::Schlagsahne",
        )

        # Basmatireis matches pantry_check ("Reis") -> unchecked by default
        self.assertIn("Basmatireis", pantry_check)
        self.assertFalse(pantry_check["Basmatireis"]["checked"])
        self.assertEqual(
            pantry_check["Basmatireis"]["flaschenpost_item"],
            "350g Reis & Getreide::Basmatireis",
        )

    def test_piece_heuristics_and_count_items(self) -> None:
        onion = normalizer.parse_ingredient_entry(
            {"name": "Zwiebel, halbiert", "description": "2 Stück"},
            pantry_config=self.pantry,
        )
        assert onion is not None
        self.assertEqual(onion.amount, 160.0)
        self.assertEqual(onion.unit, "g")
        self.assertEqual(onion.pantry_bucket, "pantry_check")

        carrot = normalizer.parse_ingredient_entry(
            "3 Karotten, in Stücken",
            pantry_config=self.pantry,
        )
        assert carrot is not None
        self.assertEqual(carrot.amount, 300.0)
        self.assertEqual(carrot.unit, "g")

        parsley = normalizer.parse_ingredient_entry(
            {"name": "Petersilie", "description": "1 Bund"},
            pantry_config=self.pantry,
        )
        assert parsley is not None
        self.assertEqual(parsley.amount, 1.0)
        self.assertEqual(parsley.unit, "stk")
        self.assertEqual(
            normalizer.format_flaschenpost_item(
                parsley.amount, parsley.unit, parsley.category, parsley.product
            ),
            "1 Obst & Gemüse::Petersilie",
        )

    def test_gluten_free_substitutions_and_slot_badges(self) -> None:
        slots = [
            {
                "day_key": "tue",
                "day_short": "Di",
                "portions_override": 2,
                "recipe": {
                    "recipe_id": "r_pasta",
                    "portions": 2,
                    "ingredients": [
                        {"name": "Spaghetti", "description": "250 g"},
                        {"name": "Weizenmehl Type 405", "description": "60 g"},
                        {"name": "Sojasauce", "description": "50 ml"},
                    ],
                },
            }
        ]
        agg = normalizer.aggregate_week_ingredients(
            slots, taste_profile=self.profile, pantry_config=self.pantry
        )
        to_buy = {it["canonical_name"]: it for it in agg["to_buy"]}
        self.assertIn("Glutenfreie Spaghetti", to_buy)
        self.assertIn("Glutenfreies Mehl", to_buy)
        self.assertIn("Glutenfreie Sojasauce", to_buy)
        self.assertEqual(
            to_buy["Glutenfreie Spaghetti"]["flaschenpost_item"],
            "250g Nudeln & Kartoffelprodukte::Glutenfreie Spaghetti",
        )
        self.assertIn("Spaghetti → Glutenfreie Spaghetti", agg["slot_substitutions"]["tue"])
        self.assertIn("Weizenmehl → Glutenfreies Mehl", agg["slot_substitutions"]["tue"])

    def test_trace_units_ignored_unless_threshold_reached(self) -> None:
        slots = [
            {
                "day_key": "mon",
                "day_short": "Mo",
                "portions_override": 2,
                "recipe": {
                    "recipe_id": "r1",
                    "portions": 2,
                    "ingredients": [
                        {"name": "Salz", "description": "1 TL"},
                        {"name": "Olivenöl", "description": "2 EL"},
                        {"name": "Tomatenmark", "description": "2 EL"},
                    ],
                },
            },
            {
                "day_key": "thu",
                "day_short": "Do",
                "portions_override": 2,
                "recipe": {
                    "recipe_id": "r2",
                    "portions": 2,
                    "ingredients": [
                        {"name": "Tomatenmark", "description": "2 EL"},
                    ],
                },
            },
        ]
        agg = normalizer.aggregate_week_ingredients(
            slots, taste_profile=self.profile, pantry_config=self.pantry
        )
        to_buy_names = {it["canonical_name"] for it in agg["to_buy"]}
        ignored_names = {it["canonical_name"] for it in agg["ignored"]}
        self.assertIn("Tomatenmark", to_buy_names)
        self.assertIn("Salz", ignored_names)
        self.assertIn("Olivenöl", ignored_names)

    def test_ingredient_cache_override_and_kg_l_formatting(self) -> None:
        cache = {
            "spezialkäse": {"category": "Käse", "product": "Bio Feta Premium"}
        }
        slots = [
            {
                "day_key": "fri",
                "day_short": "Fr",
                "portions_override": 4,
                "recipe": {
                    "recipe_id": "r_big",
                    "portions": 2,
                    "ingredients": [
                        {"name": "Spezialkäse", "description": "200 g"},
                        {"name": "Kartoffeln", "description": "600 g"},
                        {"name": "Kokosmilch", "description": "600 ml"},
                    ],
                },
            }
        ]
        agg = normalizer.aggregate_week_ingredients(
            slots,
            taste_profile=self.profile,
            pantry_config=self.pantry,
            ingredient_cache=cache,
        )
        to_buy = {it["canonical_name"]: it for it in agg["to_buy"]}
        pantry_check = {it["canonical_name"]: it for it in agg["pantry_check"]}

        self.assertEqual(
            to_buy["Spezialkäse"]["flaschenpost_item"],
            "400g Käse::Bio Feta Premium",
        )
        self.assertEqual(
            to_buy["Kokosmilch"]["flaschenpost_item"],
            "1,2L Kochen & Vorrat::Kokosmilch",
        )
        self.assertEqual(
            pantry_check["Kartoffeln"]["flaschenpost_item"],
            "1,2kg Obst & Gemüse::Kartoffeln",
        )

    def test_pantry_compounds_and_naturally_gf_flours(self) -> None:
        kokos = normalizer.parse_ingredient_entry(
            {"name": "Kokosmilch", "description": "400 ml"},
            substitutions=self.profile["substitutions"],
            pantry_config=self.pantry,
        )
        assert kokos is not None
        self.assertEqual(kokos.pantry_bucket, "to_buy")

        vollmilch = normalizer.parse_ingredient_entry(
            {"name": "Vollmilch", "description": "200 ml"},
            substitutions=self.profile["substitutions"],
            pantry_config=self.pantry,
        )
        assert vollmilch is not None
        self.assertEqual(vollmilch.pantry_bucket, "pantry_check")

        mandelmehl = normalizer.parse_ingredient_entry(
            {"name": "Mandelmehl", "description": "100 g"},
            substitutions=self.profile["substitutions"],
            pantry_config=self.pantry,
        )
        assert mandelmehl is not None
        self.assertEqual(mandelmehl.canonical_name, "Mandelmehl")
        self.assertIsNone(mandelmehl.substitution)

        dinkelmehl = normalizer.parse_ingredient_entry(
            {"name": "Dinkelmehl Type 630", "description": "150 g"},
            substitutions=self.profile["substitutions"],
            pantry_config=self.pantry,
        )
        assert dinkelmehl is not None
        self.assertEqual(dinkelmehl.canonical_name, "Glutenfreies Mehl")
        self.assertIsNotNone(dinkelmehl.substitution)

    def test_rich_ingredient_replacements(self) -> None:
        rich_subs = {
            **self.profile["substitutions"],
            "Ingwer": {"target": "Ingwer", "from_unit": "stk", "unit": "g", "amount": 5},
            "Kokosjoghurt": {"target": "Kokosjoghurt", "from_unit": "g", "unit": "ml"},
            "Knoblauch": {"target": "Knoblauch", "from_unit": "stk", "unit": "g", "amount": 5},
        }

        # 1. Piece -> 5g rule (with portion scaling) while keeping explicit grams untouched
        ingwer_piece = normalizer.parse_ingredient_entry(
            {"name": "frischer Ingwer", "description": "1 Stück"},
            substitutions=rich_subs,
            pantry_config=self.pantry,
        )
        assert ingwer_piece is not None
        self.assertEqual(ingwer_piece.canonical_name, "Ingwer")
        self.assertEqual(ingwer_piece.amount, 5.0)
        self.assertEqual(ingwer_piece.unit, "g")
        self.assertEqual(ingwer_piece.substitution, ("Ingwer (stk)", "5g Ingwer"))

        ingwer_scaled = normalizer.parse_ingredient_entry(
            {"name": "Ingwer", "description": "1 Stück"},
            scale_factor=2.0,
            substitutions=rich_subs,
            pantry_config=self.pantry,
        )
        assert ingwer_scaled is not None
        self.assertEqual(ingwer_scaled.amount, 10.0)
        self.assertEqual(ingwer_scaled.unit, "g")

        ingwer_grams = normalizer.parse_ingredient_entry(
            {"name": "Ingwer", "description": "20 g"},
            substitutions=rich_subs,
            pantry_config=self.pantry,
        )
        assert ingwer_grams is not None
        self.assertEqual(ingwer_grams.amount, 20.0)
        self.assertEqual(ingwer_grams.unit, "g")
        self.assertIsNone(ingwer_grams.substitution)

        # 2. Liquid g -> ml rule + new oil/passata liquid defaults
        kokos_g = normalizer.parse_ingredient_entry(
            {"name": "Kokosjoghurt", "description": "200 g"},
            substitutions=rich_subs,
            pantry_config=self.pantry,
        )
        assert kokos_g is not None
        self.assertEqual(kokos_g.amount, 200.0)
        self.assertEqual(kokos_g.unit, "ml")
        self.assertEqual(kokos_g.substitution, ("Kokosjoghurt (g)", "(ml) Kokosjoghurt"))

        olivenoel = normalizer.parse_ingredient_entry(
            {"name": "Olivenöl", "description": "100 g"},
            substitutions=rich_subs,
            pantry_config=self.pantry,
        )
        assert olivenoel is not None
        self.assertEqual(olivenoel.amount, 100.0)
        self.assertEqual(olivenoel.unit, "ml")

        passata = normalizer.parse_ingredient_entry(
            {"name": "Passierte Tomaten", "description": "250 g"},
            substitutions=rich_subs,
            pantry_config=self.pantry,
        )
        assert passata is not None
        self.assertEqual(passata.amount, 250.0)
        self.assertEqual(passata.unit, "ml")

        # 3. Canonical key matching ("2 Zehen Knoblauch" -> canonical "Knoblauch", source_unit "stk")
        knobi = normalizer.parse_ingredient_entry(
            {"name": "Knoblauchzehen", "description": "2 Zehen"},
            substitutions=rich_subs,
            pantry_config=self.pantry,
        )
        assert knobi is not None
        self.assertEqual(knobi.canonical_name, "Knoblauch")
        self.assertEqual(knobi.amount, 10.0)
        self.assertEqual(knobi.unit, "g")

        # 4. Trace units must NOT be overridden to 5g
        ingwer_tl = normalizer.parse_ingredient_entry(
            {"name": "Ingwer", "description": "1 TL"},
            substitutions=rich_subs,
            pantry_config=self.pantry,
        )
        assert ingwer_tl is not None
        self.assertTrue(ingwer_tl.is_trace)
        self.assertEqual(ingwer_tl.unit, "trace")
        self.assertIsNone(ingwer_tl.substitution)

        # 5. Aggregation merges 1 Stück Ingwer (5g) + 20g Ingwer -> 25g Ingwer and keeps GF swaps intact
        agg = normalizer.aggregate_week_ingredients(
            [
                {
                    "day_key": "mon",
                    "day_short": "Mo",
                    "portions_override": 2,
                    "recipe": {
                        "recipe_id": "r_rich",
                        "portions": 2,
                        "ingredients": [
                            {"name": "Ingwer", "description": "1 Stück"},
                            {"name": "Ingwer", "description": "20 g"},
                            {"name": "Weizenmehl", "description": "100 g"},
                        ],
                    },
                }
            ],
            taste_profile={**self.profile, "substitutions": rich_subs},
            pantry_config=self.pantry,
        )
        to_buy = {it["canonical_name"]: it for it in agg["to_buy"]}
        self.assertEqual(to_buy["Ingwer"]["amount"], 25.0)
        self.assertEqual(to_buy["Ingwer"]["unit"], "g")
        self.assertIn("Glutenfreies Mehl", to_buy)
        self.assertIn("Ingwer (stk) → 5g Ingwer", agg["slot_substitutions"]["mon"])
        self.assertIn("Weizenmehl → Glutenfreies Mehl", agg["slot_substitutions"]["mon"])

    def test_virtual_pantry_reserve_pack_leftover_and_matching(self) -> None:
        # 1. Reserve math: 500 g with 20% reserve -> 400 g usable, 100 g reserve
        usable_g, res_g = normalizer.apply_virtual_pantry_reserve(500.0, "g", 20.0)
        self.assertEqual(usable_g, 400.0)
        self.assertEqual(res_g, 100.0)

        # Piece reserve floors fractional pieces (e.g. 5 Stk - 20% = 4 Stk; 3 Stk - 20% = 2 Stk)
        usable_stk, _ = normalizer.apply_virtual_pantry_reserve(3.0, "stk", 20.0)
        self.assertEqual(usable_stk, 2.0)

        # Minimum threshold checks (<5g/5ml and <1 stk are ignored)
        self.assertEqual(normalizer._vp_min_threshold("g"), 5.0)
        self.assertEqual(normalizer._vp_min_threshold("ml"), 5.0)
        self.assertEqual(normalizer._vp_min_threshold("stk"), 1.0)

        # 2. Pack leftover math: 500g Schweine Steak pack - 150g used - 20% reserve (100g) = 250g usable
        pack_item = {
            "canonical_name": "Schweine Steak",
            "amount": 150.0,
            "unit": "g",
            "stock_status": "in_stock",
            "stock_packs": 1,
            "stock_package_weight_g": 500.0,
        }
        leftover = normalizer.compute_item_pack_leftover(pack_item, reserve_pct=20.0)
        self.assertIsNotNone(leftover)
        assert leftover is not None
        self.assertEqual(leftover["amount"], 250.0)
        self.assertEqual(leftover["unit"], "g")
        self.assertEqual(leftover["gross_amount"], 500.0)
        self.assertEqual(leftover["used_amount"], 150.0)
        self.assertEqual(leftover["reserve_amount"], 100.0)

        # Sub-threshold leftover (< 5g) returns None
        tiny_leftover = normalizer.compute_item_pack_leftover(
            {**pack_item, "amount": 397.0}, reserve_pct=20.0
        )
        self.assertIsNone(tiny_leftover)

        # 3. Compound spacing & liquid g<->ml matching
        vp_map = normalizer.build_virtual_pantry_map(
            [
                {"id": "vp1", "canonical_name": "Schweine Steak", "amount": 250.0, "unit": "g"},
                {"id": "vp2", "canonical_name": "Schlagsahne", "amount": 200.0, "unit": "g"},
            ]
        )
        hit_compound = normalizer.match_virtual_pantry_entry(vp_map, "Schweinesteak", "g")
        self.assertIsNotNone(hit_compound)
        assert hit_compound is not None
        self.assertEqual(hit_compound["id"], "vp1")

        # Note: LIQUID_GRAM_EQUIVALENTS maps Sahne/Schlagsahne g -> ml cleanly on build and match
        hit_liquid = normalizer.match_virtual_pantry_entry(vp_map, "Schlagsahne", "ml")
        self.assertIsNotNone(hit_liquid)
        assert hit_liquid is not None
        self.assertEqual(hit_liquid["id"], "vp2")

    def test_aggregate_week_virtual_pantry_deduction_and_sku_invalidation(self) -> None:
        vp_entries = [
            {"id": "vp_steak", "canonical_name": "Schweine Steak", "amount": 250.0, "unit": "g"},
            {"id": "vp_sahne", "canonical_name": "Schlagsahne", "amount": 100.0, "unit": "ml"},
        ]
        slots = [
            {
                "day_key": "mon",
                "day_short": "Mo",
                "portions_override": 2,
                "recipe": {
                    "recipe_id": "r_vp",
                    "portions": 2,
                    "ingredients": [
                        {"name": "Schweinesteak", "description": "150 g"},
                        {"name": "Schlagsahne", "description": "300 ml"},
                    ],
                },
            }
        ]
        prev_items = {
            "schlagsahne::ml": {
                "item_key": "schlagsahne::ml",
                "amount": 300.0,
                "stock_status": "in_stock",
                "stock_article_id": 777,
                "stock_packs": 2,
                "stock_line_total_eur": 2.98,
                "stock_product_name": "Bio Schlagsahne",
            }
        }
        agg = normalizer.aggregate_week_ingredients(
            slots,
            taste_profile=self.profile,
            pantry_config=self.pantry,
            ingredient_cache={"schlagsahne": {"article_id": 777, "category": "Eier & Molkerei", "product": "Schlagsahne"}},
            previous_items_map=prev_items,
            virtual_pantry=vp_entries,
        )

        # 1. Schweinesteak (150g <= 250g) is 100% covered -> pantry_covered, absent from to_buy
        to_buy_names = {it["canonical_name"] for it in agg["to_buy"]}
        self.assertNotIn("Schweinesteak", to_buy_names)
        covered_by_name = {it["canonical_name"]: it for it in agg["pantry_covered"]}
        self.assertIn("Schweinesteak", covered_by_name)
        self.assertEqual(covered_by_name["Schweinesteak"]["virtual_pantry_used"], 150.0)
        self.assertEqual(covered_by_name["Schweinesteak"]["virtual_pantry_id"], "vp_steak")

        # 2. Schlagsahne (300ml - 100ml = 200ml) stays in to_buy with stale SKU invalidated for re-resolution
        sahne = next(it for it in agg["to_buy"] if it["canonical_name"] == "Schlagsahne")
        self.assertEqual(sahne["amount"], 200.0)
        self.assertEqual(sahne["virtual_pantry_used"], 100.0)
        self.assertEqual(sahne["virtual_pantry_total_needed"], 300.0)
        self.assertEqual(sahne["stock_article_id"], 777)
        self.assertEqual(sahne["stock_status"], "unchecked")

        # 3. virtual_pantry_usage reports both depletions accurately
        usage_by_id = {u["id"]: u for u in agg["virtual_pantry_usage"]}
        self.assertEqual(usage_by_id["vp_steak"]["used_amount"], 150.0)
        self.assertEqual(usage_by_id["vp_steak"]["remaining_amount"], 100.0)
        self.assertEqual(usage_by_id["vp_sahne"]["used_amount"], 100.0)
        self.assertEqual(usage_by_id["vp_sahne"]["remaining_amount"], 0.0)


    def test_virtual_pantry_strict_threshold_week_scoping_and_no_self_consumption(self) -> None:
        # 1. Strict > reserve_pct threshold: 320g/400g = 20% surplus <= 20% reserve -> None
        tomato_pack = {
            "canonical_name": "Cherrytomaten",
            "amount": 320.0,
            "unit": "g",
            "stock_status": "in_stock",
            "stock_packs": 1,
            "stock_package_weight_g": 400.0,
        }
        self.assertIsNone(
            normalizer.compute_item_pack_leftover(tomato_pack, reserve_pct=20.0)
        )

        # 318g/400g = 20.5% (> 20%), raw leftover after 20% reserve = 2g < 5g min threshold -> None
        self.assertIsNone(
            normalizer.compute_item_pack_leftover({**tomato_pack, "amount": 318.0}, reserve_pct=20.0)
        )

        # 310g/400g = 22.5% (> 20%), leftover = 90 - 80 = 10g (>= 5g) -> valid
        edge_ok = normalizer.compute_item_pack_leftover(
            {**tomato_pack, "amount": 310.0}, reserve_pct=20.0
        )
        self.assertIsNotNone(edge_ok)
        assert edge_ok is not None
        self.assertEqual(edge_ok["amount"], 10.0)
        self.assertEqual(edge_ok["surplus_pct"], 22.5)

        # 2. Week-scoped eligibility
        imm = {"id": "vp_imm", "canonical_name": "Feta", "amount": 150.0, "unit": "g"}
        w1 = {
            "id": "vp_w1",
            "canonical_name": "Cherrytomaten",
            "amount": 250.0,
            "unit": "g",
            "source_week_start": "2026-12-14",
        }
        self.assertTrue(normalizer.is_vp_entry_eligible_for_week(imm, "2026-12-14"))
        self.assertTrue(normalizer.is_vp_entry_eligible_for_week(imm, None))
        self.assertTrue(normalizer.is_vp_entry_eligible_for_week(w1, None))  # unspecified target falls back to True
        self.assertFalse(normalizer.is_vp_entry_eligible_for_week(w1, "2026-12-07"))
        self.assertFalse(normalizer.is_vp_entry_eligible_for_week(w1, "2026-12-14"))
        self.assertTrue(normalizer.is_vp_entry_eligible_for_week(w1, "2026-12-21"))
        self.assertEqual(
            [e["id"] for e in normalizer.filter_virtual_pantry_for_week([imm, w1], "2026-12-14")],
            ["vp_imm"],
        )
        self.assertEqual(
            [e["id"] for e in normalizer.filter_virtual_pantry_for_week([imm, w1], "2026-12-21")],
            ["vp_imm", "vp_w1"],
        )

        # 3. Same-week Cherrytomaten 250g surplus (from 2026-12-14) must NOT self-consume 150g in 2026-12-14
        slots = [
            {
                "day_key": "mon",
                "day_short": "Mo",
                "portions_override": 2,
                "recipe": {
                    "recipe_id": "r_tom",
                    "portions": 2,
                    "ingredients": [
                        {"name": "Cherrytomaten", "description": "150 g"},
                        {"name": "Salz", "description": "10 g"},  # always_ignore must skip VP
                    ],
                },
            }
        ]
        vp_with_salt = [
            w1,
            {"id": "vp_salz", "canonical_name": "Salz", "amount": 100.0, "unit": "g"},
        ]
        agg_same = normalizer.aggregate_week_ingredients(
            slots,
            taste_profile=self.profile,
            pantry_config=self.pantry,
            virtual_pantry=vp_with_salt,
            week_start="2026-12-14",
        )
        to_buy_same = {it["canonical_name"]: it for it in agg_same["to_buy"]}
        self.assertIn("Cherrytomaten", to_buy_same)
        self.assertEqual(to_buy_same["Cherrytomaten"]["amount"], 150.0)
        self.assertEqual(agg_same["pantry_covered"], [])
        self.assertEqual(agg_same["virtual_pantry_usage"], [])

        # In week 2026-12-21, Cherrytomaten 250g covers 150g cleanly, while Salz remains ignored
        agg_next = normalizer.aggregate_week_ingredients(
            slots,
            taste_profile=self.profile,
            pantry_config=self.pantry,
            virtual_pantry=vp_with_salt,
            week_start="2026-12-21",
        )
        self.assertEqual(agg_next["to_buy"], [])
        self.assertEqual(
            [it["canonical_name"] for it in agg_next["pantry_covered"]], ["Cherrytomaten"]
        )
        self.assertEqual(agg_next["virtual_pantry_usage"][0]["used_amount"], 150.0)
        self.assertEqual(agg_next["virtual_pantry_usage"][0]["remaining_amount"], 100.0)


if __name__ == "__main__":
    unittest.main()
