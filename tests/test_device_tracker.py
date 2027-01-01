"""Home Assistant entity behavior tests for the parent entry architecture."""

from types import MappingProxyType
from typing import cast
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import STATE_HOME, STATE_NOT_HOME
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.openwrt_presence.api import ObserverClient
from custom_components.openwrt_presence.config_flow import (
    CONF_ENABLE_NEW_TRACKERS,
    SUBENTRY_TYPE_OBSERVER,
)
from custom_components.openwrt_presence.const import (
    CONF_AGENT_ID,
    CONF_TOKEN,
    CONF_USE_SSL,
    CONF_VERIFY_SSL,
    DOMAIN,
)
from custom_components.openwrt_presence.device_tracker import (
    LegacyOpenWrtClientTracker,
    OpenWrtClientTracker,
    _async_migrate_legacy_entity_ids,
    _legacy_registered_client_ids,
)
from custom_components.openwrt_presence.manager import ConnectionManager
from custom_components.openwrt_presence.models import (
    ObserverInfo,
    parse_client,
    parse_info,
    parse_snapshot,
)
from custom_components.openwrt_presence.presence import aggregate_presence
from custom_components.openwrt_presence.runtime import (
    ObserverRuntimeData,
    OpenWrtPresenceRuntimeData,
)
from custom_components.openwrt_presence.store import ObserverStore

from .helpers import AGENT_ID, CLIENT_ID, TOKEN, client, info, snapshot

SECOND_AGENT_ID = "ffeeddccbbaa99887766554433221100"
SUBENTRY_A = "observer-one"
SUBENTRY_B = "observer-two"


def observer_data(agent_id: str) -> dict:
    """Return valid connection data for a configured observer."""
    return {
        "host": "router.local" if agent_id == AGENT_ID else "be5000.local",
        "port": 8787,
        CONF_TOKEN: TOKEN,
        CONF_USE_SSL: False,
        CONF_VERIFY_SSL: True,
        CONF_AGENT_ID: agent_id,
    }


def parent_entry(
    hass, *, two_observers: bool = True, enable_new_trackers: bool = True
) -> MockConfigEntry:
    """Create the single parent entry and its independent observer subentries."""
    subentries = [
        {
            "subentry_id": SUBENTRY_A,
            "subentry_type": SUBENTRY_TYPE_OBSERVER,
            "title": "W1700K",
            "unique_id": AGENT_ID,
            "data": observer_data(AGENT_ID),
        }
    ]
    if two_observers:
        subentries.append(
            {
                "subentry_id": SUBENTRY_B,
                "subentry_type": SUBENTRY_TYPE_OBSERVER,
                "title": "BE5000",
                "unique_id": SECOND_AGENT_ID,
                "data": observer_data(SECOND_AGENT_ID),
            }
        )
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="openwrt_presence_parent",
        title="OpenWrt Presence",
        data={},
        options={CONF_ENABLE_NEW_TRACKERS: enable_new_trackers},
    )
    entry.add_to_hass(hass)
    for subentry in subentries:
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType(subentry["data"]),
                subentry_type=subentry["subentry_type"],
                title=subentry["title"],
                unique_id=subentry["unique_id"],
                subentry_id=subentry["subentry_id"],
            ),
        )
    return entry


