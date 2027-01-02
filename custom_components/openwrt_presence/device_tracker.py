"""Per-observer and globally aggregated client presence trackers."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import cast

from homeassistant.components.device_tracker.const import SourceType
from homeassistant.components.device_tracker.entity import BaseScannerEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from . import OpenWrtPresenceConfigEntry
from .config_flow import CONF_ENABLE_NEW_TRACKERS
from .const import DOMAIN
from .presence import aggregate_presence
from .runtime import ObserverRuntimeData

PARALLEL_UPDATES = 0
GLOBAL_ABSENCE_GRACE_SECONDS = 10


@callback
def _get_client_device(
    device_registry: dr.DeviceRegistry, mac: str, config_entry_id: str
) -> dr.DeviceEntry | None:
    """Look up a client device, supporting older Home Assistant releases."""
    get_by_connection = getattr(device_registry, "async_get_device_by_connection", None)
    if get_by_connection is not None:
        return cast(
            dr.DeviceEntry | None,
            get_by_connection((CONNECTION_NETWORK_MAC, mac), config_entry_id),
        )

    device = device_registry.async_get_device(
        connections={(CONNECTION_NETWORK_MAC, mac)}
    )
    if device is None or config_entry_id not in device.config_entries:
        return None
    return device


def _observer_display_name(observer: ObserverRuntimeData) -> str:
    """Return a concise AP label instead of a raw Zeroconf service FQDN."""
    title = observer.subentry.title.strip()
    suffix = "._openwrt-presence-agent._tcp.local."
    title = title.removesuffix(suffix)
    prefix = "openwrt-presence-agent-"
    if title.startswith(prefix):
        return f"AP {title[len(prefix) :]}"
    return str(title)


def _entity_object_id(mac: str, agent_id: str | None) -> str:
    """Build a hostname-independent object ID from the client MAC and AP key."""
    mac_slug = mac.lower().replace(":", "_")
    if agent_id is None:
        return f"client_{mac_slug}_global_presence"
    return f"client_{mac_slug}_ap_{agent_id[:8].lower()}"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OpenWrtPresenceConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create all source and global entities for each known MAC."""
    runtime = entry.runtime_data
    known = set().union(*(store.clients for store in runtime.stores.values()))
    known.update(_registered_client_ids(hass, entry))

    def add_client(client_id: str) -> None:
        for subentry_id in runtime.observers:
            async_add_entities([OpenWrtClientTracker(entry, client_id, subentry_id)])
        async_add_entities([OpenWrtClientTracker(entry, client_id, None)])

    device_registry = dr.async_get(hass)

    @callback
    def async_update_device_name(client_id: str) -> None:
        """Refresh the shared device name even when all trackers are disabled."""
        mac = client_id.removeprefix("mac:").upper()
        candidates = [
            (observed_at, observer_id, value)
            for observer_id, observer in runtime.observers.items()
            if (
                value := observer.store.metadata_values.get(client_id, {}).get(
                    "hostname"
                )
            )
            and (
                observed_at := observer.store.metadata_observed_at.get(
                    client_id, {}
                ).get("hostname")
            )
        ]
        name = max(candidates)[2] if candidates else mac
        device = _get_client_device(device_registry, mac, entry.entry_id)
        if device is not None and device.name != name:
            device_registry.async_update_device(device.id, name=name)

    def subscribe_client_metadata(client_id: str) -> None:
        """Track metadata independently of entity enabled/disabled state."""
        for observer in runtime.observers.values():

            @callback
            def async_metadata_updated(
                client_id: str = client_id,
            ) -> None:
                async_update_device_name(client_id)

            entry.async_on_unload(
                observer.store.subscribe_client(client_id, async_metadata_updated)
            )
        async_update_device_name(client_id)

    for client_id in sorted(known):
        add_client(client_id)
        subscribe_client_metadata(client_id)

    @callback
    def async_client_added(client_id: str) -> None:
        if client_id in known:
            return
        known.add(client_id)
        add_client(client_id)
        subscribe_client_metadata(client_id)

    for observer in runtime.observers.values():
        entry.async_on_unload(observer.store.subscribe_new_clients(async_client_added))


@callback
def _registered_client_ids(
    hass: HomeAssistant, entry: OpenWrtPresenceConfigEntry
) -> set[str]:
    """Recover MAC client IDs already registered for this parent entry."""
    prefix = "global_mac:"
    return {
        f"mac:{item.unique_id.removeprefix(prefix)}"
        for item in er.async_get(hass).entities.values()
        if item.domain == "device_tracker"
        and item.platform == DOMAIN
        and item.config_entry_id == entry.entry_id
        and item.unique_id.startswith(prefix)
    }


