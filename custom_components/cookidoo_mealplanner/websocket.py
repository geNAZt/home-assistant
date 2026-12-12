"""WebSocket API commands for snappy Cookidoo Mealplanner UI interactions."""

from __future__ import annotations

from datetime import date
import logging
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .coordinator import resolve_coordinator

_LOGGER = logging.getLogger(__name__)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/get_state",
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_get_state(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return full state: draft, profile, pantry, virtual_pantry, crawler, pool_stats, history, flaschenpost_catalog."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        connection.send_result(msg["id"], coord.get_full_ui_state())
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/get_state: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/generate_week",
        vol.Optional("target_week_start"): str,
        vol.Optional("ignore_existing_locks", default=False): bool,
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_generate_week(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Regenerate unlocked week slots using full-catalog discovery + synergy scoring."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        week_start = (
            date.fromisoformat(msg["target_week_start"])
            if msg.get("target_week_start")
            else None
        )
        await coord.async_generate_week(
            target_week_start=week_start,
            ignore_existing_locks=bool(msg.get("ignore_existing_locks", False)),
        )
        connection.send_result(msg["id"], coord.get_full_ui_state())
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/generate_week: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/swap_slot",
        vol.Required("day_key"): str,
        vol.Optional("mode", default="smart"): vol.In(["smart", "search"]),
        vol.Optional("recipe_id"): str,
        vol.Optional("keep_suggestions", default=True): bool,
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_swap_slot(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Swap a single day's recipe instantly (or pick from 5 suggestions / catalog)."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        recipe_id = msg.get("recipe_id")
        mode = "search" if recipe_id else msg.get("mode", "smart")
        await coord.async_swap_slot(
            msg["day_key"],
            mode=mode,
            recipe_id=recipe_id,
            keep_suggestions=bool(msg.get("keep_suggestions", True)),
        )
        connection.send_result(msg["id"], coord.get_full_ui_state())
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/swap_slot: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/select_week",
        vol.Optional("target_week_start"): str,
        vol.Optional("offset_weeks", default=0): vol.Coerce(int),
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_select_week(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Switch active/selected week forward or backward (for advance planning)."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        state = await coord.async_select_week(
            target_week_start=msg.get("target_week_start"),
            offset_weeks=int(msg.get("offset_weeks", 0)),
        )
        connection.send_result(msg["id"], state)
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/select_week: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/learn_profile_from_favorites",
        vol.Optional("apply_changes", default=True): bool,
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_learn_profile_from_favorites(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Train AI taste hint and tags immediately from loved & banned recipes."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        res = await coord.async_learn_profile_from_favorites(
            apply_changes=bool(msg.get("apply_changes", True)),
        )
        connection.send_result(msg["id"], res)
    except Exception as err:
        _LOGGER.exception(
            "Error in cookidoo_mealplanner/learn_profile_from_favorites: %s", err
        )
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/discover_recipes",
        vol.Optional("query", default=""): str,
        vol.Optional("count", default=16): vol.Coerce(int),
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_discover_recipes(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Fetch fresh unrated Cookidoo catalog recipes for the Favorite Trainer tab."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        res = await coord.async_discover_recipes(
            count=int(msg.get("count", 16)),
            query=str(msg.get("query", "")),
        )
        connection.send_result(msg["id"], res)
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/discover_recipes: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/update_crawler_config",
        vol.Optional("cron_enabled"): bool,
        vol.Optional("cron_interval_minutes"): vol.Coerce(int),
        vol.Optional("cron_batch_size"): vol.Coerce(int),
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_update_crawler_config(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Update background catalog discovery cron schedule settings."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        state = await coord.async_update_crawler_config(
            cron_enabled=msg.get("cron_enabled"),
            cron_interval_minutes=msg.get("cron_interval_minutes"),
            cron_batch_size=msg.get("cron_batch_size"),
        )
        connection.send_result(msg["id"], state)
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/update_crawler_config: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/run_catalog_crawl",
        vol.Optional("batch_size"): vol.Coerce(int),
        vol.Optional("reset", default=False): bool,
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_run_catalog_crawl(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Run an immediate incremental catalog crawl batch."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        res = await coord.async_discover_catalog_batch(
            batch_size=msg.get("batch_size"),
            reset=bool(msg.get("reset", False)),
            force=True,
        )
        connection.send_result(
            msg["id"],
            {
                "added_count": int(res.get("added_count") or 0),
                "cache_count": int(res.get("cache_count") or 0),
                "crawl_state": res.get("crawl_state") or {},
                "state": res.get("state") or coord.get_full_ui_state(),
            },
        )
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/run_catalog_crawl: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/search_catalog",
        vol.Optional("query", default=""): str,
        vol.Optional("category"): vol.Any(None, str),
        vol.Optional("max_active_time"): vol.Any(None, vol.Coerce(int)),
        vol.Optional("min_rating"): vol.Any(None, vol.Coerce(float)),
        vol.Optional("only_favorites", default=False): bool,
        vol.Optional("page", default=0): vol.Coerce(int),
        vol.Optional("hits_per_page", default=24): vol.Coerce(int),
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_search_catalog(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Live full-catalog Cookidoo search (Algolia + /search fallback + favorites filter)."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        result = await coord.async_search_catalog(
            query=msg.get("query", ""),
            category=msg.get("category"),
            max_active_time=msg.get("max_active_time"),
            min_rating=msg.get("min_rating"),
            only_favorites=bool(msg.get("only_favorites", False)),
            page=int(msg.get("page", 0)),
            hits_per_page=int(msg.get("hits_per_page", 24)),
        )
        connection.send_result(msg["id"], result)
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/search_catalog: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/search_pool",
        vol.Optional("query", default=""): str,
        vol.Optional("filter_tags"): [str],
        vol.Optional("max_time"): vol.Any(None, vol.Coerce(int)),
        vol.Optional("limit", default=40): vol.Coerce(int),
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_search_pool(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Search local cache & favorites pool (offline fallback)."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        results = coord.search_pool(
            query=msg.get("query", ""),
            filter_tags=msg.get("filter_tags"),
            max_time=msg.get("max_time"),
            limit=int(msg.get("limit", 40)),
        )
        connection.send_result(msg["id"], {"results": results})
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/search_pool: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/toggle_lock_slot",
        vol.Required("day_key"): str,
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_toggle_lock_slot(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Lock or unlock a day slot."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        await coord.async_toggle_lock_slot(msg["day_key"])
        connection.send_result(msg["id"], coord.get_full_ui_state())
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/toggle_lock_slot: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/set_slot_portions",
        vol.Required("day_key"): str,
        vol.Required("portions"): vol.Coerce(int),
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_set_slot_portions(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Adjust portions for a day slot and recalculate shopping list."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        await coord.async_set_slot_portions(msg["day_key"], int(msg["portions"]))
        connection.send_result(msg["id"], coord.get_full_ui_state())
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/set_slot_portions: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/toggle_day_slot",
        vol.Required("day_key"): str,
        vol.Optional("enabled"): bool,
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_toggle_day_slot(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Enable or remove a weekday slot in the current week."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        await coord.async_toggle_day_slot(msg["day_key"], enabled=msg.get("enabled"))
        connection.send_result(msg["id"], coord.get_full_ui_state())
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/toggle_day_slot: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/rate_recipe",
        vol.Required("recipe_id"): str,
        vol.Required("rating"): vol.In(["love", "neutral", "ban"]),
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_rate_recipe(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Rate a recipe ('love' | 'neutral' | 'ban'); ban auto-swaps slot."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        state = await coord.async_rate_recipe(msg["recipe_id"], msg["rating"])
        connection.send_result(msg["id"], state)
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/rate_recipe: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/update_profile",
        vol.Optional("taste_profile"): dict,
        vol.Optional("pantry_config"): dict,
        vol.Optional("crawler_config"): dict,
        vol.Optional("regenerate", default=False): bool,
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_update_profile(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Persist taste_profile, pantry_config and/or crawler_config from Tab 3."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        state = await coord.async_update_profile(
            taste_profile=msg.get("taste_profile"),
            pantry_config=msg.get("pantry_config"),
            crawler_config=msg.get("crawler_config"),
            regenerate=bool(msg.get("regenerate", False)),
        )
        connection.send_result(msg["id"], state)
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/update_profile: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/update_ingredient_mapping",
        vol.Required("item_key"): str,
        vol.Optional("checked"): bool,
        vol.Optional("flaschenpost_item"): str,
        vol.Optional("category"): vol.Any(None, str),
        vol.Optional("product"): str,
        vol.Optional("amount"): vol.Coerce(float),
        vol.Optional("unit"): str,
        vol.Optional("article_id"): vol.Any(None, vol.Coerce(int)),
        vol.Optional("clear_sku", default=False): bool,
        vol.Optional("not_available"): vol.Any(None, bool),
        vol.Optional("pantry_bucket"): vol.In(["to_buy", "pantry_check", "always_ignore"]),
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_update_ingredient_mapping(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Toggle checked status, move pantry bucket, pin/clear Flaschenpost SKU, or tweak mapping."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        await coord.async_update_ingredient_mapping(
            item_key=msg["item_key"],
            checked=msg.get("checked"),
            flaschenpost_item=msg.get("flaschenpost_item"),
            category=msg.get("category"),
            product=msg.get("product"),
            amount=msg.get("amount"),
            unit=msg.get("unit"),
            article_id=msg.get("article_id"),
            clear_sku=bool(msg.get("clear_sku", False)),
            not_available=msg.get("not_available"),
            pantry_bucket=msg.get("pantry_bucket"),
        )
        connection.send_result(msg["id"], coord.get_full_ui_state())
    except Exception as err:
        _LOGGER.exception(
            "Error in cookidoo_mealplanner/update_ingredient_mapping: %s", err
        )
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/save_ingredient_replacement",
        vol.Required("original_name"): str,
        vol.Optional("target_name", default=""): str,
        vol.Optional("from_unit", default=""): vol.In(["", "g", "ml", "stk"]),
        vol.Optional("unit", default=""): vol.In(["", "g", "ml", "stk"]),
        vol.Optional("amount"): vol.Any(
            None, vol.All(vol.Coerce(float), vol.Range(min=0.01))
        ),
        vol.Optional("delete", default=False): bool,
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_save_ingredient_replacement(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Persist an ingredient replacement rule (name, unit, and/or amount) and refresh current week."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        state = await coord.async_save_ingredient_replacement(
            original_name=msg["original_name"],
            target_name=str(msg.get("target_name") or ""),
            from_unit=str(msg.get("from_unit") or ""),
            unit=str(msg.get("unit") or ""),
            amount=msg.get("amount"),
            delete=bool(msg.get("delete", False)),
        )
        connection.send_result(msg["id"], state)
    except Exception as err:
        _LOGGER.exception(
            "Error in cookidoo_mealplanner/save_ingredient_replacement: %s", err
        )
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/save_virtual_pantry_item",
        vol.Optional("item_id"): vol.Any(None, str),
        vol.Optional("name", default=""): str,
        vol.Required("amount"): vol.Coerce(float),
        vol.Optional("unit", default="g"): vol.In(
            ["g", "kg", "ml", "l", "stk", "Stück"]
        ),
        vol.Optional("deduct_reserve", default=False): bool,
        vol.Optional("note"): vol.Any(None, str),
        vol.Optional("available_next_week", default=False): bool,
        vol.Optional("source_week_start"): vol.Any(None, str),
        vol.Optional("source_item_key"): vol.Any(None, str),
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_save_virtual_pantry_item(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Add, accumulate, or update a Virtual Pantry leftover item and recalculate week."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        state = await coord.async_save_virtual_pantry_item(
            item_id=msg.get("item_id"),
            name=str(msg.get("name") or ""),
            amount=float(msg["amount"]),
            unit=str(msg.get("unit") or "g"),
            deduct_reserve=bool(msg.get("deduct_reserve", False)),
            note=msg.get("note"),
            available_next_week=bool(msg.get("available_next_week", False)),
            source_week_start=msg.get("source_week_start"),
            source_item_key=msg.get("source_item_key"),
        )
        connection.send_result(msg["id"], state)
    except Exception as err:
        _LOGGER.exception(
            "Error in cookidoo_mealplanner/save_virtual_pantry_item: %s", err
        )
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/delete_virtual_pantry_item",
        vol.Required("item_id"): str,
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_delete_virtual_pantry_item(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Delete a Virtual Pantry leftover item by ID and recalculate week."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        state = await coord.async_delete_virtual_pantry_item(
            item_id=str(msg["item_id"]),
        )
        connection.send_result(msg["id"], state)
    except Exception as err:
        _LOGGER.exception(
            "Error in cookidoo_mealplanner/delete_virtual_pantry_item: %s", err
        )
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/set_sku_custom_amount",
        vol.Required("article_id"): vol.Coerce(int),
        vol.Required("amount"): vol.All(vol.Coerce(float), vol.Range(min=0.01)),
        vol.Optional("unit", default="Stück"): str,
        vol.Optional("product_name"): vol.Any(None, str),
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_set_sku_custom_amount(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Persist custom content/unit for a Flaschenpost SKU and recalculate pack plans."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        res = await coord.async_set_sku_custom_amount(
            article_id=int(msg["article_id"]),
            amount=float(msg["amount"]),
            unit=str(msg.get("unit") or "Stück"),
            product_name=msg.get("product_name"),
        )
        connection.send_result(msg["id"], res)
    except Exception as err:
        _LOGGER.exception(
            "Error in cookidoo_mealplanner/set_sku_custom_amount: %s", err
        )
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/delete_sku_custom_amount",
        vol.Required("article_id"): vol.Coerce(int),
        vol.Optional("unit"): vol.Any(None, str),
        vol.Optional("id"): vol.Any(None, vol.Coerce(int)),
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_delete_sku_custom_amount(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Delete custom content/unit override for a Flaschenpost SKU and recalculate pack plans."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        res = await coord.async_delete_sku_custom_amount(
            article_id=int(msg["article_id"]),
            unit=msg.get("unit"),
            entry_id=msg.get("id"),
        )
        connection.send_result(msg["id"], res)
    except Exception as err:
        _LOGGER.exception(
            "Error in cookidoo_mealplanner/delete_sku_custom_amount: %s", err
        )
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/search_flaschenpost_skus",
        vol.Optional("query", default=""): str,
        vol.Optional("item_key"): vol.Any(None, str),
        vol.Optional("amount"): vol.Any(None, vol.Coerce(float)),
        vol.Optional("unit"): vol.Any(None, str),
        vol.Optional("category"): vol.Any(None, str),
        vol.Optional("limit", default=20): vol.Coerce(int),
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_search_flaschenpost_skus(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Search synced local Flaschenpost warehouse catalog + live warehouse for exact SKU picker."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        res = await coord.async_search_flaschenpost_skus(
            query=str(msg.get("query") or ""),
            item_key=msg.get("item_key"),
            amount=msg.get("amount"),
            unit=msg.get("unit"),
            category=msg.get("category"),
            limit=int(msg.get("limit", 20)),
        )
        connection.send_result(msg["id"], res)
    except Exception as err:
        _LOGGER.exception(
            "Error in cookidoo_mealplanner/search_flaschenpost_skus: %s", err
        )
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/sync_flaschenpost_catalog",
        vol.Optional("force", default=True): bool,
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_sync_flaschenpost_catalog(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Sync Flaschenpost warehouse food catalog into persistent storage."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        summary = await coord.async_sync_flaschenpost_catalog(
            force=bool(msg.get("force", True)),
            notify=True,
        )
        connection.send_result(
            msg["id"],
            {
                "catalog": summary,
                "state": coord.get_full_ui_state(),
            },
        )
    except Exception as err:
        _LOGGER.exception(
            "Error in cookidoo_mealplanner/sync_flaschenpost_catalog: %s", err
        )
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/recheck_stock",
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_recheck_stock(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Re-run strict Flaschenpost SKU resolution & pack planning for the active week."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        state = await coord.async_recheck_stock()
        connection.send_result(msg["id"], state)
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/recheck_stock: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/sync_recipes",
        vol.Optional("force", default=False): bool,
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_sync_recipes(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Sync favorites & collections from Cookidoo."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        await coord.async_sync_recipes(force=bool(msg.get("force", False)))
        if coord.store.current_week_draft is None:
            await coord.async_generate_week()
        connection.send_result(msg["id"], coord.get_full_ui_state())
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/sync_recipes: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/commit_week",
        vol.Optional("shopping_items"): [str],
        vol.Optional("add_to_cart"): bool,
        vol.Optional("clear_calendar"): bool,
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_commit_week(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Push week to Cookidoo calendar and save Flaschenpost shopping list."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        result = await coord.async_commit_week(
            shopping_items=msg.get("shopping_items"),
            add_to_cart=msg.get("add_to_cart"),
            clear_calendar=msg.get("clear_calendar"),
        )
        connection.send_result(
            msg["id"],
            {
                "commit_result": result,
                "state": coord.get_full_ui_state(),
            },
        )
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/commit_week: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/get_llm_log",
        vol.Optional("config_entry_id"): str,
        vol.Optional("limit"): vol.All(vol.Coerce(int), vol.Range(min=1, max=500)),
    }
)
@websocket_api.async_response
async def ws_get_llm_log(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the last LLM conversations (newest first) plus translation cron status."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        connection.send_result(msg["id"], coord.get_llm_log(msg.get("limit")))
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/get_llm_log: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/update_llm_config",
        vol.Optional("paused"): bool,
        vol.Optional("translation_cron"): str,
        vol.Optional("search_terms_cron"): str,
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_update_llm_config(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Pause/resume LLM usage and set the interval of the LLM crons."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        await coord.async_update_llm_config(
            paused=msg.get("paused"),
            translation_cron=msg.get("translation_cron"),
            search_terms_cron=msg.get("search_terms_cron"),
        )
        connection.send_result(msg["id"], coord.get_llm_log())
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_cron", str(err))
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/update_llm_config: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/clear_llm_log",
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_clear_llm_log(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Clear the persisted LLM audit log."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        await coord.async_clear_llm_log()
        connection.send_result(msg["id"], coord.get_llm_log())
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/clear_llm_log: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/run_translation_sweep",
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_run_translation_sweep(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Start a background translation sweep now (non-blocking)."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        started = coord.schedule_translation_sweep()
        connection.send_result(
            msg["id"], {"started": started, "translation": coord.translation_status()}
        )
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/run_translation_sweep: %s", err)
        connection.send_error(msg["id"], "error", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "cookidoo_mealplanner/refresh_search_terms",
        vol.Optional("config_entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_refresh_search_terms(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Force regeneration of cached search terms now (non-blocking kickoff)."""
    try:
        coord = resolve_coordinator(hass, msg.get("config_entry_id"))
        started = coord.schedule_search_terms_refresh()
        connection.send_result(
            msg["id"],
            {
                "started": started,
                "search_terms": dict(getattr(coord, "_search_terms_summary_cache", None) or {}),
            },
        )
    except Exception as err:
        _LOGGER.exception("Error in cookidoo_mealplanner/refresh_search_terms: %s", err)
        connection.send_error(msg["id"], "error", str(err))


def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register all Cookidoo Mealplanner WebSocket commands once."""
    if hass.data.get(f"{DOMAIN}_ws_registered"):
        return
    websocket_api.async_register_command(hass, ws_get_state)
    websocket_api.async_register_command(hass, ws_generate_week)
    websocket_api.async_register_command(hass, ws_swap_slot)
    websocket_api.async_register_command(hass, ws_select_week)
    websocket_api.async_register_command(hass, ws_learn_profile_from_favorites)
    websocket_api.async_register_command(hass, ws_discover_recipes)
    websocket_api.async_register_command(hass, ws_update_crawler_config)
    websocket_api.async_register_command(hass, ws_run_catalog_crawl)
    websocket_api.async_register_command(hass, ws_search_catalog)
    websocket_api.async_register_command(hass, ws_search_pool)
    websocket_api.async_register_command(hass, ws_toggle_lock_slot)
    websocket_api.async_register_command(hass, ws_set_slot_portions)
    websocket_api.async_register_command(hass, ws_toggle_day_slot)
    websocket_api.async_register_command(hass, ws_rate_recipe)
    websocket_api.async_register_command(hass, ws_update_profile)
    websocket_api.async_register_command(hass, ws_update_ingredient_mapping)
    websocket_api.async_register_command(hass, ws_save_ingredient_replacement)
    websocket_api.async_register_command(hass, ws_save_virtual_pantry_item)
    websocket_api.async_register_command(hass, ws_delete_virtual_pantry_item)
    websocket_api.async_register_command(hass, ws_set_sku_custom_amount)
    websocket_api.async_register_command(hass, ws_delete_sku_custom_amount)
    websocket_api.async_register_command(hass, ws_search_flaschenpost_skus)
    websocket_api.async_register_command(hass, ws_sync_flaschenpost_catalog)
    websocket_api.async_register_command(hass, ws_recheck_stock)
    websocket_api.async_register_command(hass, ws_sync_recipes)
    websocket_api.async_register_command(hass, ws_commit_week)
    websocket_api.async_register_command(hass, ws_get_llm_log)
    websocket_api.async_register_command(hass, ws_clear_llm_log)
    websocket_api.async_register_command(hass, ws_update_llm_config)
    websocket_api.async_register_command(hass, ws_run_translation_sweep)
    websocket_api.async_register_command(hass, ws_refresh_search_terms)
    hass.data[f"{DOMAIN}_ws_registered"] = True