async def test_parent_setup_creates_ap_and_global_trackers_on_one_client(
    hass,
) -> None:
    """Two observer trackers and Global Presence share one MAC device."""
    entry = parent_entry(hass)

    async def start_with_snapshot(manager, *, wait_for_snapshot=True) -> None:
        state = "present" if manager._client._host == "router.local" else "absent"
        manager._store.apply_snapshot(parse_snapshot(snapshot(state)), available=True)

    with patch(
        "custom_components.openwrt_presence.ConnectionManager.async_start",
        autospec=True,
        side_effect=start_with_snapshot,
    ) as start:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    trackers = hass.states.async_all("device_tracker")
    assert len(trackers) == 3
    assert sum(state.state == STATE_HOME for state in trackers) == 2
    assert sum(state.state == STATE_NOT_HOME for state in trackers) == 1

    device = dr.async_get(hass).async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "02:00:00:00:00:01"), entry.entry_id
    )
    assert device is not None
    assert device.name == "Client 02:00:00:00:00:01"

    registry = er.async_get(hass)
    tracker_entries = [
        item
        for item in registry.entities.values()
        if item.domain == "device_tracker"
        and item.platform == DOMAIN
        and item.config_entry_id == entry.entry_id
    ]
    assert len(tracker_entries) == 3
    assert {item.device_id for item in tracker_entries} == {device.id}
    assert {item.unique_id for item in tracker_entries} == {
        f"{AGENT_ID}_{CLIENT_ID}",
        f"{SECOND_AGENT_ID}_{CLIENT_ID}",
        "global_mac:02:00:00:00:00:01",
    }
    assert {item.config_subentry_id for item in tracker_entries} == {None}
    assert start.await_count == 2


async def test_global_presence_never_treats_offline_observer_as_absent(hass) -> None:
    """Global state is present if one AP sees the client and unknown if both cannot."""
    entry = parent_entry(hass)
    stores = {
        SUBENTRY_A: ObserverStore(),
        SUBENTRY_B: ObserverStore(),
    }
    stores[SUBENTRY_A].apply_snapshot(
        parse_snapshot(snapshot("present")), available=True
    )
    stores[SUBENTRY_B].apply_snapshot(
        parse_snapshot(snapshot("absent")), available=True
    )
    entry.runtime_data = OpenWrtPresenceRuntimeData(
        observers={
            subentry_id: ObserverRuntimeData(
                subentry=entry.subentries[subentry_id],
                client=cast(ObserverClient, None),
                manager=cast(ConnectionManager, None),
                store=store,
                info=cast(ObserverInfo, parse_info(info())),
            )
            for subentry_id, store in stores.items()
        }
    )

    global_tracker = OpenWrtClientTracker(entry, CLIENT_ID, None)
    assert global_tracker.is_connected is True
    assert global_tracker.available

    stores[SUBENTRY_A].update_client(parse_client(client("absent")), 5)
    stores[SUBENTRY_B].set_available(False)
    assert global_tracker.is_connected is None
    assert not global_tracker.available
    assert aggregate_presence(stores, CLIENT_ID).is_connected is None

    stores[SUBENTRY_B].apply_snapshot(
        parse_snapshot(snapshot("absent")), available=True
    )
    assert global_tracker.is_connected is False
    assert global_tracker.available


async def test_new_trackers_remain_disabled_by_default(hass) -> None:
    """New client entities respect the integration's default opt-in setting."""
    entry = parent_entry(hass, two_observers=False, enable_new_trackers=False)
    store = ObserverStore()
    store.apply_snapshot(parse_snapshot(snapshot()), available=True)
    entry.runtime_data = OpenWrtPresenceRuntimeData(
        observers={
            SUBENTRY_A: ObserverRuntimeData(
                subentry=entry.subentries[SUBENTRY_A],
                client=cast(ObserverClient, None),
                manager=cast(ConnectionManager, None),
                store=store,
                info=cast(ObserverInfo, parse_info(info())),
            )
        }
    )
    tracker = OpenWrtClientTracker(entry, CLIENT_ID, SUBENTRY_A)
    assert not tracker.entity_registry_enabled_default


