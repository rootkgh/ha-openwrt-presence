"""Tests for cross-observer global presence aggregation."""

from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.openwrt_presence.const import DOMAIN
from custom_components.openwrt_presence.global_presence import GlobalPresenceCoordinator
from custom_components.openwrt_presence.models import parse_client, parse_snapshot
from custom_components.openwrt_presence.store import ObserverStore

from .helpers import CLIENT_ID, client, snapshot


def make_entry(hass, unique_id: str) -> MockConfigEntry:
    """Create a configured observer entry."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=unique_id)
    entry.add_to_hass(hass)
    return entry


def test_any_present_observer_means_home(hass) -> None:
    """A present client on one AP wins over absence on another."""
    first = make_entry(hass, "a" * 32)
    second = make_entry(hass, "b" * 32)
    store_a = ObserverStore()
    store_b = ObserverStore()
    store_a.apply_snapshot(parse_snapshot(snapshot("absent")), available=True)
    store_b.apply_snapshot(parse_snapshot(snapshot("present")), available=True)
    coordinator = GlobalPresenceCoordinator(hass)
    coordinator.register(first.entry_id, store_a, lambda _: None)
    coordinator.register(second.entry_id, store_b, lambda _: None)

    assert coordinator.state(CLIENT_ID) == "home"


def test_all_available_and_absent_means_not_home(hass) -> None:
    """Away requires authoritative absence from every configured AP."""
    first = make_entry(hass, "a" * 32)
    second = make_entry(hass, "b" * 32)
    store_a = ObserverStore()
    store_b = ObserverStore()
    store_a.apply_snapshot(parse_snapshot(snapshot("absent")), available=True)
    store_b.apply_snapshot(parse_snapshot(snapshot("absent")), available=True)
    coordinator = GlobalPresenceCoordinator(hass)
    coordinator.register(first.entry_id, store_a, lambda _: None)
    coordinator.register(second.entry_id, store_b, lambda _: None)

    assert coordinator.state(CLIENT_ID) == "not_home"


def test_unavailable_observer_prevents_false_away(hass) -> None:
    """A disconnected AP makes the aggregate unavailable unless another sees home."""
    first = make_entry(hass, "a" * 32)
    second = make_entry(hass, "b" * 32)
    store_a = ObserverStore()
    store_b = ObserverStore()
    store_a.apply_snapshot(parse_snapshot(snapshot("absent")), available=True)
    store_b.apply_snapshot(parse_snapshot(snapshot("absent")), available=False)
    coordinator = GlobalPresenceCoordinator(hass)
    coordinator.register(first.entry_id, store_a, lambda _: None)
    coordinator.register(second.entry_id, store_b, lambda _: None)

    assert coordinator.state(CLIENT_ID) == "unavailable"
    store_a.update_client(parse_client(client("present")), 5)
    assert coordinator.state(CLIENT_ID) == "home"


def test_unknown_is_preserved_unless_another_observer_sees_home(hass) -> None:
    """Unknown remains distinct from away and unavailable."""
    first = make_entry(hass, "a" * 32)
    second = make_entry(hass, "b" * 32)
    store_a = ObserverStore()
    store_b = ObserverStore()
    store_a.apply_snapshot(parse_snapshot(snapshot("unknown")), available=True)
    store_b.apply_snapshot(parse_snapshot(snapshot("absent")), available=True)
    coordinator = GlobalPresenceCoordinator(hass)
    coordinator.register(first.entry_id, store_a, lambda _: None)
    coordinator.register(second.entry_id, store_b, lambda _: None)

    assert coordinator.state(CLIENT_ID) == "unknown"
    store_b.update_client(parse_client(client("present")), 5)
    assert coordinator.state(CLIENT_ID) == "home"


def test_unknown_takes_priority_over_an_unavailable_observer(hass) -> None:
    """An explicit unknown observation outranks missing data from another AP."""
    first = make_entry(hass, "a" * 32)
    second = make_entry(hass, "b" * 32)
    store_a = ObserverStore()
    store_b = ObserverStore()
    store_a.apply_snapshot(parse_snapshot(snapshot("unknown")), available=True)
    store_b.apply_snapshot(parse_snapshot(snapshot("absent")), available=False)
    coordinator = GlobalPresenceCoordinator(hass)
    coordinator.register(first.entry_id, store_a, lambda _: None)
    coordinator.register(second.entry_id, store_b, lambda _: None)

    assert coordinator.state(CLIENT_ID) == "unknown"

    store_a.update_client(parse_client(client("present")), 5)
    assert coordinator.state(CLIENT_ID) == "home"


def test_owner_handoff_keeps_global_client_known(hass) -> None:
    """Removing the first observer elects a survivor without losing MAC identity."""
    first = make_entry(hass, "a" * 32)
    second = make_entry(hass, "b" * 32)
    store_a = ObserverStore()
    store_b = ObserverStore()
    store_a.apply_snapshot(parse_snapshot(snapshot("present")), available=True)
    store_b.apply_snapshot(parse_snapshot(snapshot("absent")), available=True)
    additions_a: list[set[str]] = []
    additions_b: list[set[str]] = []
    coordinator = GlobalPresenceCoordinator(hass)
    coordinator.register(first.entry_id, store_a, additions_a.append)
    coordinator.register(second.entry_id, store_b, additions_b.append)
    registry = er.async_get(hass)
    registry_entry = registry.async_get_or_create(
        "device_tracker",
        DOMAIN,
        f"global_{CLIENT_ID}",
        config_entry=first,
    )
    notifications: list[bool] = []
    coordinator.subscribe_client(CLIENT_ID, lambda: notifications.append(True))

    coordinator.unregister(first.entry_id)

    handoff_notifications = len(notifications)
    store_a.update_client(parse_client(client("absent")), 6)
    assert len(notifications) == handoff_notifications

    store_b.update_client(parse_client(client("present")), 7)
    assert len(notifications) > handoff_notifications
    assert coordinator.state(CLIENT_ID) == "home"

    assert coordinator._owner == second.entry_id
    assert additions_b
    assert CLIENT_ID in additions_b[-1]
    assert (
        registry.async_get(registry_entry.entity_id).config_entry_id == second.entry_id
    )


def test_second_observer_registration_refreshes_existing_global_tracker(hass) -> None:
    """Registering the final observer refreshes already-created global entities."""
    first = make_entry(hass, "a" * 32)
    second = make_entry(hass, "b" * 32)
    store_a = ObserverStore()
    store_b = ObserverStore()
    store_a.apply_snapshot(parse_snapshot(snapshot("absent")), available=True)
    store_b.apply_snapshot(parse_snapshot(snapshot("absent")), available=True)
    coordinator = GlobalPresenceCoordinator(hass)
    coordinator.register(first.entry_id, store_a, lambda _: None)

    notifications: list[bool] = []
    coordinator.subscribe_client(CLIENT_ID, lambda: notifications.append(True))

    # The second entry is configured but not yet registered, so the existing
    # global entity must not claim authoritative absence.
    assert coordinator.state(CLIENT_ID) == "unavailable"

    coordinator.register(second.entry_id, store_b, lambda _: None)

    assert coordinator.state(CLIENT_ID) == "not_home"
    assert notifications == [True]


def test_new_duplicate_mac_subscribes_to_the_discovering_observer(hass) -> None:
    """A second observer's later discovery must notify the global entity."""
    first = make_entry(hass, "a" * 32)
    second = make_entry(hass, "b" * 32)
    store_a = ObserverStore()
    store_b = ObserverStore()
    store_a.apply_snapshot(parse_snapshot(snapshot("absent")), available=True)
    store_b.apply_snapshot(parse_snapshot(snapshot(clients=[])), available=True)
    coordinator = GlobalPresenceCoordinator(hass)
    coordinator.register(first.entry_id, store_a, lambda _: None)
    coordinator.register(second.entry_id, store_b, lambda _: None)

    notifications: list[bool] = []
    coordinator.subscribe_client(CLIENT_ID, lambda: notifications.append(True))

    store_b.update_client(parse_client(client("present")), 5)
    assert coordinator.state(CLIENT_ID) == "home"
    discovery_notifications = len(notifications)

    store_b.update_client(parse_client(client("absent")), 6)

    assert coordinator.state(CLIENT_ID) == "not_home"
    assert len(notifications) > discovery_notifications


