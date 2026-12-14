"""Tests for the LLM audit log (Audit tab) and the background translation cron."""

from __future__ import annotations

import asyncio
from datetime import date
import sys
import types
import unittest
from unittest.mock import patch

from tests.test_features_v12 import (
    _FakeHass,
    _make_recipe,
    const,
    coordinator_mod,
    llm_helper,
    planner,
    store_mod,
)

llm_audit = sys.modules["cookidoo_mealplanner.llm_audit"]


class _FakeResp:
    def __init__(self, status: int, body: str) -> None:
        self.status = status
        self._body = body

    async def text(self) -> str:
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> bool:
        return False


class _FakeSession:
    def __init__(self, *, status: int = 200, body: str = "", exc: Exception | None = None) -> None:
        self.status = status
        self.body = body
        self.exc = exc
        self.posts: list[dict] = []

    def post(self, url, headers=None, json=None):
        self.posts.append({"url": url, "json": json})
        if self.exc is not None:
            raise self.exc
        return _FakeResp(self.status, self.body)


def _completion(content: str) -> str:
    import json

    return json.dumps({"choices": [{"message": {"content": content}}]})


POLISH_INGREDIENTS = [{"name": "mąki pszennej", "description": "200 g"}]


class TestLlmAuditLog(unittest.TestCase):
    """Ring buffer keeps only the newest 100 conversations, newest first."""

    def test_ring_buffer_newest_first_and_capped(self) -> None:
        log = llm_audit.LlmAuditLog(None, "entry")
        for i in range(105):
            log.record(
                purpose="translate",
                model="m",
                endpoint="http://x/v1/chat/completions",
                duration_ms=i,
                status="ok",
                request=f"req {i}",
            )
        entries = log.entries()
        self.assertEqual(len(entries), const.LLM_AUDIT_MAX_ENTRIES)
        self.assertEqual(entries[0]["id"], 105)
        self.assertEqual(entries[-1]["id"], 6)
        self.assertEqual(entries[0]["request"], "req 104")
        self.assertEqual(len(log.entries(5)), 5)

    def test_long_texts_are_truncated(self) -> None:
        log = llm_audit.LlmAuditLog(None, "entry")
        entry = log.record(
            purpose="rank_week",
            model="m",
            endpoint="e",
            duration_ms=1,
            status="ok",
            response="x" * (const.LLM_AUDIT_MAX_TEXT_CHARS + 500),
        )
        self.assertLess(len(entry["response"]), const.LLM_AUDIT_MAX_TEXT_CHARS + 100)
        self.assertIn("gekürzt", entry["response"])

    def test_load_and_clear_persisted_entries(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            log = llm_audit.LlmAuditLog(hass, "entry")
            log._store._data = {  # noqa: SLF001 - FakeStore backing data
                "entries": [
                    {"id": 7, "purpose": "translate", "status": "ok"},
                    {"id": 8, "purpose": "select_sku", "status": "timeout"},
                ]
            }
            await log.async_load()
            self.assertEqual([e["id"] for e in log.entries()], [8, 7])
            new_entry = log.record(
                purpose="x", model="m", endpoint="e", duration_ms=1, status="ok"
            )
            self.assertEqual(new_entry["id"], 9)

            await log.async_clear()
            self.assertEqual(log.entries(), [])
            self.assertEqual(log._store._data, {"entries": []})  # noqa: SLF001

        asyncio.run(_run())


class TestChatJsonAudit(unittest.TestCase):
    """Every _chat_json call is recorded with purpose, status and raw response."""

    def _run_chat(self, session: _FakeSession, *, purpose: str = "translate"):
        log = llm_audit.LlmAuditLog(None, "entry")
        helper = llm_helper.LocalLlmHelper(
            object(), base_url="http://llm:8080", api_key="", model="qwen3", audit_log=log
        )
        with patch.object(llm_helper, "async_get_clientsession", lambda _hass: session):
            result = asyncio.run(
                helper._chat_json(  # noqa: SLF001
                    "Antworte als JSON", {"title": "Coca"}, timeout_seconds=5, purpose=purpose
                )
            )
        return result, log.entries()

    def test_ok_response_recorded(self) -> None:
        result, entries = self._run_chat(
            _FakeSession(body=_completion('{"title": "Zwiebelkuchen"}')), purpose="translate"
        )
        self.assertEqual(result, {"title": "Zwiebelkuchen"})
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["status"], "ok")
        self.assertEqual(entry["purpose"], "translate")
        self.assertEqual(entry["model"], "qwen3")
        self.assertEqual(entry["endpoint"], "http://llm:8080/v1/chat/completions")
        self.assertEqual(entry["system_prompt"], "Antworte als JSON")
        self.assertIn("Coca", entry["request"])
        self.assertIn("Zwiebelkuchen", entry["response"])
        self.assertEqual(entry["http_status"], 200)

    def test_invalid_json_content_recorded(self) -> None:
        result, entries = self._run_chat(_FakeSession(body=_completion("Sorry, I cannot")))
        self.assertIsNone(result)
        self.assertEqual(entries[0]["status"], "invalid_json")
        self.assertEqual(entries[0]["response"], "Sorry, I cannot")

    def test_non_json_body_recorded(self) -> None:
        result, entries = self._run_chat(_FakeSession(body="<html>Bad Gateway</html>"))
        self.assertIsNone(result)
        self.assertEqual(entries[0]["status"], "invalid_json")
        self.assertIn("Bad Gateway", entries[0]["response"])

    def test_http_error_recorded(self) -> None:
        result, entries = self._run_chat(_FakeSession(status=503, body="overloaded"))
        self.assertIsNone(result)
        self.assertEqual(entries[0]["status"], "http_error")
        self.assertEqual(entries[0]["http_status"], 503)
        self.assertEqual(entries[0]["response"], "overloaded")

    def test_connection_error_and_timeout_recorded(self) -> None:
        _, entries = self._run_chat(
            _FakeSession(exc=llm_helper.ClientError("Server disconnected"))
        )
        self.assertEqual(entries[0]["status"], "connection_error")
        self.assertIn("Server disconnected", entries[0]["error"])

        _, entries = self._run_chat(_FakeSession(exc=TimeoutError()))
        self.assertEqual(entries[0]["status"], "timeout")


