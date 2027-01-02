"""Tests for shared client devices and per-AP/global trackers."""

from datetime import timedelta
from types import MappingProxyType, SimpleNamespace
from unittest.mock import patch

from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import STATE_HOME
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.openwrt_presence.api import ObserverConnectionError
from custom_components.openwrt_presence.config_flow import SUBENTRY_TYPE_OBSERVER
from custom_components.openwrt_presence.const import (
    CONF_AGENT_ID,
    CONF_TOKEN,
    CONF_USE_SSL,
    CONF_VERIFY_SSL,
    DOMAIN,
)
from custom_components.openwrt_presence.models import (
    parse_client,
    parse_info,
    parse_snapshot,
)

from .helpers import AGENT_ID, CLIENT_ID, TOKEN, client, info, snapshot

SECOND_AGENT_ID = "ffeeddccbbaa99887766554433221100"


def _observer_data(agent_id: str, host: str) -> dict:
    return {
        "host": host,
        "port": 8787,
        CONF_TOKEN: TOKEN,
        CONF_USE_SSL: False,
        CONF_VERIFY_SSL: True,
        CONF_AGENT_ID: agent_id,
    }


def _parent_entry(
    hass, *, first_title: str = "W1700K", enable_new_trackers: bool = True
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="openwrt_presence_parent",
        title="OpenWrt Presence",
        data={},
        options={"enable_new_trackers": enable_new_trackers},
    )
    entry.add_to_hass(hass)
    for agent_id, host, title, subentry_id in (
        (AGENT_ID, "router.local", first_title, "observer-one"),
        (SECOND_AGENT_ID, "be5000.local", "BE5000", "observer-two"),
    ):
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType(_observer_data(agent_id, host)),
                subentry_type=SUBENTRY_TYPE_OBSERVER,
                title=title,
                unique_id=agent_id,
                subentry_id=subentry_id,
            ),
        )
    return entry


