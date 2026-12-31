"""OpenWrt Presence integration."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import ObserverClient
from .config_flow import SUBENTRY_TYPE_OBSERVER
from .const import (
    CONF_AGENT_ID,
    CONF_TOKEN,
    CONF_USE_SSL,
    CONF_VERIFY_SSL,
    DOMAIN,
    PLATFORMS,
)
from .manager import ConnectionManager
from .models import ObserverInfo
from .runtime import ObserverRuntimeData, OpenWrtPresenceRuntimeData
from .store import ObserverStore

_LOGGER = logging.getLogger(__name__)

type OpenWrtPresenceConfigEntry = ConfigEntry[OpenWrtPresenceRuntimeData]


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
        raise ConfigEntryNotReady("no OpenWrt observers are configured")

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


async def async_unload_entry(
    hass: HomeAssistant, entry: OpenWrtPresenceConfigEntry
) -> bool:
    """Unload platforms and stop all independent observer streams."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        for observer in entry.runtime_data.observers.values():
            await observer.manager.async_stop()
    return unloaded
