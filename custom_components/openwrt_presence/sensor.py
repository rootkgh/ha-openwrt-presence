"""Per-observer diagnostic status sensors."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import OpenWrtPresenceConfigEntry
from .runtime import ObserverRuntimeData

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OpenWrtPresenceConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create one observer status sensor under each observer subentry."""
    for subentry_id, observer in entry.runtime_data.observers.items():
        async_add_entities(
            [ObserverStatusSensor(observer)],
            config_subentry_id=subentry_id,
        )


class ObserverStatusSensor(SensorEntity):
    """Expose the connection health of one independent observer."""

    _attr_has_entity_name = True
    _attr_name = "Observer Status"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:access-point-network"

    def __init__(self, observer: ObserverRuntimeData) -> None:
        self._observer = observer
        self._attr_unique_id = f"{observer.info.agent_id}_observer_status"

    @property
    def unique_id(self) -> str:
        """Return stable observer status identity."""
        return self._attr_unique_id

    @property
    def native_value(self) -> str:
        """Return online/offline without confusing offline with client absence."""
        return "online" if self._observer.store.available else "offline"

    @property
    def available(self) -> bool:
        """Keep the diagnostic entity available while the observer is offline."""
        return True

    @property
    def device_info(self) -> DeviceInfo:
        """Attach status to the matching Observe device."""
        return DeviceInfo(
            identifiers={
                (
                    "openwrt_presence",
                    self._observer.info.agent_id,
                )
            },
            name=self._observer.subentry.title,
            manufacturer="OpenWrt Client Observation API",
            model="Presence Agent",
        )

    async def async_added_to_hass(self) -> None:
        """Subscribe to observer availability."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._observer.store.subscribe_availability(self._async_write)
        )

    @callback
    def _async_write(self) -> None:
        """Update the status sensor."""
        self.async_write_ha_state()
