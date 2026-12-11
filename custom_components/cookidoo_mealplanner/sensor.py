"""Sensor platform for Cookidoo Mealplanner."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import CookidooMealplannerCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Cookidoo Mealplanner sensor."""
    coordinator: CookidooMealplannerCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([CookidooMealplannerStatusSensor(coordinator, entry)])


class CookidooMealplannerStatusSensor(
    CoordinatorEntity[CookidooMealplannerCoordinator], SensorEntity
):
    """Status sensor reflecting current weekly draft & sync state."""

    _attr_has_entity_name = True
    _attr_name = "Status"
    _attr_icon = "mdi:silverware-fork-knife"

    def __init__(
        self,
        coordinator: CookidooMealplannerCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize status sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_status"
        self.entity_id = "sensor.cookidoo_mealplanner_status"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Cookidoo Mealplanner",
            manufacturer="Vorwerk / Cookidoo",
            model="Weekly Meal Planner",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> str:
        """Return lightweight planner state."""
        return self.coordinator.get_status()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return lightweight summary attributes (no large arrays)."""
        summary = self.coordinator.build_status_summary()
        return {
            "is_ranking": summary.get("is_ranking", False),
            "week_label": summary["week_label"],
            "week_start": summary["week_start"],
            "planned_count": summary["planned_count"],
            "to_buy_count": summary["to_buy_count"],
            "recipe_pool_size": summary["recipe_pool_size"],
            "translated_count": summary["translated_count"],
            "crawl_last_batch_new": summary["crawl_last_batch_new"],
            "crawl_completed_passes": summary["crawl_completed_passes"],
            "crawl_estimated_total_hits": summary["crawl_estimated_total_hits"],
            "cron_enabled": summary["cron_enabled"],
            "target_flaschenpost_list": summary["target_flaschenpost_list"],
            "last_synced": summary["last_synced"],
            "committed_at": summary["committed_at"],
        }
