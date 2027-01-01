"""Parent-level client trackers with per-observer and global presence."""

from __future__ import annotations

from typing import Any

from homeassistant.components.device_tracker.entity import ScannerEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import OpenWrtPresenceConfigEntry
from .config_flow import CONF_ENABLE_NEW_TRACKERS
from .const import DOMAIN
from .metadata import select_client_metadata
from .presence import aggregate_presence
from .store import ObserverStore

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OpenWrtPresenceConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create one client device per MAC and source/global trackers on it."""
    runtime = entry.runtime_data
    if runtime.legacy_store is not None:
        _async_migrate_legacy_entity_ids(hass, entry)
        _async_setup_legacy_trackers(
            hass, entry, async_add_entities, runtime.legacy_store
        )
        return
    stores = runtime.stores
    known = set().union(*(store.clients for store in stores.values()))
    known.update(_registered_client_ids(hass, entry))

    def add_client(client_id: str) -> None:
        for subentry_id in runtime.observers:
            async_add_entities([OpenWrtClientTracker(entry, client_id, subentry_id)])
        async_add_entities([OpenWrtClientTracker(entry, client_id, None)])

    for client_id in sorted(known):
        add_client(client_id)

    @callback
    def async_client_added(_client_id: str) -> None:
        client_id = _client_id
        if client_id in known:
            return
        known.add(client_id)
        add_client(client_id)

    for observer in runtime.observers.values():
        entry.async_on_unload(observer.store.subscribe_new_clients(async_client_added))


@callback
def _async_setup_legacy_trackers(
    hass: HomeAssistant,
    entry: OpenWrtPresenceConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    store: ObserverStore,
) -> None:
    """Preserve the old one-entry/one-observer entity identity and behavior."""
    known = set(store.clients) | _legacy_registered_client_ids(hass, entry)

    def add_client(client_id: str) -> None:
        async_add_entities([LegacyOpenWrtClientTracker(entry, store, client_id)])

    for client_id in sorted(known):
        add_client(client_id)

    @callback
    def async_client_added(client_id: str) -> None:
        if client_id in known:
            return
        known.add(client_id)
        add_client(client_id)

    entry.async_on_unload(store.subscribe_new_clients(async_client_added))


@callback
def _async_migrate_legacy_entity_ids(
    hass: HomeAssistant, entry: OpenWrtPresenceConfigEntry
) -> None:
    """Keep the original one-time generated entity-ID cleanup for legacy entries."""
    registry = er.async_get(hass)
    legacy_prefix = f"device_tracker.openwrt_presence_{entry.unique_id}_mac_"
    unique_id_prefix = f"{entry.unique_id}_mac:"

    for registry_entry in list(registry.entities.values()):
        if (
            registry_entry.domain != "device_tracker"
            or registry_entry.platform != "openwrt_presence"
            or registry_entry.config_entry_id != entry.entry_id
            or not registry_entry.entity_id.startswith(legacy_prefix)
            or not registry_entry.unique_id.startswith(unique_id_prefix)
        ):
            continue
        mac = registry_entry.unique_id.removeprefix(unique_id_prefix)
        registry.async_update_entity(
            registry_entry.entity_id,
            new_entity_id=f"device_tracker.client_{mac.replace(':', '_')}",
        )


@callback
def _legacy_registered_client_ids(
    hass: HomeAssistant, entry: OpenWrtPresenceConfigEntry
) -> set[str]:
    """Recover old observer-scoped client IDs from the entity registry."""
    prefix = f"{entry.unique_id}_"
    return {
        item.unique_id.removeprefix(prefix)
        for item in er.async_get(hass).entities.values()
        if item.domain == "device_tracker"
        and item.platform == "openwrt_presence"
        and item.config_entry_id == entry.entry_id
        and item.unique_id.startswith(prefix)
        and item.unique_id.removeprefix(prefix).startswith("mac:")
    }


class LegacyOpenWrtClientTracker(ScannerEntity):
    """Compatibility entity retaining the legacy unique ID and entity name."""

    _attr_has_entity_name = False
    _attr_name = None
    _attr_should_poll = False

    def __init__(
        self, entry: OpenWrtPresenceConfigEntry, store: ObserverStore, client_id: str
    ) -> None:
        self._entry = entry
        self._store = store
        self._client_id = client_id
        self._mac = client_id.removeprefix("mac:").upper()
        self._attr_mac_address = self._mac
        self._unique_id = f"{self._entry.unique_id}_{self._client_id}"

    @property
    def device_info(self) -> DeviceInfo:
        """Return the stable MAC-based client device with its best-known name."""
        metadata = select_client_metadata(
            {self._entry.unique_id or self._entry.entry_id: self._store},
            self._client_id,
        )
        return DeviceInfo(
            identifiers={(DOMAIN, f"client_{self._mac.lower()}")},
            connections={(CONNECTION_NETWORK_MAC, self._mac)},
            name=metadata.hostname or f"Client {self._mac}",
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the source's best-known DHCP metadata."""
        metadata = select_client_metadata(
            {self._entry.unique_id or self._entry.entry_id: self._store},
            self._client_id,
        )
        attributes: dict[str, Any] = {}
        if metadata.hostname:
            attributes["hostname"] = metadata.hostname
        if metadata.ip_address:
            attributes["ip_address"] = metadata.ip_address
        return attributes

    @property
    def name(self) -> str:
        """Use the DHCP hostname when available, otherwise the MAC address."""
        metadata = select_client_metadata(
            {self._entry.unique_id or self._entry.entry_id: self._store},
            self._client_id,
        )
        return f"{metadata.hostname or self._mac} {self._entry.title} Presence"

    @property
    def unique_id(self) -> str:
        """Keep the original unique ID for registry continuity."""
        return self._unique_id

    @property
    def available(self) -> bool:
        """Expose the legacy observer's connection state."""
        return self._store.available

    @property
    def is_connected(self) -> bool | None:
        """Expose the legacy observer's literal client state."""
        client = self._store.clients.get(self._client_id)
        if client is None:
            return False
        if client.state == "unknown":
            return None
        return client.state == "present"

    @property
    def entity_registry_enabled_default(self) -> bool:
        """Preserve the existing opt-in setting for new trackers."""
        return bool(self._entry.options.get(CONF_ENABLE_NEW_TRACKERS, False))

    async def async_added_to_hass(self) -> None:
        """Subscribe to legacy observer state."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._store.subscribe_client(self._client_id, self._async_write)
        )
        self.async_on_remove(self._store.subscribe_availability(self._async_write))

    @callback
    def _async_write(self) -> None:
        """Write observer state changes."""
        self.async_write_ha_state()


@callback
def _registered_client_ids(
    hass: HomeAssistant, entry: OpenWrtPresenceConfigEntry
) -> set[str]:
    """Recover client IDs from this parent entry's entity registry."""
    return {
        f"mac:{registry_entry.unique_id.split('_mac:', 1)[1]}"
        for registry_entry in er.async_get(hass).entities.values()
        if registry_entry.domain == "device_tracker"
        and registry_entry.platform == "openwrt_presence"
        and registry_entry.config_entry_id == entry.entry_id
        and "_mac:" in registry_entry.unique_id
    }


