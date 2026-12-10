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


if __name__ == "__main__":
    unittest.main()
