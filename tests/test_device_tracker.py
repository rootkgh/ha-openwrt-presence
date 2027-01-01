"""Home Assistant entity behavior tests."""

from unittest.mock import AsyncMock, patch

from homeassistant.const import STATE_HOME, STATE_NOT_HOME, STATE_UNAVAILABLE
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.openwrt_presence.config_flow import CONF_ENABLE_NEW_TRACKERS
from custom_components.openwrt_presence.const import (
    CONF_AGENT_ID,
    CONF_TOKEN,
    CONF_USE_SSL,
    CONF_VERIFY_SSL,
    DOMAIN,
)
from custom_components.openwrt_presence.device_tracker import (
    OpenWrtClientTracker,
    OpenWrtGlobalClientTracker,
)
from custom_components.openwrt_presence.presence import PresenceCoordinator
from custom_components.openwrt_presence.models import (
    parse_client,
    parse_info,
    parse_snapshot,
)
from custom_components.openwrt_presence.store import ObserverStore

from .helpers import AGENT_ID, CLIENT_ID, TOKEN, client, info, snapshot


def make_tracker(
    hass, state: str = "present"
) -> tuple[OpenWrtClientTracker, ObserverStore]:
    """Create an enabled tracker backed by authoritative in-memory state."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=AGENT_ID,
        title="Observer",
        options={CONF_ENABLE_NEW_TRACKERS: True},
    )
    entry.add_to_hass(hass)
    store = ObserverStore()
    store.apply_snapshot(parse_snapshot(snapshot(state)), available=True)
    return OpenWrtClientTracker(entry, store, CLIENT_ID), store


async def test_literal_state_mapping_and_namespaced_identity(hass) -> None:
    """Present, absent, unknown, and unavailable remain distinguishable."""
    tracker, store = make_tracker(hass)
    tracker.hass = hass

    assert tracker.unique_id == f"{AGENT_ID}_{CLIENT_ID}"
    assert tracker.is_connected is True
    assert tracker.available
    assert tracker.mac_address == "02:00:00:00:00:01"

    store.update_client(parse_client(client("absent")), 5)
    assert tracker.is_connected is False
    store.update_client(parse_client(client("unknown")), 6)
    assert tracker.is_connected is None
    store.set_available(False)
    assert not tracker.available
    assert tracker.is_connected is None


async def test_authoritative_snapshot_omission_means_away(hass) -> None:
    """A registered client omitted after restart is away, not unavailable."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=AGENT_ID,
        title="Router",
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
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "device_tracker",
        DOMAIN,
        f"{AGENT_ID}_{CLIENT_ID}",
        config_entry=entry,
        suggested_object_id="phone",
    )

    async def start_with_empty_snapshot(manager) -> None:
        manager._store.apply_snapshot(
            parse_snapshot(snapshot(clients=[])), available=True
        )

    with (
        patch(
            "custom_components.openwrt_presence.ObserverClient.async_get_info",
            AsyncMock(return_value=parse_info(info())),
        ),
        patch(
            "custom_components.openwrt_presence.ConnectionManager.async_start",
            autospec=True,
            side_effect=start_with_empty_snapshot,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get("device_tracker.phone")
    assert state is not None
    assert state.state == STATE_NOT_HOME


async def test_entity_names_follow_hostname_and_observer(hass) -> None:
    """AP tracker names use the observer label and latest hostname."""
    tracker, store = make_tracker(hass)
    tracker.hass = hass
    raw = client("present")
    raw["hostname"] = "phone"
    store.update_client(parse_client(raw), 5)
    coordinator = PresenceCoordinator()
    coordinator.register(AGENT_ID, store)
    hass.data.setdefault(DOMAIN, {})["presence_coordinator"] = coordinator

    assert tracker.name == "Observer · phone"
    assert tracker.device_info["name"] == "phone"
    global_tracker = OpenWrtGlobalClientTracker(
        coordinator, CLIENT_ID, enabled_default=False
    )
    assert global_tracker.name == "Global · phone"


async def test_disabled_by_default(hass) -> None:
    """New client trackers require explicit user opt-in."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=AGENT_ID)
    entry.add_to_hass(hass)
    store = ObserverStore()
    store.apply_snapshot(parse_snapshot(snapshot()), available=True)
    tracker = OpenWrtClientTracker(entry, store, CLIENT_ID)

    assert not tracker.entity_registry_enabled_default


async def test_config_entry_creates_push_tracker_and_unloads(hass) -> None:
    """A real config-entry setup writes push state and unloads cleanly."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=AGENT_ID,
        title="Observer",
        data={
            "host": "router.local",
            "port": 8787,
            CONF_TOKEN: TOKEN,
            CONF_USE_SSL: False,
            CONF_VERIFY_SSL: True,
            CONF_AGENT_ID: AGENT_ID,
        },
        options={CONF_ENABLE_NEW_TRACKERS: True},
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
        ) as start,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    states = hass.states.async_all("device_tracker")
    assert len(states) == 2
    entity_id = "device_tracker.client_02_00_00_00_00_01"
    global_entity_id = er.async_get(hass).async_get_entity_id(
        "device_tracker", DOMAIN, f"global_{CLIENT_ID}"
    )
    assert global_entity_id is not None
    assert hass.states.get(entity_id).state == STATE_HOME
    assert hass.states.get(global_entity_id).state == STATE_HOME
    first_entity = er.async_get(hass).async_get(entity_id)
    global_entry = er.async_get(hass).async_get(global_entity_id)
    assert first_entity is not None
    assert global_entry is not None
    assert hass.states.get(global_entity_id).name == "Global · 02:00:00:00:00:01"
    assert hass.states.get(entity_id).name == "Observer · 02:00:00:00:00:01"
    device = dr.async_get(hass).async_get_device(
        connections={(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:00:01")}
    )
    assert device is not None
    assert device.name == "02:00:00:00:00:01"
    entity_entry = er.async_get(hass).async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == device.id
    start.assert_awaited_once()

    entry.runtime_data.store.update_client(parse_client(client("absent")), 5)
    assert hass.states.get(entity_id).state == STATE_NOT_HOME

    second_id = "mac:02:00:00:00:00:02"
    entry.runtime_data.store.update_client(
        parse_client(client("present", second_id)), 6
    )
    await hass.async_block_till_done()
    assert len(hass.states.async_all("device_tracker")) == 4

    with patch(
        "custom_components.openwrt_presence.ConnectionManager.async_stop",
        AsyncMock(),
    ) as stop:
        assert await hass.config_entries.async_unload(entry.entry_id)
    stop.assert_awaited_once()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert hass.states.get(global_entity_id).state == STATE_UNAVAILABLE


async def test_global_tracker_is_unique_and_transfers_with_owner(hass) -> None:
    """Only one Global entity exists and it survives its owning AP unloading."""
    second_agent_id = "11112222333344445555666677778888"

    def make_entry(agent_id: str, title: str, host: str) -> MockConfigEntry:
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=agent_id,
            title=title,
            data={
                "host": host,
                "port": 8787,
                CONF_TOKEN: TOKEN,
                CONF_USE_SSL: False,
                CONF_VERIFY_SSL: True,
                CONF_AGENT_ID: agent_id,
            },
            options={CONF_ENABLE_NEW_TRACKERS: True},
        )
        entry.add_to_hass(hass)
        return entry

    first = make_entry(AGENT_ID, "AP1", "ap1.local")
    second_info = info()
    second_info["agent_id"] = second_agent_id

    async def start_with_snapshot(manager) -> None:
        state = "present" if manager._entry.data["host"] == "ap1.local" else "absent"
        manager._store.apply_snapshot(parse_snapshot(snapshot(state)), available=True)

    with (
        patch(
            "custom_components.openwrt_presence.ObserverClient.async_get_info",
            AsyncMock(side_effect=[parse_info(info()), parse_info(second_info)]),
        ),
        patch(
            "custom_components.openwrt_presence.ConnectionManager.async_start",
            autospec=True,
            side_effect=start_with_snapshot,
        ),
    ):
        assert await hass.config_entries.async_setup(first.entry_id)
        await hass.async_block_till_done()
        second = make_entry(second_agent_id, "AP2", "ap2.local")
        assert await hass.config_entries.async_setup(second.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    global_entity_id = registry.async_get_entity_id(
        "device_tracker", DOMAIN, f"global_{CLIENT_ID}"
    )
    assert global_entity_id is not None
    assert len(hass.states.async_all("device_tracker")) == 3
    assert hass.states.get(global_entity_id).state == STATE_HOME

    first_entity_id = registry.async_get_entity_id(
        "device_tracker", DOMAIN, f"{AGENT_ID}_{CLIENT_ID}"
    )
    second_entity_id = registry.async_get_entity_id(
        "device_tracker", DOMAIN, f"{second_agent_id}_{CLIENT_ID}"
    )
    first_entity = registry.async_get(first_entity_id) if first_entity_id else None
    second_entity = registry.async_get(second_entity_id) if second_entity_id else None
    global_entity = registry.async_get(global_entity_id)
    assert first_entity is not None
    assert second_entity is not None
    assert global_entity is not None
    assert first_entity.device_id == second_entity.device_id == global_entity.device_id
    assert hass.states.get(first_entity_id).name == "AP1 · 02:00:00:00:00:01"
    assert hass.states.get(second_entity_id).name == "AP2 · 02:00:00:00:00:01"
    assert hass.states.get(global_entity_id).name == "Global · 02:00:00:00:00:01"

    assert await hass.config_entries.async_unload(first.entry_id)
    await hass.async_block_till_done()

    # Home Assistant retains the unloaded AP1 entity as a restored
    # unavailable state; only the live AP2 tracker and Global tracker remain.
    first_entity_id = registry.async_get_entity_id(
        "device_tracker", DOMAIN, f"{AGENT_ID}_{CLIENT_ID}"
    )
    second_entity_id = registry.async_get_entity_id(
        "device_tracker", DOMAIN, f"{second_agent_id}_{CLIENT_ID}"
    )
    assert first_entity_id is not None
    assert second_entity_id is not None
    assert hass.states.get(first_entity_id).state == STATE_UNAVAILABLE
    assert hass.states.get(second_entity_id).state == STATE_NOT_HOME
    assert hass.states.get(global_entity_id).state == STATE_NOT_HOME
    global_registry_entry = registry.async_get(global_entity_id)
    assert global_registry_entry is not None
    assert global_registry_entry.config_entry_id == second.entry_id
