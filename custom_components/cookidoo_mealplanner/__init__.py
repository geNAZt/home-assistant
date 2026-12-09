"""The Cookidoo Mealplanner Home Assistant integration."""

from __future__ import annotations

from datetime import date
import logging
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_COMPONENT_LOADED, Platform
from homeassistant.core import Event, HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import (
    CARD_JS_NAME,
    CARD_VERSION,
    DOMAIN,
    FRONTEND_URL,
    SERVICE_COMMIT_WEEK,
    SERVICE_DISCOVER_CATALOG_BATCH,
    SERVICE_GENERATE_WEEK,
    SERVICE_SYNC_FLASCHENPOST_CATALOG,
    SERVICE_SYNC_RECIPES,
)
from .coordinator import CookidooMealplannerCoordinator
from .websocket import async_register_websocket_commands

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BUTTON]


async def _async_register_lovelace_resource(hass: HomeAssistant) -> None:
    """Register static path and inject Lovelace JS resource without manual setup."""
    frontend_dir = Path(__file__).parent / "frontend"
    card_url = f"{FRONTEND_URL}/{CARD_JS_NAME}"
    versioned_url = f"{card_url}?v={CARD_VERSION}"

    if not hass.data.get(f"{DOMAIN}_static_registered"):
        if hasattr(hass.http, "async_register_static_paths"):
            try:
                from homeassistant.components.http import StaticPathConfig

                await hass.http.async_register_static_paths(
                    [StaticPathConfig(FRONTEND_URL, str(frontend_dir), cache_headers=False)]
                )
                hass.data[f"{DOMAIN}_static_registered"] = True
            except Exception as err:
                _LOGGER.debug("Could not register static path via async_register_static_paths: %s", err)
        elif hasattr(hass.http, "register_static_path"):
            try:
                hass.http.register_static_path(FRONTEND_URL, str(frontend_dir), cache_headers=False)
                hass.data[f"{DOMAIN}_static_registered"] = True
            except Exception as err:
                _LOGGER.debug("Could not register static path: %s", err)

    async def _attach_to_lovelace() -> None:
        if hass.data.get(f"{DOMAIN}_resource_registered"):
            return
        try:
            from homeassistant.components import frontend
            from homeassistant.components.lovelace.resources import (
                ResourceStorageCollection,
            )

            lovelace = hass.data.get("lovelace")
            resources = None
            if lovelace is not None:
                resources = (
                    lovelace.resources
                    if hasattr(lovelace, "resources")
                    else lovelace.get("resources")
                )

            if isinstance(resources, ResourceStorageCollection):
                await resources.async_get_info()
                existing_id: str | None = None
                existing_url: str | None = None
                for item in resources.async_items():
                    if isinstance(item, dict) and str(item.get("url") or "").startswith(card_url):
                        existing_id = item.get("id")
                        existing_url = item.get("url")
                        break
                if existing_id and existing_url != versioned_url:
                    await resources.async_update_item(
                        existing_id, {"res_type": "module", "url": versioned_url}
                    )
                elif not existing_id:
                    await resources.async_create_item(
                        {"res_type": "module", "url": versioned_url}
                    )
                hass.data[f"{DOMAIN}_resource_registered"] = True
                return

            if hasattr(frontend, "add_extra_js_url"):
                frontend.add_extra_js_url(hass, versioned_url)
                hass.data[f"{DOMAIN}_resource_registered"] = True
        except Exception as err:
            _LOGGER.debug("Could not register Lovelace card resource: %s", err)

    await _attach_to_lovelace()

    if not hass.data.get(f"{DOMAIN}_resource_registered") and not hass.data.get(
        f"{DOMAIN}_lovelace_listener"
    ):
        async def _on_component_loaded(event: Event) -> None:
            if event.data.get("component") == "lovelace":
                await _attach_to_lovelace()

        hass.data[f"{DOMAIN}_lovelace_listener"] = hass.bus.async_listen(
            EVENT_COMPONENT_LOADED, _on_component_loaded
        )


def _resolve_coordinator(
    hass: HomeAssistant, config_entry_id: str | None = None
) -> CookidooMealplannerCoordinator:
    """Resolve coordinator for service handlers."""
    entries: dict[str, CookidooMealplannerCoordinator] = hass.data.get(DOMAIN, {})
    if not entries:
        raise ServiceValidationError("Cookidoo Mealplanner ist nicht konfiguriert.")
    if config_entry_id:
        coord = entries.get(config_entry_id)
        if not coord:
            raise ServiceValidationError(
                f"Cookidoo Mealplanner entry '{config_entry_id}' nicht gefunden."
            )
        return coord
    return next(iter(entries.values()))