async def test_parent_entry_unloads_every_observer(hass) -> None:
    """Unloading the parent stops each independently managed stream."""
    entry = parent_entry(hass)

    async def start_without_wait(self, *, wait_for_snapshot=True) -> None:
        return None

    with (
        patch(
            "custom_components.openwrt_presence.ConnectionManager.async_start",
            autospec=True,
            side_effect=start_without_wait,
        ),
        patch(
            "custom_components.openwrt_presence.ConnectionManager.async_stop",
            new_callable=AsyncMock,
        ) as stop,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        assert await hass.config_entries.async_unload(entry.entry_id)

    assert stop.await_count == 2
    assert hass.states.async_all("device_tracker") == []


async def test_legacy_entry_recovers_registered_mac_clients_when_offline(hass) -> None:
    """Retain previously registered client IDs even before the AP reconnects."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=AGENT_ID,
        title="W1700K",
        data=observer_data(AGENT_ID),
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "device_tracker",
        DOMAIN,
        f"{AGENT_ID}_mac:02:00:00:00:00:01",
        config_entry=entry,
    )

    assert _legacy_registered_client_ids(hass, entry) == {"mac:02:00:00:00:00:01"}

    tracker = LegacyOpenWrtClientTracker(
        entry, ObserverStore(), "mac:02:00:00:00:00:01"
    )
    assert tracker.unique_id == f"{AGENT_ID}_mac:02:00:00:00:00:01"


async def test_legacy_entity_id_cleanup_preserves_user_registry_metadata(hass) -> None:
    """The legacy generated-ID cleanup must not reset user customizations."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=AGENT_ID,
        title="W1700K",
        data=observer_data(AGENT_ID),
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    registry_entry = registry.async_get_or_create(
        "device_tracker",
        DOMAIN,
        f"{AGENT_ID}_mac:02:00:00:00:00:01",
        config_entry=entry,
        suggested_object_id=f"openwrt_presence_{AGENT_ID}_mac_02_00_00_00_00_01",
    )
    area_id = ar.async_get(hass).async_create("Living room").id
    registry.async_update_entity(
        registry_entry.entity_id,
        name="Family phone",
        icon="mdi:cellphone",
        area_id=area_id,
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    _async_migrate_legacy_entity_ids(hass, entry)

    migrated = registry.async_get("device_tracker.client_02_00_00_00_00_01")
    assert migrated is not None
    assert migrated.unique_id == f"{AGENT_ID}_mac:02:00:00:00:00:01"
    assert migrated.name == "Family phone"
    assert migrated.icon == "mdi:cellphone"
    assert migrated.area_id == area_id
    assert migrated.disabled_by == er.RegistryEntryDisabler.USER


async def test_source_tracker_uses_other_observer_metadata_when_local_is_empty(
    hass,
) -> None:
    """An AP without DHCP still displays metadata learned by its peer AP."""
    entry = parent_entry(hass)
    ap_one_client = client()
    ap_one_client["hostname"] = "Fixture-Phone"
    ap_one_client["ip_address"] = "192.0.2.50"
    ap_two_client = client()
    ap_two_client["hostname"] = ""
    ap_two_client["ip_address"] = ""

    ap_one_snapshot = snapshot(clients=[ap_one_client])
    ap_one_snapshot["generated_at"] = "2026-07-23T12:05:00Z"
    ap_two_snapshot = snapshot(clients=[ap_two_client])
    ap_two_snapshot["generated_at"] = "2026-07-23T12:00:00Z"

    stores = {
        SUBENTRY_A: ObserverStore(),
        SUBENTRY_B: ObserverStore(),
    }
    stores[SUBENTRY_A].apply_snapshot(
        parse_snapshot(ap_one_snapshot), available=True
    )
    stores[SUBENTRY_B].apply_snapshot(
        parse_snapshot(ap_two_snapshot), available=True
    )
    entry.runtime_data = OpenWrtPresenceRuntimeData(
        observers={
            subentry_id: ObserverRuntimeData(
                subentry=entry.subentries[subentry_id],
                client=cast(ObserverClient, None),
                manager=cast(ConnectionManager, None),
                store=store,
                info=cast(ObserverInfo, parse_info(info())),
            )
            for subentry_id, store in stores.items()
        }
    )

    ap_two_tracker = OpenWrtClientTracker(entry, CLIENT_ID, SUBENTRY_B)
    global_tracker = OpenWrtClientTracker(entry, CLIENT_ID, None)

    assert ap_two_tracker.name == "Fixture-Phone BE5000 Presence"
    assert ap_two_tracker.extra_state_attributes["hostname"] == "Fixture-Phone"
    assert ap_two_tracker.extra_state_attributes["ip_address"] == "192.0.2.50"
    assert ap_two_tracker.extra_state_attributes["ip_address_source"] == SUBENTRY_A
    assert global_tracker.name == "Fixture-Phone Global Presence"
