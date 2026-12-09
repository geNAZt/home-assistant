"""Unit tests for v1.2.0/v1.2.1 features: 5 suggestions/day, multi-week store, Favorite Trainer, and fresh Cookidoo discovery/reroll."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import date, datetime, timezone
import importlib.util
from pathlib import Path
import sys
import types
import unittest

from tests import load_component_modules

PACKAGE_NAME = "cookidoo_mealplanner"
PACKAGE_DIR = Path(__file__).resolve().parent.parent


def _ensure_ha_storage_stubs() -> None:
    """Install minimal Home Assistant, aiohttp, and cookidoo_api stubs cleanly."""
    aiohttp_mod = sys.modules.get("aiohttp")
    if aiohttp_mod is None:
        aiohttp_mod = types.ModuleType("aiohttp")
        sys.modules["aiohttp"] = aiohttp_mod
    if not hasattr(aiohttp_mod, "ClientError"):
        aiohttp_mod.ClientError = type("ClientError", (Exception,), {})  # type: ignore[attr-defined]
    if not hasattr(aiohttp_mod, "ClientSession"):
        aiohttp_mod.ClientSession = type("ClientSession", (), {})  # type: ignore[attr-defined]
    if not hasattr(aiohttp_mod, "CookieJar"):
        aiohttp_mod.CookieJar = type("CookieJar", (), {})  # type: ignore[attr-defined]

    if "homeassistant" not in sys.modules:
        sys.modules["homeassistant"] = types.ModuleType("homeassistant")
    ha_core = sys.modules.get("homeassistant.core")
    if ha_core is None:
        ha_core = types.ModuleType("homeassistant.core")
        sys.modules["homeassistant.core"] = ha_core
    if not hasattr(ha_core, "HomeAssistant"):
        ha_core.HomeAssistant = type("HomeAssistant", (), {})  # type: ignore[attr-defined]
    if not hasattr(ha_core, "callback"):
        ha_core.callback = lambda fn: fn  # type: ignore[attr-defined]

    ha_cfg = sys.modules.get("homeassistant.config_entries")
    if ha_cfg is None:
        ha_cfg = types.ModuleType("homeassistant.config_entries")
        sys.modules["homeassistant.config_entries"] = ha_cfg
    if not hasattr(ha_cfg, "ConfigEntry"):
        ha_cfg.ConfigEntry = type("ConfigEntry", (), {})  # type: ignore[attr-defined]

    ha_exc = sys.modules.get("homeassistant.exceptions")
    if ha_exc is None:
        ha_exc = types.ModuleType("homeassistant.exceptions")
        sys.modules["homeassistant.exceptions"] = ha_exc
    for exc_name in ("ConfigEntryAuthFailed", "HomeAssistantError"):
        if not hasattr(ha_exc, exc_name):
            setattr(ha_exc, exc_name, type(exc_name, (Exception,), {}))

    if "homeassistant.helpers" not in sys.modules:
        sys.modules["homeassistant.helpers"] = types.ModuleType("homeassistant.helpers")
    ha_aiohttp = sys.modules.get("homeassistant.helpers.aiohttp_client")
    if ha_aiohttp is None:
        ha_aiohttp = types.ModuleType("homeassistant.helpers.aiohttp_client")
        sys.modules["homeassistant.helpers.aiohttp_client"] = ha_aiohttp
    if not hasattr(ha_aiohttp, "async_get_clientsession"):
        ha_aiohttp.async_get_clientsession = lambda *a, **kw: None  # type: ignore[attr-defined]

    ha_coord = sys.modules.get("homeassistant.helpers.update_coordinator")
    if ha_coord is None:
        ha_coord = types.ModuleType("homeassistant.helpers.update_coordinator")
        sys.modules["homeassistant.helpers.update_coordinator"] = ha_coord
    if not hasattr(ha_coord, "UpdateFailed"):
        ha_coord.UpdateFailed = type("UpdateFailed", (Exception,), {})  # type: ignore[attr-defined]
    if not hasattr(ha_coord, "DataUpdateCoordinator"):

        class _FakeDUC:
            def __class_getitem__(cls, _item):
                return cls

            def __init__(self, hass, logger, *, name="", update_interval=None, config_entry=None):
                self.hass = hass
                self.logger = logger
                self.name = name
                self.update_interval = update_interval
                self.config_entry = config_entry
                self.data = None

            def async_set_updated_data(self, data):
                self.data = data

        ha_coord.DataUpdateCoordinator = _FakeDUC  # type: ignore[attr-defined]

    if "homeassistant.util" not in sys.modules:
        sys.modules["homeassistant.util"] = types.ModuleType("homeassistant.util")
    ha_dt = sys.modules.get("homeassistant.util.dt")
    if ha_dt is None:
        ha_dt = types.ModuleType("homeassistant.util.dt")
        sys.modules["homeassistant.util.dt"] = ha_dt
    if not hasattr(ha_dt, "now"):
        ha_dt.now = lambda: datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)  # type: ignore[attr-defined]
    if not hasattr(ha_dt, "utcnow"):
        ha_dt.utcnow = lambda: datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)  # type: ignore[attr-defined]

    ha_storage = sys.modules.get("homeassistant.helpers.storage")
    if ha_storage is None:
        ha_storage = types.ModuleType("homeassistant.helpers.storage")
        sys.modules["homeassistant.helpers.storage"] = ha_storage
    if not hasattr(ha_storage, "Store"):

        class FakeStore:
            def __init__(self, hass, version, key) -> None:
                self.hass = hass
                self.version = version
                self.key = key
                self._data = None

            async def async_load(self):
                return deepcopy(self._data)

            async def async_save(self, data) -> None:
                self._data = deepcopy(data)

        ha_storage.Store = FakeStore  # type: ignore[attr-defined]

    if "cookidoo_api" not in sys.modules:
        cookidoo_mod = types.ModuleType("cookidoo_api")
        cookidoo_mod.Cookidoo = type("Cookidoo", (), {})  # type: ignore[attr-defined]
        cookidoo_mod.CookidooAuthException = type("CookidooAuthException", (Exception,), {})  # type: ignore[attr-defined]
        cookidoo_mod.CookidooConfig = type("CookidooConfig", (), {})  # type: ignore[attr-defined]
        cookidoo_mod.CookidooException = type("CookidooException", (Exception,), {})  # type: ignore[attr-defined]
        cookidoo_mod.CookidooLocalizationConfig = type("CookidooLocalizationConfig", (), {})  # type: ignore[attr-defined]
        cookidoo_mod.CookidooRequestException = type("CookidooRequestException", (Exception,), {})  # type: ignore[attr-defined]
        sys.modules["cookidoo_api"] = cookidoo_mod


def _load_module(name: str, filename: str) -> types.ModuleType:
    full_name = f"{PACKAGE_NAME}.{name}"
    if full_name in sys.modules:
        return sys.modules[full_name]
    _ensure_ha_storage_stubs()
    spec = importlib.util.spec_from_file_location(full_name, PACKAGE_DIR / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = mod
    spec.loader.exec_module(mod)
    return mod


const, _normalizer, planner = load_component_modules()
llm_helper = _load_module("llm_helper", "llm_helper.py")
store_mod = _load_module("store", "store.py")
_load_module("catalog_search", "catalog_search.py")
_load_module("cookidoo_client", "cookidoo_client.py")
coordinator_mod = _load_module("coordinator", "coordinator.py")


def _make_recipe(idx: int | str, *, is_fav: bool = False, cat: str = "Asiatisch & Curry") -> dict:
    rid = f"r_{idx}"
    return {
        "recipe_id": rid,
        "title": f"Testgericht {idx}",
        "image_url": f"https://example.com/{rid}.jpg",
        "thumbnail_url": f"https://example.com/{rid}_t.jpg",
        "rating": 4.7,
        "rating_count": 50,
        "active_time_min": 20,
        "total_time_min": 30,
        "portions": 2,
        "categories": [cat, "Hauptgerichte"],
        "collections": ["Favoriten"] if is_fav else [],
        "ingredients": [
            {"name": "Kokosmilch", "description": "200 ml"},
            {"name": "Hähnchenbrustfilet", "description": "300 g"},
        ],
        "cookidoo_url": f"https://cookidoo.de/recipes/recipe/de-DE/{rid}",
        "is_favorite": is_fav,
    }


class _FakeHass:
    def __init__(self) -> None:
        self.services = types.SimpleNamespace(has_service=lambda *a, **kw: False)
        self.tasks: list[asyncio.Task] = []

    def async_create_task(self, coro, name: str | None = None):
        task = asyncio.create_task(coro)
        self.tasks.append(task)
        return task


class TestFeaturesV12(unittest.TestCase):
    """Tests for 5-suggestions/day, multi-week storage, favorite trainer, and fresh discovery."""

    def setUp(self) -> None:
        self.profile = deepcopy(const.DEFAULT_TASTE_PROFILE)
        self.pantry = deepcopy(const.DEFAULT_PANTRY_CONFIG)
        self.pool = {
            f"r_{i}": _make_recipe(i, is_fav=(i % 3 == 0), cat="Asiatisch & Curry" if i % 2 == 0 else "One-Pot")
            for i in range(1, 22)
        }

    def test_five_suggestions_per_day_and_stable_switch(self) -> None:
        draft = planner.generate_week_plan(
            recipe_pool=self.pool,
            taste_profile=self.profile,
            pantry_config=self.pantry,
            cooking_history=[],
            target_week_start=date(2026, 12, 14),
        )
        slots = draft["slots"]
        self.assertEqual(len(slots), 5)

        active_ids = {s["recipe"]["recipe_id"] for s in slots}
        for slot in slots:
            sugs = slot.get("suggestions") or []
            self.assertEqual(len(sugs), 5)
            sug_ids = [s["recipe_id"] for s in sugs]
            self.assertEqual(sug_ids[0], slot["recipe"]["recipe_id"])
            # Other days' active dishes should not be suggested in this day's 5 options
            other_active = active_ids - {slot["recipe"]["recipe_id"]}
            self.assertFalse(set(sug_ids) & other_active)

        # Switch Monday to its 3rd suggestion keeping the 5 options stable
        mon_slot = slots[0]
        original_sug_ids = [s["recipe_id"] for s in mon_slot["suggestions"]]
        third_id = original_sug_ids[2]
        planner.swap_slot_recipe(
            draft,
            "mon",
            recipe_pool=self.pool,
            taste_profile=self.profile,
            pantry_config=self.pantry,
            cooking_history=[],
            mode="search",
            recipe_id=third_id,
            keep_suggestions=True,
        )
        updated_mon = draft["slots"][0]
        self.assertEqual(updated_mon["recipe"]["recipe_id"], third_id)
        self.assertEqual([s["recipe_id"] for s in updated_mon["suggestions"]], original_sug_ids)

        # Reroll ("smart" with keep_suggestions=False) picks a new dish & refreshes suggestions
        planner.swap_slot_recipe(
            draft,
            "mon",
            recipe_pool=self.pool,
            taste_profile=self.profile,
            pantry_config=self.pantry,
            cooking_history=[],
            mode="smart",
            keep_suggestions=False,
        )
        rerolled_mon = draft["slots"][0]
        self.assertNotEqual(rerolled_mon["recipe"]["recipe_id"], third_id)
        self.assertEqual(len(rerolled_mon["suggestions"]), 5)
        self.assertEqual(rerolled_mon["suggestions"][0]["recipe_id"], rerolled_mon["recipe"]["recipe_id"])

    def test_reroll_boost_recipe_ids_and_excludes_old_suggestions(self) -> None:
        draft = planner.generate_week_plan(
            recipe_pool=self.pool,
            taste_profile=self.profile,
            pantry_config=self.pantry,
            cooking_history=[],
            target_week_start=date(2026, 12, 14),
        )
        old_mon_sugs = {s["recipe_id"] for s in draft["slots"][0]["suggestions"]}

        # Add 6 brand-new catalog hits to the pool and boost them during reroll
        fresh_ids = {f"r_fresh_{k}" for k in range(1, 7)}
        for k in range(1, 7):
            self.pool[f"r_fresh_{k}"] = _make_recipe(f"fresh_{k}", is_fav=False, cat="Mediterran")

        planner.swap_slot_recipe(
            draft,
            "mon",
            recipe_pool=self.pool,
            taste_profile=self.profile,
            pantry_config=self.pantry,
            cooking_history=[],
            mode="smart",
            keep_suggestions=False,
            boost_recipe_ids=fresh_ids,
        )

        mon_after = draft["slots"][0]
        new_active = mon_after["recipe"]["recipe_id"]
        new_sugs = [s["recipe_id"] for s in mon_after["suggestions"]]

        self.assertIn(new_active, fresh_ids)
        self.assertEqual(len(new_sugs), 5)
        self.assertEqual(new_sugs[0], new_active)
        # All 5 suggestions should avoid repeating the previous 5 since fresh + remaining pool has >= 5 choices
        self.assertFalse(set(new_sugs) & old_mon_sugs)
        # Boosted fresh recipes should dominate the new 5 suggestions
        self.assertGreaterEqual(len(set(new_sugs) & fresh_ids), 4)

    def test_extra_cooldown_ids_avoids_other_week_dishes(self) -> None:
        # Restrict active_weekdays to 3 days and block first 15 recipes via extra_cooldown_ids
        self.profile["active_weekdays"] = ["mon", "tue", "wed"]
        other_week_ids = {f"r_{i}" for i in range(1, 16)}
        draft = planner.generate_week_plan(
            recipe_pool=self.pool,
            taste_profile=self.profile,
            pantry_config=self.pantry,
            cooking_history=[],
            target_week_start=date(2026, 12, 21),
            extra_cooldown_ids=other_week_ids,
        )
        picked_ids = {s["recipe"]["recipe_id"] for s in draft["slots"]}
        self.assertEqual(len(picked_ids), 3)
        self.assertFalse(picked_ids & other_week_ids)

    def test_store_multi_week_migration_switching_and_pruning(self) -> None:
        async def _run() -> None:
            st = store_mod.CookidooMealplannerStore(object(), "entry_1")
            legacy_draft = {"week_start": "2026-12-14", "week_label": "KW 51", "slots": []}
            st._data_store._data = {
                "favorites_pool": {},
                "current_week_draft": legacy_draft,
                "cooking_history": [],
            }
            await st.async_load()
            self.assertEqual(st.selected_week_start, "2026-12-14")
            self.assertEqual(st.current_week_draft["week_label"], "KW 51")

            next_draft = {"week_start": "2026-12-21", "week_label": "KW 52", "slots": []}
            st.set_week_draft(next_draft, select=True)
            self.assertEqual(st.selected_week_start, "2026-12-21")
            self.assertEqual(st.current_week_draft["week_label"], "KW 52")

            # Switch back to KW 51
            st.selected_week_start = "2026-12-14"
            self.assertEqual(st.current_week_draft["week_label"], "KW 51")

            # Add an ancient week draft and verify prune_old_drafts cleans it while keeping active ones
            st.week_drafts["2020-01-06"] = {"week_start": "2020-01-06", "slots": []}
            await st.async_save_data()
            self.assertNotIn("2020-01-06", st.week_drafts)
            self.assertIn("2026-12-14", st.week_drafts)
            self.assertIn("2026-12-21", st.week_drafts)

        asyncio.run(_run())

    def test_coordinator_discover_and_reroll_fetch_fresh_recipes(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            entry = types.SimpleNamespace(entry_id="entry_test", data={}, options={})
            st = store_mod.CookidooMealplannerStore(hass, "entry_test")
            await st.async_load()
            # Pre-seed detail cache with initial 10 recipes (r_1..r_10)
            for i in range(1, 11):
                st.put_cached_detail(_make_recipe(i))
            draft = planner.generate_week_plan(
                recipe_pool=st.recipe_pool,
                taste_profile=st.taste_profile,
                pantry_config=st.pantry_config,
                cooking_history=[],
                target_week_start=date(2026, 12, 14),
            )
            st.set_week_draft(draft, select=True)

            sample_calls: list[dict] = []

            async def fake_sample_weekly_candidates(taste_profile, *, llm_queries=None, per_query_hits=12, max_page=4):
                sample_calls.append({"max_page": max_page, "per_query_hits": per_query_hits})
                # Return a mix of already-cached IDs AND genuinely new Cookidoo IDs
                if len(sample_calls) == 1:
                    return [_make_recipe(1), *[_make_recipe(f"disc_{k}") for k in range(1, 9)]]
                return [_make_recipe(2), *[_make_recipe(f"roll_{k}") for k in range(1, 8)]]

            async def fake_fetch_details(hits, get_cached, put_cached, *, favorites_ids=None, concurrency=5):
                out = []
                for h in hits:
                    rec = dict(h)
                    put_cached(rec)
                    out.append(rec)
                return out

            fake_client = types.SimpleNamespace(
                cookidoo=object(),
                session=object(),
                async_ensure_logged_in=lambda: asyncio.sleep(0),
                async_fetch_recipe_details_batch=fake_fetch_details,
            )
            llm = llm_helper.LocalLlmHelper(hass, base_url="", api_key="", model="")
            coord = coordinator_mod.CookidooMealplannerCoordinator(
                hass, entry, st, fake_client, llm
            )
            coord.catalog_search.async_sample_weekly_candidates = fake_sample_weekly_candidates  # type: ignore[method-assign]

            # 1. Trainer discovery excludes already-cached recipes, pulls only genuinely new ones,
            # and NEVER blocks waiting on LLM translation (schedules it in background instead)
            llm_configured = llm_helper.LocalLlmHelper(
                hass, base_url="http://localhost:11434/v1", api_key="", model="qwen3"
            )
            translate_inline_calls = 0

            async def fake_translate_batch(recipes, concurrency=1):
                nonlocal translate_inline_calls
                translate_inline_calls += 1
                out = []
                for rec in recipes:
                    tr = dict(rec)
                    tr["translated_to"] = "de"
                    out.append(tr)
                return out

            llm_configured.async_translate_recipes_batch = fake_translate_batch  # type: ignore[method-assign]
            coord.llm = llm_configured

            disc_res = await coord.async_discover_recipes(count=6)
            self.assertEqual(disc_res["discovered_count"], 6)
            self.assertEqual(sample_calls[0]["max_page"], 10)
            # No inline blocking translation during async_discover_recipes
            self.assertEqual(translate_inline_calls, 0)
            unrated_ids = {r["recipe_id"] for r in disc_res["state"]["pool_stats"]["unrated_recipes"]}
            self.assertTrue(any(rid.startswith("r_disc_") for rid in unrated_ids))
            self.assertIn("translated_count", coord.build_status_summary())
            coord.llm = llm

            # 2. Rerolling Monday ("Andere 5") fetches fresh Cookidoo hits & swaps to a new recipe
            old_mon_sugs = {s["recipe_id"] for s in st.current_week_draft["slots"][0]["suggestions"]}
            updated_draft = await coord.async_swap_slot("mon", mode="smart", keep_suggestions=False)
            self.assertEqual(sample_calls[1]["max_page"], 10)
            new_mon = updated_draft["slots"][0]
            new_mon_id = new_mon["recipe"]["recipe_id"]
            self.assertTrue(new_mon_id.startswith("r_roll_"))
            new_mon_sugs = {s["recipe_id"] for s in new_mon["suggestions"]}
            self.assertFalse(new_mon_sugs & old_mon_sugs)

            # Clean up background tasks if scheduled
            for t in hass.tasks:
                t.cancel()
                try:
                    await t
                except BaseException:
                    pass

        asyncio.run(_run())

    def test_learn_profile_from_favorites_llm_and_heuristic_and_examples(self) -> None:
        loved = [_make_recipe(1, is_fav=True, cat="Asiatisch & Curry"), _make_recipe(2, is_fav=True, cat="Vegetarisch")]
        banned = [_make_recipe(3, cat="Innereien")]

        async def _run() -> None:
            # 1. Heuristic fallback when LLM not configured
            helper_plain = llm_helper.LocalLlmHelper(object(), base_url="", api_key="", model="")
            res_heur = await helper_plain.async_learn_profile_from_favorites(
                loved_recipes=loved,
                banned_recipes=banned,
                current_profile=self.profile,
            )
            self.assertEqual(res_heur["trained_by"], "heuristic")
            self.assertIn("Testgericht 1", res_heur["ai_hint"])
            self.assertIn("Asiatisch & Curry", res_heur["suggested_liked_tags"])

            # 2. Mocked LLM mode
            helper_llm = llm_helper.LocalLlmHelper(
                object(), base_url="http://localhost:11434/v1", api_key="", model="qwen3"
            )
            captured_payloads: list[dict] = []

            async def fake_chat_json(system_prompt: str, user_payload: dict, timeout_seconds: float = 20.0):
                captured_payloads.append(user_payload)
                if "loved_recipes" in user_payload:
                    return {
                        "ai_hint": "Cremige asiatische Currys und leichte vegetarische Pfannen.",
                        "suggested_liked_tags": ["Thai-Curry", "Kokosmilch", "Schnell"],
                    }
                if "queries" in system_prompt:
                    return {"queries": ["Thai Curry Kokos", "Gemüsepfanne schnell"]}
                return {
                    "selected_recipe_ids": ["r_1"],
                    "synergy_notes": {"r_1": "Teilt Kokosmilch"},
                }

            helper_llm._chat_json = fake_chat_json  # type: ignore[method-assign]

            res_llm = await helper_llm.async_learn_profile_from_favorites(
                loved_recipes=loved,
                banned_recipes=banned,
                current_profile=self.profile,
            )
            self.assertEqual(res_llm["trained_by"], "llm")
            self.assertIn("asiatische Currys", res_llm["ai_hint"])
            self.assertEqual(res_llm["suggested_liked_tags"], ["Thai-Curry", "Kokosmilch", "Schnell"])

            queries = await helper_llm.async_expand_search_queries(
                self.profile,
                count=2,
                loved_examples=loved,
                banned_examples=banned,
            )
            self.assertEqual(queries, ["Thai Curry Kokos", "Gemüsepfanne schnell"])
            self.assertTrue(len(captured_payloads[-1]["loved_examples"]) == 2)
            self.assertEqual(captured_payloads[-1]["banned_examples"], ["Testgericht 3"])

            curated = await helper_llm.async_rank_and_curate_week(
                candidates=list(self.pool.values())[:5],
                taste_profile=self.profile,
                needed_count=1,
                locked_recipes=[],
                loved_examples=loved,
                banned_examples=banned,
            )
            self.assertEqual(curated, (["r_1"], {"r_1": "Teilt Kokosmilch"}))
            self.assertTrue(len(captured_payloads[-1]["loved_examples"]) == 2)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
