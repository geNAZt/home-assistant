"""Unit tests for v1.2.0/v1.3.0 features: 5 suggestions/day, multi-week store, Favorite Trainer, configurable biases, and background catalog crawler."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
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
    for exc_name in ("ConfigEntryAuthFailed", "HomeAssistantError", "ServiceValidationError"):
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
    if not hasattr(ha_aiohttp, "async_create_clientsession"):
        ha_aiohttp.async_create_clientsession = lambda *a, **kw: None  # type: ignore[attr-defined]

    ha_event = sys.modules.get("homeassistant.helpers.event")
    if ha_event is None:
        ha_event = types.ModuleType("homeassistant.helpers.event")
        sys.modules["homeassistant.helpers.event"] = ha_event
    if not hasattr(ha_event, "async_track_time_interval"):

        def _fake_track_time_interval(hass, action, interval, *, name=None, cancel_on_shutdown=None):
            calls = getattr(hass, "_cron_registrations", None)
            if isinstance(calls, list):
                calls.append({"action": action, "interval": interval})

            def _unsub():
                unsubs = getattr(hass, "_cron_unsubs", None)
                if isinstance(unsubs, list):
                    unsubs.append(interval)

            return _unsub

        ha_event.async_track_time_interval = _fake_track_time_interval  # type: ignore[attr-defined]
    if not hasattr(ha_event, "async_track_point_in_time"):
        ha_event.async_track_point_in_time = lambda *a, **kw: (lambda: None)  # type: ignore[attr-defined]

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
        cookidoo_mod.CookidooAuthData = type("CookidooAuthData", (), {})  # type: ignore[attr-defined]
        cookidoo_mod.CookidooAuthException = type("CookidooAuthException", (Exception,), {})  # type: ignore[attr-defined]
        cookidoo_mod.CookidooConfig = type("CookidooConfig", (), {})  # type: ignore[attr-defined]
        cookidoo_mod.CookidooException = type("CookidooException", (Exception,), {})  # type: ignore[attr-defined]
        cookidoo_mod.CookidooLocalizationConfig = type("CookidooLocalizationConfig", (), {})  # type: ignore[attr-defined]
        cookidoo_mod.CookidooParseException = type("CookidooParseException", (Exception,), {})  # type: ignore[attr-defined]
        cookidoo_mod.CookidooRequestException = type("CookidooRequestException", (Exception,), {})  # type: ignore[attr-defined]
        cookidoo_mod.CookidooShoppingRecipeDetails = type("CookidooShoppingRecipeDetails", (), {})  # type: ignore[attr-defined]
        cookidoo_mod.get_localization_options = lambda *a, **kw: []  # type: ignore[attr-defined]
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
catalog_search = _load_module("catalog_search", "catalog_search.py")
_load_module("cookidoo_client", "cookidoo_client.py")
coordinator_mod = _load_module("coordinator", "coordinator.py")


def _make_recipe(
    idx: int | str,
    *,
    is_fav: bool = False,
    cat: str = "Mediterran",
    title_prefix: str = "Testgericht",
    ingredients: list[dict] | None = None,
    rating: float = 4.7,
    rating_count: int = 50,
    active_time_min: int = 20,
    category_ids: list[str] | None = None,
) -> dict:
    rid = f"r_{idx}"
    return {
        "recipe_id": rid,
        "title": f"{title_prefix} {idx}",
        "image_url": f"https://example.com/{rid}.jpg",
        "thumbnail_url": f"https://example.com/{rid}_t.jpg",
        "rating": rating,
        "rating_count": rating_count,
        "active_time_min": active_time_min,
        "total_time_min": active_time_min + 10,
        "portions": 2,
        "categories": [cat, "Hauptgerichte"],
        **({"category_ids": category_ids} if category_ids is not None else {}),
        "collections": ["Favoriten"] if is_fav else [],
        "ingredients": ingredients
        or [
            {"name": "Kokosmilch", "description": "200 ml"},
            {"name": "Hähnchenbrustfilet", "description": "300 g"},
        ],
        "cookidoo_url": f"https://cookidoo.de/recipes/recipe/de-DE/{rid}",
        "is_favorite": is_fav,
    }


class _FakeHass:
    def __init__(self) -> None:
        async def _async_call(*a, **kw):
            return {}

        self.services = types.SimpleNamespace(
            has_service=lambda *a, **kw: False,
            async_call=_async_call,
        )
        self.tasks: list[asyncio.Task] = []
        self._cron_registrations: list[dict] = []
        self._cron_unsubs: list[timedelta] = []

    def async_create_task(self, coro, name: str | None = None):
        task = asyncio.create_task(coro)
        self.tasks.append(task)
        return task


class TestFeaturesV12(unittest.TestCase):
    """Tests for 5-suggestions/day, multi-week storage, favorite trainer, configurable biases, and crawler."""

    def setUp(self) -> None:
        self.profile = deepcopy(const.DEFAULT_TASTE_PROFILE)
        self.pantry = deepcopy(const.DEFAULT_PANTRY_CONFIG)
        self.pool = {
            f"r_{i}": _make_recipe(i, is_fav=(i % 3 == 0), cat="Mediterran" if i % 2 == 0 else "One-Pot")
            for i in range(1, 22)
        }

    def test_no_hardcoded_culinary_or_scoring_biases_in_defaults(self) -> None:
        self.assertEqual(const.DEFAULT_TASTE_PROFILE["liked_tags"], [])
        self.assertEqual(const.DEFAULT_TASTE_PROFILE["disliked_ingredients"], [])
        self.assertEqual(const.DEFAULT_TASTE_PROFILE["substitutions"], {})
        self.assertEqual(const.DEFAULT_TASTE_PROFILE["ai_hint"], "")
        self.assertEqual(const.DEFAULT_TASTE_PROFILE["preferred_categories"], [])
        self.assertEqual(const.RECIPE_DETAIL_CACHE_MAX_SIZE, 200000)

        for weight_key in (
            "synergy_weight",
            "diversity_weight",
            "rating_weight",
            "time_fit_weight",
            "tag_weight",
            "loved_boost",
            "out_of_stock_penalty_weight",
            "max_soups_per_week",
            "main_courses_only",
            "min_rating_count",
            "preferred_tm_version",
        ):
            self.assertIn(weight_key, const.DEFAULT_TASTE_PROFILE)

        # No hardcoded curry archetype in diversity check or HIGH_SYNERGY_KEYWORDS favoritism
        self.assertFalse(hasattr(planner, "HIGH_SYNERGY_KEYWORDS"))
        self.assertNotIn(
            "curry",
            planner._primary_protein_or_type({"title": "Gemüse-Curry", "categories": []}),
        )
        self.assertEqual(catalog_search.CATEGORY_FILTER_MAP["asiatisch"], (None, "Asiatisch"))

    def test_configurable_weights_and_constraints(self) -> None:
        # 1. synergy_weight=0 disables synergy boost; synergy_weight=100 rewards shared ingredients strongly
        base = _make_recipe(
            "base",
            ingredients=[{"name": "Zucchini", "description": "1 Stück"}],
        )
        shared = _make_recipe(
            "shared",
            ingredients=[{"name": "Zucchini", "description": "2 Stück"}],
        )
        prof_zero = {**self.profile, "synergy_weight": 0, "diversity_weight": 0}
        prof_high = {**self.profile, "synergy_weight": 100, "diversity_weight": 0}
        s_zero = planner.score_recipe_for_slot(
            shared, "tue", prof_zero, [base], self.pantry, set(), {}
        )
        s_high = planner.score_recipe_for_slot(
            shared, "tue", prof_high, [base], self.pantry, set(), {}
        )
        self.assertGreater(s_high, s_zero)

        # 2. rating_weight=0 removes star-rating bonus; loved_boost=0 removes loved bonus
        r_hi = _make_recipe("r_hi", rating=4.9, rating_count=500, is_fav=True)
        r_lo = _make_recipe("r_lo", rating=4.0, rating_count=5, is_fav=False)
        p_loved = {**self.profile, "discovery_ratio": 50, "loved_recipe_ids": ["r_r_hi"], "rating_weight": 0, "loved_boost": 0, "tag_weight": 0}
        self.assertEqual(
            planner.score_recipe_for_slot(r_hi, "mon", p_loved, [], self.pantry, set(), {}),
            planner.score_recipe_for_slot(r_lo, "mon", p_loved, [], self.pantry, set(), {}),
        )
        p_loved_on = {**p_loved, "loved_boost": 100}
        self.assertGreater(
            planner.score_recipe_for_slot(r_hi, "mon", p_loved_on, [], self.pantry, set(), {}),
            planner.score_recipe_for_slot(r_lo, "mon", p_loved_on, [], self.pantry, set(), {}),
        )

        # 3. min_rating=0 disables rating threshold filter
        mixed_pool = {
            "r_low": _make_recipe("low", rating=3.1),
            "r_ok": _make_recipe("ok", rating=4.6),
        }
        allowed_all, _ = planner.filter_candidates(
            mixed_pool, {**self.profile, "min_rating": 0}, []
        )
        self.assertEqual({r["recipe_id"] for r in allowed_all}, {"r_low", "r_ok"})

        # 4. max_soups_per_week=0 allows multiple soups; max_soups_per_week=1 enforces 1 soup
        soups_pool = {
            f"r_s{i}": _make_recipe(f"s{i}", title_prefix=f"Tomaten-Suppe {i}", cat="Suppen")
            for i in range(1, 6)
        }
        soups_pool["r_main1"] = _make_recipe("main1", title_prefix="Ofengemüse", cat="Vegetarisch")
        soups_pool["r_main2"] = _make_recipe("main2", title_prefix="Reispfanne", cat="Pasta")

        draft_1soup = planner.generate_week_plan(
            recipe_pool=soups_pool,
            taste_profile={**self.profile, "active_weekdays": ["mon", "tue", "wed"], "max_soups_per_week": 1},
            pantry_config=self.pantry,
            cooking_history=[],
            target_week_start=date(2026, 12, 14),
        )
        soup_count_limited = sum(
            1 for s in draft_1soup["slots"] if s.get("recipe") and "suppe" in s["recipe"]["title"].lower()
        )
        self.assertEqual(soup_count_limited, 1)

        draft_unlim = planner.generate_week_plan(
            recipe_pool={f"r_s{i}": soups_pool[f"r_s{i}"] for i in range(1, 4)},
            taste_profile={**self.profile, "active_weekdays": ["mon", "tue", "wed"], "max_soups_per_week": 0},
            pantry_config=self.pantry,
            cooking_history=[],
            target_week_start=date(2026, 12, 14),
        )
        soup_count_unlim = sum(
            1 for s in draft_unlim["slots"] if s.get("recipe") and "suppe" in s["recipe"]["title"].lower()
        )
        self.assertEqual(soup_count_unlim, 3)

        # 5. preferred_categories filters non-matching catalog entries
        cat_pool = {
            "r_veg": _make_recipe("veg", cat="Vegetarisch", category_ids=["VrkNavCategory-RPF-006"]),
            "r_meat": _make_recipe("meat", cat="Fleisch", category_ids=["VrkNavCategory-RPF-004"]),
        }
        allowed_cat, _ = planner.filter_candidates(
            cat_pool, {**self.profile, "preferred_categories": ["vegetarisch"]}, []
        )
        self.assertEqual([r["recipe_id"] for r in allowed_cat], ["r_veg"])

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
            other_active = active_ids - {slot["recipe"]["recipe_id"]}
            self.assertFalse(set(sug_ids) & other_active)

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
        self.assertFalse(set(new_sugs) & old_mon_sugs)
        self.assertGreaterEqual(len(set(new_sugs) & fresh_ids), 4)

    def test_extra_cooldown_ids_avoids_other_week_dishes(self) -> None:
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
            self.assertEqual(st.crawler_config["cron_interval_minutes"], 30)
            self.assertEqual(st.catalog_crawl_state["cursor_index"], 0)

            next_draft = {"week_start": "2026-12-21", "week_label": "KW 52", "slots": []}
            st.set_week_draft(next_draft, select=True)
            self.assertEqual(st.selected_week_start, "2026-12-21")
            self.assertEqual(st.current_week_draft["week_label"], "KW 52")

            st.selected_week_start = "2026-12-14"
            self.assertEqual(st.current_week_draft["week_label"], "KW 51")

            st.week_drafts["2020-01-06"] = {"week_start": "2020-01-06", "slots": []}
            await st.async_save_data()
            self.assertNotIn("2020-01-06", st.week_drafts)
            self.assertIn("2026-12-14", st.week_drafts)
            self.assertIn("2026-12-21", st.week_drafts)
            self.assertNotIn("current_week_draft", st.data)

        asyncio.run(_run())

    def test_catalog_crawler_incremental_wrap_reset_cron_and_local_pool(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            entry = types.SimpleNamespace(entry_id="entry_crawl", data={}, options={})
            st = store_mod.CookidooMealplannerStore(hass, "entry_crawl")
            await st.async_load()

            slices = catalog_search.get_catalog_crawl_slices()
            self.assertGreater(len(slices), 20)

            search_calls: list[dict] = []

            async def fake_search_catalog(
                *,
                query="",
                categories=None,
                page=0,
                hits_per_page=50,
                **kwargs,
            ):
                search_calls.append({"query": query, "categories": categories, "page": page})
                base_idx = len(search_calls) * 100
                return {
                    "hits": [
                        _make_recipe(f"crawl_{base_idx + k}", title_prefix=f"Crawl Rezept {base_idx + k}")
                        for k in range(1, 6)
                    ],
                    "total_hits": 20000,
                    "total_pages": 2 if len(search_calls) == 1 else 1,
                    "page": page,
                    "backend": "algolia",
                }

            async def fake_fetch_details(hits, get_cached, put_cached, *, favorites_ids=None, concurrency=2):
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
            coord.catalog_search.async_search_catalog = fake_search_catalog  # type: ignore[method-assign]

            # 1. Incremental batch crawl fetches 8 unique recipes across slices/pages
            res1 = await coord.async_discover_catalog_batch(batch_size=8, force=True)
            self.assertEqual(res1["added_count"], 8)
            self.assertEqual(res1["cache_count"], 8)
            self.assertEqual(st.catalog_crawl_state["last_batch_new"], 8)
            self.assertGreater(st.catalog_crawl_state["estimated_total_hits"], 0)
            summary = coord.build_status_summary()
            self.assertEqual(summary["crawl_last_batch_new"], 8)
            self.assertEqual(summary["crawl_estimated_total_hits"], 20000)

            # 2. Wrap around the end of slices increments completed_passes
            st.catalog_crawl_state["cursor_index"] = len(slices) - 1
            st.catalog_crawl_state["page"] = 0
            res_wrap = await coord.async_discover_catalog_batch(batch_size=5, force=True)
            self.assertEqual(res_wrap["added_count"], 5)
            self.assertEqual(st.catalog_crawl_state["completed_passes"], 1)
            self.assertEqual(st.catalog_crawl_state["cursor_index"], 0)

            # 3. Reset restarts cursor from slice 0 while keeping completed pass counter
            st.catalog_crawl_state["cursor_index"] = 5
            st.catalog_crawl_state["page"] = 3
            res_reset = await coord.async_discover_catalog_batch(batch_size=5, reset=True, force=True)
            self.assertEqual(res_reset["added_count"], 5)
            self.assertEqual(st.catalog_crawl_state["last_slice_label"], slices[0]["label"])
            self.assertEqual(st.catalog_crawl_state["completed_passes"], 1)

            # 4. Cron config updates register & cancel interval timers
            await coord.async_update_crawler_config(
                cron_enabled=True, cron_interval_minutes=15, cron_batch_size=30
            )
            self.assertEqual(len(hass._cron_registrations), 1)
            self.assertEqual(hass._cron_registrations[0]["interval"], timedelta(minutes=15))

            await coord.async_update_crawler_config(cron_enabled=False)
            self.assertEqual(len(hass._cron_unsubs), 1)
            self.assertFalse(coord.build_status_summary()["cron_enabled"])

            # 4b. High-throughput config allows 1-min intervals and up to 1000 batch size
            await coord.async_update_crawler_config(
                cron_enabled=True, cron_interval_minutes=2, cron_batch_size=500
            )
            self.assertEqual(st.crawler_config["cron_interval_minutes"], 2)
            self.assertEqual(st.crawler_config["cron_batch_size"], 500)
            self.assertEqual(hass._cron_registrations[-1]["interval"], timedelta(minutes=2))
            await coord.async_update_crawler_config(cron_enabled=False)

            # 5. Local crawled recipes feed into async_generate_week alongside live search
            async def fake_empty_sample(*a, **kw):
                return []

            coord.catalog_search.async_sample_weekly_candidates = fake_empty_sample  # type: ignore[method-assign]
            draft = await coord.async_generate_week(target_week_start=date(2026, 12, 14), notify=False)
            planned_ids = [s["recipe"]["recipe_id"] for s in draft["slots"] if s.get("recipe")]
            self.assertEqual(len(planned_ids), 5)
            self.assertTrue(all(rid.startswith("r_crawl_") for rid in planned_ids))

            await coord.async_shutdown()
            for t in hass.tasks:
                if not t.done():
                    t.cancel()
                    try:
                        await t
                    except BaseException:
                        pass

        asyncio.run(_run())

    def test_coordinator_discover_and_reroll_fetch_fresh_recipes(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            entry = types.SimpleNamespace(entry_id="entry_test", data={}, options={})
            st = store_mod.CookidooMealplannerStore(hass, "entry_test")
            await st.async_load()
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

            async def fake_sample_weekly_candidates(taste_profile, *, llm_queries=None, virtual_pantry=None, target_week_start=None, per_query_hits=12, max_page=4):
                sample_calls.append({"max_page": max_page, "per_query_hits": per_query_hits})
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
            self.assertEqual(translate_inline_calls, 0)
            unrated_ids = {r["recipe_id"] for r in disc_res["state"]["pool_stats"]["unrated_recipes"]}
            self.assertTrue(any(rid.startswith("r_disc_") for rid in unrated_ids))
            self.assertIn("translated_count", coord.build_status_summary())
            coord.llm = llm

            old_mon_sugs = {s["recipe_id"] for s in st.current_week_draft["slots"][0]["suggestions"]}
            updated_draft = await coord.async_swap_slot("mon", mode="smart", keep_suggestions=False)
            self.assertEqual(sample_calls[1]["max_page"], 10)
            new_mon = updated_draft["slots"][0]
            new_mon_id = new_mon["recipe"]["recipe_id"]
            self.assertTrue(new_mon_id.startswith("r_roll_"))
            new_mon_sugs = {s["recipe_id"] for s in new_mon["suggestions"]}
            self.assertFalse(new_mon_sugs & old_mon_sugs)

            for t in hass.tasks:
                t.cancel()
                try:
                    await t
                except BaseException:
                    pass

        asyncio.run(_run())

    def test_generate_week_non_blocking_translation_and_fresh_profile_pool(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            entry = types.SimpleNamespace(entry_id="entry_test", data={}, options={})
            st = store_mod.CookidooMealplannerStore(hass, "entry_test")
            await st.async_load()
            st.taste_profile["discovery_ratio"] = 100
            st.taste_profile["liked_tags"] = ["Mediterran", "Pasta"]

            for i in range(1, 21):
                st.put_cached_detail(
                    _make_recipe(f"old_{i}", cat="Curry", title_prefix="Old Kokos Curry")
                )

            fresh_med = [
                _make_recipe(f"med_{i}", cat="Mediterran", title_prefix="Kurczak z pomidorami")
                for i in range(1, 19)
            ]

            async def fake_sample_weekly_candidates(taste_profile, *, llm_queries=None, virtual_pantry=None, target_week_start=None, per_query_hits=12, max_page=4):
                return list(fresh_med)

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

            llm_configured = llm_helper.LocalLlmHelper(
                hass, base_url="http://localhost:11434/v1", api_key="", model="qwen3"
            )
            translate_inline_calls = 0

            async def fake_translate_batch(recipes, concurrency=1):
                nonlocal translate_inline_calls
                translate_inline_calls += 1
                return [{**r, "translated_to": "de"} for r in recipes]

            async def fake_expand_queries(*a, **kw):
                return ["Mediterran Pasta"]

            async def fake_rank(*, candidates, needed_count, **kw):
                return [c["recipe_id"] for c in candidates[:needed_count]], {}

            llm_configured.async_translate_recipes_batch = fake_translate_batch  # type: ignore[method-assign]
            llm_configured.async_expand_search_queries = fake_expand_queries  # type: ignore[method-assign]
            llm_configured.async_rank_and_curate_week = fake_rank  # type: ignore[method-assign]

            coord = coordinator_mod.CookidooMealplannerCoordinator(
                hass, entry, st, fake_client, llm_configured
            )
            coord.catalog_search.async_sample_weekly_candidates = fake_sample_weekly_candidates  # type: ignore[method-assign]

            draft = await coord.async_generate_week(target_week_start=date(2026, 12, 14), notify=True)
            self.assertFalse(coord.is_generating)
            self.assertEqual(coord.build_status_summary()["status"], const.STATUS_DRAFT_READY)
            self.assertEqual(translate_inline_calls, 0)
            self.assertGreaterEqual(len(hass.tasks), 1)
            planned_ids = {s["recipe"]["recipe_id"] for s in draft["slots"]}
            self.assertEqual(len(planned_ids), 5)
            self.assertTrue(all(rid.startswith("r_med_") for rid in planned_ids))

            for t in hass.tasks:
                t.cancel()
                try:
                    await t
                except BaseException:
                    pass

        asyncio.run(_run())

    def test_update_profile_enforces_dislikes_and_regenerate_option(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            entry = types.SimpleNamespace(entry_id="entry_test", data={}, options={})
            st = store_mod.CookidooMealplannerStore(hass, "entry_test")
            await st.async_load()

            st.put_cached_detail(
                _make_recipe(
                    "cel_1",
                    title_prefix="Sellerie Auflauf",
                    ingredients=[{"name": "Sellerie", "description": "200 g"}],
                )
            )
            st.put_cached_detail(
                _make_recipe(
                    "cel_2",
                    title_prefix="Cremige Sellerie-Suppe",
                    ingredients=[{"name": "Staudensellerie", "description": "300 g"}],
                )
            )
            for i in range(1, 13):
                st.put_cached_detail(_make_recipe(f"clean_{i}", title_prefix="Hähnchen Pasta"))

            draft = planner.generate_week_plan(
                recipe_pool=st.recipe_pool,
                taste_profile=st.taste_profile,
                pantry_config=st.pantry_config,
                cooking_history=[],
                target_week_start=date(2026, 12, 14),
            )
            cel_1 = st.recipe_pool["r_cel_1"]
            cel_2 = st.recipe_pool["r_cel_2"]
            draft["slots"][0]["recipe"] = planner._slot_recipe_summary(cel_1)
            draft["slots"][0]["suggestions"][0] = planner._suggestion_preview(cel_1)
            draft["slots"][0]["suggestions"][1] = planner._suggestion_preview(cel_2)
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

            state_after = await coord.async_update_profile(
                taste_profile={"disliked_ingredients": ["Sellerie"]},
                regenerate=False,
            )
            mon_after = state_after["draft"]["slots"][0]
            self.assertNotIn(mon_after["recipe"]["recipe_id"], {"r_cel_1", "r_cel_2"})
            sug_ids_after = {s["recipe_id"] for s in mon_after["suggestions"]}
            self.assertFalse(sug_ids_after & {"r_cel_1", "r_cel_2"})

            regen_calls = 0

            async def fake_gen_week(**kw):
                nonlocal regen_calls
                regen_calls += 1
                return st.current_week_draft

            coord.async_generate_week = fake_gen_week  # type: ignore[method-assign]
            await coord.async_update_profile(
                taste_profile={"liked_tags": ["Mediterran"]},
                regenerate=True,
            )
            self.assertEqual(regen_calls, 1)

        asyncio.run(_run())

    def test_learn_profile_from_favorites_llm_and_heuristic_and_examples(self) -> None:
        loved = [_make_recipe(1, is_fav=True, cat="Mediterran"), _make_recipe(2, is_fav=True, cat="Vegetarisch")]
        banned = [_make_recipe(3, cat="Innereien")]

        async def _run() -> None:
            helper_plain = llm_helper.LocalLlmHelper(object(), base_url="", api_key="", model="")
            res_heur = await helper_plain.async_learn_profile_from_favorites(
                loved_recipes=loved,
                banned_recipes=banned,
                current_profile=self.profile,
            )
            self.assertEqual(res_heur["trained_by"], "heuristic")
            self.assertIn("Testgericht 1", res_heur["ai_hint"])
            self.assertIn("Mediterran", res_heur["suggested_liked_tags"])

            helper_llm = llm_helper.LocalLlmHelper(
                object(), base_url="http://localhost:11434/v1", api_key="", model="qwen3"
            )
            captured_payloads: list[dict] = []

            async def fake_chat_json(system_prompt: str, user_payload: dict, timeout_seconds: float = 20.0, **_kwargs):
                captured_payloads.append(user_payload)
                if "loved_recipes" in user_payload:
                    return {
                        "ai_hint": "Cremige mediterrane Gerichte und leichte vegetarische Pfannen.",
                        "suggested_liked_tags": ["Mediterran", "One-Pot", "Schnell"],
                    }
                if "queries" in system_prompt:
                    return {"queries": ["Ofengemüse Feta", "Gemüsepfanne schnell"]}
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
            self.assertIn("mediterrane", res_llm["ai_hint"])
            self.assertEqual(res_llm["suggested_liked_tags"], ["Mediterran", "One-Pot", "Schnell"])

            queries = await helper_llm.async_expand_search_queries(
                self.profile,
                count=2,
                loved_examples=loved,
                banned_examples=banned,
            )
            self.assertEqual(queries, ["Ofengemüse Feta", "Gemüsepfanne schnell"])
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


    def test_first_refresh_and_sync_never_block_on_llm_translation(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            bg_tasks: list[asyncio.Task] = []

            def _create_bg_task(hass_arg, coro, *, name: str = ""):
                t = asyncio.create_task(coro)
                bg_tasks.append(t)
                hass.tasks.append(t)
                return t

            entry = types.SimpleNamespace(
                entry_id="entry_boot",
                data={const.CONF_VERIFY_WAREHOUSE_STOCK: False},
                options={},
                async_create_background_task=_create_bg_task,
            )
            st = store_mod.CookidooMealplannerStore(hass, "entry_boot")
            await st.async_load()
            # Force sync on first refresh (stale timestamp > 24h ago)
            st.last_synced = "2026-12-01T00:00:00+00:00"

            # Pre-populate 10 untranslated Polish cached recipes + 1 already-translated favorite
            for i in range(1, 11):
                st.put_cached_detail(
                    _make_recipe(
                        f"pl_{i}",
                        title_prefix="Chleb twarogowy z jajkami",
                        ingredients=[{"name": "mąki pszennej", "description": "200 g"}],
                    )
                )
            already_tr_fav = {
                **_make_recipe("fav_tr", is_fav=True, title_prefix="Quarkbrot"),
                "translated_to": "de",
                "original_title": "Chleb twarogowy",
            }
            st.favorites_pool["r_fav_tr"] = already_tr_fav
            st.put_cached_detail(already_tr_fav)

            # Untranslated Polish draft slot
            pl_slot_rec = _make_recipe(
                "pl_slot",
                title_prefix="Płomyki z szynką parmeńską",
                ingredients=[{"name": "mąki pszennej", "description": "170 g"}],
            )
            st.put_cached_detail(pl_slot_rec)
            draft = planner.generate_week_plan(
                recipe_pool=st.recipe_pool,
                taste_profile=st.taste_profile,
                pantry_config=st.pantry_config,
                cooking_history=[],
                target_week_start=date(2026, 12, 14),
            )
            draft["slots"][0]["recipe"] = planner._slot_recipe_summary(pl_slot_rec)
            st.set_week_draft(draft, select=True)

            # Cookidoo returns raw untranslated fav_tr + 1 brand new Polish favorite fav_new
            async def fake_sync_pool(*, existing_pool=None, force_refresh_details=False):
                return {
                    "r_fav_tr": _make_recipe(
                        "fav_tr",
                        is_fav=True,
                        title_prefix="Chleb twarogowy",
                        ingredients=[{"name": "twarogu", "description": "200 g"}],
                    ),
                    "r_fav_new": _make_recipe(
                        "fav_new",
                        is_fav=True,
                        title_prefix="Żurek staropolski",
                        ingredients=[{"name": "zakwasu żytniego", "description": "500 ml"}],
                    ),
                }

            fake_client = types.SimpleNamespace(
                cookidoo=object(),
                session=object(),
                async_ensure_logged_in=lambda: asyncio.sleep(0),
                async_sync_recipe_pool=fake_sync_pool,
            )

            llm_configured = llm_helper.LocalLlmHelper(
                hass, base_url="http://localhost:11434/v1", api_key="", model="qwen3"
            )
            translate_started = asyncio.Event()
            release_translate = asyncio.Event()

            async def slow_translate_batch(recipes, concurrency=1):
                translate_started.set()
                await release_translate.wait()
                return [{**r, "title": f"DE: {r['title']}", "translated_to": "de"} for r in recipes]

            async def noop_normalize(*a, **kw):
                return {}

            llm_configured.async_translate_recipes_batch = slow_translate_batch  # type: ignore[method-assign]
            llm_configured.async_normalize_ingredients = noop_normalize  # type: ignore[method-assign]

            coord = coordinator_mod.CookidooMealplannerCoordinator(
                hass, entry, st, fake_client, llm_configured
            )
            # Auto-planning of upcoming weeks is covered in test_week_auto_plan.py
            coord._schedule_auto_plan_weeks = lambda *a, **kw: None  # type: ignore[method-assign]

            # _async_update_data must finish immediately (< 1s) WITHOUT waiting on slow_translate_batch
            summary = await asyncio.wait_for(coord._async_update_data(), timeout=1.0)
            self.assertIn("status", summary)
            # Preserved existing German translation in memory even when Cookidoo returned raw title
            self.assertEqual(st.favorites_pool["r_fav_tr"]["translated_to"], "de")
            self.assertEqual(st.favorites_pool["r_fav_tr"]["title"], "Quarkbrot fav_tr")
            # Background task was scheduled via config_entry.async_create_background_task
            self.assertEqual(len(bg_tasks), 1)
            self.assertIn("r_fav_new", coord._pending_translate_ids)

            # Let background translation run and finish cleanly
            await asyncio.wait_for(translate_started.wait(), timeout=1.0)
            release_translate.set()
            await asyncio.wait_for(bg_tasks[0], timeout=2.0)

            self.assertEqual(st.favorites_pool["r_fav_new"]["translated_to"], "de")
            self.assertEqual(st.current_week_draft["slots"][0]["recipe"]["translated_to"], "de")

            # Also ensure slow/failing Cookidoo sync when cached pool exists times out cleanly without raising UpdateFailed
            async def hanging_sync_pool(*, existing_pool=None, force_refresh_details=False):
                raise TimeoutError("Cookidoo slow")

            fake_client.async_sync_recipe_pool = hanging_sync_pool
            st.last_synced = "2026-12-01T00:00:00+00:00"
            summary2 = await coord._async_update_data()
            self.assertGreater(summary2["recipe_pool_size"], 0)

            await coord.async_shutdown()
            for t in hass.tasks:
                if not t.done():
                    t.cancel()
                    try:
                        await t
                    except BaseException:
                        pass

        asyncio.run(_run())

    def test_catalog_crawler_high_throughput_and_favorites_lists_first(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            entry = types.SimpleNamespace(entry_id="entry_prio", data={}, options={})
            st = store_mod.CookidooMealplannerStore(hass, "entry_prio")
            await st.async_load()
            st.taste_profile["loved_recipe_ids"] = ["loved_1", "loved_2"]

            hydrated_order: list[str] = []
            recorded_concurrency: list[int] = []
            search_calls = 0

            async def fake_discover_stubs():
                return (
                    {
                        "fav_col_1": {
                            "recipe_id": "fav_col_1",
                            "title": "Cookidoo Fav 1",
                            "collections": ["Meine Favoriten"],
                            "is_favorite": True,
                            "source": "favorite",
                        },
                        "fav_col_2": {
                            "recipe_id": "fav_col_2",
                            "title": "Cookidoo Liste 2",
                            "collections": ["Wochenend-Liste"],
                            "is_favorite": True,
                            "source": "favorite",
                        },
                        "fav_col_3": {
                            "recipe_id": "fav_col_3",
                            "title": "Cookidoo Fav 3",
                            "collections": ["Meine Favoriten"],
                            "is_favorite": True,
                            "source": "favorite",
                        },
                        "fav_col_4": {
                            "recipe_id": "fav_col_4",
                            "title": "Cookidoo Fav 4",
                            "collections": ["Meine Favoriten"],
                            "is_favorite": True,
                            "source": "favorite",
                        },
                    },
                    {},
                )

            async def fake_search_catalog(
                *,
                query="",
                categories=None,
                page=0,
                hits_per_page=50,
                **kwargs,
            ):
                nonlocal search_calls
                search_calls += 1
                base = search_calls * 100
                return {
                    "hits": [
                        _make_recipe(f"cat_{base + k}", title_prefix=f"Cat {base + k}")
                        for k in range(50)
                    ],
                    "total_hits": 150000,
                    "total_pages": 20,
                    "page": page,
                    "backend": "algolia",
                }

            async def fake_fetch_details(
                hits,
                get_cached,
                put_cached,
                *,
                favorites_ids=None,
                concurrency=2,
            ):
                recorded_concurrency.append(concurrency)
                out = []
                for h in hits:
                    rid = str(h["recipe_id"])
                    hydrated_order.append(rid)
                    rec = _make_recipe(rid, is_fav=rid in (favorites_ids or set()))
                    rec["recipe_id"] = rid
                    if h.get("collections"):
                        rec["collections"] = list(h["collections"])
                    put_cached(rec)
                    out.append(rec)
                return out

            fake_client = types.SimpleNamespace(
                cookidoo=object(),
                session=object(),
                async_ensure_logged_in=lambda: asyncio.sleep(0),
                async_discover_favorite_recipe_stubs=fake_discover_stubs,
                async_fetch_recipe_details_batch=fake_fetch_details,
            )
            llm = llm_helper.LocalLlmHelper(hass, base_url="", api_key="", model="")
            coord = coordinator_mod.CookidooMealplannerCoordinator(
                hass, entry, st, fake_client, llm
            )
            coord.catalog_search.async_search_catalog = fake_search_catalog  # type: ignore[method-assign]

            # 1. Batch of 5 when 6 priority recipes exist (4 Cookidoo favs/lists + 2 loved):
            #    must sync ONLY priority recipes first and skip general catalog search.
            res1 = await coord.async_discover_catalog_batch(batch_size=5, force=True)
            self.assertEqual(res1["added_count"], 5)
            self.assertEqual(search_calls, 0)
            self.assertEqual(st.catalog_crawl_state["last_slice_label"], "Favoriten & Listen")
            self.assertEqual(
                hydrated_order,
                ["fav_col_1", "fav_col_2", "fav_col_3", "fav_col_4", "loved_1"],
            )
            self.assertEqual(recorded_concurrency[-1], const.CRAWLER_HYDRATE_CONCURRENCY)
            # Cookidoo favorites are also promoted into favorites_pool with collections
            self.assertIn("fav_col_1", st.favorites_pool)
            self.assertIn("Meine Favoriten", st.favorites_pool["fav_col_1"]["collections"])
            self.assertIn("fav_col_2", st.favorites_pool)
            self.assertIn("Wochenend-Liste", st.favorites_pool["fav_col_2"]["collections"])

            # 2. Next high-throughput batch (350 items): syncs remaining loved_2 FIRST,
            #    then dynamically fetches >5 catalog pages to fill all 350 items.
            hydrated_order.clear()
            res2 = await coord.async_discover_catalog_batch(batch_size=350, force=True)
            self.assertEqual(res2["added_count"], 350)
            self.assertEqual(hydrated_order[0], "loved_2")
            self.assertGreater(search_calls, 5)
            self.assertEqual(len(st.recipe_detail_cache), 355)

        asyncio.run(_run())

    def test_catalog_crawler_finishes_partial_page_before_advancing_slice(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            entry = types.SimpleNamespace(entry_id="entry_partial", data={}, options={})
            st = store_mod.CookidooMealplannerStore(hass, "entry_partial")
            await st.async_load()

            slices = catalog_search.get_catalog_crawl_slices()
            slice0_cats = slices[0]["categories"]
            slice1_cats = slices[1]["categories"]

            # Slice 0 has 1 page with 8 recipes; Slice 1 has 1 page with 5 recipes.
            slice0_hits = [_make_recipe(f"s0_{k}") for k in range(8)]
            for idx, h in enumerate(slice0_hits):
                h["recipe_id"] = f"s0_{idx}"
            slice1_hits = [_make_recipe(f"s1_{k}") for k in range(5)]
            for idx, h in enumerate(slice1_hits):
                h["recipe_id"] = f"s1_{idx}"

            async def fake_search_catalog(*, categories=None, page=0, **kwargs):
                if categories == slice0_cats:
                    return {
                        "hits": slice0_hits,
                        "total_hits": len(slice0_hits),
                        "total_pages": 1,
                        "page": page,
                        "backend": "algolia",
                    }
                if categories == slice1_cats:
                    return {
                        "hits": slice1_hits,
                        "total_hits": len(slice1_hits),
                        "total_pages": 1,
                        "page": page,
                        "backend": "algolia",
                    }
                return {"hits": [], "total_hits": 0, "total_pages": 1, "page": page, "backend": "algolia"}

            async def fake_fetch_details(hits, get_cached, put_cached, *, favorites_ids=None, concurrency=2):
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
            coord.catalog_search.async_search_catalog = fake_search_catalog  # type: ignore[method-assign]

            # Batch 1 (size 5): hydrates s0_0..s0_4, MUST stay on slice 0 page 0
            r1 = await coord.async_discover_catalog_batch(batch_size=5, force=True)
            self.assertEqual(r1["added_count"], 5)
            self.assertEqual(st.catalog_crawl_state["cursor_index"], 0)
            self.assertEqual(st.catalog_crawl_state["page"], 0)
            for k in range(5):
                self.assertIn(f"s0_{k}", st.recipe_detail_cache)
            self.assertNotIn("s0_5", st.recipe_detail_cache)

            # Batch 2 (size 5): finishes s0_5..s0_7, advances to slice 1, hydrates s1_0..s1_1,
            # and stays on slice 1 page 0 for s1_2..s1_4!
            r2 = await coord.async_discover_catalog_batch(batch_size=5, force=True)
            self.assertEqual(r2["added_count"], 5)
            for k in range(8):
                self.assertIn(f"s0_{k}", st.recipe_detail_cache)
            self.assertIn("s1_0", st.recipe_detail_cache)
            self.assertIn("s1_1", st.recipe_detail_cache)
            self.assertNotIn("s1_2", st.recipe_detail_cache)
            self.assertEqual(st.catalog_crawl_state["cursor_index"], 1)
            self.assertEqual(st.catalog_crawl_state["page"], 0)

            # Batch 3 (size 5): finishes s1_2..s1_4 and advances past slice 1
            r3 = await coord.async_discover_catalog_batch(batch_size=5, force=True)
            self.assertEqual(r3["added_count"], 3)
            for k in range(5):
                self.assertIn(f"s1_{k}", st.recipe_detail_cache)
            self.assertGreaterEqual(st.catalog_crawl_state["cursor_index"], 2)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