class OpenWrtClientTracker(BaseScannerEntity):
    """Represent one AP's observation or the global aggregate for a client."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_source_type = SourceType.ROUTER

    def __init__(
        self,
        entry: OpenWrtPresenceConfigEntry,
        client_id: str,
        subentry_id: str | None,
    ) -> None:
        self._entry = entry
        self._client_id = client_id
        self._subentry_id = subentry_id
        self._mac = client_id.removeprefix("mac:").upper()
        self._attr_mac_address = self._mac

        self._base_name = (
            "Global Presence"
            if subentry_id is None
            else f"{_observer_display_name(entry.runtime_data.observers[subentry_id])} Presence"
        )
        if subentry_id is None:
            self._unique_id = f"global_mac:{self._mac.lower()}"
            agent_id = None
            self._store = None
            self._global_is_connected: bool | None = None
            self._cancel_absence_grace: Callable[[], None] | None = None
        else:
            observer = entry.runtime_data.observers[subentry_id]
            agent_id = observer.info.agent_id
            self._unique_id = f"{agent_id}_mac:{self._mac.lower()}"
            self._store = observer.store

        self.entity_id = f"device_tracker.{_entity_object_id(self._mac, agent_id)}"
        self._attr_name = self._entity_name()
        self._attr_ip_address = self._latest_metadata("ip_address")

    def _latest_metadata(self, field: str) -> str | None:
        """Select the newest non-empty value reported by any observer."""
        candidates = [
            (observed_at, observer_id, value)
            for observer_id, observer in self._entry.runtime_data.observers.items()
            if (
                value := observer.store.metadata_values.get(self._client_id, {}).get(
                    field
                )
            )
            and (
                observed_at := observer.store.metadata_observed_at.get(
                    self._client_id, {}
                ).get(field)
            )
        ]
        return max(candidates)[2] if candidates else None

    def _hostname(self) -> str | None:
        """Select the newest non-empty hostname reported by any observer."""
        return self._latest_metadata("hostname")

    def _device_name(self) -> str:
        """Use the DHCP hostname or fall back to the MAC address."""
        return self._hostname() or self._mac

    def _entity_name(self) -> str:
        """Return the AP/Global Presence label; HA prefixes the device name."""
        return self._base_name

    @property
    def device_info(self) -> DeviceInfo:
        """Attach every entity for a MAC to exactly one client device."""
        return DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, self._mac)},
            name=self._device_name(),
        )

    @property
    def unique_id(self) -> str:
        """Return a stable source-specific or global identity."""
        return self._unique_id

    @property
    def available(self) -> bool:
        """Expose observer or aggregate availability without false departures."""
        if self._store is not None:
            return self._store.available
        return aggregate_presence(
            self._entry.runtime_data.stores, self._client_id
        ).available

    @property
    def is_connected(self) -> bool | None:
        """Expose literal AP presence or the parent-level aggregate."""
        if self._store is None:
            return self._global_is_connected
        if not self._store.available:
            return None
        client = self._store.clients.get(self._client_id)
        if client is None:
            return False
        if client.state == "unknown":
            return None
        return client.state == "present"

    @property
    def entity_registry_enabled_default(self) -> bool:
        """Keep new client trackers disabled until the user opts in."""
        return bool(self._entry.options.get(CONF_ENABLE_NEW_TRACKERS, False))

    async def async_added_to_hass(self) -> None:
        """Subscribe to every state source that affects this tracker."""
        await super().async_added_to_hass()
        for observer in self._entry.runtime_data.observers.values():
            self.async_on_remove(
                observer.store.subscribe_client(self._client_id, self._async_write)
            )
            self.async_on_remove(
                observer.store.subscribe_availability(self._async_write)
            )
        self._async_write()

    async def async_will_remove_from_hass(self) -> None:
        """Cancel a pending global absence transition when removed."""
        if self._store is None:
            self._cancel_pending_absence()
        await super().async_will_remove_from_hass()

    @callback
    def _cancel_pending_absence(self) -> None:
        """Cancel the global absence grace timer when presence returns."""
        if self._cancel_absence_grace is not None:
            self._cancel_absence_grace()
            self._cancel_absence_grace = None

    @callback
    def _async_absence_grace_expired(self, _now: datetime) -> None:
        """Commit absence only if every observer still authoritatively reports it."""
        self._cancel_absence_grace = None
        if self._store is not None:
            return
        aggregate = aggregate_presence(self._entry.runtime_data.stores, self._client_id)
        self._global_is_connected = aggregate.is_connected
        self.async_write_ha_state()

    @callback
    def _async_update_global_presence(self) -> None:
        """Apply immediate arrivals and delayed departures to the global tracker."""
        aggregate = aggregate_presence(self._entry.runtime_data.stores, self._client_id)
        if aggregate.is_connected is True:
            self._cancel_pending_absence()
            self._global_is_connected = True
        elif aggregate.is_connected is None:
            self._cancel_pending_absence()
            self._global_is_connected = None
        elif self._global_is_connected is True:
            if self._cancel_absence_grace is None:
                self._cancel_absence_grace = async_call_later(
                    self.hass,
                    GLOBAL_ABSENCE_GRACE_SECONDS,
                    self._async_absence_grace_expired,
                )
        else:
            self._global_is_connected = False

    @callback
    def _async_write(self) -> None:
        """Refresh the hostname-backed device name and tracker state."""
        self._attr_name = self._entity_name()
        self._attr_ip_address = self._latest_metadata("ip_address")
        device_registry = dr.async_get(self.hass)
        device = _get_client_device(device_registry, self._mac, self._entry.entry_id)
        if device is not None:
            device_registry.async_update_device(device.id, name=self._device_name())
        if self._store is None:
            self._async_update_global_presence()
        self.async_write_ha_state()