async def test_two_aps_create_one_client_device_and_three_trackers(hass) -> None:
    """Each AP gets a source tracker and both share one global client device."""
    entry = _parent_entry(hass)

    async def start_with_snapshot(manager, *, wait_for_snapshot=True) -> None:
        manager._store.apply_snapshot(
            parse_snapshot(snapshot("present")), available=True
        )

    with (
        patch(
            "custom_components.openwrt_presence.ObserverClient.async_get_info",
            side_effect=[
                parse_info(info()),
                parse_info({**info(), "agent_id": SECOND_AGENT_ID}),
            ],
        ),
        patch(
            "custom_components.openwrt_presence.ConnectionManager.async_start",
            autospec=True,
            side_effect=start_with_snapshot,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    for index, observer in enumerate(entry.runtime_data.observers.values()):
        observer.store.update_client(
            parse_client(
                {
                    **client("absent" if index == 0 else "present"),
                    "hostname": "Galaxy-S24" if index == 0 else "",
                    "ip_address": "192.168.1.50" if index == 0 else "",
                }
            ),
            sequence=5,
        )
    await hass.async_block_till_done()
    # Client naming is independent of observer insertion order.
    entry.runtime_data.observers = dict(
        reversed(list(entry.runtime_data.observers.items()))
    )

    # Each entity contributes only its AP or Global label; HA adds the device name.
    from custom_components.openwrt_presence.device_tracker import OpenWrtClientTracker

    ap1_tracker = OpenWrtClientTracker(entry, CLIENT_ID, "observer-one")
    ap2_tracker = OpenWrtClientTracker(entry, CLIENT_ID, "observer-two")
    global_tracker = OpenWrtClientTracker(entry, CLIENT_ID, None)
    assert ap1_tracker.name == "W1700K Presence"
    assert ap2_tracker.name == "BE5000 Presence"
    assert global_tracker.name == "Global Presence"

    trackers = hass.states.async_all("device_tracker")
    assert len(trackers) == 3
    states_by_name = {item.attributes["friendly_name"]: item.state for item in trackers}
    assert states_by_name["Galaxy-S24 W1700K Presence"] != STATE_HOME
    assert states_by_name["Galaxy-S24 BE5000 Presence"] == STATE_HOME
    assert states_by_name["Galaxy-S24 Global Presence"] == STATE_HOME

    device = dr.async_get(hass).async_get_device(
        connections={(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:00:01")}
    )
    assert device is not None
    assert device.name == "Galaxy-S24"

    registry = er.async_get(hass)
    entities = [
        item
        for item in registry.entities.values()
        if item.domain == "device_tracker"
        and item.platform == DOMAIN
        and item.config_entry_id == entry.entry_id
    ]
    assert len(entities) == 3
    assert {item.device_id for item in entities} == {device.id}
    assert {item.unique_id for item in entities} == {
        f"{AGENT_ID}_{CLIENT_ID}",
        f"{SECOND_AGENT_ID}_{CLIENT_ID}",
        "global_mac:02:00:00:00:00:01",
    }
    assert {item.entity_id for item in entities} == {
        f"device_tracker.client_02_00_00_00_00_01_ap_{AGENT_ID[:8]}",
        f"device_tracker.client_02_00_00_00_00_01_ap_{SECOND_AGENT_ID[:8]}",
        "device_tracker.client_02_00_00_00_00_01_global_presence",
    }
    assert {item.config_subentry_id for item in entities} == {None}

    global_registry_entry = next(
        item for item in entities if item.unique_id.startswith("global_mac:")
    )
    global_state = hass.states.get(global_registry_entry.entity_id)
    assert global_state is not None
    assert "Galaxy-S24 Global Presence" == global_state.attributes["friendly_name"]
    assert global_registry_entry.original_name == "Global Presence"

    source_names = {
        hass.states.get(item.entity_id).attributes["friendly_name"]
        for item in entities
        if not item.unique_id.startswith("global_mac:")
    }
    assert source_names == {
        "Galaxy-S24 W1700K Presence",
        "Galaxy-S24 BE5000 Presence",
    }
    assert {
        item.original_name
        for item in entities
        if not item.unique_id.startswith("global_mac:")
    } == {
        "W1700K Presence",
        "BE5000 Presence",
    }

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_global_presence_is_not_absence_when_one_ap_is_offline(hass) -> None:
    """A disconnected observer prevents a false global departure."""
    entry = _parent_entry(hass)

    async def start_with_snapshot(manager, *, wait_for_snapshot=True) -> None:
        manager._store.apply_snapshot(
            parse_snapshot(snapshot("absent")), available=True
        )

    with (
        patch(
            "custom_components.openwrt_presence.ObserverClient.async_get_info",
            side_effect=[
                parse_info(info()),
                parse_info({**info(), "agent_id": SECOND_AGENT_ID}),
            ],
        ),
        patch(
            "custom_components.openwrt_presence.ConnectionManager.async_start",
            autospec=True,
            side_effect=start_with_snapshot,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    global_entity_id = er.async_get(hass).async_get_entity_id(
        "device_tracker", DOMAIN, "global_mac:02:00:00:00:00:01"
    )
    assert global_entity_id is not None
    second = entry.runtime_data.observers["observer-two"]
    second.store.set_available(False)
    await hass.async_block_till_done()

    state = hass.states.get(global_entity_id)
    assert state is not None
    assert state.state == "unavailable"

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_unreachable_observer_does_not_block_other_ap(hass) -> None:
    """A transient failure on one AP does not prevent the other AP loading."""
    entry = _parent_entry(hass)
    start_count = 0

    async def start_independently(manager, *, wait_for_snapshot=True) -> None:
        nonlocal start_count
        start_count += 1
        if start_count == 2:
            manager._store.apply_snapshot(
                parse_snapshot(snapshot("present")), available=True
            )

    with (
        patch(
            "custom_components.openwrt_presence.ObserverClient.async_get_info",
            side_effect=[
                ObserverConnectionError("temporary network failure"),
                parse_info({**info(), "agent_id": SECOND_AGENT_ID}),
            ],
        ),
        patch(
            "custom_components.openwrt_presence.ConnectionManager.async_start",
            autospec=True,
            side_effect=start_independently,
        ) as start,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert start.await_count == 2
    status_values = {state.state for state in hass.states.async_all("sensor")}
    assert status_values == {"online", "offline"}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_zeroconf_service_name_is_shortened_in_tracker(hass) -> None:
    """Raw Zeroconf FQDNs are shortened before appearing in entity names."""
    entry = _parent_entry(
        hass,
        first_title="openwrt-presence-agent-8a557fd2._openwrt-presence-agent._tcp.local.",
    )
    from custom_components.openwrt_presence.device_tracker import _observer_display_name

    first = entry.subentries["observer-one"]
    assert _observer_display_name(SimpleNamespace(subentry=first)) == "AP 8a557fd2"
    zeroconf_observer = SimpleNamespace(
        subentry=SimpleNamespace(
            title="openwrt-presence-agent-8a557fd2._openwrt-presence-agent._tcp.local."
        )
    )
    assert _observer_display_name(zeroconf_observer) == "AP 8a557fd2"

    async def start_with_snapshot(manager, *, wait_for_snapshot=True) -> None:
        manager._store.apply_snapshot(
            parse_snapshot(snapshot("present")), available=True
        )

    with (
        patch(
            "custom_components.openwrt_presence.ObserverClient.async_get_info",
            side_effect=[
                parse_info(info()),
                parse_info({**info(), "agent_id": SECOND_AGENT_ID}),
            ],
        ),
        patch(
            "custom_components.openwrt_presence.ConnectionManager.async_start",
            autospec=True,
            side_effect=start_with_snapshot,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "device_tracker", DOMAIN, f"{AGENT_ID}_mac:02:00:00:00:00:01"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["friendly_name"] == (
        "02:00:00:00:00:01 AP 8a557fd2 Presence"
    )
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_newest_nonempty_hostname_from_any_observer_updates_all_names(
    hass,
) -> None:
    """The newest non-empty hostname from any AP names the shared client."""
    entry = _parent_entry(hass)

    async def start_with_snapshot(manager, *, wait_for_snapshot=True) -> None:
        manager._store.apply_snapshot(
            parse_snapshot(snapshot("present")), available=True
        )

    with (
        patch(
            "custom_components.openwrt_presence.ObserverClient.async_get_info",
            side_effect=[
                parse_info(info()),
                parse_info({**info(), "agent_id": SECOND_AGENT_ID}),
            ],
        ),
        patch(
            "custom_components.openwrt_presence.ConnectionManager.async_start",
            autospec=True,
            side_effect=start_with_snapshot,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    primary = entry.runtime_data.observers["observer-one"].store
    secondary = entry.runtime_data.observers["observer-two"].store
    primary.update_client(
        parse_client({**client("present"), "hostname": "Galaxy-S24"}),
        sequence=5,
    )
    secondary.update_client(
        parse_client({**client("present"), "hostname": "Old-Device-Name"}),
        sequence=5,
    )
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    ap1_entity_id = registry.async_get_entity_id(
        "device_tracker", DOMAIN, f"{AGENT_ID}_{CLIENT_ID}"
    )
    global_entity_id = registry.async_get_entity_id(
        "device_tracker", DOMAIN, "global_mac:02:00:00:00:00:01"
    )
    assert ap1_entity_id is not None
    assert global_entity_id is not None
    ap2_entity_id = registry.async_get_entity_id(
        "device_tracker", DOMAIN, f"{SECOND_AGENT_ID}_{CLIENT_ID}"
    )
    assert ap2_entity_id is not None
    ap2_state = hass.states.get(ap2_entity_id)
    assert ap2_state is not None
    assert ap2_state.attributes["friendly_name"] == "Old-Device-Name BE5000 Presence"
    assert hass.states.get(ap1_entity_id).attributes["friendly_name"] == (
        "Old-Device-Name W1700K Presence"
    )
    assert hass.states.get(global_entity_id).attributes["friendly_name"] == (
        "Old-Device-Name Global Presence"
    )

    device = dr.async_get(hass).async_get_device(
        connections={(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:00:01")}
    )
    assert device is not None
    assert device.name == "Old-Device-Name"

    primary.update_client(
        parse_client({**client("present"), "hostname": "Galaxy-S25"}),
        sequence=6,
    )
    await hass.async_block_till_done()
    assert (
        dr.async_get(hass)
        .async_get_device(
            connections={(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:00:01")}
        )
        .name
        == "Galaxy-S25"
    )
    assert hass.states.get(ap2_entity_id).attributes["friendly_name"] == (
        "Galaxy-S25 BE5000 Presence"
    )
    assert hass.states.get(ap1_entity_id).attributes["friendly_name"] == (
        "Galaxy-S25 W1700K Presence"
    )
    assert hass.states.get(global_entity_id).attributes["friendly_name"] == (
        "Galaxy-S25 Global Presence"
    )
    assert registry.async_get(global_entity_id).original_name == "Global Presence"
    assert registry.async_get(ap1_entity_id).original_name == "W1700K Presence"
    assert registry.async_get(ap2_entity_id).original_name == "BE5000 Presence"

    primary.update_client(parse_client(client("present")), sequence=7)
    await hass.async_block_till_done()
    # Empty metadata from either observer must not erase the latest valid hostname.
    mac_name = "02:00:00:00:00:01"
    assert (
        dr.async_get(hass)
        .async_get_device(connections={(dr.CONNECTION_NETWORK_MAC, mac_name)})
        .name
        == "Galaxy-S25"
    )
    assert hass.states.get(ap2_entity_id).attributes["friendly_name"] == (
        "Galaxy-S25 BE5000 Presence"
    )
    assert hass.states.get(ap1_entity_id).attributes["friendly_name"] == (
        "Galaxy-S25 W1700K Presence"
    )
    assert hass.states.get(global_entity_id).attributes["friendly_name"] == (
        "Galaxy-S25 Global Presence"
    )

    secondary.update_client(parse_client(client("present")), sequence=6)
    await hass.async_block_till_done()
    assert (
        dr.async_get(hass)
        .async_get_device(connections={(dr.CONNECTION_NETWORK_MAC, mac_name)})
        .name
        == "Galaxy-S25"
    )
    assert hass.states.get(ap2_entity_id).attributes["friendly_name"] == (
        "Galaxy-S25 BE5000 Presence"
    )

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_hostname_updates_when_all_trackers_are_disabled(hass) -> None:
    """Device metadata updates without relying on enabled tracker entities."""
    entry = _parent_entry(hass, enable_new_trackers=False)

    async def start_with_snapshot(manager, *, wait_for_snapshot=True) -> None:
        manager._store.apply_snapshot(
            parse_snapshot(snapshot("present")), available=True
        )

    with (
        patch(
            "custom_components.openwrt_presence.ObserverClient.async_get_info",
            side_effect=[
                parse_info(info()),
                parse_info({**info(), "agent_id": SECOND_AGENT_ID}),
            ],
        ),
        patch(
            "custom_components.openwrt_presence.ConnectionManager.async_start",
            autospec=True,
            side_effect=start_with_snapshot,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    client_entities = [
        item
        for item in registry.entities.values()
        if item.domain == "device_tracker"
        and item.platform == DOMAIN
        and item.config_entry_id == entry.entry_id
    ]
    assert len(client_entities) == 3
    assert all(
        item.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        for item in client_entities
    )
    assert all(hass.states.get(item.entity_id) is None for item in client_entities)

    device_registry = dr.async_get(hass)
    device = device_registry.async_get_device(
        connections={(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:00:01")}
    )
    assert device is not None
    assert device.name == "02:00:00:00:00:01"

    entry.runtime_data.observers["observer-one"].store.update_client(
        parse_client({**client("present"), "hostname": "Galaxy-S24"}),
        sequence=5,
    )
    await hass.async_block_till_done()

    device = device_registry.async_get_device(
        connections={(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:00:01")}
    )
    assert device is not None
    assert device.name == "Galaxy-S24"
    assert all(hass.states.get(item.entity_id) is None for item in client_entities)

    assert await hass.config_entries.async_unload(entry.entry_id)

 
async def test_global_presence_grace_period_handles_ap_roaming(hass) -> None:
    """A brief gap while roaming between APs does not create an away state."""
    entry = _parent_entry(hass)

    async def start_with_snapshot(manager, *, wait_for_snapshot=True) -> None:
        manager._store.apply_snapshot(
            parse_snapshot(snapshot("present")), available=True
        )

    with (
        patch(
            "custom_components.openwrt_presence.ObserverClient.async_get_info",
            side_effect=[
                parse_info(info()),
                parse_info({**info(), "agent_id": SECOND_AGENT_ID}),
            ],
        ),
        patch(
            "custom_components.openwrt_presence.ConnectionManager.async_start",
            autospec=True,
            side_effect=start_with_snapshot,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    global_entity_id = er.async_get(hass).async_get_entity_id(
        "device_tracker", DOMAIN, "global_mac:02:00:00:00:00:01"
    )
    assert global_entity_id is not None
    primary = entry.runtime_data.observers["observer-one"].store
    secondary = entry.runtime_data.observers["observer-two"].store

    primary.update_client(parse_client(client("absent")), sequence=6)
    secondary.update_client(parse_client(client("absent")), sequence=6)
    await hass.async_block_till_done()
    assert hass.states.get(global_entity_id).state == STATE_HOME

    secondary.update_client(parse_client(client("present")), sequence=7)
    await hass.async_block_till_done()
    assert hass.states.get(global_entity_id).state == STATE_HOME

    secondary.update_client(parse_client(client("absent")), sequence=8)
    await hass.async_block_till_done()
    assert hass.states.get(global_entity_id).state == STATE_HOME

    future = dt_util.utcnow() + timedelta(seconds=11)
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()
    assert hass.states.get(global_entity_id).state != STATE_HOME

    assert await hass.config_entries.async_unload(entry.entry_id)
