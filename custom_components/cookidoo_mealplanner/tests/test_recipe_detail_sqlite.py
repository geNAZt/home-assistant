"""Unit tests for SQLite-backed recipe detail cache: persistence, direct SQLite reads, migration, and pool views."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from unittest.mock import patch

from tests import _ensure_external_stubs, _load_mod

# Home Assistant + full cookidoo_api stubs are required to import the store standalone.
from tests.test_features_v12 import _ensure_ha_storage_stubs

_ensure_ha_storage_stubs()
_ensure_external_stubs()

store_mod = _load_mod("store")
storage_mod = _load_mod("recipe_detail_storage")


def _make_recipe(
    recipe_id: str,
    *,
    translated_to: str | None = None,
    categories: list[str] | None = None,
    collections: list[str] | None = None,
) -> dict:
    rec: dict = {
        "recipe_id": recipe_id,
        "title": f"Recipe {recipe_id}",
        "categories": categories or [],
        "collections": collections or [],
    }
    if translated_to is not None:
        rec["translated_to"] = translated_to
    return rec


class TestRecipeDetailSqlite(unittest.TestCase):
    def test_sqlite_persistence_without_memory_lru(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmpdir:
                db_path = os.path.join(tmpdir, "recipes.db")
                st = store_mod.CookidooMealplannerStore(
                    object(), "e1", detail_db_path=db_path
                )
                await st.async_load()
                for i in range(1, 21):
                    st.put_cached_detail(
                        _make_recipe(
                            f"r{i}",
                            translated_to="de" if i % 2 == 0 else None,
                            categories=[f"Cat{i % 5}"],
                            collections=[f"Coll{i % 3}"],
                        )
                    )

                # All 20 rows live in SQLite; there is no in-memory LRU layer.
                self.assertEqual(len(st.recipe_detail_cache), 20)
                self.assertFalse(hasattr(st.recipe_detail_cache, "_lru"))
                self.assertEqual(st.translated_count, 10)

                # Cold fetch loads r3 directly from SQLite.
                detail = st.get_cached_detail("r3")
                self.assertIsNotNone(detail)
                self.assertEqual(detail["recipe_id"], "r3")
                self.assertFalse(hasattr(st.recipe_detail_cache, "_lru"))

                await st.async_flush_detail_cache()
                await st.async_close()

                # Reopen on the same db_path: everything must survive.
                st2 = store_mod.CookidooMealplannerStore(
                    object(), "e1", detail_db_path=db_path
                )
                await st2.async_load()
                self.assertEqual(len(st2.recipe_detail_cache), 20)
                self.assertEqual(st2.translated_count, 10)
                self.assertEqual(st2.recipe_pool_size, 20)
                self.assertEqual(list(reversed(st2.recipe_detail_cache))[0], "r3")
                expected_tags = sorted(
                    {f"Cat{i % 5}" for i in range(1, 21)}
                    | {f"Coll{i % 3}" for i in range(1, 21)}
                )
                self.assertEqual(st2.get_available_tags(), expected_tags)

        asyncio.run(_run())

    def test_lru_eviction_respects_get_touch(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmpdir:
                db_path = os.path.join(tmpdir, "recipes.db")
                st = store_mod.CookidooMealplannerStore(
                    object(), "e1", detail_db_path=db_path
                )
                await st.async_load()
                with patch.object(store_mod, "RECIPE_DETAIL_CACHE_MAX_SIZE", 3):
                    st.put_cached_detail(_make_recipe("r1"))
                    st.put_cached_detail(_make_recipe("r2"))
                    st.put_cached_detail(_make_recipe("r3"))
                    # Touch r1 so r2 becomes the least-recently-used entry.
                    self.assertIsNotNone(st.get_cached_detail("r1"))
                    st.put_cached_detail(_make_recipe("r4"))

                    self.assertEqual(len(st.recipe_detail_cache), 3)
                    self.assertIn("r1", st.recipe_detail_cache)
                    self.assertNotIn("r2", st.recipe_detail_cache)
                    self.assertIn("r3", st.recipe_detail_cache)
                    self.assertIn("r4", st.recipe_detail_cache)
                await st.async_close()

        asyncio.run(_run())

    def test_json_to_sqlite_migration_and_idempotency(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmpdir:
                db_path = os.path.join(tmpdir, "recipes.db")
                st = store_mod.CookidooMealplannerStore(
                    object(), "e1", detail_db_path=db_path
                )

                legacy_payload = {
                    "order": ["r2", "r1", "r3", "r4"],
                    "items": {
                        "r1": _make_recipe("r1", translated_to="de"),
                        "r2": _make_recipe("r2"),
                        "r3": _make_recipe("r3"),
                        "r4": _make_recipe("r4", translated_to="de"),
                    },
                }

                async def _fake_legacy_load() -> dict:
                    return legacy_payload

                with patch.object(
                    st._detail_cache_store, "async_load", side_effect=_fake_legacy_load
                ):
                    with patch.object(store_mod, "RECIPE_DETAIL_CACHE_MAX_SIZE", 3):
                        await st.async_load()

                # Only the newest 3 entries (r1, r3, r4) survive the max_size cap.
                self.assertEqual(list(st.recipe_detail_cache), ["r1", "r3", "r4"])
                self.assertEqual(list(reversed(st.recipe_detail_cache)), ["r4", "r3", "r1"])
                self.assertEqual(st.translated_count, 2)
                self.assertTrue(st.recipe_detail_cache.is_json_migrated())
                await st.async_close()

                # Second open must NOT re-read the legacy JSON store.
                st2 = store_mod.CookidooMealplannerStore(
                    object(), "e1", detail_db_path=db_path
                )

                async def _must_not_reload() -> dict:
                    raise AssertionError("must not re-read legacy JSON")

                with patch.object(st2._detail_cache_store, "async_load", side_effect=_must_not_reload):
                    await st2.async_load()

                self.assertEqual(list(st2.recipe_detail_cache), ["r1", "r3", "r4"])
                await st2.async_close()

        asyncio.run(_run())

    def test_recipe_pool_view_and_overlay_pool(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmpdir:
                db_path = os.path.join(tmpdir, "recipes.db")
                st = store_mod.CookidooMealplannerStore(
                    object(), "e1", detail_db_path=db_path
                )
                await st.async_load()
                st.put_cached_detail(_make_recipe("r1", categories=["Pasta"]))
                st.put_cached_detail(_make_recipe("r2", categories=["Suppe"]))

                snap = st.get_catalog_snapshot()
                self.assertIsInstance(snap.pool, storage_mod.RecipePoolView)
                self.assertEqual(len(snap.pool), 2)
                self.assertIn("r1", snap.pool)
                self.assertFalse(snap.pool["r1"].get("is_favorite", False))

                st.favorites_pool = {
                    "r1": {"recipe_id": "r1", "collections": ["Favs"]},
                    "f1": {"recipe_id": "f1", "title": "Custom f1"},
                }

                snap2 = st.get_catalog_snapshot()
                self.assertIsInstance(snap2.pool, storage_mod.RecipePoolView)
                merged_r1 = snap2.pool["r1"]
                self.assertTrue(merged_r1["is_favorite"])
                self.assertEqual(merged_r1["collections"], ["Favs"])
                self.assertIn("f1", snap2.pool)
                self.assertEqual(len(snap2.pool), 3)
                self.assertTrue(bool(snap2.pool))
                self.assertIn("r2", snap2.pool)
                self.assertNotIn("missing", snap2.pool)

                # items()/values() views must stay consistent with len/contains/iteration.
                item_keys = [rid for rid, _entry in snap2.pool.items()]
                self.assertEqual(len(item_keys), len(snap2.pool))
                self.assertEqual(sorted(item_keys), sorted(["r1", "r2", "f1"]))
                values = list(snap2.pool.values())
                self.assertEqual(len(values), len(snap2.pool))
                self.assertTrue(all(isinstance(v, dict) for v in values))

                # Overlay pool: overlay wins for r1, adds r_new, keeps everything else.
                override = {"recipe_id": "r1", "title": "Overridden"}
                new_rec = {"recipe_id": "r_new", "title": "Brand new"}
                overlay = storage_mod.OverlayRecipePool(
                    snap2.pool, {"r1": override, "r_new": new_rec}
                )
                self.assertIs(overlay["r1"], override)
                self.assertIn("r_new", overlay)
                self.assertEqual(len(overlay), len(snap2.pool) + 1)
                overlay_keys = list(overlay)
                self.assertEqual(len(overlay_keys), len(set(overlay_keys)))
                self.assertEqual(sorted(overlay_keys), sorted(["r1", "r2", "f1", "r_new"]))

                await st.async_close()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()