"""OpenWrt Presence integration with one parent entry and AP subentries."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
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
)
from .manager import ConnectionManager
from .models import ObserverInfo, ProtocolError, UnsupportedObserverError
from .runtime import ObserverRuntimeData, OpenWrtPresenceRuntimeData
from .store import ObserverStore

type OpenWrtPresenceConfigEntry = ConfigEntry[OpenWrtPresenceRuntimeData]

_LOGGER = logging.getLogger(__name__)


async def async_reload_entry(
    hass: HomeAssistant, entry: OpenWrtPresenceConfigEntry
) -> None:
    """Reload the parent when an observer subentry changes."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_setup_entry(
    hass: HomeAssistant, entry: OpenWrtPresenceConfigEntry
) -> bool:
    """Set up all configured observers under the single parent entry."""
    subentries = entry.get_subentries_of_type(SUBENTRY_TYPE_OBSERVER)
    if not subentries:
        raise ConfigEntryNotReady("at least one observer must be configured")

    observers: dict[str, ObserverRuntimeData] = {}
    start_observers: set[str] = set()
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
        can_start = True
        try:
            info = await client.async_get_info()
            if info.agent_id != data[CONF_AGENT_ID]:
                can_start = False
                raise ObserverError("observer identity changed")
        except (
            ObserverAuthError,
            ObserverConnectionError,
            ObserverNotReadyError,
        ) as err:
            _LOGGER.warning(
                "Observer %s is not reachable during setup; its stream will retry: %s",
                subentry.title,
                err,
            )
            info = ObserverInfo(
                agent_id=data[CONF_AGENT_ID],
                version="unknown",
                capabilities=frozenset(),
            )
        except (ObserverError, ProtocolError, UnsupportedObserverError) as err:
            can_start = False
            _LOGGER.error(
                "Observer %s failed validation and will remain offline: %s",
                subentry.title,
                err,
            )
            info = ObserverInfo(
                agent_id=data[CONF_AGENT_ID],
                version="unknown",
                capabilities=frozenset(),
            )

        store = ObserverStore()

        async def async_auth_failed(
            target_store: ObserverStore = store,
            observer_title: str = subentry.title,
        ) -> None:
            """Mark this observer unavailable after authentication failure."""
            target_store.set_available(False)
            _LOGGER.error(
                "Authentication failed for observer %s; reconfigure its subentry.",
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
        if can_start:
            start_observers.add(subentry.subentry_id)
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            config_subentry_id=subentry.subentry_id,
            identifiers={(DOMAIN, info.agent_id)},
            name=subentry.title,
            manufacturer="OpenWrt Client Observation API",
            model="Presence Agent",
            sw_version=info.version,
            configuration_url=client.base_url,
        )

    entry.runtime_data = OpenWrtPresenceRuntimeData(observers=observers)
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    started: list[ConnectionManager] = []
    try:
        for subentry_id, observer in observers.items():
            if subentry_id in start_observers:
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
    """Unload platforms and stop every observer stream."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        for observer in entry.runtime_data.observers.values():
            await observer.manager.async_stop()
    return unloaded
