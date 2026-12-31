"""OpenWrt Presence integration."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    ObserverAuthError,
    ObserverClient,
    ObserverConnectionError,
    ObserverError,
    ObserverNotReadyError,
)
from .config_flow import SUBENTRY_TYPE_OBSERVER
from .const import (
    CONF_AGENT_ID,
    CONF_TOKEN,
    CONF_USE_SSL,
    CONF_VERIFY_SSL,
    DOMAIN,
    PLATFORMS,
    SERVICE_MIGRATION_PREVIEW,
)
from .manager import ConnectionManager
from .migration import async_build_migration_inventory
from .models import ObserverInfo, ProtocolError, UnsupportedObserverError
from .runtime import ObserverRuntimeData, OpenWrtPresenceRuntimeData
from .store import ObserverStore

_LOGGER = logging.getLogger(__name__)

type OpenWrtPresenceConfigEntry = ConfigEntry[OpenWrtPresenceRuntimeData]


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Register the read-only migration preview service."""

    async def async_migration_preview(_call: ServiceCall) -> dict[str, Any]:
        return await async_build_migration_inventory(hass)

    hass.services.async_register(
        DOMAIN,
        SERVICE_MIGRATION_PREVIEW,
        async_migration_preview,
        supports_response=SupportsResponse.ONLY,
    )
    return True


async def async_reload_entry(
    hass: HomeAssistant, entry: OpenWrtPresenceConfigEntry
) -> None:
    """Reload after an observer subentry or parent option changes."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_setup_entry(
    hass: HomeAssistant, entry: OpenWrtPresenceConfigEntry
) -> bool:
    """Set up each observer independently under one parent entry."""
    subentries = entry.get_subentries_of_type(SUBENTRY_TYPE_OBSERVER)
    if not subentries:
        return await _async_setup_legacy_entry(hass, entry)

    observers: dict[str, ObserverRuntimeData] = {}
    device_registry = dr.async_get(hass)

    for subentry in subentries:
        data = subentry.data
        client = ObserverClient(
            async_get_clientsession(hass, verify_ssl=data[CONF_VERIFY_SSL]),
            host=data["host"],
            port=data["port"],
            token=data[CONF_TOKEN],
            use_ssl=data[CONF_USE_SSL],
            verify_ssl=data[CONF_VERIFY_SSL],
        )
        store = ObserverStore()
        info = ObserverInfo(
            agent_id=data[CONF_AGENT_ID],
            version="unknown",
            capabilities=frozenset(),
        )

        async def async_auth_failed(
            observer_title: str = subentry.title,
        ) -> None:
            _LOGGER.error(
                "Authentication failed for OpenWrt observer %s. "
                "Reconfigure this observer subentry with a valid token.",
                observer_title,
            )

        manager = ConnectionManager(
            hass,
            entry,
            client,
            store,
            on_auth_failed=async_auth_failed,
        )
        observers[subentry.subentry_id] = ObserverRuntimeData(
            subentry=subentry,
            client=client,
            manager=manager,
            store=store,
            info=info,
        )
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            config_subentry_id=subentry.subentry_id,
            identifiers={(DOMAIN, data[CONF_AGENT_ID])},
            name=subentry.title,
            manufacturer="OpenWrt Client Observation API",
            model="Presence Agent",
            sw_version="unknown",
            configuration_url=client.base_url,
        )

    entry.runtime_data = OpenWrtPresenceRuntimeData(observers=observers)
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    started: list[ConnectionManager] = []
    try:
        for observer in observers.values():
            await observer.manager.async_start(wait_for_snapshot=False)
            started.append(observer.manager)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        for manager in started:
            await manager.async_stop()
        raise

    return True


async def _async_setup_legacy_entry(
    hass: HomeAssistant, entry: OpenWrtPresenceConfigEntry
) -> bool:
    """Keep pre-subentry installations operational until migration is ready."""
    client = ObserverClient(
        async_get_clientsession(hass, verify_ssl=entry.data[CONF_VERIFY_SSL]),
        host=entry.data["host"],
        port=entry.data["port"],
        token=entry.data[CONF_TOKEN],
        use_ssl=entry.data[CONF_USE_SSL],
        verify_ssl=entry.data[CONF_VERIFY_SSL],
    )
    try:
        info = await client.async_get_info()
        if info.agent_id != entry.data[CONF_AGENT_ID]:
            raise ConfigEntryNotReady("observer identity changed")
    except ObserverAuthError as err:
        raise ConfigEntryAuthFailed from err
    except (ObserverConnectionError, ObserverNotReadyError) as err:
        raise ConfigEntryNotReady from err
    except (ObserverError, ProtocolError, UnsupportedObserverError) as err:
        raise ConfigEntryNotReady from err

    store = ObserverStore()

    async def async_start_reauth() -> None:
        entry.async_start_reauth(hass)

    manager = ConnectionManager(
        hass, entry, client, store, on_auth_failed=async_start_reauth
    )
    try:
        await manager.async_start()
    except ObserverAuthError as err:
        raise ConfigEntryAuthFailed from err
    except (ObserverError, ProtocolError, UnsupportedObserverError) as err:
        raise ConfigEntryNotReady from err

    entry.runtime_data = OpenWrtPresenceRuntimeData(
        observers={},
        legacy_store=store,
        legacy_manager=manager,
        legacy_client=client,
        legacy_info=info,
    )
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, info.agent_id)},
        name=entry.title,
        manufacturer="OpenWrt Client Observation API",
        model="Presence Agent",
        sw_version=info.version,
        configuration_url=client.base_url,
    )
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await manager.async_stop()
        raise
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: OpenWrtPresenceConfigEntry
) -> bool:
    """Unload platforms and stop all independent observer streams."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        if entry.runtime_data.legacy_manager is not None:
            await entry.runtime_data.legacy_manager.async_stop()
        else:
            for observer in entry.runtime_data.observers.values():
                await observer.manager.async_stop()
    return unloaded
