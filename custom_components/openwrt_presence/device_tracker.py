"""Push device trackers for observed network clients."""

from __future__ import annotations

from homeassistant.components.device_tracker.entity import ScannerEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import OpenWrtPresenceConfigEntry
from .config_flow import CONF_ENABLE_NEW_TRACKERS
from .const import DOMAIN
from .metadata import ClientMetadata, select_client_metadata
from .presence import PresenceCoordinator
from .store import ObserverStore

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OpenWrtPresenceConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up all known clients and retain dynamic discovery."""
    store = entry.runtime_data.store
    _async_migrate_legacy_entity_ids(hass, entry)
    known = set(store.clients) | _registered_client_ids(hass, entry)

    def entity(client_id: str) -> OpenWrtClientTracker:
        return OpenWrtClientTracker(entry, store, client_id)

    async_add_entities(entity(client_id) for client_id in sorted(known))

    @callback
    def async_client_added(client_id: str) -> None:
        if client_id in known:
            return
        known.add(client_id)
        async_add_entities([entity(client_id)])

    entry.async_on_unload(store.subscribe_new_clients(async_client_added))

    coordinator = hass.data.get(DOMAIN, {}).get("presence_coordinator")
    if isinstance(coordinator, PresenceCoordinator):
        coordinator.remember_client_ids(_registered_global_client_ids(hass))
        coordinator.remember_client_ids(_registered_client_ids(hass, entry))
        global_known: set[str] = set()

        @callback
        def async_global_client_added(client_id: str) -> None:
            if client_id in global_known:
                return
            global_known.add(client_id)
            async_add_entities(
                [
                    OpenWrtGlobalClientTracker(
                        coordinator,
                        client_id,
                        enabled_default=coordinator.global_enabled,
                    )
                ]
            )

        coordinator.register_global_platform(
            entry.entry_id,
            async_global_client_added,
            enabled=bool(entry.options.get(CONF_ENABLE_NEW_TRACKERS, False)),
        )


@callback
def _registered_client_ids(
    hass: HomeAssistant, entry: OpenWrtPresenceConfigEntry
) -> set[str]:
    """Return clients retained in the entity registry across restarts."""
    registry = er.async_get(hass)
    unique_id_prefix = f"{entry.unique_id}_mac:"
    return {
        registry_entry.unique_id.removeprefix(f"{entry.unique_id}_")
        for registry_entry in registry.entities.values()
        if registry_entry.domain == "device_tracker"
        and registry_entry.platform == "openwrt_presence"
        and registry_entry.config_entry_id == entry.entry_id
        and registry_entry.unique_id.startswith(unique_id_prefix)
    }


@callback
def _registered_global_client_ids(hass: HomeAssistant) -> set[str]:
    """Return global MAC identities retained in the entity registry."""
    registry = er.async_get(hass)
    prefix = "global_mac:"
    return {
        registry_entry.unique_id.removeprefix("global_")
        for registry_entry in registry.entities.values()
        if registry_entry.domain == "device_tracker"
        and registry_entry.platform == "openwrt_presence"
        and registry_entry.unique_id.startswith(prefix)
    }


@callback
def _async_migrate_legacy_entity_ids(
    hass: HomeAssistant, entry: OpenWrtPresenceConfigEntry
) -> None:
    """Replace the initial, implementation-heavy generated entity IDs.

    Entity unique IDs remain namespaced by observer and MAC address.  Only the
    Home Assistant-facing entity ID is shortened, and only when it still has
    the exact generated form used by the first integration release.
    """
    registry = er.async_get(hass)
    legacy_prefix = f"device_tracker.openwrt_presence_{entry.unique_id}_mac_"
    unique_id_prefix = f"{entry.unique_id}_mac:"

    for registry_entry in registry.entities.values():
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


class OpenWrtClientTracker(ScannerEntity):
    """One observer-specific network client tracker."""

    _attr_has_entity_name = False
    _attr_should_poll = False

    def __init__(
        self,
        entry: OpenWrtPresenceConfigEntry,
        store: ObserverStore,
        client_id: str,
    ) -> None:
        self._entry = entry
        self._store = store
        self._client_id = client_id
        self._mac = client_id.removeprefix("mac:").upper()
        self._attr_mac_address = self._mac

    @property  # type: ignore[misc]
    def device_info(self) -> DeviceInfo:
        """Return the client device this tracker belongs to.

        Newer Home Assistant releases expose ``device_info`` on ScannerEntity
        and expect integrations to attach trackers to a device, so the entity
        carries no name of its own and takes the device name.
        """
        metadata = self._metadata()
        return DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, self._mac)},
            name=metadata.hostname or self._mac,
        )

    @property
    def name(self) -> str:
        """Show the observer name and client identity in every AP tracker."""
        metadata = self._metadata()
        return f"{self._entry.title} · {metadata.hostname or self._mac}"

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Expose selected identity metadata and its provenance."""
        metadata = self._metadata()
        return {
            "hostname": metadata.hostname,
            "ip_address": metadata.ip_address,
            "hostname_source": metadata.hostname_source,
            "ip_address_source": metadata.ip_address_source,
            "hostname_observed_at": (
                metadata.hostname_observed_at.isoformat()
                if metadata.hostname_observed_at
                else None
            ),
            "ip_address_observed_at": (
                metadata.ip_address_observed_at.isoformat()
                if metadata.ip_address_observed_at
                else None
            ),
        }

    def _metadata(self) -> ClientMetadata:
        """Select local metadata first, falling back to other observers."""
        coordinator = self.hass.data.get(DOMAIN, {}).get("presence_coordinator")
        if not isinstance(coordinator, PresenceCoordinator):
            return select_client_metadata(PresenceCoordinator(), self._client_id)
        return select_client_metadata(
            coordinator,
            self._client_id,
            preferred_observer=self._entry.runtime_data.info.agent_id,
        )

    @property
    def unique_id(self) -> str:
        """Namespace registry identity by observer and client."""
        return f"{self._entry.unique_id}_{self._client_id}"

    @property
    def available(self) -> bool:
        """Return whether observer state is authoritative."""
        return self._store.available

    @property
    def is_connected(self) -> bool | None:
        """Project observer state literally."""
        client = self._store.clients.get(self._client_id)
        if client is None:
            return False
        if client.state == "unknown":
            return None
        return client.state == "present"

    @property
    def entity_registry_enabled_default(self) -> bool:
        """Disable new trackers unless explicitly opted in."""
        return bool(self._entry.options.get(CONF_ENABLE_NEW_TRACKERS, False))

    async def async_added_to_hass(self) -> None:
        """Subscribe only while the entity is enabled and loaded."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._store.subscribe_client(self._client_id, self._async_write)
        )
        self.async_on_remove(self._store.subscribe_availability(self._async_write))
        coordinator = self.hass.data.get(DOMAIN, {}).get("presence_coordinator")
        if isinstance(coordinator, PresenceCoordinator):

            @callback
            def coordinator_changed(client_id: str) -> None:
                if client_id == self._client_id:
                    self._async_write()

            self.async_on_remove(coordinator.subscribe(coordinator_changed))

    @callback
    def _async_write(self) -> None:
        self.async_write_ha_state()


class OpenWrtGlobalClientTracker(ScannerEntity):
    """One MAC-based tracker representing presence across all configured APs."""

    _attr_has_entity_name = False
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: PresenceCoordinator,
        client_id: str,
        *,
        enabled_default: bool,
    ) -> None:
        self._coordinator = coordinator
        self._client_id = client_id
        self._attr_entity_registry_enabled_default = enabled_default
        self._mac = client_id.removeprefix("mac:").upper()
        self._attr_mac_address = self._mac

    @property
    def name(self) -> str:
        """Show Global and the client hostname or MAC."""
        metadata = self._metadata()
        return f"Global · {metadata.hostname or self._mac}"

    @property
    def unique_id(self) -> str:
        """Keep one stable global identity per MAC, independent of AP ownership."""
        return f"global_{self._client_id}"

    @property  # type: ignore[misc]
    def device_info(self) -> DeviceInfo:
        """Attach the global tracker to the same MAC-based device."""
        metadata = self._metadata()
        return DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, self._mac)},
            name=metadata.hostname or self._mac,
        )

    @property
    def available(self) -> bool:
        """Remain available while at least one observer is healthy."""
        return self._coordinator.available

    @property
    def is_connected(self) -> bool | None:
        """Expose the aggregate multi-AP presence state."""
        state = self._coordinator.state(self._client_id)
        if state == "unknown":
            return None
        return state == "present"

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Expose merged identity values and their sources."""
        metadata = self._metadata()
        return {
            "hostname": metadata.hostname,
            "ip_address": metadata.ip_address,
            "hostname_source": metadata.hostname_source,
            "ip_address_source": metadata.ip_address_source,
            "hostname_observed_at": (
                metadata.hostname_observed_at.isoformat()
                if metadata.hostname_observed_at
                else None
            ),
            "ip_address_observed_at": (
                metadata.ip_address_observed_at.isoformat()
                if metadata.ip_address_observed_at
                else None
            ),
        }

    def _metadata(self) -> ClientMetadata:
        """Select the newest non-empty metadata across all APs."""
        return select_client_metadata(self._coordinator, self._client_id)

    async def async_added_to_hass(self) -> None:
        """Subscribe to aggregate changes for this MAC."""
        await super().async_added_to_hass()

        @callback
        def coordinator_changed(client_id: str) -> None:
            if client_id == self._client_id:
                self._async_write()

        self.async_on_remove(self._coordinator.subscribe(coordinator_changed))

    @callback
    def _async_write(self) -> None:
        self.async_write_ha_state()