def test_two_observer_reconnect_restores_authoritative_away_state(hass) -> None:
    """A reconnect only restores away after every configured observer is ready."""
    first = make_entry(hass, "a" * 32)
    second = make_entry(hass, "b" * 32)
    store_a = ObserverStore()
    store_b = ObserverStore()
    store_a.apply_snapshot(parse_snapshot(snapshot("absent")), available=True)
    store_b.apply_snapshot(parse_snapshot(snapshot("present")), available=True)
    coordinator = GlobalPresenceCoordinator(hass)
    coordinator.register(first.entry_id, store_a, lambda _: None)
    coordinator.register(second.entry_id, store_b, lambda _: None)

    assert coordinator.state(CLIENT_ID) == "home"

    store_a.set_available(False)
    store_b.set_available(False)
    assert coordinator.state(CLIENT_ID) == "unavailable"

    store_a.apply_snapshot(parse_snapshot(snapshot("absent")), available=True)
    assert coordinator.state(CLIENT_ID) == "unavailable"

    store_b.apply_snapshot(parse_snapshot(snapshot("absent")), available=True)
    assert coordinator.state(CLIENT_ID) == "not_home"


def test_global_entity_identity_survives_client_eviction_and_rediscovery(hass) -> None:
    """A MAC removed from snapshots keeps its registry identity when rediscovered."""
    entry = make_entry(hass, "a" * 32)
    first_store = ObserverStore()
    first_store.apply_snapshot(parse_snapshot(snapshot("present")), available=True)
    additions: list[set[str]] = []
    coordinator = GlobalPresenceCoordinator(hass)
    coordinator.register(entry.entry_id, first_store, additions.append)

    registry = er.async_get(hass)
    global_entry = registry.async_get_or_create(
        "device_tracker",
        DOMAIN,
        f"global_{CLIENT_ID}",
        config_entry=entry,
    )
    entity_id = global_entry.entity_id

    first_store.remove_client(CLIENT_ID, 5)
    assert coordinator.state(CLIENT_ID) == "not_home"
    first_store.apply_snapshot(parse_snapshot(snapshot(clients=[])), available=True)
    coordinator.unregister(entry.entry_id)

    # A fresh observer snapshot can omit the MAC, but the registry remains the
    # source of truth for the stable global entity identity.
    restarted_store = ObserverStore()
    restarted_store.apply_snapshot(parse_snapshot(snapshot(clients=[])), available=True)
    restarted_additions: list[set[str]] = []
    coordinator.register(entry.entry_id, restarted_store, restarted_additions.append)

    assert CLIENT_ID in restarted_additions[0]
    assert coordinator.state(CLIENT_ID) == "not_home"
    restored_entry = registry.async_get(entity_id)
    assert restored_entry is not None
    assert restored_entry.unique_id == f"global_{CLIENT_ID}"
    assert restored_entry.entity_id == entity_id

    restarted_store.update_client(parse_client(client("present")), 6)
    assert coordinator.state(CLIENT_ID) == "home"
