"""Button platform for Cookidoo Mealplanner."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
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
    """Set up Cookidoo Mealplanner buttons."""
    coordinator: CookidooMealplannerCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            CookidooGenerateWeekButton(coordinator, entry),
            CookidooSyncRecipesButton(coordinator, entry),
        ]
    )


class CookidooMealplannerBaseButton(
    CoordinatorEntity[CookidooMealplannerCoordinator], ButtonEntity
):
    """Shared base button entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: CookidooMealplannerCoordinator,
        entry: ConfigEntry,
        key: str,
        name: str,
        entity_id: str,
        icon: str,
    ) -> None:
        """Initialize button."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_name = name
        self.entity_id = entity_id
        self._attr_icon = icon
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Cookidoo Mealplanner",
            manufacturer="Vorwerk / Cookidoo",
            model="Weekly Meal Planner",
            entry_type=DeviceEntryType.SERVICE,
        )


class CookidooGenerateWeekButton(CookidooMealplannerBaseButton):
    """Button to generate a fresh weekly proposal (preserving locked slots)."""

    def __init__(
        self, coordinator: CookidooMealplannerCoordinator, entry: ConfigEntry
    ) -> None:
        """Initialize generate week button."""
        super().__init__(
            coordinator,
            entry,
            key="generate_week",
            name="Wochenplan generieren",
            entity_id="button.cookidoo_mealplanner_generate_week",
            icon="mdi:dice-multiple",
        )

    async def async_press(self) -> None:
        """Generate a fresh weekly proposal."""
        await self.coordinator.async_generate_week()


class CookidooSyncRecipesButton(CookidooMealplannerBaseButton):
    """Button to sync recipe pool from Cookidoo collections and bookmarks."""

    def __init__(
        self, coordinator: CookidooMealplannerCoordinator, entry: ConfigEntry
    ) -> None:
        """Initialize sync button."""
        super().__init__(
            coordinator,
            entry,
            key="sync_cookidoo",
            name="Cookidoo synchronisieren",
            entity_id="button.cookidoo_mealplanner_sync_cookidoo",
            icon="mdi:sync",
        )

    async def async_press(self) -> None:
        """Sync Cookidoo collections and recipes."""
        await self.coordinator.async_sync_recipes(force=False)