async def _make_coord(hass: _FakeHass, llm):
    bg_tasks: list[asyncio.Task] = []

    def _create_bg_task(_hass, coro, *, name: str = ""):
        task = asyncio.create_task(coro)
        bg_tasks.append(task)
        hass.tasks.append(task)
        return task

    entry = types.SimpleNamespace(
        entry_id="entry_tr_cron",
        data={const.CONF_VERIFY_WAREHOUSE_STOCK: False},
        options={},
        async_create_background_task=_create_bg_task,
    )
    st = store_mod.CookidooMealplannerStore(hass, "entry_tr_cron")
    await st.async_load()
    coord = coordinator_mod.CookidooMealplannerCoordinator(
        hass, entry, st, types.SimpleNamespace(cookidoo=object(), session=object()), llm
    )
    coord._schedule_stock_check = lambda *a, **kw: None  # type: ignore[method-assign]
    return coord, st, bg_tasks


class TestTranslationCron(unittest.TestCase):
    """Periodic background translation sweeps work without any active user."""

    def _configured_llm(self, hass, translated_batches: list[list[str]]):
        llm = llm_helper.LocalLlmHelper(
            hass, base_url="http://localhost:11434/v1", api_key="", model="qwen3"
        )

        async def fake_translate_batch(recipes, concurrency=1):
            translated_batches.append([r["recipe_id"] for r in recipes])
            return [
                {**r, "title": f"DE {r['title']}", "translated_to": "de"} for r in recipes
            ]

        async def noop_normalize(*a, **kw):
            return {}

        llm.async_translate_recipes_batch = fake_translate_batch  # type: ignore[method-assign]
        llm.async_normalize_ingredients = noop_normalize  # type: ignore[method-assign]
        return llm

    def test_sweep_translates_draft_first_then_cache_in_bounded_batches(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            batches: list[list[str]] = []
            coord, st, _ = await _make_coord(hass, self._configured_llm(hass, batches))

            for i in range(10):
                st.put_cached_detail(
                    _make_recipe(
                        f"pl_{i}",
                        title_prefix="Chleb twarogowy z jajkami",
                        ingredients=POLISH_INGREDIENTS,
                    )
                )
            slot_rec = _make_recipe(
                "pl_slot", title_prefix="Płomyki z szynką", ingredients=POLISH_INGREDIENTS
            )
            st.put_cached_detail(slot_rec)
            draft = planner.generate_week_plan(
                recipe_pool=st.recipe_pool,
                taste_profile=st.taste_profile,
                pantry_config=st.pantry_config,
                cooking_history=[],
                target_week_start=date(2026, 12, 14),
            )
            for slot in draft["slots"]:
                slot["suggestions"] = []
            draft["slots"][0]["recipe"] = planner._slot_recipe_summary(slot_rec)  # noqa: SLF001
            st.set_week_draft(draft, select=True)

            status = await coord._async_translation_sweep(batch_size=3)  # noqa: SLF001
            # Draft slot recipes are translated first, at most 3 per sweep
            flat = [rid for batch in batches for rid in batch]
            self.assertEqual(len(flat), 3)
            self.assertEqual(flat[0], "r_pl_slot")
            self.assertEqual(status["last_translated"], 3)
            self.assertEqual(
                st.current_week_draft["slots"][0]["recipe"]["translated_to"], "de"
            )

            # Repeated sweeps eventually translate the whole cache
            for _ in range(5):
                await coord._async_translation_sweep(batch_size=3)  # noqa: SLF001
            self.assertEqual(st.translated_count, 11)
            self.assertEqual(coord.translation_status()["total_translated"], 11)

        asyncio.run(_run())

    def test_sweep_yields_to_user_generation_and_cron_registration(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            batches: list[list[str]] = []
            coord, st, bg_tasks = await _make_coord(hass, self._configured_llm(hass, batches))
            for i in range(6):
                st.put_cached_detail(
                    _make_recipe(
                        f"pl_{i}",
                        title_prefix="Chleb twarogowy z jajkami",
                        ingredients=POLISH_INGREDIENTS,
                    )
                )

            coord.is_generating = True
            self.assertFalse(coord.schedule_translation_sweep())
            status = await coord._async_translation_sweep()  # noqa: SLF001
            self.assertEqual(batches, [])
            self.assertEqual(status["last_stopped_reason"], "user_activity")
            coord.is_generating = False

            # Cron registration: periodic timer + delayed startup sweep in background
            with patch.object(
                sys.modules["cookidoo_mealplanner.translation"],
                "TRANSLATION_CRON_STARTUP_DELAY_SECONDS",
                0,
            ):
                coord.start_translation_cron()
            self.assertEqual(
                hass._cron_registrations[-1]["interval"], const.TRANSLATION_CRON_INTERVAL
            )
            self.assertEqual(len(bg_tasks), 1)
            await asyncio.wait_for(bg_tasks[0], timeout=2)
            self.assertEqual(st.translated_count, 6)

            # Tick while a sweep is still running does not start a second one
            hass._cron_registrations[-1]["action"]()
            hass._cron_registrations[-1]["action"]()
            self.assertEqual(len(bg_tasks), 2)
            await asyncio.gather(*bg_tasks)

            await coord.async_shutdown()
            self.assertIsNone(coord._translate_cron_unsub)  # noqa: SLF001

        asyncio.run(_run())

    def test_get_llm_log_payload(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            coord, _, _ = await _make_coord(hass, self._configured_llm(hass, []))
            coord.llm_audit.record(
                purpose="select_sku", model="m", endpoint="e", duration_ms=12, status="ok"
            )
            payload = coord.get_llm_log()
            self.assertEqual(payload["max_entries"], const.LLM_AUDIT_MAX_ENTRIES)
            self.assertTrue(payload["llm_enabled"])
            self.assertEqual(payload["entries"][0]["purpose"], "select_sku")
            self.assertIn("interval_minutes", payload["translation"])
            await coord.async_clear_llm_log()
            self.assertEqual(coord.get_llm_log()["entries"], [])

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()

class TestResponseFormatJsonSchema(unittest.TestCase):
    """All LLM calls send OpenAI-compatible json_schema response_format (never legacy json_object)."""

    def _invoke(self, body: str, coro_factory) -> dict:
        helper = llm_helper.LocalLlmHelper(
            object(), base_url="http://llm:8080/v1", api_key="", model="qwen3"
        )
        session = _FakeSession(body=body)
        with patch.object(llm_helper, "async_get_clientsession", lambda _hass: session):
            asyncio.run(coro_factory(helper))
        self.assertTrue(session.posts, "expected at least one HTTP post")
        return session.posts[0]["json"]

    def _assert_schema(self, request: dict, *, expected_required: list[str]) -> None:
        rf = request.get("response_format") or {}
        self.assertEqual(rf.get("type"), "json_schema")
        js = rf.get("json_schema") or {}
        self.assertIs(js.get("strict"), True)
        self.assertTrue(isinstance(js.get("name"), str) and js["name"].strip())
        schema = js.get("schema")
        self.assertIsInstance(schema, dict)
        self.assertEqual(schema.get("type"), "object")
        self.assertEqual(list(schema.get("required") or []), expected_required)

    def test_chat_json_default_schema_is_json_schema_not_json_object(self) -> None:
        body = _completion('{"title": "ok"}')

        async def run(helper):
            await helper._chat_json(  # noqa: SLF001
                "sys", {"x": 1}, timeout_seconds=5, purpose="test"
            )

        req = self._invoke(body, run)
        rf = req["response_format"]
        self.assertEqual(rf["type"], "json_schema")
        self.assertNotEqual(rf["type"], "json_object")
        self.assertEqual(rf["json_schema"]["schema"]["type"], "object")

    def test_async_test_connection_sends_strict_json_schema(self) -> None:
        body = _completion('{"ok": true}')

        async def run(helper):
            await helper.async_test_connection()

        self._assert_schema(self._invoke(body, run), expected_required=["ok"])

    def test_async_translate_recipe_to_german_sends_strict_json_schema(self) -> None:
        recipe = {
            "recipe_id": "r1",
            "title": "Chleb twarogowy z jajkami (niskowęglowodanowy)",
            "categories": ["Desayuno"],
            "ingredients": [{"name": "jajek", "description": "5", "preparation": ""}],
        }
        body = _completion(
            '{"title": "Quarkbrot mit Eiern", "categories": ["Frühstück"], '
            '"ingredients": [{"idx": 0, "name": "Eier", "description": "5", "preparation": ""}]}'
        )

        async def run(helper):
            await helper.async_translate_recipe_to_german(recipe)

        self._assert_schema(
            self._invoke(body, run), expected_required=["title", "categories", "ingredients"]
        )

    def test_async_expand_search_queries_sends_strict_json_schema(self) -> None:
        body = _completion('{"queries": ["Käsekuchen", "Gemüsesuppe"]}')

        async def run(helper):
            await helper.async_expand_search_queries(
                {"liked_tags": ["Mediterran"], "ai_hint": "x"}, count=2
            )

        self._assert_schema(self._invoke(body, run), expected_required=["queries"])

    def test_async_learn_profile_from_favorites_sends_strict_json_schema(self) -> None:
        body = _completion('{"ai_hint": "Liebt Mediterranes", "suggested_liked_tags": ["Mediterran"]}')
        loved = [{"recipe_id": "r1", "title": "Testgericht", "categories": ["Mediterran"]}]

        async def run(helper):
            await helper.async_learn_profile_from_favorites(
                loved_recipes=loved, banned_recipes=[], current_profile={}
            )

        self._assert_schema(
            self._invoke(body, run), expected_required=["ai_hint", "suggested_liked_tags"]
        )

    def test_async_rank_and_curate_week_sends_strict_json_schema(self) -> None:
        candidates = [
            {"recipe_id": "r1", "title": "Suppe", "ingredients": [{"name": "Karotte"}], "categories": ["Suppe"]}
        ]
        body = _completion('{"selected_recipe_ids": ["r1"], "synergy_notes": {"r1": "passt zusammen"}}')

        async def run(helper):
            await helper.async_rank_and_curate_week(
                candidates=candidates, taste_profile={}, needed_count=1, locked_recipes=[]
            )

        self._assert_schema(
            self._invoke(body, run), expected_required=["selected_recipe_ids", "synergy_notes"]
        )

    def test_async_normalize_ingredients_sends_strict_json_schema(self) -> None:
        body = _completion(
            '{"mappings": {"ingwer": {"category": "Obst & Gemüse", "product": "Ingwer"}}}'
        )

        async def run(helper):
            await helper.async_normalize_ingredients(
                ["ingwer"], ["Obst & Gemüse"], {}
            )

        self._assert_schema(self._invoke(body, run), expected_required=["mappings"])

    def test_async_select_flaschenpost_sku_sends_strict_json_schema(self) -> None:
        candidates = [{"article_id": 3002, "name": "Frischer Ingwer"}]
        body = _completion('{"article_id": 3002, "reason": "beste passende SKU"}')

        async def run(helper):
            await helper.async_select_flaschenpost_sku(
                ingredient_name="Ingwer", amount_display="100 g", candidates=candidates
            )

        self._assert_schema(
            self._invoke(body, run), expected_required=["article_id", "reason"]
        )
