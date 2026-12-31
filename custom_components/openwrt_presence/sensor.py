"""Diagnostic entity for one OpenWrt observation point."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.core import HomeAssistant, callback
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .runtime import OpenWrtPresenceRuntimeData

type OpenWrtPresenceConfigEntry = ConfigEntry[OpenWrtPresenceRuntimeData]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OpenWrtPresenceConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the single diagnostic status entity for this observer."""
    async_add_entities([OpenWrtObserverStatusSensor(entry)])


class OpenWrtObserverStatusSensor(SensorEntity):
    """Expose the health and identity of one AP observation point."""

    _attr_has_entity_name = True
    _attr_name = "Observer Status"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False
    _attr_translation_key = "observer_status"

    def __init__(self, entry: OpenWrtPresenceConfigEntry) -> None:
        self._entry = entry
        self._store = entry.runtime_data.store
        self._info = entry.runtime_data.info
        self._attr_unique_id = f"{self._info.agent_id}_observer_status"

    @property
    def device_info(self) -> DeviceInfo:
        """Attach this diagnostic entity to its independent Observe device."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._info.agent_id)},
            name=self._entry.title,
            manufacturer="OpenWrt Client Observation API",
            model="Presence Agent",
            sw_version=self._info.version,
            configuration_url=self._entry.runtime_data.client.base_url,
        )

    @property
    def native_value(self) -> str:
        """Report whether this observation point is currently connected."""
        return "online" if self._store.available else "offline"

    @property
    def extra_state_attributes(self) -> dict[str, str | int | list[str]]:
        """Expose stable observer metadata without creating redundant entities."""
        attributes: dict[str, str | int | list[str]] = {
            "agent_id": self._info.agent_id,
            "version": self._info.version,
            "capabilities": sorted(self._info.capabilities),
        }
        if self._store.sequence is not None:
            attributes["stream_sequence"] = self._store.sequence
        return attributes

    async def async_added_to_hass(self) -> None:
        """Refresh the diagnostic status when the connection changes."""
        await super().async_added_to_hass()
        self.async_on_remove(self._store.subscribe_availability(self._async_write))

    @callback
    def _async_write(self) -> None:
        self.async_write_ha_state()
