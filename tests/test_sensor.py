"""Tests for observer diagnostic entities."""

from unittest.mock import AsyncMock, patch

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.openwrt_presence.const import (
    CONF_AGENT_ID,
    CONF_TOKEN,
    CONF_USE_SSL,
    CONF_VERIFY_SSL,
    DOMAIN,
)
from custom_components.openwrt_presence.models import parse_info, parse_snapshot
from .helpers import AGENT_ID, TOKEN, info, snapshot


async def test_observer_status_is_attached_to_independent_observe_device(hass) -> None:
    """Each AP has its own Observe device and one diagnostic status entity."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=AGENT_ID,
        title="W1700K",
        data={
            "host": "router.local",
            "port": 8787,
            CONF_TOKEN: TOKEN,
            CONF_USE_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_AGENT_ID: AGENT_ID,
        },
    )
    entry.add_to_hass(hass)

    async def start_with_snapshot(manager) -> None:
        manager._store.apply_snapshot(parse_snapshot(snapshot()), available=True)

    with (
        patch(
            "custom_components.openwrt_presence.ObserverClient.async_get_info",
            AsyncMock(return_value=parse_info(info())),
        ),
        patch(
            "custom_components.openwrt_presence.ConnectionManager.async_start",
            autospec=True,
            side_effect=start_with_snapshot,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = dr.async_get(hass)
    observe_device = registry.async_get_device(identifiers={(DOMAIN, AGENT_ID)})
    client_device = registry.async_get_device(
        connections={(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:00:01")}
    )
    assert observe_device is not None
    assert client_device is not None
    assert observe_device.id != client_device.id

    status_entity = next(
        item
        for item in er.async_get(hass).entities.values()
        if item.unique_id == f"{AGENT_ID}_observer_status"
    )
    assert status_entity.device_id == observe_device.id
    assert hass.states.get(status_entity.entity_id).state == "online"
    status_state = hass.states.get(status_entity.entity_id)
    assert status_state.attributes["agent_id"] == AGENT_ID
    assert status_state.attributes["version"] == "1.0.0"

    entry.runtime_data.store.set_available(False)
    assert hass.states.get(status_entity.entity_id).state == "offline"

    assert await hass.config_entries.async_unload(entry.entry_id)
