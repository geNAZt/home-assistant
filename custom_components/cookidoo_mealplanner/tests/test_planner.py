"""Unit tests for HelloFresh-style weekly meal curation, discovery ratio, and synergy scoring."""

from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
import unittest
from unittest import mock

from tests import load_component_modules

const, _normalizer, planner = load_component_modules()


def _make_recipe(
    rid: str,
    title: str,
    active_min: int,
    categories: list[str],
    ingredients: list[dict[str, str]],
    *,
    rating: float | None = 4.6,
    rating_count: int = 120,
    is_favorite: bool = False,
    collections: list[str] | None = None,
) -> dict:
    return {
        "recipe_id": rid,
        "title": title,
        "image_url": f"https://example.com/{rid}.jpg",
        "thumbnail_url": f"https://example.com/{rid}_t.jpg",
        "rating": rating,
        "rating_count": rating_count,
        "active_time_min": active_min,
        "total_time_min": active_min + 15,
        "portions": 2,
        "categories": categories,
        "collections": collections if collections is not None else (["Favoriten"] if is_favorite else []),
        "ingredients": ingredients,
        "cookidoo_url": f"https://cookidoo.de/recipes/recipe/de-DE/{rid}",
        "source": "favorite" if is_favorite else "catalog",
        "is_favorite": is_favorite,
    }