class OpenWrtClientTracker(ScannerEntity):
    """One observer-specific or globally aggregated client tracker."""

    _attr_has_entity_name = False
    _attr_should_poll = False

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
        if subentry_id is None:
            self._attr_name = "Global Presence"
            self._attr_unique_id = f"global_mac:{self._mac.lower()}"
            self._store = None
            self._observer_name = None
            self._unique_id = f"global_mac:{self._mac.lower()}"
        else:
            observer = entry.runtime_data.observers[subentry_id]
            self._attr_name = f"{observer.subentry.title} Presence"
            self._unique_id = f"{observer.info.agent_id}_mac:{self._mac.lower()}"
            self._store = observer.store
            self._observer_name = observer.subentry.title

    @property
    def device_info(self) -> DeviceInfo:
        """Return the one shared MAC identity with the newest known hostname."""
        metadata = select_client_metadata(
            self._entry.runtime_data.stores, self._client_id
        )
        return DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, self._mac)},
            name=metadata.hostname or f"Client {self._mac}",
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose DHCP metadata selected for this observer or Global Presence."""
        metadata = select_client_metadata(
            self._entry.runtime_data.stores,
            self._client_id,
            preferred_source=self._subentry_id,
        )
        attributes: dict[str, Any] = {}
        if metadata.hostname:
            attributes["hostname"] = metadata.hostname
        if metadata.ip_address:
            attributes["ip_address"] = metadata.ip_address
        if metadata.hostname_source:
            attributes["hostname_source"] = metadata.hostname_source
        if metadata.ip_address_source:
            attributes["ip_address_source"] = metadata.ip_address_source
        if metadata.hostname_observed_at:
            attributes["hostname_observed_at"] = (
                metadata.hostname_observed_at.isoformat()
            )
        if metadata.ip_address_observed_at:
            attributes["ip_address_observed_at"] = (
                metadata.ip_address_observed_at.isoformat()
            )
        return attributes

    @property
    def name(self) -> str:
        """Use the newest hostname for stable, human-readable tracker names."""
        metadata = select_client_metadata(
            self._entry.runtime_data.stores,
            self._client_id,
            preferred_source=self._subentry_id,
        )
        prefix = metadata.hostname or self._mac
        suffix = (
            "Global Presence"
            if self._observer_name is None
            else f"{self._observer_name} Presence"
        )
        return f"{prefix} {suffix}"

    @property
    def unique_id(self) -> str:
        """Return stable observer-scoped or global identity."""
        return self._unique_id

    @property
    def available(self) -> bool:
        """Use source availability or aggregate availability."""
        if self._store is not None:
            return self._store.available
        return aggregate_presence(
            self._entry.runtime_data.stores, self._client_id
        ).available

    @property
    def is_connected(self) -> bool | None:
        """Return this observer's literal state or the aggregate state."""
        if self._store is None:
            return aggregate_presence(
                self._entry.runtime_data.stores, self._client_id
            ).is_connected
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
        """Disable newly observed trackers unless explicitly enabled."""
        return bool(self._entry.options.get(CONF_ENABLE_NEW_TRACKERS, False))

    async def async_added_to_hass(self) -> None:
        """Subscribe to only the source stores that can affect this entity."""
        await super().async_added_to_hass()
        if self._store is None:
            for observer in self._entry.runtime_data.observers.values():
                self.async_on_remove(
                    observer.store.subscribe_client(self._client_id, self._async_write)
                )
                self.async_on_remove(
                    observer.store.subscribe_availability(self._async_write)
                )
        else:
            self.async_on_remove(
                self._store.subscribe_client(self._client_id, self._async_write)
            )
            self.async_on_remove(self._store.subscribe_availability(self._async_write))

    @callback
    def _async_write(self) -> None:
        """Write the newly aggregated state."""
        self.async_write_ha_state()
