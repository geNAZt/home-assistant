"""Tests for automatic planning of opened/upcoming weeks."""

from __future__ import annotations

import asyncio
from datetime import date
import types
import unittest

from tests.test_features_v12 import (
    _FakeHass,
    _make_recipe,
    coordinator_mod,
    llm_helper,
    store_mod,
)

# dt_util.now() is stubbed to Wed 2026-12-09 -> first auto-plannable week is 2026-12-14.
WINDOW_START = "2026-12-14"


def _fake_draft(ws: str, *, slots: list[dict] | None = None) -> dict:
    return {
        "week_start": ws,
        "status": "draft",
        "slots": slots
        if slots is not None
        else [{"day_key": "mon", "recipe": {"recipe_id": f"x_{ws}"}}],
    }


async def _make_coord(hass: _FakeHass, *, client=None, llm=None):
    bg_tasks: list[asyncio.Task] = []

    def _create_bg_task(_hass, coro, *, name: str = ""):
        task = asyncio.create_task(coro)
        bg_tasks.append(task)
        hass.tasks.append(task)
        return task

    entry = types.SimpleNamespace(
        entry_id="entry_auto",
        data={},
        options={},
        async_create_background_task=_create_bg_task,
    )
    st = store_mod.CookidooMealplannerStore(hass, "entry_auto")
    await st.async_load()
    coord = coordinator_mod.CookidooMealplannerCoordinator(
        hass,
        entry,
        st,
        client
        or types.SimpleNamespace(cookidoo=object(), session=object()),
        llm or llm_helper.LocalLlmHelper(hass, base_url="", api_key="", model=""),
    )
    return coord, st, bg_tasks


async def _drain(tasks: list[asyncio.Task]) -> None:
    while any(not t.done() for t in tasks):
        await asyncio.gather(*tasks, return_exceptions=True)


def _install_fake_generate(coord, st) -> list[tuple[str, bool]]:
    """Replace async_generate_week with a recorder that stores a minimal draft."""
    calls: list[tuple[str, bool]] = []

    async def fake_generate(*, target_week_start=None, select=True, **_kw):
        ws = target_week_start.isoformat()
        calls.append((ws, select))
        st.set_week_draft(_fake_draft(ws), select=select)
        return st.week_drafts[ws]

    coord.async_generate_week = fake_generate  # type: ignore[method-assign]
    return calls


class TestAutoPlanWeeks(unittest.TestCase):
    """Opening an unplanned week plans it immediately plus the next lookahead weeks."""

    def test_select_empty_week_plans_it_and_next_three_in_background(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            coord, st, bg_tasks = await _make_coord(hass)
            st.set_week_draft(_fake_draft("2026-12-28"), select=False)
            calls = _install_fake_generate(coord, st)

            state = await coord.async_select_week(target_week_start="2026-12-21")

            # Selected week is planned synchronously and returned to the card
            self.assertEqual(calls[0], ("2026-12-21", True))
            self.assertEqual(state["selected_week_start"], "2026-12-21")
            self.assertIsNotNone(state["draft"])

            await _drain(bg_tasks)
            # Following 3 weeks: 12-28 already planned -> only the missing ones
            self.assertEqual(
                calls[1:], [("2027-01-04", False), ("2027-01-11", False)]
            )
            self.assertEqual(st.selected_week_start, "2026-12-21")
            self.assertEqual(coord._auto_plan_pending, set())

        asyncio.run(_run())

    def test_select_past_week_is_not_auto_planned(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            coord, st, bg_tasks = await _make_coord(hass)
            calls = _install_fake_generate(coord, st)

            state = await coord.async_select_week(target_week_start="2026-12-07")
            await _drain(bg_tasks)

            self.assertEqual(calls, [])
            self.assertIsNone(state["draft"])
            self.assertEqual(state["auto_plan_from"], WINDOW_START)

        asyncio.run(_run())

    def test_week_with_all_days_disabled_stays_empty(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            coord, st, bg_tasks = await _make_coord(hass)
            st.set_week_draft(_fake_draft("2026-12-21", slots=[]), select=False)
            calls = _install_fake_generate(coord, st)

            await coord.async_select_week(target_week_start="2026-12-21")
            await _drain(bg_tasks)

            self.assertNotIn(("2026-12-21", True), calls)
            self.assertEqual(st.week_drafts["2026-12-21"]["slots"], [])
            weeks = {w["week_start"]: w for w in coord.get_full_ui_state()["available_weeks"]}
            self.assertFalse(weeks["2026-12-21"]["auto_plan"])

        asyncio.run(_run())

    def test_refresh_window_plans_current_planning_week_and_next_three(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            coord, st, bg_tasks = await _make_coord(hass)
            st.set_week_draft(_fake_draft(WINDOW_START), select=True)
            calls = _install_fake_generate(coord, st)

            weeks = {w["week_start"]: w for w in coord.get_full_ui_state()["available_weeks"]}
            self.assertFalse(weeks[WINDOW_START]["auto_plan"])
            self.assertTrue(weeks["2026-12-21"]["auto_plan"])

            coord._schedule_auto_plan_weeks(
                coord._auto_plan_window_start(), include_start=True
            )
            await _drain(bg_tasks)

            self.assertEqual(
                calls,
                [("2026-12-21", False), ("2026-12-28", False), ("2027-01-04", False)],
            )
            self.assertEqual(st.selected_week_start, WINDOW_START)

        asyncio.run(_run())

    def test_generate_week_select_false_and_skip_if_planned(self) -> None:
        async def _run() -> None:
            hass = _FakeHass()
            fresh = [
                _make_recipe(f"med_{i}", cat="Mediterran", title_prefix="Pasta")
                for i in range(1, 31)
            ]
            sample_calls = 0

            async def fake_sample(taste_profile, **_kw):
                nonlocal sample_calls
                sample_calls += 1
                return list(fresh)

            async def fake_fetch_details(hits, get_cached, put_cached, **_kw):
                for h in hits:
                    put_cached(dict(h))
                return [dict(h) for h in hits]

            client = types.SimpleNamespace(
                cookidoo=object(),
                session=object(),
                async_ensure_logged_in=lambda: asyncio.sleep(0),
                async_fetch_recipe_details_batch=fake_fetch_details,
            )
            coord, st, bg_tasks = await _make_coord(hass, client=client)
            coord.catalog_search.async_sample_weekly_candidates = fake_sample  # type: ignore[method-assign]
            st.selected_week_start = WINDOW_START

            first = await coord.async_generate_week(
                target_week_start=date(2026, 12, 21), select=False
            )
            self.assertEqual(st.selected_week_start, WINDOW_START)
            self.assertIs(st.week_drafts["2026-12-21"], first)

            calls_before = sample_calls
            again = await coord.async_generate_week(
                target_week_start=date(2026, 12, 21), select=False, skip_if_planned=True
            )
            self.assertIs(again, first)
            self.assertEqual(sample_calls, calls_before)

            second = await coord.async_generate_week(
                target_week_start=date(2026, 12, 28), select=False
            )
            ids_first = {s["recipe"]["recipe_id"] for s in first["slots"] if s.get("recipe")}
            ids_second = {s["recipe"]["recipe_id"] for s in second["slots"] if s.get("recipe")}
            self.assertTrue(ids_first)
            self.assertTrue(ids_second)
            self.assertFalse(ids_first & ids_second)

            for t in hass.tasks:
                t.cancel()
            await asyncio.gather(*hass.tasks, return_exceptions=True)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
