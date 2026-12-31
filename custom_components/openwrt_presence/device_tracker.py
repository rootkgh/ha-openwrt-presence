"""Per-observer and globally aggregated client presence trackers."""

from __future__ import annotations

from homeassistant.components.device_tracker.const import SourceType
from homeassistant.components.device_tracker.entity import BaseScannerEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import OpenWrtPresenceConfigEntry
from .config_flow import CONF_ENABLE_NEW_TRACKERS
from .const import DOMAIN
from .presence import aggregate_presence
from .runtime import ObserverRuntimeData

PARALLEL_UPDATES = 0


def _observer_display_name(observer: ObserverRuntimeData) -> str:
    """Return a concise AP label instead of a raw Zeroconf service FQDN."""
    title = observer.subentry.title.strip()
    suffix = "._openwrt-presence-agent._tcp.local."
    title = title.removesuffix(suffix)
    prefix = "openwrt-presence-agent-"
    if title.startswith(prefix):
        return f"AP {title[len(prefix) :]}"
    return str(title)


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

    for client_id in sorted(known):
        add_client(client_id)

    @callback
    def async_client_added(client_id: str) -> None:
        if client_id in known:
            return
        known.add(client_id)
        add_client(client_id)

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

    # Keep the full client-prefixed name visible in automation/entity pickers.
    # With has_entity_name=True Home Assistant may show only the AP suffix.
    _attr_has_entity_name = False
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
            self._store = None
        else:
            observer = entry.runtime_data.observers[subentry_id]
            self._unique_id = f"{observer.info.agent_id}_mac:{self._mac.lower()}"
            self._store = observer.store
        self._attr_name = self._entity_name()

    def _hostname(self) -> str | None:
        """Use only the primary observer (W1700K) as DHCP naming authority."""
        observers = self._entry.runtime_data.observers.values()
        primary = next(
            (
                observer
                for observer in observers
                if "w1700k" in observer.subentry.title.casefold()
            ),
            None,
        )
        if primary is None:
            primary = next(iter(self._entry.runtime_data.observers.values()), None)
        if primary is None:
            return None
        client = primary.store.clients.get(self._client_id)
        return client.hostname if client is not None else None

    def _device_name(self) -> str:
        """Use the DHCP hostname or fall back to the MAC address."""
        return self._hostname() or self._mac

    def _entity_name(self) -> str:
        """Return a self-contained name that identifies the client and observer."""
        return f"{self._device_name()} {self._base_name}"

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
        self._async_set_registry_name()

    @callback
    def _async_set_registry_name(self) -> None:
        """Pin the complete client/observer label as the registry display name.

        Home Assistant 2026.10+ prefixes the device name to legacy entities
        (``has_entity_name=False``). An explicit registry name is displayed
        verbatim, which keeps automation selectors self-contained.
        """
        registry = er.async_get(self.hass)
        entity = registry.async_get(self.entity_id)
        name = self._entity_name()
        if entity is not None and entity.name != name:
            registry.async_update_entity(self.entity_id, name=name)

    @callback
    def _async_write(self) -> None:
        """Refresh names and state after a client metadata or presence event."""
        self._attr_name = self._entity_name()
        self._async_set_registry_name()
        device_registry = dr.async_get(self.hass)
        device = device_registry.async_get_device(
            connections={(CONNECTION_NETWORK_MAC, self._mac)}
        )
        if device is not None:
            device_registry.async_update_device(device.id, name=self._device_name())
        self.async_write_ha_state()