def _async_register_services(hass: HomeAssistant) -> None:
    """Register HA automation services once."""
    if hass.services.has_service(DOMAIN, SERVICE_GENERATE_WEEK):
        return

    async def handle_generate_week(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("config_entry_id"))
        week_start_raw = call.data.get("target_week_start")
        week_start = date.fromisoformat(str(week_start_raw)) if week_start_raw else None
        draft = await coord.async_generate_week(
            target_week_start=week_start,
            ignore_existing_locks=bool(call.data.get("ignore_existing_locks", False)),
        )
        return {
            "week_label": draft.get("week_label", ""),
            "week_start": draft.get("week_start", ""),
            "planned_count": sum(1 for s in (draft.get("slots") or []) if s.get("recipe")),
            "to_buy_count": len(draft.get("to_buy") or []),
        }

    async def handle_commit_week(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("config_entry_id"))
        return await coord.async_commit_week(
            add_to_cart=call.data.get("add_to_cart"),
            clear_calendar=call.data.get("clear_calendar"),
        )

    async def handle_sync_recipes(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("config_entry_id"))
        return await coord.async_sync_recipes(
            force=bool(call.data.get("force", False))
        )

    async def handle_discover_catalog_batch(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("config_entry_id"))
        res = await coord.async_discover_catalog_batch(
            batch_size=call.data.get("batch_size"),
            reset=bool(call.data.get("reset", False)),
            force=True,
        )
        return {
            "added_count": int(res.get("added_count") or 0),
            "cache_count": int(res.get("cache_count") or 0),
            "crawl_state": res.get("crawl_state") or {},
        }

    async def handle_sync_flaschenpost_catalog(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("config_entry_id"))
        return await coord.async_sync_flaschenpost_catalog(
            force=bool(call.data.get("force", True)),
            notify=True,
        )

    hass.services.async_register(
        DOMAIN,
        SERVICE_GENERATE_WEEK,
        handle_generate_week,
        schema=vol.Schema(
            {
                vol.Optional("config_entry_id"): cv.string,
                vol.Optional("target_week_start"): cv.string,
                vol.Optional("ignore_existing_locks", default=False): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_COMMIT_WEEK,
        handle_commit_week,
        schema=vol.Schema(
            {
                vol.Optional("config_entry_id"): cv.string,
                vol.Optional("add_to_cart"): cv.boolean,
                vol.Optional("clear_calendar"): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_SYNC_RECIPES,
        handle_sync_recipes,
        schema=vol.Schema(
            {
                vol.Optional("config_entry_id"): cv.string,
                vol.Optional("force", default=False): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_DISCOVER_CATALOG_BATCH,
        handle_discover_catalog_batch,
        schema=vol.Schema(
            {
                vol.Optional("config_entry_id"): cv.string,
                vol.Optional("batch_size"): vol.All(vol.Coerce(int), vol.Range(min=5, max=100)),
                vol.Optional("reset", default=False): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_SYNC_FLASCHENPOST_CATALOG,
        handle_sync_flaschenpost_catalog,
        schema=vol.Schema(
            {
                vol.Optional("config_entry_id"): cv.string,
                vol.Optional("force", default=True): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Set up static frontend assets during HA startup."""
    await _async_register_lovelace_resource(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Cookidoo Mealplanner from a config entry."""
    hass.data.setdefault(DOMAIN, {})
    await _async_register_lovelace_resource(hass)

    coordinator = await CookidooMealplannerCoordinator.async_create(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    coordinator.start_catalog_cron()

    hass.data[DOMAIN][entry.entry_id] = coordinator

    async def _async_options_updated(
        hass: HomeAssistant, updated_entry: ConfigEntry
    ) -> None:
        coord = hass.data[DOMAIN].get(updated_entry.entry_id)
        if coord:
            coord.refresh_settings_from_entry()

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    async_register_websocket_commands(hass)
    _async_register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a Cookidoo Mealplanner config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coord = hass.data[DOMAIN].pop(entry.entry_id, None)
        if coord:
            await coord.async_shutdown()
        if not hass.data[DOMAIN]:
            for svc in (
                SERVICE_GENERATE_WEEK,
                SERVICE_COMMIT_WEEK,
                SERVICE_SYNC_RECIPES,
                SERVICE_DISCOVER_CATALOG_BATCH,
                SERVICE_SYNC_FLASCHENPOST_CATALOG,
            ):
                hass.services.async_remove(DOMAIN, svc)
    return unload_ok
