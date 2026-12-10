"""Unit tests for automatic LLM translation of non-German Cookidoo recipes."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import importlib.util
from pathlib import Path
import sys
import types
import unittest

from tests import load_component_modules

PACKAGE_NAME = "cookidoo_mealplanner"
PACKAGE_DIR = Path(__file__).resolve().parent.parent


def _load_llm_helper_standalone() -> types.ModuleType:
    """Load llm_helper.py standalone with minimal homeassistant/aiohttp stubs."""
    full_name = f"{PACKAGE_NAME}.llm_helper"
    if full_name in sys.modules:
        return sys.modules[full_name]

    aiohttp_mod = sys.modules.get("aiohttp")
    if aiohttp_mod is None:
        aiohttp_mod = types.ModuleType("aiohttp")
        sys.modules["aiohttp"] = aiohttp_mod
    if not hasattr(aiohttp_mod, "ClientError"):
        aiohttp_mod.ClientError = type("ClientError", (Exception,), {})  # type: ignore[attr-defined]

    if "homeassistant" not in sys.modules:
        sys.modules["homeassistant"] = types.ModuleType("homeassistant")
    ha_core = sys.modules.get("homeassistant.core")
    if ha_core is None:
        ha_core = types.ModuleType("homeassistant.core")
        sys.modules["homeassistant.core"] = ha_core
    if not hasattr(ha_core, "HomeAssistant"):
        ha_core.HomeAssistant = type("HomeAssistant", (), {})  # type: ignore[attr-defined]

    if "homeassistant.helpers" not in sys.modules:
        sys.modules["homeassistant.helpers"] = types.ModuleType("homeassistant.helpers")
    ha_aiohttp = sys.modules.get("homeassistant.helpers.aiohttp_client")
    if ha_aiohttp is None:
        ha_aiohttp = types.ModuleType("homeassistant.helpers.aiohttp_client")
        sys.modules["homeassistant.helpers.aiohttp_client"] = ha_aiohttp
    if not hasattr(ha_aiohttp, "async_get_clientsession"):
        ha_aiohttp.async_get_clientsession = lambda *a, **kw: None  # type: ignore[attr-defined]

    if PACKAGE_NAME not in sys.modules:
        pkg = types.ModuleType(PACKAGE_NAME)
        pkg.__path__ = [str(PACKAGE_DIR)]
        sys.modules[PACKAGE_NAME] = pkg

    spec = importlib.util.spec_from_file_location(full_name, PACKAGE_DIR / "llm_helper.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = mod
    spec.loader.exec_module(mod)
    return mod


const, normalizer, planner = load_component_modules()
llm_helper = _load_llm_helper_standalone()


class TestLlmTranslation(unittest.TestCase):
    """Test non-German detection, LLM translation, fallback, and normalizer integration."""

    def setUp(self) -> None:
        self.polish_recipe = {
            "recipe_id": "r78401",
            "title": "Płomyki z szynką parmeńską",
            "image_url": "https://assets.tmecosys.com/image/upload/t_web_rdp_recipe_584x480_1_5x/r78401.jpg",
            "rating": 4.8,
            "rating_count": 320,
            "active_time_min": 15,
            "total_time_min": 35,
            "portions": 2,
            "categories": ["Pieczywo", "Przekąski"],
            "collections": [],
            "ingredients": [
                {"name": "mąki pszennej", "description": "170 g", "preparation": ""},
                {"name": "wody", "description": "90 g", "preparation": ""},
                {"name": "soli", "description": "0.5 łyżeczki", "preparation": ""},
                {"name": "ząbek czosnku", "description": "1", "preparation": ""},
                {"name": "szynki parmeńskiej", "description": "8 - 10 plastrów", "preparation": ""},
                {"name": "sera żółtego", "description": "120 g", "preparation": ""},
                {"name": "pieprzu czarnego, mielonego", "description": "2 szczypty", "preparation": ""},
                {"name": "szczypiorku, świeżego", "description": "2 łyżki", "preparation": ""},
            ],
            "cookidoo_url": "https://cookidoo.de/recipes/recipe/de-DE/r78401",
            "is_favorite": False,
        }
        self.spanish_recipe = {
            "recipe_id": "r57905",
            "title": "Coca de cebolla",
            "portions": 4,
            "categories": ["Masas"],
            "ingredients": [
                {"name": "de cebolla", "description": "300 g", "preparation": ""},
                {"name": "de azúcar", "description": "1 cucharadita", "preparation": ""},
                {"name": "de harina de fuerza", "description": "450 g", "preparation": ""},
            ],
        }
        self.german_recipe = {
            "recipe_id": "r904664",
            "title": "Thai Tom Yum",
            "categories": ["Asiatisch", "Suppen"],
            "ingredients": [
                {"name": "Garnelen", "description": "300 g", "preparation": ""},
                {"name": "Kokosmilch", "description": "400 ml", "preparation": ""},
                {"name": "Wasser", "description": "500 g", "preparation": ""},
                {"name": "Fischsauce", "description": "2 EL", "preparation": ""},
            ],
        }

    def test_recipe_needs_translation_detection(self) -> None:
        self.assertTrue(llm_helper.recipe_needs_translation(self.polish_recipe))
        self.assertTrue(llm_helper.recipe_needs_translation(self.spanish_recipe))
        self.assertTrue(
            llm_helper.recipe_needs_translation(
                {
                    "recipe_id": "r_en",
                    "title": "Creamy Garlic Chicken",
                    "ingredients": [
                        {"name": "chicken breast", "description": "500 g", "preparation": ""},
                        {"name": "garlic", "description": "2 cloves", "preparation": ""},
                        {"name": "olive oil", "description": "1 tbsp", "preparation": ""},
                    ],
                }
            )
        )

        # German dishes (even with international names or Jalapeño) must NOT trigger
        self.assertFalse(llm_helper.recipe_needs_translation(self.german_recipe))
        self.assertFalse(
            llm_helper.recipe_needs_translation(
                {
                    "recipe_id": "r_de_cf",
                    "title": "Crème fraîche Flammkuchen",
                    "ingredients": [
                        {"name": "Crème fraîche", "description": "150 g", "preparation": ""},
                        {"name": "Weizenmehl", "description": "200 g", "preparation": ""},
                        {"name": "Zwiebeln", "description": "2 Stück", "preparation": ""},
                    ],
                }
            )
        )
        self.assertFalse(
            llm_helper.recipe_needs_translation(
                {
                    "recipe_id": "r_de_jal",
                    "title": "Chili con Carne",
                    "ingredients": [
                        {"name": "Rinderhackfleisch", "description": "500 g", "preparation": ""},
                        {"name": "Jalapeño", "description": "1 Stück", "preparation": ""},
                        {"name": "Kidneybohnen", "description": "1 Dose", "preparation": ""},
                    ],
                }
            )
        )

        already_translated = dict(self.polish_recipe, translated_to="de")
        self.assertFalse(llm_helper.recipe_needs_translation(already_translated))

    def test_translate_polish_and_spanish_recipes_and_normalize_downstream(self) -> None:
        helper = llm_helper.LocalLlmHelper(
            None, base_url="http://localhost:11434", model="qwen2.5"
        )
        seen_calls: list[dict] = []

        async def _fake_chat_json(system_prompt: str, user_payload: dict, *, timeout_seconds: float = 25.0, **_kwargs) -> dict:
            seen_calls.append(user_payload)
            if user_payload["title"] == "Coca de cebolla":
                return {
                    "title": "Zwiebel-Coca",
                    "categories": ["Herzhaft backen"],
                    "ingredients": [
                        {"idx": 0, "name": "Zwiebeln", "description": "300 g", "preparation": ""},
                        {"idx": 1, "name": "Zucker", "description": "1 TL", "preparation": ""},
                        {"idx": 2, "name": "Weizenmehl Type 550", "description": "450 g", "preparation": ""},
                    ],
                }
            return {
                "title": "Flammkuchen mit Parmaschinken",
                "categories": ["Herzhaft backen", "Snacks"],
                "ingredients": [
                    {"idx": 0, "name": "Weizenmehl", "description": "170 g", "preparation": ""},
                    {"idx": 1, "name": "Wasser", "description": "90 g", "preparation": ""},
                    {"idx": 2, "name": "Salz", "description": "0.5 TL", "preparation": ""},
                    {"idx": 3, "name": "Knoblauchzehe", "description": "1", "preparation": ""},
                    {"idx": 4, "name": "Parmaschinken", "description": "8 - 10 Scheiben", "preparation": ""},
                    {"idx": 5, "name": "Gouda", "description": "120 g", "preparation": ""},
                    {"idx": 6, "name": "Schwarzer Pfeffer", "description": "2 Prisen", "preparation": "gemahlen"},
                    {"idx": 7, "name": "Schnittlauch", "description": "2 EL", "preparation": "frisch"},
                ],
            }

        helper._chat_json = _fake_chat_json  # type: ignore[method-assign]

        results = asyncio.run(
            helper.async_translate_recipes_batch(
                [self.polish_recipe, self.german_recipe, self.spanish_recipe]
            )
        )
        # Only Polish + Spanish recipes triggered LLM calls; German recipe was skipped
        self.assertEqual(len(seen_calls), 2)
        tr_pl, untouched_de, tr_es = results

        self.assertEqual(tr_pl["title"], "Flammkuchen mit Parmaschinken")
        self.assertEqual(tr_pl["original_title"], "Płomyki z szynką parmeńską")
        self.assertEqual(tr_pl["translated_to"], "de")
        self.assertEqual(tr_pl["recipe_id"], "r78401")
        self.assertEqual(tr_pl["image_url"], self.polish_recipe["image_url"])
        self.assertEqual(tr_pl["rating"], 4.8)
        self.assertEqual(untouched_de, self.german_recipe)
        self.assertEqual(tr_es["title"], "Zwiebel-Coca")
        self.assertEqual(tr_es["original_title"], "Coca de cebolla")
        self.assertEqual(tr_es["translated_to"], "de")

        # Slot summary preserves translation metadata
        summary_pl = planner._slot_recipe_summary(tr_pl)
        summary_es = planner._slot_recipe_summary(tr_es)
        self.assertEqual(summary_pl["translated_to"], "de")
        self.assertEqual(summary_pl["original_title"], "Płomyki z szynką parmeńską")
        self.assertFalse(llm_helper.recipe_needs_translation(summary_pl))

        # Downstream normalizer treats Wasser/Salz/Pfeffer/Zucker as ignored,
        # Knoblauch/Zwiebeln as pantry_check, 2 EL Schnittlauch as trace unit,
        # and applies gluten-free substitution on Weizenmehl & Weizenmehl Type 550!
        gf_profile = deepcopy(const.DEFAULT_TASTE_PROFILE)
        gf_profile["substitutions"] = {"Weizenmehl": "Glutenfreies Mehl"}
        agg = normalizer.aggregate_week_ingredients(
            [
                {"day_key": "mon", "day_short": "Mo", "portions_override": 2, "recipe": summary_pl},
                {"day_key": "tue", "day_short": "Di", "portions_override": 4, "recipe": summary_es},
            ],
            taste_profile=gf_profile,
            pantry_config=deepcopy(const.DEFAULT_PANTRY_CONFIG),
        )
        to_buy_by_name = {it["canonical_name"]: it for it in agg["to_buy"]}
        ignored_names = {it["canonical_name"] for it in agg["ignored"]}
        pantry_names = {it["canonical_name"] for it in agg["pantry_check"]}

        self.assertIn("Glutenfreies Mehl", to_buy_by_name)
        self.assertEqual(to_buy_by_name["Glutenfreies Mehl"]["amount"], 620.0)
        self.assertIn("Gouda", to_buy_by_name)
        self.assertIn("Parmaschinken", to_buy_by_name)
        # 2 łyżki -> 2 EL is correctly recognized as a trace unit in German and suppressed
        self.assertNotIn("Schnittlauch", to_buy_by_name)
        self.assertIn("Wasser", ignored_names)
        self.assertIn("Salz", ignored_names)
        self.assertIn("Zucker", ignored_names)
        self.assertIn("Knoblauch", pantry_names)
        self.assertIn("Zwiebeln", pantry_names)

    def test_translate_fallback_when_unconfigured_or_error(self) -> None:
        unconfigured = llm_helper.LocalLlmHelper(None, base_url="")
        res1 = asyncio.run(unconfigured.async_translate_recipe_to_german(self.polish_recipe))
        self.assertEqual(res1, self.polish_recipe)
        self.assertNotIn("translated_to", res1)

        failing = llm_helper.LocalLlmHelper(None, base_url="http://localhost:11434")

        async def _fail_chat(*args, **kwargs):
            return None

        failing._chat_json = _fail_chat  # type: ignore[method-assign]
        res2 = asyncio.run(failing.async_translate_recipe_to_german(self.polish_recipe))
        self.assertEqual(res2, self.polish_recipe)
        self.assertNotIn("translated_to", res2)


    def test_live_polish_spanish_italian_detection_think_strip_and_retry(self) -> None:
        self.assertTrue(
            llm_helper.recipe_needs_translation(
                {"recipe_id": "r702848", "title": "Chleb twarogowy z jajkami (niskowęglowodanowy)", "ingredients": []}
            )
        )
        self.assertTrue(
            llm_helper.recipe_needs_translation(
                {"recipe_id": "r55171", "title": "Masa básica de pizza", "ingredients": []}
            )
        )
        self.assertTrue(
            llm_helper.recipe_needs_translation(
                {"recipe_id": "r107583", "title": "Dolce di carote e mandorle", "ingredients": []}
            )
        )
        self.assertFalse(
            llm_helper.recipe_needs_translation(
                {"recipe_id": "r_de", "title": "Chili con Carne", "ingredients": []}
            )
        )
        for rid, title in (
            ("r72560", "Warm Mediterranean couscous salad"),
            ("r256779", "Crevettes au curry et coco"),
            ("r787451", "Pâtes au pesto à l'italienne et tomates cerises confites (végétarien)"),
            ("r151087", "Riz méditerranéen aux moules et au chorizo"),
            ("r752656", "Bowl de garbanzos con salsa de cacahuate (vegano)"),
            ("r490447", "Creamy coconut chicken curry (TM6)"),
            ("r783956", "Massa à italiana com pesto e tomate-cereja confitado (vegetariana)"),
            ("r695035", "Mediterranean Shrimp and Orzo Soup"),
        ):
            self.assertTrue(
                llm_helper.recipe_needs_translation({"recipe_id": rid, "title": title, "ingredients": []}),
                msg=f"Expected foreign detection for {rid}: {title}",
            )

        # <think> reasoning tags containing braces must not break JSON extraction
        parsed = llm_helper._extract_json_object(
            '<think>Let me map {foo: bar} carefully.</think>\n```json\n{"title": "Quarkbrot"}\n```'
        )
        self.assertEqual(parsed, {"title": "Quarkbrot"})

        # Transient failure triggers 1 automatic retry
        helper = llm_helper.LocalLlmHelper(None, base_url="http://localhost:11434")
        calls = 0

        async def _flaky_chat(system_prompt, user_payload, timeout_seconds=60.0, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return None
            return {
                "title": "Quarkbrot mit Eiern (Low-Carb)",
                "categories": ["Herzhaftes Gebäck"],
                "ingredients": [
                    {"idx": 0, "name": "Eier", "description": "5", "preparation": ""}
                ],
            }

        helper._chat_json = _flaky_chat  # type: ignore[method-assign]
        res = asyncio.run(
            helper.async_translate_recipe_to_german(
                {
                    "recipe_id": "r702848",
                    "title": "Chleb twarogowy z jajkami (niskowęglowodanowy)",
                    "ingredients": [{"name": "jajek", "description": "5", "preparation": ""}],
                }
            )
        )
        self.assertEqual(calls, 2)
        self.assertEqual(res["translated_to"], "de")
        self.assertEqual(res["title"], "Quarkbrot mit Eiern (Low-Carb)")

if __name__ == "__main__":
    unittest.main()
