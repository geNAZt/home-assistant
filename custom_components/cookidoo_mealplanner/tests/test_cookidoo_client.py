"""Unit tests for CookidooMealplannerClient cookidoo-api 0.18.4 compatibility."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import date
import importlib.util
from pathlib import Path
import sys
import types
import unittest

PACKAGE_NAME = "cookidoo_mealplanner"
PACKAGE_DIR = Path(__file__).resolve().parent.parent


def _load_cookidoo_client_with_0184_stubs() -> types.ModuleType:
    """Load cookidoo_client using strictly cookidoo-api 0.18.4 top-level exports."""
    for name in list(sys.modules):
        if name.startswith("cookidoo_mealplanner.cookidoo_client"):
            del sys.modules[name]

    # Minimal aiohttp stub
    aiohttp_mod = types.ModuleType("aiohttp")
    aiohttp_mod.ClientSession = type("ClientSession", (), {})  # type: ignore[attr-defined]
    aiohttp_mod.CookieJar = type("CookieJar", (), {"__init__": lambda self, **kw: None})  # type: ignore[attr-defined]
    sys.modules["aiohttp"] = aiohttp_mod

    # Strict cookidoo-api 0.18.4 __init__ exports (NO CookidooCustomRecipe at top level!)
    c_api = types.ModuleType("cookidoo_api")
    for sym in (
        "Cookidoo",
        "CookidooAuthData",
        "CookidooAuthException",
        "CookidooConfig",
        "CookidooException",
        "CookidooParseException",
        "CookidooRequestException",
        "CookidooShoppingRecipeDetails",
    ):
        cls = type(sym, (Exception,) if "Exception" in sym else (), {})
        setattr(c_api, sym, cls)
    c_api.get_localization_options = lambda **kw: []  # type: ignore[attr-defined]
    sys.modules["cookidoo_api"] = c_api

    # Minimal homeassistant stubs
    ha = types.ModuleType("homeassistant")
    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = type("HomeAssistant", (), {})  # type: ignore[attr-defined]
    ha_core.callback = lambda fn: fn  # type: ignore[attr-defined]
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_aiohttp = types.ModuleType("homeassistant.helpers.aiohttp_client")
    ha_aiohttp.async_create_clientsession = lambda *a, **kw: None  # type: ignore[attr-defined]
    sys.modules["homeassistant"] = ha
    sys.modules["homeassistant.core"] = ha_core
    sys.modules["homeassistant.helpers"] = ha_helpers
    sys.modules["homeassistant.helpers.aiohttp_client"] = ha_aiohttp

    if PACKAGE_NAME not in sys.modules:
        pkg = types.ModuleType(PACKAGE_NAME)
        pkg.__path__ = [str(PACKAGE_DIR)]
        sys.modules[PACKAGE_NAME] = pkg
    if f"{PACKAGE_NAME}.const" not in sys.modules:
        const_spec = importlib.util.spec_from_file_location(
            f"{PACKAGE_NAME}.const", PACKAGE_DIR / "const.py"
        )
        assert const_spec and const_spec.loader
        const_mod = importlib.util.module_from_spec(const_spec)
        sys.modules[f"{PACKAGE_NAME}.const"] = const_mod
        const_spec.loader.exec_module(const_mod)

    spec = importlib.util.spec_from_file_location(
        f"{PACKAGE_NAME}.cookidoo_client", PACKAGE_DIR / "cookidoo_client.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"{PACKAGE_NAME}.cookidoo_client"] = mod
    spec.loader.exec_module(mod)
    return mod


cookidoo_client = _load_cookidoo_client_with_0184_stubs()


@dataclass
class _Nutrition:
    number: float
    type: str
    unittype: str


@dataclass
class _RecipeNutrition:
    nutritions: list[_Nutrition]
    quantity: int = 1
    unit_notation: str = "Portion"


@dataclass
class _NutritionGroup:
    name: str
    recipe_nutritions: list[_RecipeNutrition]


@dataclass
class _Ingredient0184:
    """CookidooIngredient in cookidoo-api 0.18.4 has NO .preparation attribute."""

    id: str
    name: str
    description: str


@dataclass
class _CalendarDayRecipe:
    id: str
    name: str
    total_time: int = 1800
    thumbnail: str | None = None
    image: str | None = None
    url: str = ""


@dataclass
class _CalendarDay:
    id: str
    title: str
    recipes: list[_CalendarDayRecipe]
    customer_recipe_ids: list[str] = field(default_factory=list)


class TestCookidooClientCompat(unittest.TestCase):
    """Verify compatibility with cookidoo-api 0.18.4."""

    def test_details_to_pool_entry_without_preparation_and_assethost(self) -> None:
        details = types.SimpleNamespace(
            id="r621842",
            name="Hähnchen-Kokos-Curry",
            image="https://{assethost}/image/upload/{transformation}/curry.jpg",
            thumbnail="https://{assethost}/image/upload/{transformation}/curry.jpg",
            active_time=1500,
            total_time=2400,
            serving_size=4,
            categories=[types.SimpleNamespace(name="Fleisch")],
            collections=[],
            ingredients=[
                _Ingredient0184(
                    id="ing1",
                    name="Hähnchenbrustfilet",
                    description="600 g, in Stücken",
                )
            ],
            nutrition_groups=[],
            url="https://cookidoo.de/recipes/recipe/de-DE/r621842",
        )
        entry = cookidoo_client._details_to_pool_entry(
            details, catalog_hint={"rating": 4.68, "rating_count": 11721}
        )
        self.assertEqual(
            entry["image_url"],
            "https://assets.tmecosys.com/image/upload/t_web_rdp_recipe_584x480_1_5x/curry.jpg",
        )
        self.assertEqual(
            entry["thumbnail_url"],
            "https://assets.tmecosys.com/image/upload/t_web_shared_recipe_221x240/curry.jpg",
        )
        self.assertEqual(
            entry["ingredients"],
            [
                {
                    "name": "Hähnchenbrustfilet",
                    "description": "600 g, in Stücken",
                    "preparation": "",
                }
            ],
        )

    def test_extract_nutrition_0184_structure(self) -> None:
        details = types.SimpleNamespace(
            nutrition_groups=[
                _NutritionGroup(
                    name="pro Portion",
                    recipe_nutritions=[
                        _RecipeNutrition(
                            nutritions=[
                                _Nutrition(number=520, type="Kalorien", unittype="kcal"),
                                _Nutrition(number=24.5, type="Eiweiß", unittype="g"),
                            ]
                        )
                    ],
                )
            ]
        )
        extracted = cookidoo_client._extract_nutrition(details)
        self.assertIsNotNone(extracted)
        self.assertEqual(
            extracted,
            [
                {"name": "Kalorien", "value": "520", "unit": "kcal"},
                {"name": "Eiweiß", "value": "24.5", "unit": "g"},
            ],
        )

    def test_custom_recipe_string_ingredients(self) -> None:
        cr = types.SimpleNamespace(
            id="custom-1",
            name="Eigenes Curry",
            image=None,
            thumbnail=None,
            active_time=600,
            total_time=1200,
            serving_size=2,
            ingredients=["400 ml Kokosmilch", "200 g Reis"],
            url="https://cookidoo.de/created-recipes/custom-1",
        )
        entry = cookidoo_client._custom_recipe_to_pool_entry(cr)
        self.assertTrue(entry["is_custom"])
        self.assertEqual(len(entry["ingredients"]), 2)
        self.assertEqual(entry["ingredients"][0]["description"], "400 ml Kokosmilch")

    def test_push_week_to_calendar_0184_signature(self) -> None:
        calls: list[tuple[str, Any]] = []

        class _FakeCookidoo0184:
            auth_data = object()

            async def get_user_info(self) -> Any:
                return types.SimpleNamespace(id="u1")

            async def get_recipes_in_calendar_week(self, day: date) -> list[_CalendarDay]:
                calls.append(("get_week", day.isoformat()))
                return [
                    _CalendarDay(
                        id="2026-12-14",
                        title="Montag",
                        recipes=[_CalendarDayRecipe(id="r_old", name="Alt")],
                        customer_recipe_ids=["c_old"],
                    )
                ]

            async def remove_recipe_from_calendar(self, day: date, rid: str) -> None:
                calls.append(("rm_std", (day.isoformat(), rid)))

            async def remove_custom_recipe_from_calendar(self, day: date, rid: str) -> None:
                calls.append(("rm_custom", (day.isoformat(), rid)))

            async def add_recipes_to_calendar(self, day: date, rids: list[str]) -> None:
                calls.append(("add_std", (day.isoformat(), rids)))

            async def add_custom_recipes_to_calendar(self, day: date, rids: list[str]) -> None:
                calls.append(("add_custom", (day.isoformat(), rids)))

        client = cookidoo_client.CookidooMealplannerClient(_FakeCookidoo0184(), None)
        pushed = asyncio.run(
            client.async_push_week_to_calendar(
                [
                    {
                        "date": "2026-12-14",
                        "recipe": {"recipe_id": "r_new", "is_custom": False},
                    }
                ],
                clear_existing=True,
            )
        )
        self.assertEqual(pushed, 1)
        self.assertIn(("rm_std", ("2026-12-14", "r_old")), calls)
        self.assertIn(("rm_custom", ("2026-12-14", "c_old")), calls)
        self.assertIn(("add_std", ("2026-12-14", ["r_new"])), calls)


if __name__ == "__main__":
    unittest.main()