class TestPlanner(unittest.TestCase):
    """Test suite for planner.py."""

    def setUp(self) -> None:
        self.profile = deepcopy(const.DEFAULT_TASTE_PROFILE)
        self.profile["disliked_ingredients"] = ["Rosenkohl"]
        self.profile["substitutions"] = {
            "Spaghetti": "Glutenfreie Spaghetti",
            "Weizenmehl": "Glutenfreies Mehl",
        }
        self.pantry = deepcopy(const.DEFAULT_PANTRY_CONFIG)

        self.pool = {
            "r_thai": _make_recipe(
                "r_thai",
                "Rotes Thai-Curry mit Hähnchen",
                20,
                ["Asiatisch & Curry", "Hähnchen"],
                [
                    {"name": "Kokosmilch", "description": "200 ml"},
                    {"name": "Koriander", "description": "1 Bund"},
                    {"name": "Hähnchenbrustfilet", "description": "300 g"},
                ],
                rating=4.8,
                is_favorite=True,
            ),
            "r_soup": _make_recipe(
                "r_soup",
                "Süßkartoffel-Kokos-Suppe",
                25,
                ["Vegetarisch", "One-Pot"],
                [
                    {"name": "Kokosmilch", "description": "200 ml"},
                    {"name": "Koriander", "description": "1 Bund"},
                    {"name": "Süßkartoffeln", "description": "400 g"},
                ],
                rating=4.6,
                is_favorite=False,
            ),
            "r_med": _make_recipe(
                "r_med",
                "Mediterrane Gemüsepfanne mit Feta",
                25,
                ["Mediterran", "Vegetarisch"],
                [
                    {"name": "Zucchini", "description": "1 Stück"},
                    {"name": "Paprika", "description": "2 Stück"},
                    {"name": "Feta", "description": "150 g"},
                ],
                rating=4.5,
                is_favorite=False,
            ),
            "r_rice": _make_recipe(
                "r_rice",
                "Lachs-Reispfanne",
                20,
                ["Reisgerichte"],
                [
                    {"name": "Lachsfilet", "description": "300 g"},
                    {"name": "Basmatireis", "description": "200 g"},
                    {"name": "Limette", "description": "1 Stück"},
                ],
                rating=4.7,
                is_favorite=False,
            ),
            "r_pot": _make_recipe(
                "r_pot",
                "Kartoffel-Gemüse-One-Pot",
                25,
                ["Kartoffeln", "One-Pot"],
                [
                    {"name": "Kartoffeln", "description": "500 g"},
                    {"name": "Paprika", "description": "1 Stück"},
                    {"name": "Crème fraîche", "description": "150 g"},
                ],
                rating=4.4,
                is_favorite=False,
            ),
            "r_pasta": _make_recipe(
                "r_pasta",
                "Pasta Pesto",
                15,
                ["Vegetarisch"],
                [
                    {"name": "Spaghetti", "description": "250 g"},
                    {"name": "Pesto", "description": "100 g"},
                ],
                rating=4.5,
                is_favorite=False,
            ),
            "r_low_rating": _make_recipe(
                "r_low_rating",
                "Schlecht bewertetes Gericht",
                20,
                ["Schnell"],
                [{"name": "Tomaten", "description": "300 g"}],
                rating=3.2,
                is_favorite=False,
            ),
            "r_disliked": _make_recipe(
                "r_disliked",
                "Winterlicher Gemüseauflauf",
                25,
                ["Vegetarisch"],
                [
                    {"name": "Rosenkohl", "description": "400 g"},
                    {"name": "Sahne", "description": "200 ml"},
                ],
                rating=4.6,
            ),
            "r_banned": _make_recipe(
                "r_banned",
                "Gebanntes Rezept",
                15,
                ["Schnell"],
                [{"name": "Tomaten", "description": "300 g"}],
                rating=4.9,
            ),
            "r_slow": _make_recipe(
                "r_slow",
                "Aufwendiger Sonntagsbraten",
                90,
                ["Fleisch"],
                [{"name": "Rindfleisch", "description": "800 g"}],
                rating=4.7,
            ),
        }
        self.profile["banned_recipe_ids"] = ["r_banned"]

    def test_filter_candidates_excludes_banned_disliked_and_low_rated(self) -> None:
        today = date(2026, 12, 9)
        history = [
            {
                "recipe_id": "r_pasta",
                "cooked_date": (today - timedelta(days=20)).isoformat(),
            },
            {
                "recipe_id": "r_med",
                "cooked_date": (today - timedelta(days=50)).isoformat(),
            },
        ]
        allowed, recent = planner.filter_candidates(
            self.pool, self.profile, history, reference_date=today
        )
        allowed_ids = {r["recipe_id"] for r in allowed}
        self.assertNotIn("r_banned", allowed_ids)
        self.assertNotIn("r_disliked", allowed_ids)
        self.assertNotIn("r_low_rating", allowed_ids)
        self.assertIn("r_thai", allowed_ids)
        # 20 days < 6 weeks cooldown -> in cooldown; 50 days > 6 weeks -> clear
        self.assertIn("r_pasta", recent)
        self.assertNotIn("r_med", recent)

    def test_generate_week_preserves_locked_slots_and_computes_synergy(self) -> None:
        existing = {
            "week_start": "2026-12-14",
            "slots": [
                {
                    "day_key": "mon",
                    "locked": True,
                    "portions_override": 4,
                    "recipe": self.pool["r_thai"],
                }
            ],
        }
        draft = planner.generate_week_plan(
            recipe_pool=self.pool,
            taste_profile=self.profile,
            pantry_config=self.pantry,
            cooking_history=[],
            existing_draft=existing,
            target_week_start=date(2026, 12, 14),
        )
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(len(draft["slots"]), 5)
        mon = draft["slots"][0]
        self.assertEqual(mon["day_key"], "mon")
        self.assertTrue(mon["locked"])
        self.assertEqual(mon["portions_override"], 4)
        self.assertEqual(mon["recipe"]["recipe_id"], "r_thai")
        self.assertEqual(mon["recipe"]["discovery_badge"], "Euer Favorit")
        self.assertEqual(mon["recipe"]["rating"], 4.8)

        planned_ids = [s["recipe"]["recipe_id"] for s in draft["slots"] if s.get("recipe")]
        self.assertNotIn("r_banned", planned_ids)
        self.assertNotIn("r_disliked", planned_ids)
        self.assertNotIn("r_low_rating", planned_ids)
        if "r_soup" in planned_ids:
            self.assertIsNotNone(mon["synergy_badge"])
            self.assertIn("Kokosmilch", mon["synergy_badge"])

    def test_swap_slot_smart_and_direct_recipe_id(self) -> None:
        draft = planner.generate_week_plan(
            recipe_pool=self.pool,
            taste_profile=self.profile,
            pantry_config=self.pantry,
            cooking_history=[],
            target_week_start=date(2026, 12, 14),
        )
        orig_tue = draft["slots"][1]["recipe"]["recipe_id"]
        planner.swap_slot_recipe(
            draft,
            "tue",
            recipe_pool=self.pool,
            taste_profile=self.profile,
            pantry_config=self.pantry,
            cooking_history=[],
            mode="smart",
        )
        new_tue = draft["slots"][1]["recipe"]["recipe_id"]
        self.assertNotEqual(new_tue, orig_tue)

        # Even without mode="search", passing recipe_id directly replaces the slot
        planner.swap_slot_recipe(
            draft,
            "tue",
            recipe_pool=self.pool,
            taste_profile=self.profile,
            pantry_config=self.pantry,
            cooking_history=[],
            recipe_id="r_pasta",
        )
        self.assertEqual(draft["slots"][1]["recipe"]["recipe_id"], "r_pasta")
        self.assertEqual(draft["slots"][1]["recipe"]["discovery_badge"], "Neu entdeckt")
        self.assertIn("Spaghetti → Glutenfreie Spaghetti", draft["slots"][1]["substitutions"])

    def test_out_of_stock_penalty_prefers_in_stock_dishes(self) -> None:
        synergy_cache: dict[str, set[str]] = {}
        score_in_stock = planner.score_recipe_for_slot(
            self.pool["r_med"],
            "mon",
            self.profile,
            [],
            self.pantry,
            set(),
            synergy_cache,
            out_of_stock_terms={"lachsfilet"},
        )
        score_oos = planner.score_recipe_for_slot(
            self.pool["r_rice"],
            "mon",
            self.profile,
            [],
            self.pantry,
            set(),
            synergy_cache,
            out_of_stock_terms={"lachsfilet"},
        )
        self.assertGreater(score_in_stock, score_oos)

    def test_llm_picks_ignore_banned_and_unknown_ids(self) -> None:
        draft = planner.generate_week_plan(
            recipe_pool=self.pool,
            taste_profile=self.profile,
            pantry_config=self.pantry,
            cooking_history=[],
            target_week_start=date(2026, 12, 14),
            llm_selected_ids=["r_banned", "does_not_exist", "r_med", "r_rice"],
        )
        planned_ids = [s["recipe"]["recipe_id"] for s in draft["slots"] if s.get("recipe")]
        self.assertNotIn("r_banned", planned_ids)
        self.assertIn("r_med", planned_ids)
        self.assertIn("r_rice", planned_ids)

    def test_compute_target_week_start(self) -> None:
        self.assertEqual(
            planner.compute_target_week_start(date(2026, 12, 9)),
            date(2026, 12, 14),
        )
        self.assertEqual(
            planner.compute_target_week_start(date(2026, 12, 8)),
            date(2026, 12, 7),
        )

    def test_virtual_pantry_scoring_weight_depletion_and_badges(self) -> None:
        vp = [{"id": "vp_feta", "canonical_name": "Feta", "amount": 150.0, "unit": "g"}]
        self.assertTrue(
            planner.recipe_matches_virtual_pantry(
                self.pool["r_med"], self.profile, self.pantry, vp
            )
        )
        self.assertFalse(
            planner.recipe_matches_virtual_pantry(
                self.pool["r_pasta"], self.profile, self.pantry, vp
            )
        )

        prof_0 = {**deepcopy(self.profile), "synergy_weight": 0, "tag_weight": 0}
        prof_50 = {**deepcopy(self.profile), "synergy_weight": 50, "tag_weight": 0}
        prof_100 = {**deepcopy(self.profile), "synergy_weight": 100, "tag_weight": 0}

        base_0 = planner.score_recipe_for_slot(
            self.pool["r_med"], "mon", prof_0, [], self.pantry, set(), {}, virtual_pantry=vp
        )
        base_0_no_vp = planner.score_recipe_for_slot(
            self.pool["r_med"], "mon", prof_0, [], self.pantry, set(), {}, virtual_pantry=[]
        )
        self.assertEqual(base_0, base_0_no_vp)

        sc_50 = planner.score_recipe_for_slot(
            self.pool["r_med"], "mon", prof_50, [], self.pantry, set(), {}, virtual_pantry=vp
        )
        sc_100 = planner.score_recipe_for_slot(
            self.pool["r_med"], "mon", prof_100, [], self.pantry, set(), {}, virtual_pantry=vp
        )
        self.assertGreater(sc_50, base_0)
        self.assertGreater(sc_100, sc_50)

        # Sequential depletion: once r_med consumes all 150g Feta, a second Feta dish loses the leftover bonus
        r_feta2 = _make_recipe(
            "r_feta2",
            "Griechischer Bauernsalat",
            15,
            ["Salate"],
            [{"name": "Feta", "description": "150 g"}],
            rating=4.5,
        )
        sc_fresh_vp = planner.score_recipe_for_slot(
            r_feta2, "tue", prof_100, [], self.pantry, set(), {}, virtual_pantry=vp
        )
        sc_depleted_vp = planner.score_recipe_for_slot(
            r_feta2,
            "tue",
            prof_100,
            [self.pool["r_med"]],
            self.pantry,
            set(),
            {},
            virtual_pantry=vp,
        )
        self.assertGreater(sc_fresh_vp, sc_depleted_vp)

        # Slot badges respect sequential depletion across days (only first dish gets Feta badge)
        badges = planner.compute_slot_pantry_badges(
            [
                {"day_key": "mon", "portions_override": 2, "recipe": self.pool["r_med"]},
                {"day_key": "tue", "portions_override": 2, "recipe": r_feta2},
            ],
            self.profile,
            self.pantry,
            virtual_pantry=vp,
        )
        self.assertIn("mon", badges)
        self.assertIn("Feta", badges["mon"])
        self.assertIn("aus Vorrat", badges["mon"])
        self.assertNotIn("tue", badges)


    def test_virtual_pantry_week_scoping_in_planner(self) -> None:
        vp_scoped = [
            {
                "id": "vp_feta_w1",
                "canonical_name": "Feta",
                "amount": 150.0,
                "unit": "g",
                "source_week_start": "2026-12-14",
            }
        ]
        # Same week (2026-12-14) or None -> not eligible
        self.assertFalse(
            planner.recipe_matches_virtual_pantry(
                self.pool["r_med"],
                self.profile,
                self.pantry,
                vp_scoped,
                target_week_start="2026-12-14",
            )
        )
        # Subsequent week (2026-12-21) -> eligible
        self.assertTrue(
            planner.recipe_matches_virtual_pantry(
                self.pool["r_med"],
                self.profile,
                self.pantry,
                vp_scoped,
                target_week_start="2026-12-21",
            )
        )

        prof_100 = {**deepcopy(self.profile), "synergy_weight": 100, "tag_weight": 0}
        sc_same = planner.score_recipe_for_slot(
            self.pool["r_med"],
            "mon",
            prof_100,
            [],
            self.pantry,
            set(),
            {},
            virtual_pantry=vp_scoped,
            target_week_start="2026-12-14",
        )
        sc_next = planner.score_recipe_for_slot(
            self.pool["r_med"],
            "mon",
            prof_100,
            [],
            self.pantry,
            set(),
            {},
            virtual_pantry=vp_scoped,
            target_week_start="2026-12-21",
        )
        self.assertGreater(sc_next, sc_same)

        badges_same = planner.compute_slot_pantry_badges(
            [{"day_key": "mon", "portions_override": 2, "recipe": self.pool["r_med"]}],
            self.profile,
            self.pantry,
            virtual_pantry=vp_scoped,
            week_start="2026-12-14",
        )
        self.assertEqual(badges_same, {})

        badges_next = planner.compute_slot_pantry_badges(
            [{"day_key": "mon", "portions_override": 2, "recipe": self.pool["r_med"]}],
            self.profile,
            self.pantry,
            virtual_pantry=vp_scoped,
            week_start="2026-12-21",
        )
        self.assertIn("mon", badges_next)
        self.assertIn("Feta", badges_next["mon"])


    def test_refresh_draft_metadata_reuses_valid_alternatives_queue(self) -> None:
        pool = {}
        for i in range(6):
            rid = f"alt_{i}"
            pool[rid] = _make_recipe(
                rid,
                f"Gericht {i} mit Hähnchen",
                20,
                ["Hähnchen"],
                [{"name": "Kokosmilch", "description": "200 ml"}],
            )
        active = _make_recipe(
            "active_mon",
            "Aktuelles Gericht Mon",
            25,
            ["Vegetarisch"],
            [{"name": "Süßkartoffeln", "description": "400 g"}],
        )
        full_pool = dict(pool)
        full_pool["active_mon"] = active
        original_queue = [f"alt_{i}" for i in reversed(range(6))]

        def make_draft() -> dict:
            return {
                "week_start": "2026-12-14",
                "slots": [
                    {
                        "day_key": "mon",
                        "day_label": "Montag",
                        "recipe": planner._slot_recipe_summary(active),
                        "portions_override": 2,
                        "suggestions": [],
                        "alternatives_queue": list(original_queue),
                    }
                ],
            }

        # Non-force refresh keeps a valid queue untouched and skips rebuild entirely
        draft = make_draft()
        with mock.patch.object(planner, "build_alternatives_queue", side_effect=AssertionError("should not rebuild")):
            planner.refresh_draft_metadata(draft, full_pool, self.profile, self.pantry, [])
        self.assertEqual(draft["slots"][0]["alternatives_queue"], original_queue)

        # Force refresh for this day triggers rebuild even though the queue is valid
        draft = make_draft()
        with mock.patch.object(planner, "build_alternatives_queue", return_value=["forced_alt"]) as m:
            planner.refresh_draft_metadata(
                draft,
                full_pool,
                self.profile,
                self.pantry,
                [],
                force_refresh_suggestions_day="mon",
            )
        self.assertTrue(m.called)
        self.assertEqual(draft["slots"][0]["alternatives_queue"], ["forced_alt"])

        # force_refresh_all_queues also rebuilds untouched slots
        draft = make_draft()
        with mock.patch.object(planner, "build_alternatives_queue", return_value=["all_forced_alt"]) as m2:
            planner.refresh_draft_metadata(
                draft,
                full_pool,
                self.profile,
                self.pantry,
                [],
                force_refresh_all_queues=True,
            )
        self.assertTrue(m2.called)
        self.assertEqual(draft["slots"][0]["alternatives_queue"], ["all_forced_alt"])


    def test_rank_top_k_shortlist_preserves_boost_ids(self) -> None:
        pool = {}
        for i in range(360):
            rid = f"rk_{i}"
            pool[rid] = _make_recipe(
                rid,
                f"Gericht {i} mit Hähnchen",
                20 + (i % 5),
                ["Hähnchen"],
                [{"name": "Kokosmilch", "description": "200 ml"}],
            )
        boosted_rid = "rk_7"
        ctx = planner._ScoringContext(self.profile, self.pantry, set(), {})
        ranked = planner._rank_top_k_with_ctx(
            list(pool.values()),
            False,
            ctx,
            [],
            limit=12,
            jitter=0.0,
            boost_ids={boosted_rid},
        )

        expected = sorted(
            (
                (
                    planner.score_recipe_for_slot(r, "mon", self.profile, [], self.pantry, set(), {})
                    + (40.0 if r["recipe_id"] == boosted_rid else 0.0),
                    r["recipe_id"],
                )
                for r in pool.values()
            ),
            key=lambda t: t[0],
            reverse=True,
        )
        ranked_ids = [r["recipe_id"] for _, r in ranked]
        # The >300 candidates exceed the shortlist cap; boost retention keeps rk_7 in results and ranking matches brute force
        self.assertIn(boosted_rid, ranked_ids)
        self.assertEqual(ranked_ids, [rid for _, rid in expected[:12]])


if __name__ == "__main__":
    unittest.main()
